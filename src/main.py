"""V2.2.1 Production Runtime Entrypoint: Wires All 8 Resident Async Services under F10 Supervisor.

Usage:
    uv run python -m src.main [--check-only] [--config-dir config]

Services supervised by `ServiceSupervisor` (SPEC-001 BF-00 & DD-F10):
1. `f01_macro_ingestor`         - Public Web/RSS (or read-only Telethon) ingest + 3-stage prefilter + extractor
2. `f01_macro_ttl_decay`        - Every-10-min 0-Token TTL decay & MacroStateBoard refresh
3. `f02_market_sync_scheduler`  - US Equity RTH 1H/1D close sync + 08:00 ET earnings sync + manual /analyze sync
4. `f03_f05_scan_pa_worker`     - Stage-1 (1W/1D) -> Stage-2 (1H) -> F04 Router -> F05 Clean-Room Node-B + SHA256 freeze
5. `f06_macro_fusion_worker`    - Node-C SHA256 verify + VAL-009 + STK-NEV-003 + DA >=2 + atomic TBL-09/15 P1
6. `f08_invalidation_monitor`   - 0-Token post-entry 12-rule INV-* monitor (immune to LLM budget exhaustion)
7. `f07_delivery_and_bot`       - TBL-15 OutboxDispatcher (P1-P4, AT_MOST_ONCE vs AT_LEAST_ONCE) + PTB Bot polling
8. `f09_f10_review_maintenance` - Dual-track MFE/MAE tracker, Sunday postmortem, 30s lease reclaimer, 90d cleanup
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from src.agents.macro_reviewer import (
    DeterministicMacroReviewerBackend,
    MacroFusionService,
    MacroReviewerBackend,
    find_active_veto_risk_window,
)
from src.agents.models import BenchmarkMarketContext
from src.agents.store import FusionRepository, PostgreSQLFusionRepository
from src.chart_renderer import render_invalidation_chart
from src.core.budget import BudgetExceededError, BudgetGuard
from src.core.clock import Clock, SystemClock
from src.core.config import AppConfig, load_app_config
from src.core.event_bus import InProcessEventBus
from src.core.events import (
    CandleClosedEvent,
    EarningsSyncedEvent,
    HighImpactMacroEvent,
    ManualAnalyzeRequestEvent,
    PASetupFrozenEvent,
    RawTelegramMessageEvent,
    SystemHealthAlertEvent,
    UserActionFeedbackEvent,
)
from src.core.logging import configure_logging
from src.core.supervisor import ServiceSupervisor, run_outbox_lease_reclaimer
from uuid import uuid4
from src.delivery.formatter import escape_html
from src.delivery.callbacks import (
    AdminAuthGuard,
    BotInteractionStore,
    CallbackRouter,
    PostgreSQLBotInteractionStore,
)
from src.delivery.commands import AdminCommandRouter
from src.delivery.outbox_dispatcher import (
    MuteController,
    OutboxDispatcher,
    OutboxStateStore,
    PostgreSQLOutboxStateStore,
    TelegramTransport,
)
from src.delivery.tg_bot import PTBTelegramTransport, build_telegram_application
from src.execution.base import DisabledExecutionGateway
from src.invalidation_monitor import PostEntryInvalidationMonitor
from src.knowledge.models import ContextFingerprint
from src.knowledge.router import KnowledgeRouter
from src.llm_vision import OfflineHeuristicAnalyst, VisionPAAnalyst
from src.macro.extractor import DeterministicRuleMacroExtractor, MacroExtractor
from src.macro.gemini_macro_ai import (
    GeminiMacroBoardSynthesizer,
    GeminiMacroExtractor,
    build_us_market_pricing_anchor,
)
from src.macro.prefilter import TelegramPrefilter
from src.macro.sources.ocmacro_fed_client import OCMacroFedHawkDoveClient
from src.macro.sources.public_web_adapter import PublicWebTelegramAdapter
from src.macro.state_board import MacroPipelineService, MacroStateBoardService
from src.macro.store import MacroRepository, PostgreSQLMacroRepository
from src.market.calendar import NY_TZ, expected_1h_bar_schedule_utc, is_half_day, is_trading_day
from src.market.parquet_store import ParquetCandleStore
from src.market.router import MarketDataRouter
from src.pa_assistant import FridayPAAssistant
from src.pipeline import PurePAPipeline
from src.position_store import PositionRepository, PostgreSQLPositionRepository
from src.review.mfe_mae_tracker import DualTrackMFEMAETracker
from src.review.postmortem import PostmortemEngine
from src.review.store import PostgreSQLReviewRepository, ReviewRepository
from src.scanner import build_benchmark_context, evaluate_stage1, evaluate_stage2_drilldown
from src.storage.database import DatabaseManager
from src.storage.repositories import OutboxItem, PostgreSQLRepository, TradingRepository
from src.validator import AlBrooksHardValidator, load_valid_rule_ids

logger = logging.getLogger(__name__)
UTC = timezone.utc
PROJECT_ROOT = Path(__file__).resolve().parent.parent

_CYCLE_ZH: dict[str, str] = {
    "SPIKE_BULL": "多头强突破",
    "TIGHT_BULL_CHANNEL": "多头窄通道",
    "BROAD_BULL_CHANNEL": "多头宽通道",
    "TRADING_RANGE": "震荡区间",
    "BROAD_BEAR_CHANNEL": "空头宽通道",
    "TIGHT_BEAR_CHANNEL": "空头窄通道",
    "SPIKE_BEAR": "空头强突破",
}
_ZONE_ZH: dict[str, str] = {
    "EMA20_TOUCH": "回踩日线 EMA20",
    "PB_50_618": "50%/61.8% 黄金回调区",
    "CHANNEL_PB": "日线通道沿测试",
    "MTR_SECOND_TEST": "主要趋势反转二次测试",
    "TR_EXTREME_FBO": "区间极值假破测试",
    "BO_FOLLOW_THROUGH": "突破跟随延续",
    "MANUAL_FORCE": "手动强制下钻看图",
}
_ROLE_ZH: dict[str, str] = {
    "ENTRY_PLAYBOOK": "机会",
    "TRAP_WARNING": "陷阱防错",
    "DISCRIMINATOR": "甄别",
}


def _cycle_cn(code: str) -> str:
    return _CYCLE_ZH.get(code, code)


class _LogOnlyTelegramTransport(TelegramTransport):
    """Safe dry-run transport when TG_BOT_TOKEN is unset; logs deliveries without crashing."""

    async def send_formatted(self, chat_id: int, message) -> int:
        logger.info(
            "DRY_RUN Telegram delivery (chat_id=%s, photos=%d, len=%d)",
            chat_id,
            len(message.photo_paths),
            len(message.caption_html),
            extra={"service": "f07_dry_run_transport"},
        )
        return int(datetime.now(UTC).timestamp())


def purge_old_artifacts(root_dir: Path, max_age_days: int, now_utc: datetime) -> int:
    """F10-P07: Remove archived chart PNGs / pending job files older than `max_age_days`."""
    if not root_dir.exists():
        return 0
    cutoff_ts = (now_utc - timedelta(days=max_age_days)).timestamp()
    removed = 0
    for path in root_dir.rglob("*"):
        if not path.is_file():
            continue
        try:
            if path.stat().st_mtime < cutoff_ts:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


class TradingBotApplication:
    """Composable production runtime container holding all 8 services & dependencies."""

    def __init__(
        self,
        config: AppConfig,
        clock: Optional[Clock] = None,
        db_manager: Optional[DatabaseManager] = None,
        trading_repo: Optional[TradingRepository] = None,
        macro_repo: Optional[MacroRepository] = None,
        fusion_repo: Optional[FusionRepository] = None,
        position_repo: Optional[PositionRepository] = None,
        review_repo: Optional[ReviewRepository] = None,
        outbox_store: Optional[OutboxStateStore] = None,
        interaction_store: Optional[BotInteractionStore] = None,
        telegram_transport: Optional[TelegramTransport] = None,
        vision_analyst: Optional[VisionPAAnalyst] = None,
        pa_assistant: Optional[FridayPAAssistant] = None,
        macro_extractor: Optional[MacroExtractor] = None,
        macro_reviewer_backend: Optional[MacroReviewerBackend] = None,
        market_router: Optional[MarketDataRouter] = None,
        project_root: Path = PROJECT_ROOT,
        enable_ptb_polling: bool = True,
        outbox_poll_interval_sec: float = 1.0,
        lease_reclaim_interval_sec: float = 30.0,
        ttl_decay_interval_sec: float = 600.0,
        market_tick_interval_sec: float = 15.0,
    ):
        self.config = config
        self.project_root = Path(project_root)
        self.clock = clock or SystemClock()
        self.event_bus = InProcessEventBus()
        # Seam 5: Physically disabled execution gateway (ZERO auto-orders, SL or TP)
        self.execution_gateway = DisabledExecutionGateway()

        self.db_manager = db_manager
        if self.db_manager is None and trading_repo is None:
            self.db_manager = DatabaseManager(
                database_url=config.env.database_url,
                pool_size=config.env.db_pool_size,
                max_overflow=config.env.db_max_overflow,
            )

        sf = self.db_manager.session_factory if self.db_manager is not None else None
        self.trading_repo = trading_repo or PostgreSQLRepository(sf)  # type: ignore[arg-type]
        self.macro_repo = macro_repo or PostgreSQLMacroRepository(sf)  # type: ignore[arg-type]
        self.fusion_repo = fusion_repo or PostgreSQLFusionRepository(sf)  # type: ignore[arg-type]
        self.position_repo = position_repo or PostgreSQLPositionRepository(sf)  # type: ignore[arg-type]
        self.review_repo = review_repo or PostgreSQLReviewRepository(sf)  # type: ignore[arg-type]
        self.outbox_store = outbox_store or PostgreSQLOutboxStateStore(sf)  # type: ignore[arg-type]
        self.interaction_store = interaction_store or PostgreSQLBotInteractionStore(sf)  # type: ignore[arg-type]

        # Platform guards (F10)
        self.budget_guard = BudgetGuard(
            repo=self.trading_repo,
            clock=self.clock,
            daily_budget_usd=config.env.llm_daily_budget_usd,
            event_bus=self.event_bus,
        )
        self.supervisor = ServiceSupervisor(clock=self.clock, event_bus=self.event_bus)

        # F01 Macro Engine (Route 1: 24/7 Gemini AI rolling intelligence when configured)
        self.prefilter = TelegramPrefilter(
            config=config.telegram,
            repo=self.macro_repo,
            clock=self.clock,
        )
        watchlist_sym_set = {w.symbol for w in config.watchlist.watchlist if w.enabled}
        self.ocmacro_fed_client: Optional[OCMacroFedHawkDoveClient] = (
            OCMacroFedHawkDoveClient(
                cache_path=config.env.data_dir / "cache" / "ocmacro_fed_hawk_dove.json",
                proxy_url=config.env.http_proxy,
            )
            if config.env.app_env != "test"
            else None
        )
        self._macro_ai_enabled = False
        self.macro_board_synthesizer: Optional[GeminiMacroBoardSynthesizer] = None
        resolved_extractor: MacroExtractor
        if macro_extractor is not None:
            resolved_extractor = macro_extractor
        elif (
            config.env.macro_llm_enabled
            and config.env.effective_gemini_api_key
            and config.env.app_env != "test"
        ):
            self._macro_ai_enabled = True
            resolved_extractor = GeminiMacroExtractor(
                api_key=config.env.effective_gemini_api_key,
                primary_model=config.env.macro_extract_model,
                fallback_models=("gemini-3.1-flash-lite", config.env.macro_synthesis_model),
                repo=self.trading_repo,
                budget_guard=self.budget_guard,
                clock=self.clock,
                event_bus=self.event_bus,
                tz_name=config.env.app_timezone,
            )
            self.macro_board_synthesizer = GeminiMacroBoardSynthesizer(
                api_key=config.env.effective_gemini_api_key,
                primary_model=config.env.macro_synthesis_model,
                fallback_models=(config.env.macro_synthesis_fallback_model, "gemini-3.1-flash-lite"),
                repo=self.trading_repo,
                budget_guard=self.budget_guard,
                clock=self.clock,
                event_bus=self.event_bus,
                tz_name=config.env.app_timezone,
                market_context_provider=lambda: build_us_market_pricing_anchor(self.parquet_store),
                fed_context_provider=(
                    (lambda: self.ocmacro_fed_client.get_cached_context(self.clock.now_utc()))
                    if self.ocmacro_fed_client is not None
                    else None
                ),
            )
            logger.info(
                "F01 AI rolling macro engine enabled (extract=%s, synthesis=%s, fallback=%s)",
                config.env.macro_extract_model,
                config.env.macro_synthesis_model,
                config.env.macro_synthesis_fallback_model,
                extra={"service": "runtime_init"},
            )
        else:
            resolved_extractor = DeterministicRuleMacroExtractor()

        self.state_board_service = MacroStateBoardService(
            repo=self.macro_repo,
            event_bus=self.event_bus,
            clock=self.clock,
            watchlist_symbols=watchlist_sym_set,
            board_synthesizer=(
                self.macro_board_synthesizer.synthesize
                if self.macro_board_synthesizer is not None
                else None
            ),
        )
        self.macro_pipeline = MacroPipelineService(
            prefilter=self.prefilter,
            state_board_service=self.state_board_service,
            repo=self.macro_repo,
            extractor=resolved_extractor,
            defer_board_refresh=self._macro_ai_enabled,
        )
        self._macro_poll_lock = asyncio.Lock()
        self._macro_synth_lock = asyncio.Lock()
        self._market_sync_lock = asyncio.Lock()
        self._macro_channel_last_ids: dict[str, Optional[int]] = {}
        self._macro_channel_next_due: dict[str, datetime] = {}

        # F02 Market Data & Parquet Store
        self.parquet_store = ParquetCandleStore(config.env.data_dir)
        self.market_router = market_router or MarketDataRouter(
            config=config,
            store=self.parquet_store,
            clock=self.clock,
            event_bus=self.event_bus,
            session_factory=sf,
        )

        # F04 Knowledge Router & F05 Clean-Room Pipeline
        self.knowledge_router = KnowledgeRouter(project_root=self.project_root)
        rules_file = self.project_root / "rules" / "al_brooks_core.md"
        self.rules_text = (
            rules_file.read_text(encoding="utf-8") if rules_file.exists() else "Al Brooks Core Rules"
        )
        valid_rule_ids = load_valid_rule_ids(rules_file) if rules_file.exists() else set()
        rg = config.risk_guards
        self.validator = AlBrooksHardValidator(
            valid_rule_ids=valid_rule_ids,
            min_swing_rr=rg.min_swing_net_rr,
            min_with_trend_rr=rg.min_with_trend_net_rr,
            allow_scalp=rg.allow_scalp,
            min_sl_atr=rg.min_sl_atr,
            max_sl_atr=rg.max_sl_atr,
            spike_max_sl_atr=rg.spike_max_sl_atr,
            max_entry_offset_atr=rg.max_entry_offset_atr,
        )
        self.vision_analyst = vision_analyst or OfflineHeuristicAnalyst()
        self._pa_ai_enabled = False
        self.pa_assistant: Optional[FridayPAAssistant] = None
        if pa_assistant is not None:
            self.pa_assistant = pa_assistant
            self._pa_ai_enabled = True
        elif (
            config.env.pa_vision_enabled
            and config.env.effective_gemini_api_key
            and config.env.app_env != "test"
        ):
            from src.annotation_cache import AnnotationAuditLogger, AnnotationStageCache

            self._pa_ai_enabled = True
            self.pa_assistant = FridayPAAssistant(
                api_key=config.env.effective_gemini_api_key,
                knowledge_router=self.knowledge_router,
                validator=self.validator,
                primary_model=config.env.pa_vision_model,
                fallback_models=("gemini-3.1-flash-lite", config.env.pa_vision_fallback_model),
                repo=self.trading_repo,
                budget_guard=self.budget_guard,
                clock=self.clock,
                stock_context_provider=self._build_stock_qa_context,
                known_symbols_provider=self._list_known_symbols,
                audit_log_path=config.env.data_dir / "logs" / "pa_card_audit.jsonl",
                v3_annotation_mode=config.env.pa_v3_annotation_mode,
                pass2_vision_mode=config.env.pa_pass2_vision_mode,
                stage_cache=AnnotationStageCache(
                    cache_path=config.env.data_dir / "cache" / "pa_v3_stage_cache.json"
                ),
                annotation_audit_logger=AnnotationAuditLogger(
                    log_path=config.env.data_dir / "logs" / "pa_annotation_audit.jsonl"
                ),
            )
            logger.info(
                "Friday-style PA vision & 112-card Q&A engine enabled (primary=%s, fallback=%s, v3_mode=%s, pass2_vision=%s)",
                config.env.pa_vision_model,
                config.env.pa_vision_fallback_model,
                config.env.pa_v3_annotation_mode,
                config.env.pa_pass2_vision_mode,
                extra={"service": "runtime_init"},
            )
        self.pa_pipeline = PurePAPipeline(
            analyst=self.vision_analyst,
            validator=self.validator,
            rules_text=self.rules_text,
            max_attempts=rg.max_pa_attempts,
            event_bus=self.event_bus,
        )

        # F06 Node-C Macro Fusion
        self.macro_fusion = MacroFusionService(
            macro_repo=self.macro_repo,
            fusion_repo=self.fusion_repo,
            event_bus=self.event_bus,
            clock=self.clock,
            reviewer_backend=macro_reviewer_backend or DeterministicMacroReviewerBackend(),
            overlap_threshold=rg.signal_dedup_overlap_threshold,
        )

        # F08 Post-Entry 0-Token Structural Invalidation Monitor
        etf_set = {w.symbol for w in config.watchlist.watchlist if w.is_etf} | {"SPY", "QQQ", "SMH", "ES", "NQ"}
        sector_map = {w.symbol: w.sector for w in config.watchlist.watchlist}
        self.invalidation_monitor = PostEntryInvalidationMonitor(
            repo=self.position_repo,
            event_bus=self.event_bus,
            clock=self.clock,
            chart_output_dir=config.env.data_dir / "charts" / "invalidations",
            chart_renderer_fn=render_invalidation_chart,
            etf_symbols=etf_set,
            symbol_sectors=sector_map,
        )

        # F09 Dual-Track MFE/MAE & Weekly Postmortem
        self.mfe_mae_tracker = DualTrackMFEMAETracker(
            repo=self.review_repo,
            candle_loader=lambda sym, tf: self.parquet_store.load(sym, tf),  # type: ignore[arg-type]
            clock=self.clock,
            event_bus=self.event_bus,
        )
        self.postmortem_engine = PostmortemEngine(
            repo=self.review_repo,
            clock=self.clock,
            event_bus=self.event_bus,
        )

        # F07 Delivery, Mute Controller, Callbacks & 8 Admin Commands
        self.mute_controller = MuteController(clock=self.clock)
        admin_chat_id = int(config.env.tg_admin_chat_id or 0)
        self.auth_guard = AdminAuthGuard(
            admin_chat_id=admin_chat_id,
            clock=self.clock,
            event_bus=self.event_bus,
        )
        self.callback_router = CallbackRouter(
            auth=self.auth_guard,
            store=self.interaction_store,
            event_bus=self.event_bus,
            clock=self.clock,
            on_custom_price=self._handle_custom_entry_price,
        )
        self.command_router = AdminCommandRouter(
            auth=self.auth_guard,
            event_bus=self.event_bus,
            mute_controller=self.mute_controller,
            clock=self.clock,
            macro_repo=self.macro_repo,
            interaction_store=self.interaction_store,
            positions_provider=self._fetch_active_positions_dicts,
            review_provider=self._handle_review_command,
            health_provider=self._fetch_health_snapshot,
            macro_refresh_handler=self._handle_live_macro_refresh,
            qa_handler=self._handle_text_qa,
            scan_handler=self._handle_watchlist_scan,
            watchlist_symbols=[w.symbol for w in config.watchlist.watchlist if w.enabled],
            on_watchlist_change=self._handle_watchlist_change,
            tz_name=config.env.app_timezone,
            chart_output_dir=config.env.data_dir / "charts" / "macro",
        )
        self.callback_router.set_macro_chart_handler(
            self.command_router.handle_macro_chart_callback
        )
        self._ptb_app: Any = None
        self._enable_ptb_polling = enable_ptb_polling
        if telegram_transport is not None:
            self.telegram_transport = telegram_transport
        elif config.env.tg_bot_token and admin_chat_id != 0 and enable_ptb_polling:
            self._ptb_app = build_telegram_application(
                bot_token=config.env.tg_bot_token,
                callback_router=self.callback_router,
                command_router=self.command_router,
                proxy_url=config.env.http_proxy,
                auth_guard=self.auth_guard,
                photo_qa_handler=self._handle_photo_qa,
                text_qa_handler=self._handle_text_qa,
            )
            self.telegram_transport = PTBTelegramTransport(self._ptb_app.bot)
        else:
            self.telegram_transport = _LogOnlyTelegramTransport()

        self.outbox_dispatcher = OutboxDispatcher(
            store=self.outbox_store,
            transport=self.telegram_transport,
            admin_chat_id=admin_chat_id,
            mute_controller=self.mute_controller,
            clock=self.clock,
            lease_seconds=rg.outbox_lease_seconds,
            max_retries_at_least_once=rg.outbox_max_retries_at_least_once,
            tz_name=config.env.app_timezone,
        )

        # Runtime state caches & loop intervals
        self._outbox_poll_sec = outbox_poll_interval_sec
        self._lease_reclaim_sec = lease_reclaim_interval_sec
        self._ttl_decay_sec = ttl_decay_interval_sec
        self._market_tick_sec = market_tick_interval_sec
        self._stage1_cache: dict[str, Any] = {}
        self._rec_snapshot_cache: dict[int, dict[str, Any]] = {}
        self._public_web_adapter: Optional[PublicWebTelegramAdapter] = None

        self._register_services()

    async def initialize(self) -> None:
        """Fail-fast bootstrap: PG16 health check & checksum-protected migrations."""
        if self.db_manager is not None:
            await self.db_manager.health_check()
            applied = await self.db_manager.apply_migrations()
            logger.info(
                "PostgreSQL 16 ready (newly applied migrations=%s)",
                applied,
                extra={"service": "runtime_init"},
            )

    async def _fetch_active_positions_dicts(self) -> list[dict[str, Any]]:
        positions = await self.position_repo.list_active_positions()
        return [p.model_dump() for p in positions]

    async def _handle_custom_entry_price(self, rec_id: int, actual_price: float) -> str:
        """Persist user-replied actual fill price into F08 tracked_positions (strict ±10% guard)."""
        try:
            updated = await self.invalidation_monitor.set_custom_entry_price(rec_id, actual_price)
            return (
                f"✅ 已记录建议单 <b>#{rec_id}</b>（{escape_html(updated.symbol)}）实际成交价："
                f"<b>{actual_price:.2f}</b>（初始结构失效位 {updated.initial_invalidation_level:.2f} 保持不变）。"
            )
        except ValueError as exc:
            return f"⚠️ 成交价未更新：{escape_html(str(exc))}（原参考价与失效防线保持不变）。"

    async def _handle_review_command(self, period: str) -> str:
        valid_p = period if period in ("7D", "30D", "ALL") else "7D"
        return await self.postmortem_engine.build_telegram_review_html(valid_p)  # type: ignore[arg-type]

    async def _fetch_health_snapshot(self) -> dict[str, Any]:
        spend = await self.trading_repo.get_daily_external_spend_usd(self.clock.today_utc())
        spy_df = self.parquet_store.load("SPY", "1D")
        spy_last = (
            str(spy_df["bar_close_utc"].iloc[-1]) if not spy_df.empty else "N/A"
        )
        board = await self.macro_repo.get_latest_state_board("us_equity")
        if self._macro_ai_enabled:
            ver_part = f" · 快照 v{board.snapshot_version}" if board else ""
            macro_ai_status = (
                f"AI 滚动研判 ({self.config.env.macro_extract_model} → "
                f"{self.config.env.macro_synthesis_model}{ver_part})"
            )
        else:
            macro_ai_status = "0-Token 本地规则模式"
        if self._pa_ai_enabled:
            pa_ai_status = (
                f"Friday 多模态看图 + 112卡深度检索 ({self.config.env.pa_vision_model})"
            )
        else:
            pa_ai_status = "离线占位模式"
        return {
            "db_status": "HEALTHY",
            "macro_ai_status": macro_ai_status,
            "pa_ai_status": pa_ai_status,
            "outbox_pending": 0,
            "outbox_timeout": 0,
            "spy_last_bar": spy_last,
            "daily_spend_usd": spend,
            "daily_budget_usd": self.config.env.llm_daily_budget_usd,
        }

    async def _handle_photo_qa(self, image_bytes: bytes, mime_type: str, caption: str) -> str:
        if self.pa_assistant is None:
            return "⚠️ PA 多模态看图引擎尚未启用，请检查 .env 中的 GEMINI_API_KEY。"
        return await self.pa_assistant.analyze_uploaded_chart(
            image_bytes=image_bytes,
            mime_type=mime_type,
            user_caption=caption,
        )

    @staticmethod
    def _is_watchlist_scan_intent(text: str) -> bool:
        """Detect natural-language queries asking which watchlist stocks have setups right now."""
        low = (text or "").strip().lower()
        if not low:
            return False
        list_kw = any(k in low for k in ("观察list", "观察列表", "自选", "watchlist", "股票池", "哪些股票", "哪只股票", "有什么股票", "扫一下", "扫描"))
        action_kw = any(k in low for k in ("入场", "进场", "机会", "能做", "可以买", "可以空", "可以做", "值得", "推荐", "埋伏", "扫描", "扫一下"))
        return list_kw and action_kw

    async def _handle_text_qa(self, question_text: str) -> str:
        if self._is_watchlist_scan_intent(question_text):
            return await self._handle_watchlist_scan()
        if self.pa_assistant is None:
            return "⚠️ PA 笔记问答引擎尚未启用，请检查 .env 中的 GEMINI_API_KEY。"
        return await self.pa_assistant.answer_pa_question(question_text)

    async def _handle_watchlist_scan(self) -> str:
        """0-Token radar scan across all enabled watchlist symbols ranking closest-to-trigger setups."""
        from src.bpa_engine import analyze_bpa_structure

        enabled_items = [w for w in self.config.watchlist.watchlist if w.enabled]
        if not enabled_items:
            return "📋 当前自选池为空，请先使用 <code>/watchlist add &lt;代码&gt;</code> 添加标的。"

        all_syms = list(dict.fromkeys([*self.config.watchlist.benchmarks, *[w.symbol for w in enabled_items]]))
        if self.config.env.app_env != "test":
            await self._sync_stale_market_data(all_syms, timeframes=("1D", "1H"), emit_event=False)

        bench = build_benchmark_context(
            df_spy_1w=self.parquet_store.load("SPY", "1W"),
            df_spy_1d=self.parquet_store.load("SPY", "1D"),
            df_qqq_1w=self.parquet_store.load("QQQ", "1W"),
            df_qqq_1d=self.parquet_store.load("QQQ", "1D"),
            df_vix_1d=self.parquet_store.load("^VIX", "1D"),
        )

        ranked_active: list[tuple[int, dict[str, Any]]] = []
        skipped_rows: list[str] = []

        for item in enabled_items:
            sym = item.symbol
            df_1w = self.parquet_store.load(sym, "1W")
            df_1d = self.parquet_store.load(sym, "1D")
            df_1h = self.parquet_store.load(sym, "1H")
            if df_1d.empty or df_1h.empty:
                skipped_rows.append(f"{sym}(无行情)")
                continue

            s1 = evaluate_stage1(
                symbol=sym,
                df_1w=df_1w,
                df_1d=df_1d,
                benchmark_ctx=bench,
                is_etf=item.is_etf,
                manual_force=False,
            )
            if s1.stage1_status != "CANDIDATE_ACTIVE" or s1.snapshot_1d is None:
                short_r = (
                    "新股数据不足"
                    if s1.error_code == "ERR-F03-001"
                    else ("命中硬禁区" if s1.stage1_status == "BLOCKED_TRAP" else (
                        "财报静音窗" if s1.stage1_status == "BLOCKED_EARNINGS" else "远离关键位"
                    ))
                )
                skipped_rows.append(f"{sym}({short_r})")
                continue

            snap_1d = s1.snapshot_1d
            snap_1h = None
            try:
                snap_1h = analyze_bpa_structure(
                    df_htf=df_1d,
                    df_ltf=df_1h,
                    symbol=sym,
                    htf_timeframe="1D",
                    ltf_timeframe="1H",
                    context_bars=120,
                    is_etf=item.is_etf,
                    min_bars_required=40,
                )
            except Exception:
                pass

            score = 30
            zones = list(s1.htf_anchors.candidate_zone_types) if s1.htf_anchors else []
            forbid = list(s1.htf_anchors.forbidden_directions) if s1.htf_anchors else []
            score += min(len(zones) * 4, 12)
            if snap_1d.always_in in ("ALWAYS_IN_LONG", "ALWAYS_IN_SHORT"):
                score += 8

            l_cycle = snap_1h.effective_market_cycle if snap_1h is not None else "TRADING_RANGE"
            bar_cnt = snap_1h.latest_bar_count if snap_1h is not None else None
            cands = [p.pattern_type for p in snap_1h.candidate_patterns] if snap_1h is not None else []
            is_bw_1h = bool(snap_1h.is_barbwire) if snap_1h is not None else False
            rpos_1h = float(snap_1h.range_position_pct) if snap_1h is not None else 0.5

            if cands:
                score += 12
            if bar_cnt in ("H2", "H3", "L2", "L3"):
                score += 10
            if is_bw_1h:
                score -= 20
            elif l_cycle in ("TRADING_RANGE", "UNCERTAIN") and 0.35 <= rpos_1h <= 0.65 and not cands:
                score -= 10

            # Directional hint
            if "LONG" in forbid and "SHORT" not in forbid:
                dir_lbl = "🔴顺势空"
            elif "SHORT" in forbid and "LONG" not in forbid:
                dir_lbl = "🟢顺势多"
            elif snap_1d.always_in == "ALWAYS_IN_LONG":
                dir_lbl = "🟢偏多"
            elif snap_1d.always_in == "ALWAYS_IN_SHORT":
                dir_lbl = "🔴偏空"
            else:
                dir_lbl = "⚖️双向极值"

            # Compact 1H micro tag
            micro_bits: list[str] = []
            if bar_cnt:
                micro_bits.append(f"计数{bar_cnt}")
            if cands:
                micro_bits.append(cands[0].replace("_", " ").lower())
            if is_bw_1h:
                micro_bits.append("⚠️1H铁丝网")

            ranked_active.append(
                (
                    score,
                    {
                        "symbol": sym,
                        "price": snap_1h.current_price if snap_1h is not None else snap_1d.current_price,
                        "d_cycle": _cycle_cn(snap_1d.effective_market_cycle),
                        "h_cycle": _cycle_cn(l_cycle),
                        "zones_cn": " / ".join(_ZONE_ZH.get(z, z) for z in zones[:2]) or "结构区",
                        "dir_lbl": dir_lbl,
                        "ema20_1d": snap_1d.ema20_ltf,
                        "micro_tag": " · ".join(micro_bits),
                    },
                )
            )

        ranked_active.sort(key=lambda x: (-x[0], x[1]["symbol"]))
        top5 = ranked_active[:5]
        rest_active = [item["symbol"] for _, item in ranked_active[5:]]

        lines = [
            f"📡 <b>自选池 PA 雷达扫描（共 {len(enabled_items)} 只 · 0-Token 排榜）</b>",
            f"大盘：SPY {_cycle_cn(bench.spy_cycle)} ｜ QQQ {_cycle_cn(bench.qqq_cycle)}"
            + (f" ｜ VIX {bench.vix_close:.1f}" if bench.vix_close is not None else ""),
            "━━━━━━━━━━━━━━━━━━",
        ]

        if top5:
            lines.append("🔥 <b>重点盯盘 Top 5（最接近入场 / 条件埋伏）</b>")
            for idx, (sc, info) in enumerate(top5, 1):
                micro_part = f" ｜ {escape_html(info['micro_tag'])}" if info["micro_tag"] else ""
                lines.append(
                    f"\n<b>{idx}. {escape_html(info['symbol'])}</b>（{info['price']:.2f}）· {info['dir_lbl']}\n"
                    f"   周期：日线 {escape_html(info['d_cycle'])} → 1H {escape_html(info['h_cycle'])}\n"
                    f"   战区：{escape_html(info['zones_cn'])} ｜ 日线EMA20 {info['ema20_1d']:.2f}{micro_part}"
                )
        else:
            lines.append("当前自选池暂无进入高价值日线战区的标的，建议耐心观望。")

        if rest_active:
            lines.append(f"\n👀 <b>其余战区观察</b>：<code>{escape_html(', '.join(rest_active))}</code>")
        if skipped_rows:
            lines.append(f"⏸️ <b>暂观望/过滤</b>：{escape_html(' · '.join(skipped_rows[:8]))}")

        lines.append("\n直接发 <code>/analyze 代码</code> 查看四尺度高清图与条件埋伏计划。")
        return "\n".join(lines)

    def _list_known_symbols(self) -> set[str]:
        syms = {w.symbol.upper() for w in self.config.watchlist.watchlist}
        syms.update(s.upper() for s in self.config.watchlist.benchmarks if not s.startswith("^"))
        candles_dir = self.config.env.data_dir / "candles"
        if candles_dir.exists():
            for p in candles_dir.glob("*_1D.parquet"):
                syms.add(p.name.replace("_1D.parquet", "").upper())
        return syms

    async def _build_stock_qa_context(self, symbol: str) -> Optional[dict[str, Any]]:
        """Build real dated 1D/1H OHLCV+EMA20 tables & charts for stock-specific `/ask` questions."""
        import pandas as pd

        sym = symbol.strip().upper()
        if self.config.env.app_env != "test":
            await self._sync_stale_market_data([sym], timeframes=("1W", "1D", "1H"), emit_event=False)
        df_1w = self.parquet_store.load(sym, "1W")
        df_1d = self.parquet_store.load(sym, "1D")
        df_1h = self.parquet_store.load(sym, "1H")
        if df_1d.empty:
            return None

        def _fmt_table(df: pd.DataFrame, tf: str, n: int) -> str:
            sub = df.copy()
            sub["ema20"] = sub["close"].astype(float).ewm(span=20, adjust=False).mean()
            tail = sub.tail(n)
            rows = [f"【{sym} 最近 {len(tail)} 根 {tf} 真实 K 线（时间 | O/H/L/C | 涨跌 | 实体/下影/上影占比 | EMA20）】"]
            prev_c: Optional[float] = None
            for _, r in tail.iterrows():
                ts_dt = pd.to_datetime(r["bar_close_utc"], utc=True)
                t_str = (
                    ts_dt.astimezone(NY_TZ).strftime("%Y-%m-%d")
                    if tf == "1D"
                    else ts_dt.astimezone(NY_TZ).strftime("%m-%d %H:%M ET")
                )
                o, h, l, c, ema = float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]), float(r["ema20"])
                rng = max(h - l, 1e-6)
                body_pct = abs(c - o) / rng * 100.0
                lt_pct = (min(o, c) - l) / rng * 100.0
                ut_pct = (h - max(o, c)) / rng * 100.0
                bar_type = "阳" if c >= o else "阴"
                chg = f"{(c / prev_c - 1.0) * 100.0:+.1f}%" if prev_c and prev_c > 0 else "—"
                prev_c = c
                rows.append(
                    f"{t_str} | {bar_type} O:{o:.2f} H:{h:.2f} L:{l:.2f} C:{c:.2f} ({chg}) | "
                    f"体{body_pct:.0f}% 下影{lt_pct:.0f}% 上影{ut_pct:.0f}% | EMA20:{ema:.2f}"
                )
            return "\n".join(rows)

        bars_blocks = [_fmt_table(df_1d, "1D", 30)]
        if not df_1h.empty:
            bars_blocks.append(_fmt_table(df_1h, "1H", 28))

        last_c = float(df_1d["close"].iloc[-1])
        last_dt = pd.to_datetime(df_1d["bar_close_utc"].iloc[-1], utc=True).astimezone(NY_TZ).strftime("%Y-%m-%d")
        ema_1d = float(df_1d["close"].astype(float).ewm(span=20, adjust=False).mean().iloc[-1])
        header_meta = f"截至 {last_dt} 收盘 {last_c:.2f} ｜ 日线 EMA20 {ema_1d:.2f}"

        chart_paths: list[str] = []
        routed_cards: list[Any] = []
        try:
            if len(df_1d) >= 60 and not df_1h.empty:
                bench = build_benchmark_context(
                    df_spy_1w=self.parquet_store.load("SPY", "1W"),
                    df_spy_1d=self.parquet_store.load("SPY", "1D"),
                    df_qqq_1w=self.parquet_store.load("QQQ", "1W"),
                    df_qqq_1d=self.parquet_store.load("QQQ", "1D"),
                    df_vix_1d=self.parquet_store.load("^VIX", "1D"),
                )
                s1 = evaluate_stage1(sym, df_1w, df_1d, benchmark_ctx=bench, manual_force=True)
                s2 = await evaluate_stage2_drilldown(
                    symbol=sym,
                    df_1w=df_1w,
                    df_1d=df_1d,
                    df_1h=df_1h,
                    stage1_res=s1,
                    output_dir=self.config.env.data_dir / "charts",
                    pending_jobs_dir=self.config.env.data_dir / "pending_jobs",
                    trigger_source="MANUAL_CMD",
                )
                for k in ("1d_ctx", "1d_micro", "1h_drill"):
                    if k in s2.chart_paths:
                        chart_paths.append(str(s2.chart_paths[k]))
                if s2.snapshot_1h is not None:
                    header_meta = (
                        f"截至 {last_dt} 收盘 {last_c:.2f} ｜ 日线 {_cycle_cn(s2.snapshot_1h.htf_market_cycle)} "
                        f"→ 1H {_cycle_cn(s2.snapshot_1h.effective_market_cycle)} ｜ 日线EMA20 {ema_1d:.2f}"
                    )
                    fp = ContextFingerprint(
                        operating_mode="STAGE2_1H_DRILLDOWN",
                        market_cycle=s2.snapshot_1h.ltf_market_cycle,
                        htf_market_cycle=s2.snapshot_1h.htf_market_cycle,
                        candidate_patterns=[p.pattern_type for p in s2.snapshot_1h.candidate_patterns],
                        active_flags=list(s2.snapshot_1h.active_flags),
                    )
                    routed_cards = list(self.knowledge_router.route(fp).selected_cards)
        except Exception as exc:
            logger.debug("Optional chart render for stock Q&A %s skipped: %s", sym, exc)

        return {
            "header_meta_zh": header_meta,
            "bars_prompt_text": "\n\n".join(bars_blocks),
            "chart_paths": chart_paths,
            "routed_cards": routed_cards,
        }

    async def _handle_watchlist_change(self, action: str, symbol: str) -> str:
        """Persist `/watchlist add|remove <SYM>` to config/watchlist.yaml & immediately sync 1W/1D/1H."""
        import yaml
        from src.core.config import WatchlistItem

        sym = symbol.strip().upper()
        wl_path = self.project_root / "config" / "watchlist.yaml"

        if action == "add":
            # Immediately sync 1W, 1D, 1H candles so `/analyze <SYM>` works right away
            if self.config.env.app_env != "test":
                await self._sync_stale_market_data([sym], timeframes=("1W", "1D", "1H"), emit_event=False)
                df_1d = self.parquet_store.load(sym, "1D")
                df_1h = self.parquet_store.load(sym, "1H")
                if df_1d.empty or df_1h.empty:
                    if sym in self.command_router._watchlist:
                        self.command_router._watchlist.remove(sym)
                    return f"⚠️ 未能从行情源拉取到 <b>{escape_html(sym)}</b> 的有效美股历史数据，请确认股票代码是否正确。"
                last_close = float(df_1d["close"].iloc[-1])
                last_dt = str(df_1d["bar_close_utc"].iloc[-1])[:10]
                sync_note = f"（已同步最新 1W/1D/1H 行情，{last_dt} 收盘 {last_close:.2f}）"
            else:
                sync_note = ""

            # Update in-memory config
            existing = next((w for w in self.config.watchlist.watchlist if w.symbol == sym), None)
            if existing is not None:
                existing.enabled = True
            else:
                self.config.watchlist.watchlist.append(
                    WatchlistItem(symbol=sym, name=sym, is_etf=False, sector="OTHER", enabled=True)
                )

            # Persist cleanly to config/watchlist.yaml
            if wl_path.exists() and self.config.env.app_env != "test":
                try:
                    raw_yaml = yaml.safe_load(wl_path.read_text(encoding="utf-8")) or {}
                    items = raw_yaml.get("watchlist") or []
                    found = False
                    for item in items:
                        if str(item.get("symbol", "")).upper() == sym:
                            item["enabled"] = True
                            found = True
                            break
                    if not found:
                        items.append(
                            {
                                "symbol": sym,
                                "name": sym,
                                "is_etf": False,
                                "sector": "OTHER",
                                "enabled": True,
                            }
                        )
                    raw_yaml["watchlist"] = items
                    wl_path.write_text(
                        yaml.safe_dump(raw_yaml, allow_unicode=True, sort_keys=False),
                        encoding="utf-8",
                    )
                except Exception as exc:
                    logger.warning("Failed to persist watchlist.yaml add %s: %s", sym, exc)

            return f"✅ 已添加 <b>{escape_html(sym)}</b> 至自选池{sync_note}，现在可直接发 <code>/analyze {escape_html(sym)}</code>。"

        # action == "remove"
        for w in self.config.watchlist.watchlist:
            if w.symbol == sym:
                w.enabled = False
        if wl_path.exists() and self.config.env.app_env != "test":
            try:
                raw_yaml = yaml.safe_load(wl_path.read_text(encoding="utf-8")) or {}
                items = raw_yaml.get("watchlist") or []
                for item in items:
                    if str(item.get("symbol", "")).upper() == sym:
                        item["enabled"] = False
                raw_yaml["watchlist"] = items
                wl_path.write_text(
                    yaml.safe_dump(raw_yaml, allow_unicode=True, sort_keys=False),
                    encoding="utf-8",
                )
            except Exception as exc:
                logger.warning("Failed to persist watchlist.yaml remove %s: %s", sym, exc)
        return f"🗑️ 已将 <b>{escape_html(sym)}</b> 移出自选池。"

    async def _build_macro_overlay_line(self, symbol: str) -> Optional[str]:
        """Node-C post-freeze 1-line macro context note (NEVER fed into Node-B clean room)."""
        try:
            board = await self.macro_repo.get_latest_state_board("us_equity")
        except Exception:
            return None
        if board is None:
            return None
        bias_map = {
            "RISK_ON": "偏多（RISK_ON）",
            "RISK_OFF": "偏空避险（RISK_OFF）",
            "MIXED": "多空交织（MIXED）",
            "EVENT_PENDING": "重磅数据前观望",
            "NEUTRAL": "中性",
        }
        sec_map = {
            "TECH": "大科技",
            "SEMIS": "半导体/AI",
            "FINANCE": "金融",
            "ENERGY": "能源",
            "HEALTHCARE": "医疗",
            "CONSUMER": "消费",
            "INDUSTRIAL": "工业",
            "MACRO_RATES": "大盘/利率",
        }
        wl_item = next((w for w in self.config.watchlist.watchlist if w.symbol == symbol), None)
        sec_code = wl_item.sector if wl_item else "TECH"
        sec_bias = (board.sector_bias or {}).get(sec_code)
        sec_note = ""
        if sec_bias in ("BULLISH", "BEARISH"):
            sec_note = f"，{sec_map.get(sec_code, sec_code)}{'偏多' if sec_bias == 'BULLISH' else '偏空'}"
        narrative_short = (board.dominant_narrative or "").strip().split("。")[0][:75]
        fed_lag_note = ""
        if self.ocmacro_fed_client is not None and self.ocmacro_fed_client.latest_snapshot is not None:
            fsnap = self.ocmacro_fed_client.latest_snapshot
            short_win = fsnap.lead_window_end_ym[2:] if len(fsnap.lead_window_end_ym) >= 7 else fsnap.lead_window_end_ym
            if fsnap.lag_regime == "HAWKISH_HEADWIND":
                c3_str = f"Δ3M {fsnap.change_3m:+.2f}" if fsnap.change_3m is not None else f"{fsnap.index:+.2f}"
                win_str = f"至{short_win}" if short_win else ""
                fed_lag_note = f" 联储3月滞后逆风（{c3_str}，窗口{win_str}）：做多忌高位追突破、偏短打落袋。"
            elif fsnap.lag_regime == "LAGGED_HAWKISH_OVERHANG":
                fed_lag_note = " 联储虽边际转鸽但3个月前高鹰余威尚存，警惕反复震荡。"
            elif fsnap.lag_regime == "DOVISH_TAILWIND":
                fed_lag_note = " 联储3月滞后顺风支撑低位多头回调承接。"
        base_line = f"美股宏观{bias_map.get(board.net_bias, board.net_bias)}{sec_note}。{narrative_short}。" if narrative_short else f"美股宏观{bias_map.get(board.net_bias, board.net_bias)}{sec_note}。"
        return base_line + fed_lag_note

    def _get_public_channels(self) -> list[Any]:
        tier_rank = {"tier2_research": 0, "tier3_alpha": 1, "tier1_wire": 2}
        channels = [
            ch
            for ch in self.config.telegram.channels
            if ch.enabled and ch.access_mode in ("public_web", "rsshub")
        ]
        # Poll low-frequency high-signal research & alpha channels BEFORE high-volume wire feeds
        channels.sort(key=lambda c: tier_rank.get(c.tier, 9))
        return channels

    async def _poll_public_channels_once(
        self,
        *,
        force_all: bool = False,
        direct_process: bool = False,
        stop_event: Optional[asyncio.Event] = None,
    ) -> int:
        """Poll enabled public Telegram channels once; returns number of raw messages fetched."""
        public_channels = self._get_public_channels()
        if not public_channels:
            return 0
        if self._public_web_adapter is None:
            self._public_web_adapter = PublicWebTelegramAdapter(
                clock=self.clock,
                proxy=self.config.env.http_proxy,
            )

        lookback_min = self.config.telegram.global_settings.lookback_minutes_on_startup
        max_backfill = self.config.telegram.global_settings.max_backfill_per_channel
        fetched_count = 0

        async with self._macro_poll_lock:
            now_utc = self.clock.now_utc()
            due_channels: list[tuple[Any, Optional[int], Optional[datetime], int]] = []
            for ch in public_channels:
                if stop_event is not None and stop_event.is_set():
                    break
                if ch.id not in self._macro_channel_last_ids:
                    self._macro_channel_last_ids[ch.id] = await self.macro_repo.get_last_message_id(ch.id)
                next_due = self._macro_channel_next_due.get(ch.id, now_utc)
                if not force_all and now_utc < next_due:
                    continue
                last_id = self._macro_channel_last_ids[ch.id]
                if ch.tier in ("tier2_research", "tier3_alpha"):
                    ch_cutoff = now_utc - timedelta(hours=36)
                    ch_limit = min(max_backfill, 15)
                else:
                    ch_cutoff = now_utc - timedelta(minutes=lookback_min)
                    ch_limit = min(max_backfill, 25)
                due_channels.append((ch, last_id, ch_cutoff if last_id is None else None, ch_limit))

            if not due_channels:
                return 0

            # Fetch all due channels concurrently (semaphore=6) so 11 channels finish in ~1.5-2.5s
            sem = asyncio.Semaphore(6)

            async def _fetch_one(
                item: tuple[Any, Optional[int], Optional[datetime], int]
            ) -> tuple[Any, list[Any]]:
                ch, last_id, cutoff, lim = item
                async with sem:
                    try:
                        msgs = await self._public_web_adapter.fetch_since(  # type: ignore[union-attr]
                            channel=ch,
                            last_message_id=last_id,
                            cutoff_utc=cutoff,
                            limit=lim,
                        )
                        return ch, msgs
                    except Exception as exc:
                        logger.warning(
                            "Public channel poll failed for %s: %s",
                            ch.id,
                            exc,
                            extra={"service": "f01_public_poller", "err_code": "ERR-F01-002"},
                        )
                        return ch, []

            fetched_results = await asyncio.gather(*(_fetch_one(item) for item in due_channels))

            # Ingest in deterministic tier priority order (research -> alpha -> wire)
            direct_batch: list[RawTelegramMessageEvent] = []
            for ch, msgs in fetched_results:
                if stop_event is not None and stop_event.is_set():
                    break
                for m in msgs:
                    cur_last = self._macro_channel_last_ids.get(ch.id)
                    if cur_last is None or m.message_id > cur_last:
                        self._macro_channel_last_ids[ch.id] = m.message_id
                    raw_ev = RawTelegramMessageEvent(
                        occurred_at_utc=self.clock.now_utc(),
                        channel_id=m.channel_id,
                        channel_alias=m.channel_alias,
                        message_id=m.message_id,
                        text=m.text,
                        published_at_utc=m.published_at_utc,
                        channel_weight=m.channel_weight,
                        channel_asset_hints=list(m.channel_asset_hints),
                    )
                    fetched_count += 1
                    if direct_process:
                        direct_batch.append(raw_ev)
                    else:
                        self.event_bus.publish(raw_ev)
                interval = self._public_web_adapter.jittered_interval(ch.poll_interval_sec)
                self._macro_channel_next_due[ch.id] = self.clock.now_utc() + timedelta(seconds=interval)

            if direct_batch:
                await self.macro_pipeline.process_raw_events_batch(direct_batch, batch_size=10)

        return fetched_count

    def _last_expected_closed_us_session_date(self, now_utc: datetime):
        now_et = now_utc.astimezone(NY_TZ)
        d = now_et.date()
        if is_trading_day(d):
            close_hr = 13 if is_half_day(d) else 16
            close_et = datetime(d.year, d.month, d.day, close_hr, 2, tzinfo=NY_TZ)
            if now_et >= close_et:
                return d
        d = d - timedelta(days=1)
        for _ in range(10):
            if is_trading_day(d):
                return d
            d = d - timedelta(days=1)
        return d

    def _is_symbol_tf_stale(self, symbol: str, tf: str, now_utc: datetime) -> bool:
        import pandas as pd

        try:
            df = self.parquet_store.load(symbol, tf)  # type: ignore[arg-type]
        except Exception:
            return True
        if df is None or df.empty or "bar_close_utc" not in df.columns:
            return True
        last_close = pd.to_datetime(df["bar_close_utc"].iloc[-1], utc=True).to_pydatetime()
        if tf == "1D":
            expected_day = self._last_expected_closed_us_session_date(now_utc)
            return last_close.astimezone(NY_TZ).date() < expected_day
        if tf == "1H":
            now_et = now_utc.astimezone(NY_TZ)
            today_et = now_et.date()
            if is_trading_day(today_et):
                closed_today = [
                    c for _, c in expected_1h_bar_schedule_utc(today_et) if c + timedelta(seconds=30) <= now_utc
                ]
                if closed_today:
                    return last_close < closed_today[-1]
            expected_day = self._last_expected_closed_us_session_date(now_utc)
            prev_sched = expected_1h_bar_schedule_utc(expected_day)
            if prev_sched:
                return last_close < prev_sched[-1][1] - timedelta(minutes=5)
            return (now_utc - last_close) > timedelta(hours=24)
        return (now_utc - last_close) > timedelta(days=7)

    async def _sync_stale_market_data(
        self,
        symbols: list[str],
        timeframes: tuple[str, ...] = ("1D", "1H"),
        emit_event: bool = False,
        emit_only_if_new: bool = False,
    ) -> int:
        """Concurrently catch up only stale `(symbol, tf)` Parquet files without blocking fresh data."""
        if self.config.env.app_env == "test":
            return 0
        now_utc = self.clock.now_utc()
        unique_syms = list(dict.fromkeys(s.upper() for s in symbols if s))
        stale_pairs = [
            (s, tf)
            for s in unique_syms
            for tf in timeframes
            if self._is_symbol_tf_stale(s, tf, now_utc)
        ]
        if not stale_pairs:
            return 0
        bench_set = {b.upper() for b in self.config.watchlist.benchmarks}
        async with self._market_sync_lock:
            now_utc = self.clock.now_utc()
            stale_pairs = [
                (s, tf)
                for s, tf in stale_pairs
                if self._is_symbol_tf_stale(s, tf, now_utc)
            ]
            if not stale_pairs:
                return 0
            # Sync benchmark symbols first so SPY/QQQ/^VIX context is up-to-date before stock scan events fire
            bench_pairs = [(s, tf) for s, tf in stale_pairs if s in bench_set]
            stock_pairs = [(s, tf) for s, tf in stale_pairs if s not in bench_set]
            results: list[Any] = []
            for batch in (bench_pairs, stock_pairs):
                if not batch:
                    continue
                batch_res = await asyncio.gather(
                    *[
                        self.market_router.sync_symbol_timeframe(
                            s,
                            tf,  # type: ignore[arg-type]
                            emit_event=emit_event,
                            emit_only_if_new=emit_only_if_new,
                        )
                        for s, tf in batch
                    ],
                    return_exceptions=True,
                )
                results.extend(batch_res)
            ok_cnt = sum(1 for r in results if not isinstance(r, Exception) and getattr(r, "success", False))
            if ok_cnt > 0:
                logger.info(
                    "Real-time market catch-up synced %d/%d stale series (%s)",
                    ok_cnt,
                    len(stale_pairs),
                    ",".join(sorted({s for s, _ in stale_pairs}))[:80],
                    extra={"service": "f02_market_sync"},
                )
            return ok_cnt

    async def _handle_live_macro_refresh(self) -> str:
        """On-demand `/macro`: refresh stale benchmarks + Fed Hawk-Dove + all public channels + AI synthesis."""
        bench_and_leaders = [
            *self.config.watchlist.benchmarks,
            "SMH",
            "NVDA",
            "AVGO",
            "AMD",
            "AAPL",
            "MSFT",
            "META",
            "AMZN",
            "GOOGL",
            "TSLA",
        ]
        coros = [self._sync_stale_market_data(bench_and_leaders, timeframes=("1D",), emit_event=False)]
        if self.ocmacro_fed_client is not None:
            coros.append(self.ocmacro_fed_client.refresh_if_stale())  # type: ignore[arg-type]
        await asyncio.gather(*coros, return_exceptions=True)
        fetched = await self._poll_public_channels_once(force_all=True, direct_process=True)
        async with self._macro_synth_lock:
            board = await self.state_board_service.refresh_state_board(force=True)
        if board is not None:
            logger.info(
                "On-demand /macro now completed (fetched=%d, snapshot=v%d, bias=%s, mode=%s)",
                fetched,
                board.snapshot_version,
                board.net_bias,
                board.analysis_meta.get("mode", "unknown"),
                extra={"service": "f01_state_board"},
            )
        return await self.command_router.render_macro_card_html()

    def _register_services(self) -> None:
        self.supervisor.register("f01_macro_ingestor", self._svc_f01_macro_ingestor)
        self.supervisor.register("f01_macro_ttl_decay", self._svc_f01_ttl_decay)
        self.supervisor.register("f02_market_sync_scheduler", self._svc_f02_market_sync)
        self.supervisor.register("f03_f05_scan_pa_worker", self._svc_f03_f05_scan_and_pa)
        self.supervisor.register("f06_macro_fusion_worker", self._svc_f06_macro_fusion)
        self.supervisor.register("f08_invalidation_monitor", self._svc_f08_invalidation_monitor)
        self.supervisor.register("f07_delivery_and_bot", self._svc_f07_delivery_and_bot)
        self.supervisor.register("f09_f10_review_maintenance", self._svc_f09_f10_maintenance)

    # ------------------------------------------------------------------
    # Service 1: F01 Telegram Ingestor, AI Extractor & Rolling Macro Brain
    # ------------------------------------------------------------------
    async def _svc_f01_macro_ingestor(self, stop_event: asyncio.Event) -> None:
        await self.prefilter.warm_start()
        q_raw = self.event_bus.subscribe("tg.raw_message", "f01_macro_pipeline")
        public_channels = self._get_public_channels()
        last_activity_ts: list[float] = [0.0]
        dirty_since_ts: list[Optional[float]] = [None]
        first_poll_done = asyncio.Event()

        async def _consume_raw() -> None:
            while not stop_event.is_set():
                try:
                    first_ev = await asyncio.wait_for(q_raw.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                batch: list[RawTelegramMessageEvent] = []
                if isinstance(first_ev, RawTelegramMessageEvent):
                    batch.append(first_ev)
                # Micro-batch up to 10 messages arriving in the same 1.2s poll wave into 1 Gemini call
                loop = asyncio.get_running_loop()
                deadline = loop.time() + 1.2
                while len(batch) < 10 and not stop_event.is_set():
                    rem = deadline - loop.time()
                    if rem <= 0:
                        break
                    try:
                        nxt = await asyncio.wait_for(q_raw.get(), timeout=rem)
                    except asyncio.TimeoutError:
                        break
                    if isinstance(nxt, RawTelegramMessageEvent):
                        batch.append(nxt)
                if batch:
                    try:
                        await self.macro_pipeline.process_raw_events_batch(batch, batch_size=10)
                    except Exception as exc:
                        logger.warning(
                            "Macro raw batch processing error (%d msgs): %s",
                            len(batch),
                            exc,
                            extra={"service": "f01_macro_pipeline", "err_code": "ERR-F01-005"},
                        )
                    now_mono = loop.time()
                    last_activity_ts[0] = now_mono
                    if self.state_board_service.has_pending_synthesis and dirty_since_ts[0] is None:
                        dirty_since_ts[0] = now_mono

        async def _poll_public() -> None:
            if self.ocmacro_fed_client is not None:
                await self.ocmacro_fed_client.refresh_if_stale(force=True)
            if not public_channels:
                first_poll_done.set()
                await stop_event.wait()
                return
            first_round = True
            while not stop_event.is_set():
                if self.ocmacro_fed_client is not None:
                    await self.ocmacro_fed_client.refresh_if_stale()
                await self._poll_public_channels_once(
                    force_all=first_round,
                    direct_process=False,
                    stop_event=stop_event,
                )
                if first_round:
                    first_round = False
                    first_poll_done.set()
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    continue

        async def _rolling_synth_loop() -> None:
            """Batch-debounced rolling AI macro strategist updating snapshots as news arrives."""
            max_wait = float(self.config.env.macro_synthesis_debounce_sec)
            quiet_gap = 3.0
            initial_check_done = False

            while not stop_event.is_set():
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=1.5)
                    break
                except asyncio.TimeoutError:
                    pass

                if not self._macro_ai_enabled:
                    continue

                # Ensure initial startup produces an AI snapshot once backfill finishes draining
                if not initial_check_done and first_poll_done.is_set() and q_raw.empty():
                    initial_check_done = True
                    latest = await self.macro_repo.get_latest_state_board("us_equity")
                    if (
                        latest is None
                        or not str(latest.analysis_meta.get("mode", "")).startswith("ai_rolling")
                        or not latest.analysis_meta.get("market_anchor_line_zh")
                    ):
                        self.state_board_service.mark_dirty()
                        if dirty_since_ts[0] is None:
                            dirty_since_ts[0] = asyncio.get_running_loop().time()

                if not self.state_board_service.has_pending_synthesis:
                    dirty_since_ts[0] = None
                    continue

                now_mono = asyncio.get_running_loop().time()
                first_dirty = dirty_since_ts[0] or now_mono
                quiet_elapsed = now_mono - last_activity_ts[0] if last_activity_ts[0] > 0 else quiet_gap
                total_wait = now_mono - first_dirty
                if (q_raw.empty() and quiet_elapsed >= quiet_gap) or total_wait >= max_wait:
                    async with self._macro_synth_lock:
                        if not self.state_board_service.has_pending_synthesis:
                            dirty_since_ts[0] = None
                            continue
                        board = await self.state_board_service.refresh_state_board(force=True)
                        dirty_since_ts[0] = None
                        if board is not None:
                            logger.info(
                                "F01 AI rolling MacroStateBoard updated: v%d bias=%s model=%s latency=%sms new=%s",
                                board.snapshot_version,
                                board.net_bias,
                                board.analysis_meta.get("model", "rule"),
                                board.analysis_meta.get("latency_ms", 0),
                                board.analysis_meta.get("new_events_count", 0),
                                extra={"service": "f01_state_board"},
                            )

        consumer_task = asyncio.create_task(_consume_raw(), name="f01:raw_consumer")
        poller_task = asyncio.create_task(_poll_public(), name="f01:public_poller")
        synth_task = asyncio.create_task(_rolling_synth_loop(), name="f01:rolling_synthesizer")
        try:
            await stop_event.wait()
        finally:
            for t in (consumer_task, poller_task, synth_task):
                t.cancel()
            await asyncio.gather(consumer_task, poller_task, synth_task, return_exceptions=True)
            if self._public_web_adapter is not None:
                await self._public_web_adapter.close()

    # ------------------------------------------------------------------
    # Service 2: F01 10-Min 0-Token TTL Decay
    # ------------------------------------------------------------------
    async def _svc_f01_ttl_decay(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            async with self._macro_synth_lock:
                await self.state_board_service.run_ttl_decay_cycle()
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self._ttl_decay_sec)
            except asyncio.TimeoutError:
                continue

    # ------------------------------------------------------------------
    # Service 3: F02 Market Sync Scheduler (RTH 1H/1D + 08:00 ET Earnings)
    # ------------------------------------------------------------------
    async def _svc_f02_market_sync(self, stop_event: asyncio.Event) -> None:
        synced_marks: set[str] = set()
        all_syms = list(
            dict.fromkeys(
                [*self.config.watchlist.benchmarks, *[w.symbol for w in self.config.watchlist.watchlist if w.enabled]]
            )
        )
        # Startup catch-up so overnight restarts/sleep never leave Parquet stuck on old trading sessions
        if self.config.env.app_env != "test":
            await self._sync_stale_market_data(all_syms, timeframes=("1W",), emit_event=False)
            await self._sync_stale_market_data(
                all_syms, timeframes=("1D", "1H"), emit_event=True, emit_only_if_new=True
            )
        last_catchup_mono = asyncio.get_running_loop().time()

        while not stop_event.is_set():
            now_utc = self.clock.now_utc()
            now_et = now_utc.astimezone(NY_TZ)
            today_et = now_et.date()

            # Periodic 5-minute safety-net catch-up for any delayed or missed 1H/1D bar closes
            now_mono = asyncio.get_running_loop().time()
            if self.config.env.app_env != "test" and (now_mono - last_catchup_mono) >= 300.0:
                last_catchup_mono = now_mono
                await self._sync_stale_market_data(
                    all_syms, timeframes=("1D", "1H"), emit_event=True, emit_only_if_new=True
                )

            if is_trading_day(today_et):
                # 08:00 ET Earnings Calendar refresh
                earn_mark = f"earn:{today_et.isoformat()}"
                if now_et.hour == 8 and now_et.minute < 5 and earn_mark not in synced_marks:
                    synced_marks.add(earn_mark)
                    for item in self.config.watchlist.watchlist:
                        if item.enabled and not item.is_etf:
                            await self.market_router.sync_earnings_for_symbol(item.symbol)

                # Standard 1H RTH bar close sync (+3s buffer)
                for _, bar_close_utc in expected_1h_bar_schedule_utc(today_et):
                    mark_1h = f"1H:{bar_close_utc.isoformat()}"
                    if (
                        bar_close_utc + timedelta(seconds=3)
                        <= now_utc
                        <= bar_close_utc + timedelta(minutes=3)
                        and mark_1h not in synced_marks
                    ):
                        synced_marks.add(mark_1h)
                        for sym in self.config.watchlist.benchmarks:
                            await self.market_router.sync_symbol_timeframe(sym, "1H")
                        for item in self.config.watchlist.watchlist:
                            if item.enabled:
                                await self.market_router.sync_symbol_timeframe(item.symbol, "1H")

                # 1D RTH close sync (16:00 ET or 13:00 ET half-day + 15s)
                close_hr = 13 if is_half_day(today_et) else 16
                close_1d_utc = datetime(
                    today_et.year, today_et.month, today_et.day, close_hr, 0, tzinfo=NY_TZ
                ).astimezone(UTC)
                mark_1d = f"1D:{today_et.isoformat()}"
                if (
                    close_1d_utc + timedelta(seconds=15)
                    <= now_utc
                    <= close_1d_utc + timedelta(minutes=10)
                    and mark_1d not in synced_marks
                ):
                    synced_marks.add(mark_1d)
                    for sym in self.config.watchlist.benchmarks:
                        await self.market_router.sync_symbol_timeframe(
                            sym, "1D", run_cross_check=(sym in ("SPY", "QQQ"))
                        )
                    for item in self.config.watchlist.watchlist:
                        if item.enabled:
                            await self.market_router.sync_symbol_timeframe(item.symbol, "1D")

            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self._market_tick_sec)
            except asyncio.TimeoutError:
                continue

    # ------------------------------------------------------------------
    # Service 4: F03 -> F04 -> F05 Clean-Room Scan & PA Pipeline Worker
    # ------------------------------------------------------------------
    async def _enqueue_manual_html_card(
        self,
        html: str,
        tag: str,
        chart_paths: Optional[dict[str, str]] = None,
        silent: bool = False,
    ) -> None:
        """Guarantee every manual `/analyze` receives a clean, readable Telegram response."""
        now_utc = self.clock.now_utc()
        await self.trading_repo.enqueue_outbox(
            OutboxItem(
                dedup_key=f"manual:{tag}:{uuid4().hex[:10]}",
                channel_priority="P3",
                delivery_semantics="AT_MOST_ONCE",
                severity="INFO",
                payload={
                    "kind": "raw_html_card",
                    "html": html,
                    "chart_paths": chart_paths or {},
                    "disable_notification": silent,
                },
                next_retry_at_utc=now_utc,
            ),
            now_utc=now_utc,
        )

    async def _enqueue_auto_conditional_card(
        self,
        *,
        symbol: str,
        run_id: str,
        pa_res: Any,
        chart_paths: Optional[dict[str, str]] = None,
    ) -> Optional[int]:
        """Push automated CONDITIONAL (条件埋伏·待触发) alerts with VAL-009 & daily dedup guards."""
        now_utc = self.clock.now_utc()
        # Respect VAL-009 macro release blackout window ([-30m, +15m]) just like Node-C P1
        try:
            upcoming = await self.macro_repo.list_upcoming_risk_windows(
                now_utc=now_utc,
                horizon_hours=1,
                board_scope="us_equity",
            )
            active_veto = find_active_veto_risk_window(upcoming, now_utc)
            if active_veto is not None:
                logger.info(
                    "Suppressing automated CONDITIONAL alert for %s during VAL-009 window (%s)",
                    symbol,
                    active_veto.event_name,
                    extra={"service": "f03_f05_worker", "run_id": run_id},
                )
                return None
        except Exception as exc:
            logger.debug("Ignoring VAL-009 check error on auto conditional alert: %s", exc)

        cdir = str(getattr(pa_res, "conditional_direction", None) or "SETUP").upper()
        trade_date_et = now_utc.astimezone(NY_TZ).date().isoformat()
        # Persistent TBL-15 UNIQUE(dedup_key): at most 1 automatic CONDITIONAL push per (symbol, direction, US trading day)
        dedup_key = f"cond:{symbol.upper()}:{cdir}:{trade_date_et}"
        oid = await self.trading_repo.enqueue_outbox(
            OutboxItem(
                dedup_key=dedup_key,
                channel_priority="P3",
                delivery_semantics="AT_MOST_ONCE",
                severity="INFO",
                payload={
                    "kind": "raw_html_card",
                    "html": pa_res.html_card,
                    "chart_paths": chart_paths or {},
                    "disable_notification": False,
                },
                next_retry_at_utc=now_utc,
            ),
            now_utc=now_utc,
        )
        if oid is None:
            logger.info(
                "Dedup-suppressed repeat automated CONDITIONAL alert for %s (%s)",
                symbol,
                dedup_key,
                extra={"service": "f03_f05_worker", "run_id": run_id},
            )
        return oid

    async def process_symbol_scan_and_pa(
        self,
        symbol: str,
        trigger_source: str,
        force_stage2: bool = False,
        fresh_rerun: bool = False,
    ) -> Optional[PASetupFrozenEvent]:
        """Execute Stage-1 -> Stage-2 -> F04 Router -> F05 Clean-Room Node-B for one symbol."""
        sym = symbol.upper()
        is_manual = trigger_source == "MANUAL_CMD"
        if is_manual and self.config.env.app_env != "test":
            await self._sync_stale_market_data(
                [sym, *self.config.watchlist.benchmarks],
                timeframes=("1W", "1D", "1H"),
                emit_event=False,
            )
        df_1w = self.parquet_store.load(sym, "1W")
        df_1d = self.parquet_store.load(sym, "1D")
        df_1h = self.parquet_store.load(sym, "1H")
        if df_1w.empty or df_1d.empty or df_1h.empty:
            if is_manual:
                wl = ", ".join(w.symbol for w in self.config.watchlist.watchlist if w.enabled)
                await self._enqueue_manual_html_card(
                    html=(
                        f"⚠️ <b>未找到 {escape_html(sym)} 的本地历史行情</b>\n"
                        "━━━━━━━━━━━━━━━━━━\n"
                        f"• 当前自选池支持直接分析：\n<code>{escape_html(wl)}</code>\n"
                        "• 常用别名已支持：<code>Amazon→AMZN</code>、<code>SP500→ES</code>、<code>NASDAQ→NQ</code>\n"
                        "• 如需新加标的，可发送 <code>/watchlist add 代码</code> 并同步行情。"
                    ),
                    tag=f"nodata:{sym}",
                )
            return None

        bench = build_benchmark_context(
            df_spy_1w=self.parquet_store.load("SPY", "1W"),
            df_spy_1d=self.parquet_store.load("SPY", "1D"),
            df_qqq_1w=self.parquet_store.load("QQQ", "1W"),
            df_qqq_1d=self.parquet_store.load("QQQ", "1D"),
            df_vix_1d=self.parquet_store.load("^VIX", "1D"),
        )
        wl_item = next((w for w in self.config.watchlist.watchlist if w.symbol == sym), None)
        is_etf = wl_item.is_etf if wl_item else (sym in ("SPY", "QQQ", "SMH", "ES", "NQ"))

        s1 = evaluate_stage1(
            symbol=sym,
            df_1w=df_1w,
            df_1d=df_1d,
            benchmark_ctx=bench,
            is_etf=is_etf,
            manual_force=force_stage2,
        )
        self._stage1_cache[sym] = s1

        # When Friday PA AI is enabled and user manually runs `/analyze <SYM>`,
        # always render 4-scale charts and run deep multimodal analysis while passing
        # the TRUE Stage-1 status/reason so AI honestly outputs WAIT when in TR/IDLE.
        true_s1_status = s1.stage1_status
        true_s1_reason = s1.reason
        s1_for_drill = s1
        if s1.stage1_status != "CANDIDATE_ACTIVE" and not force_stage2:
            if is_manual and self.pa_assistant is not None and s1.snapshot_1d is not None:
                s1_for_drill = evaluate_stage1(
                    symbol=sym,
                    df_1w=df_1w,
                    df_1d=df_1d,
                    benchmark_ctx=bench,
                    is_etf=is_etf,
                    manual_force=True,
                )
            else:
                if is_manual:
                    snap1d = s1.snapshot_1d
                    status_badge = {
                        "IDLE": "⏸️ 暂未进入高价值战区（观望 NO_TRADE）",
                        "BLOCKED_TRAP": "🚫 命中阿布硬禁区（观望 NO_TRADE）",
                        "BLOCKED_EARNINGS": "📅 命中财报静音窗（观望 NO_TRADE）",
                    }.get(s1.stage1_status, "⏸️ 观望 NO_TRADE")
                    detail_lines = [
                        f"<b>{escape_html(sym)} 日线结构初筛</b>",
                        "━━━━━━━━━━━━━━━━━━",
                        f"<b>结论</b>：{status_badge}",
                    ]
                    if snap1d is not None:
                        detail_lines.append(
                            f"<b>最新收盘</b>：{snap1d.current_price:.2f}（日线：{_cycle_cn(snap1d.effective_market_cycle)}）"
                        )
                        detail_lines.append(
                            f"<b>日线参考</b>：EMA20 {snap1d.ema20_ltf:.2f}"
                            + (f" ｜ 50%回调 {snap1d.pb_50_price:.2f}" if snap1d.pb_50_price else "")
                        )
                    detail_lines.append(f"<b>原因说明</b>：{escape_html(s1.reason)}")
                    await self._enqueue_manual_html_card(html="\n".join(detail_lines), tag=f"s1:{sym}")
                return None

        sf = self.db_manager.session_factory if self.db_manager is not None else None
        s2 = await evaluate_stage2_drilldown(
            symbol=sym,
            df_1w=df_1w,
            df_1d=df_1d,
            df_1h=df_1h,
            stage1_res=s1_for_drill,
            output_dir=self.config.env.data_dir / "charts",
            pending_jobs_dir=self.config.env.data_dir / "pending_jobs",
            trigger_source=trigger_source,  # type: ignore[arg-type]
            session_factory=sf,
            event_bus=self.event_bus,
        )
        if not s2.triggered or s2.snapshot_1h is None or not s2.run_id:
            if is_manual:
                snap1d = s1.snapshot_1d
                zones_cn = " / ".join(
                    _ZONE_ZH.get(z, z) for z in (s1.htf_anchors.candidate_zone_types if s1.htf_anchors else [])
                ) or "观察区"
                lines = [
                    f"👀 <b>{escape_html(sym)} 日线已入战区，1H 暂未出扳机（观望）</b>",
                    "━━━━━━━━━━━━━━━━━━",
                ]
                if snap1d is not None:
                    lines.append(
                        f"<b>最新收盘</b>：{snap1d.current_price:.2f}（日线：{_cycle_cn(snap1d.effective_market_cycle)}）"
                    )
                lines.append(f"<b>日线战区</b>：{escape_html(zones_cn)}")
                lines.append(f"<b>1H 暂缓原因</b>：{escape_html(s2.reason)}")
                await self._enqueue_manual_html_card(html="\n".join(lines), tag=f"s2:{sym}")
            return None

        # External LLM budget check before running paid vision providers (0-Token/native always pass)
        provider_name = "offline"
        if self.pa_assistant is not None or self.config.env.inference_mode == "external_api":
            provider_name = "google"
        elif self.config.env.inference_mode == "antigravity_native":
            provider_name = "antigravity_native"
        try:
            await self.budget_guard.check_external_call_allowed(provider_name)
        except BudgetExceededError:
            logger.warning(
                "Skipping external PA vision call for %s due to 100%% daily budget exhaustion",
                sym,
                extra={"service": "f03_f05_worker", "err_code": "ERR-F10-005"},
            )
            return None

        snap_1h = s2.snapshot_1h
        fp = ContextFingerprint(
            operating_mode="STAGE2_1H_DRILLDOWN",
            market_cycle=snap_1h.ltf_market_cycle,
            htf_market_cycle=snap_1h.htf_market_cycle,
            candidate_patterns=[p.pattern_type for p in snap_1h.candidate_patterns],
            active_flags=list(snap_1h.active_flags),
        )
        bundle = self.knowledge_router.route(fp)
        chart_paths_obj = {k: Path(v) for k, v in s2.chart_paths.items()}

        # Persist FS-03 pending_job JSON silently on disk for full audit / replay
        if s2.pending_job_path and Path(s2.pending_job_path).exists():
            try:
                job_file = Path(s2.pending_job_path)
                job_data = json.loads(job_file.read_text(encoding="utf-8"))
                job_data["knowledge_bundle"] = {
                    "bundle_id": bundle.bundle_id,
                    "coverage_status": bundle.coverage_status,
                    "matched_cards": bundle.matched_cards,
                    "omitted_cards": bundle.omitted_cards,
                    "concept_graph_expansions": bundle.concept_graph_expansions,
                    "selected_cards": [
                        {
                            "card_id": c.card_id,
                            "role": c.role,
                            "title": c.title,
                            "source_pages": c.source_pages,
                            "is_protected_trap": c.is_protected_trap,
                        }
                        for c in bundle.selected_cards
                    ],
                    "visual_cases": [
                        {
                            "case_id": vc.case_id,
                            "png_path": vc.png_path,
                            "polarity": vc.polarity,
                            "source_card_id": vc.source_card_id,
                        }
                        for vc in bundle.visual_cases
                    ],
                }
                job_file.write_text(
                    json.dumps(job_data, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except OSError:
                pass

        # Friday-style 24/7 Gemini Multimodal PA Vision + Deep 112-Card Application
        selected_card_ids = [c.card_id for c in bundle.selected_cards]
        close_1h_utc: Optional[datetime] = None
        if not df_1h.empty and "bar_close_utc" in df_1h.columns:
            import pandas as pd

            close_1h_utc = pd.to_datetime(df_1h["bar_close_utc"].iloc[-1], utc=True).to_pydatetime()

        if self.pa_assistant is not None and isinstance(self.vision_analyst, OfflineHeuristicAnalyst):
            anchors = s1_for_drill.htf_anchors
            forbid = list(anchors.forbidden_directions) if anchors else []
            macro_overlay = await self._build_macro_overlay_line(sym)
            facts_1h_text = (
                s2.objective_facts_1h.to_prompt_text()
                if s2.objective_facts_1h is not None
                else None
            )
            try:
                pa_res = await self.pa_assistant.analyze_stock_charts(
                    symbol=sym,
                    run_id=s2.run_id,
                    snapshot_1d=s1.snapshot_1d or s1_for_drill.snapshot_1d,
                    snapshot_1h=snap_1h,
                    stage1_status=true_s1_status,
                    stage1_reason=true_s1_reason,
                    forbidden_directions=forbid,
                    chart_paths=chart_paths_obj,
                    knowledge_bundle=bundle,
                    macro_overlay_line_zh=macro_overlay,
                    objective_facts_text=facts_1h_text,
                    bar_window_1h=s2.bar_window_1h,
                    enable_v3_two_stage=is_manual,
                    fresh_rerun=fresh_rerun,
                )
            except Exception as exc:
                logger.warning(
                    "Friday PA multimodal analysis failed for %s: %s",
                    sym,
                    exc,
                    extra={"service": "f03_f05_worker"},
                )
                if is_manual:
                    await self._enqueue_manual_html_card(
                        html=(
                            f"⚠️ <b>{escape_html(sym)} 多模态看图暂时遇到模型波动</b>\n"
                            f"最新收盘 {snap_1h.current_price:.2f}（日线 {_cycle_cn(snap_1h.htf_market_cycle)} → 1H {_cycle_cn(snap_1h.effective_market_cycle)}），请几秒后重试 <code>/analyze {escape_html(sym)}</code>。"
                        ),
                        tag=f"paerr:{s2.run_id}",
                        chart_paths=s2.chart_paths,
                    )
                return None

            # V3.1 Layer-2 Verified overlay: re-render ONLY 1H drilldown chart when verified annotations exist
            if pa_res.verified_annotations and "1h_drill" in chart_paths_obj:
                try:
                    from src.chart_renderer import render_1h_verified_drilldown_chart

                    render_1h_verified_drilldown_chart(
                        df_1h=df_1h,
                        snapshot_1h=snap_1h,
                        output_path=chart_paths_obj["1h_drill"],
                        htf_anchors=anchors,
                        objective_facts=s2.objective_facts_1h,
                        verified_annotations=pa_res.verified_annotations,
                    )
                except Exception as exc:
                    logger.debug("Verified 1H re-render skipped, keeping deterministic 1A+1B chart: %s", exc)

            # Actionable LONG/SHORT -> write back TBL-08 analysis_runs & enter F06/F07(P1)/F08/F09 closed loop!
            if pa_res.verdict_action in ("LONG", "SHORT") and pa_res.frozen_setup is not None:
                frozen = pa_res.frozen_setup
                frozen_dict = frozen.setup.model_dump(mode="json")
                await self.fusion_repo.record_pa_run_result(
                    run_id=s2.run_id,
                    selected_card_ids=selected_card_ids,
                    pa_attempts=list(pa_res.attempts_log),
                    frozen_pa_json=frozen_dict,
                    frozen_pa_sha256=frozen.immutable_payload_sha256,
                    final_decision="PENDING",
                    ext_meta={
                        "engine": "friday_pa_assistant",
                        "model": pa_res.model_used,
                        "latency_ms": pa_res.latency_ms,
                        "trigger_source": trigger_source,
                        "friday_verdict_action": pa_res.verdict_action,
                    },
                )
                ev_frozen = PASetupFrozenEvent(
                    occurred_at_utc=self.clock.now_utc(),
                    run_id=s2.run_id,
                    symbol=sym,
                    frozen_setup_json=frozen_dict,
                    frozen_pa_sha256=frozen.immutable_payload_sha256,
                    computed_net_rr=frozen.computed_net_rr,
                    card_citations=list(pa_res.cited_cards),
                    chart_paths=s2.chart_paths,
                    friday_card_html=pa_res.pure_pa_html_card or pa_res.html_card,
                    trigger_source=trigger_source,
                    atr_1h=float(snap_1h.atr_20_ltf),
                    bar_close_utc=None if is_manual else close_1h_utc,
                )
                self.event_bus.publish(ev_frozen)
                return ev_frozen

            # Non-actionable WAIT / CONDITIONAL -> write back TBL-08 and send P3 card for manual `/analyze`
            non_action_decision = "WAIT" if pa_res.verdict_action == "CONDITIONAL" else "NO_TRADE"
            await self.fusion_repo.record_pa_run_result(
                run_id=s2.run_id,
                selected_card_ids=selected_card_ids,
                pa_attempts=list(pa_res.attempts_log),
                final_decision=non_action_decision,
                ext_meta={
                    "engine": "friday_pa_assistant",
                    "model": pa_res.model_used,
                    "latency_ms": pa_res.latency_ms,
                    "trigger_source": trigger_source,
                    "friday_verdict_action": pa_res.verdict_action,
                    "validator_downgraded": pa_res.validator_downgraded,
                    "validator_issues": list(pa_res.validator_issues),
                },
            )
            if is_manual:
                await self._enqueue_manual_html_card(
                    html=pa_res.html_card,
                    tag=f"pa:{s2.run_id}",
                    chart_paths=s2.chart_paths,
                    silent=False,
                )
            elif pa_res.verdict_action == "CONDITIONAL":
                await self._enqueue_auto_conditional_card(
                    symbol=sym,
                    run_id=s2.run_id,
                    pa_res=pa_res,
                    chart_paths=s2.chart_paths,
                )
            return None

        if self.config.env.inference_mode == "antigravity_native" and isinstance(
            self.vision_analyst, OfflineHeuristicAnalyst
        ):
            snap1d = s1.snapshot_1d
            card_html_lines = [
                f"📐 <b>{escape_html(sym)} 多周期结构图已就绪（1D → 1H）</b>",
                "━━━━━━━━━━━━━━━━━━",
                f"收盘 {snap_1h.current_price:.2f} ｜ 日线 {_cycle_cn(snap_1h.htf_market_cycle)} → 1H {_cycle_cn(snap_1h.effective_market_cycle)}",
            ]
            if snap1d is not None:
                card_html_lines.append(
                    f"日线 EMA20：{snap1d.ema20_ltf:.2f}"
                    + (f" ｜ 50%回调：{snap1d.pb_50_price:.2f}" if snap1d.pb_50_price else "")
                )
            await self._enqueue_manual_html_card(
                html="\n".join(card_html_lines),
                tag=f"ag:{s2.run_id}",
                chart_paths=s2.chart_paths,
                silent=(not is_manual),
            )
            return None

        pipe_res = self.pa_pipeline.run(
            case_id=s2.run_id,
            snapshot=snap_1h,
            chart_paths=chart_paths_obj,
            knowledge_bundle=bundle,
        )
        pipe_attempts = [
            {
                "attempt": idx + 1,
                "passed": vr.passed,
                "computed_net_rr": vr.computed_net_rr,
                "issues": [f"{i.rule_id}: {i.saw}" for i in vr.issues[:3]],
            }
            for idx, vr in enumerate(pipe_res.validation_history)
        ]
        if pipe_res.decision != "TRADE_PLAN" or pipe_res.frozen_setup is None:
            await self.fusion_repo.record_pa_run_result(
                run_id=s2.run_id,
                selected_card_ids=selected_card_ids,
                pa_attempts=pipe_attempts,
                final_decision="CIRCUIT_BROKEN" if pipe_res.circuit_broken else "NO_TRADE",
                ext_meta={"engine": "pa_pipeline", "trigger_source": trigger_source},
            )
            return None

        frozen = pipe_res.frozen_setup
        frozen_dict = frozen.setup.model_dump(mode="json")
        await self.fusion_repo.record_pa_run_result(
            run_id=s2.run_id,
            selected_card_ids=selected_card_ids,
            pa_attempts=pipe_attempts,
            frozen_pa_json=frozen_dict,
            frozen_pa_sha256=frozen.immutable_payload_sha256,
            final_decision="PENDING",
            ext_meta={"engine": "pa_pipeline", "trigger_source": trigger_source},
        )
        ev_frozen = PASetupFrozenEvent(
            occurred_at_utc=self.clock.now_utc(),
            run_id=s2.run_id,
            symbol=sym,
            frozen_setup_json=frozen_dict,
            frozen_pa_sha256=frozen.immutable_payload_sha256,
            computed_net_rr=frozen.computed_net_rr,
            card_citations=[
                {"card_id": c.card_id, "source_pages": c.source_pages}
                for c in bundle.selected_cards
            ],
            chart_paths=s2.chart_paths,
            trigger_source=trigger_source,
            atr_1h=float(snap_1h.atr_20_ltf),
            bar_close_utc=None if is_manual else close_1h_utc,
        )
        self.event_bus.publish(ev_frozen)
        return ev_frozen

    async def _svc_f03_f05_scan_and_pa(self, stop_event: asyncio.Event) -> None:
        q_candle = self.event_bus.subscribe("market.candle_closed", "f03_scanner")
        q_macro = self.event_bus.subscribe("macro.high_impact", "f03_scanner")
        q_manual = self.event_bus.subscribe("user.manual_analyze", "f03_scanner")

        while not stop_event.is_set():
            # Drain prioritized queues
            handled = False
            for q, src in ((q_manual, "MANUAL_CMD"), (q_macro, "MACRO_SURGE"), (q_candle, "SCHEDULE")):
                try:
                    ev = q.get_nowait()
                except asyncio.QueueEmpty:
                    continue
                handled = True
                try:
                    if isinstance(ev, ManualAnalyzeRequestEvent):
                        await self.process_symbol_scan_and_pa(
                            ev.symbol,
                            "MANUAL_CMD",
                            force_stage2=ev.force_stage2,
                            fresh_rerun=ev.fresh_rerun,
                        )
                    elif isinstance(ev, HighImpactMacroEvent):
                        enabled_syms = {w.symbol.upper() for w in self.config.watchlist.watchlist if w.enabled}
                        raw_targets = ev.affected_symbols or [
                            w.symbol for w in self.config.watchlist.watchlist if w.enabled
                        ][:5]
                        index_bridge = {"SPY": "ES", "QQQ": "NQ"}
                        targets = list(
                            dict.fromkeys(
                                (
                                    index_bridge[s.upper()]
                                    if s.upper() in index_bridge
                                    and s.upper() not in enabled_syms
                                    and index_bridge[s.upper()] in enabled_syms
                                    else s.upper()
                                )
                                for s in raw_targets
                            )
                        )
                        for sym in targets:
                            if sym not in enabled_syms:
                                continue
                            try:
                                await self.process_symbol_scan_and_pa(sym, "MACRO_SURGE")
                            except Exception as sym_exc:
                                logger.exception(
                                    "F03/F05 MACRO_SURGE scan error for %s: %s",
                                    sym,
                                    sym_exc,
                                    extra={"service": "f03_f05_worker"},
                                )
                    elif isinstance(ev, CandleClosedEvent) and ev.timeframe in ("1H", "1D"):
                        trig = "SCHEDULE_1D" if ev.timeframe == "1D" else "SCHEDULE_1H"
                        enabled_syms = {w.symbol.upper() for w in self.config.watchlist.watchlist if w.enabled}
                        if not ev.symbol.startswith("^") and ev.symbol.upper() in enabled_syms:
                            await self.process_symbol_scan_and_pa(ev.symbol, trig)
                except Exception as exc:
                    logger.exception(
                        "F03/F05 worker event error (%s): %s",
                        type(ev).__name__,
                        exc,
                        extra={"service": "f03_f05_worker"},
                    )
            if not handled:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=0.25)
                except asyncio.TimeoutError:
                    continue

    # ------------------------------------------------------------------
    # Service 5: F06 Node-C Macro Fusion Worker
    # ------------------------------------------------------------------
    async def process_frozen_pa_event(self, ev: PASetupFrozenEvent) -> Any:
        """Run F06 Node-C macro fusion for one frozen EV-007 event and update caches / manual fallback."""
        sector_map = {w.symbol: w.sector for w in self.config.watchlist.watchlist}
        bench_ctx = build_benchmark_context(
            df_spy_1w=self.parquet_store.load("SPY", "1W"),
            df_spy_1d=self.parquet_store.load("SPY", "1D"),
            df_qqq_1w=self.parquet_store.load("QQQ", "1W"),
            df_qqq_1d=self.parquet_store.load("QQQ", "1D"),
            df_vix_1d=self.parquet_store.load("^VIX", "1D"),
        )
        macro_overlay = await self._build_macro_overlay_line(ev.symbol)
        fres = await self.macro_fusion.fuse(
            event=ev,
            benchmark=BenchmarkMarketContext(
                spy_1d_cycle=bench_ctx.spy_cycle,
                qqq_1d_cycle=bench_ctx.qqq_cycle,
                vix_close=bench_ctx.vix_close,
            ),
            symbol_sector=sector_map.get(ev.symbol, "OTHER"),
            atr_1h=ev.atr_1h,
            bar_close_utc=ev.bar_close_utc,
            macro_overlay_line_zh=macro_overlay,
        )
        if fres.rec_id is not None and fres.recommendation is not None:
            rec = fres.recommendation
            self._rec_snapshot_cache[fres.rec_id] = {
                "symbol": rec.symbol,
                "direction": rec.direction,
                "execution_timeframe": rec.execution_timeframe,
                "entry_ref_price": rec.entry_ref_price,
                "initial_invalidation_level": rec.initial_invalidation_level,
                "signal_bar_extreme": rec.initial_invalidation_level,
                "setup_name": rec.setup_name,
                "cited_cards": rec.cited_cards,
            }

        # Guarantee manual `/analyze` never falls silent when F06 vetoes (shadow) or dedup-suppresses P1
        if ev.trigger_source == "MANUAL_CMD" and (fres.is_shadow or fres.dedup_suppressed):
            base_card = (ev.friday_card_html or f"📐 <b>{escape_html(ev.symbol)} 纯 PA 信号已冻结</b>").strip()
            if fres.is_shadow:
                reasons_txt = "\n".join(
                    f"• {escape_html(r)}" for r in fres.review.devils_advocate_reasons[:3]
                )
                notice = (
                    f"<blockquote><b>🚫 节点 C 宏观风控拦截（VETO · 影子单 #{fres.rec_id} 已入库）</b>\n"
                    f"{escape_html(fres.review.macro_rationale_zh)}\n"
                    f"{reasons_txt}</blockquote>"
                )
            else:
                notice = (
                    f"<blockquote><b>♻️ 24h 重叠去重拦截（IoU={fres.overlap_iou:.2f}）</b>\n"
                    f"24 小时内已有同方向高度重叠区间的开仓建议，为防刷屏不重复下发 P1 按钮卡。</blockquote>"
                )
            await self._enqueue_manual_html_card(
                html=base_card + "\n" + notice,
                tag=f"f06block:{ev.run_id}",
                chart_paths=ev.chart_paths,
                silent=False,
            )
        return fres

    async def _svc_f06_macro_fusion(self, stop_event: asyncio.Event) -> None:
        q_frozen = self.event_bus.subscribe("pa.setup_frozen", "f06_fusion")
        while not stop_event.is_set():
            try:
                ev = await asyncio.wait_for(q_frozen.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            if not isinstance(ev, PASetupFrozenEvent):
                continue
            try:
                await self.process_frozen_pa_event(ev)
            except Exception as exc:
                logger.error(
                    "F06 macro fusion worker error for %s (%s): %s",
                    ev.symbol,
                    ev.run_id,
                    exc,
                    extra={"service": "f06_fusion", "run_id": ev.run_id},
                )

    # ------------------------------------------------------------------
    # Service 6: F08 Post-Entry 0-Token Structural Invalidation Monitor
    # ------------------------------------------------------------------
    async def _svc_f08_invalidation_monitor(self, stop_event: asyncio.Event) -> None:
        q_fb = self.event_bus.subscribe("user.action_feedback", "f08_monitor")
        q_candle = self.event_bus.subscribe("market.candle_closed", "f08_monitor")
        q_macro = self.event_bus.subscribe("macro.high_impact", "f08_monitor")
        q_earn = self.event_bus.subscribe("market.earnings_synced", "f08_monitor")

        while not stop_event.is_set():
            handled = False
            for q in (q_fb, q_macro, q_earn, q_candle):
                try:
                    ev = q.get_nowait()
                except asyncio.QueueEmpty:
                    continue
                handled = True
                try:
                    if isinstance(ev, UserActionFeedbackEvent):
                        await self._handle_f08_user_feedback(ev)
                    elif isinstance(ev, HighImpactMacroEvent):
                        await self.invalidation_monitor.evaluate_high_impact_macro(ev)
                    elif isinstance(ev, EarningsSyncedEvent):
                        await self.invalidation_monitor.evaluate_earnings_proximity(ev)
                    elif isinstance(ev, CandleClosedEvent) and ev.timeframe in ("1H", "1D"):
                        df = self.parquet_store.load(ev.symbol, ev.timeframe)
                        if not df.empty:
                            await self.invalidation_monitor.evaluate_candle_close(
                                symbol=ev.symbol,
                                timeframe=ev.timeframe,
                                df=df,
                                bar_close_utc=ev.bar_close_utc,
                            )
                except Exception as exc:
                    logger.warning(
                        "F08 monitor event handling error (%s): %s",
                        type(ev).__name__,
                        exc,
                        extra={"service": "f08_invalidation_monitor", "err_code": "ERR-F08-005"},
                    )
            if not handled:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=0.2)
                except asyncio.TimeoutError:
                    continue

    async def _handle_f08_user_feedback(self, ev: UserActionFeedbackEvent) -> None:
        if ev.action == "ENTERED" and ev.rec_id is not None:
            meta = self._rec_snapshot_cache.get(ev.rec_id)
            if meta is None:
                # Fallback query from F09 review repo (TBL-09)
                all_recs = await self.review_repo.list_recommendations_since(None)
                match = next((r for r in all_recs if r.rec_id == ev.rec_id), None)
                if match is not None:
                    meta = {
                        "symbol": match.symbol,
                        "direction": match.direction,
                        "execution_timeframe": match.execution_timeframe,
                        "entry_ref_price": match.entry_ref_price,
                        "initial_invalidation_level": match.initial_invalidation_level,
                        "signal_bar_extreme": match.initial_invalidation_level,
                        "setup_name": match.setup_name,
                        "cited_cards": match.cited_cards,
                    }
            if meta is not None:
                await self.invalidation_monitor.bind_entry_position(
                    rec_id=ev.rec_id,
                    symbol=meta["symbol"],
                    direction=meta["direction"],
                    monitor_timeframe=meta["execution_timeframe"],
                    entry_ref_price=meta["entry_ref_price"],
                    initial_invalidation_level=meta["initial_invalidation_level"],
                    signal_bar_extreme=meta["signal_bar_extreme"],
                    origin_setup_type=meta["setup_name"],
                    origin_card_ids=[str(c.get("card_id", "")) for c in meta.get("cited_cards", []) if c.get("card_id")],
                    actual_entry_price=ev.custom_price,
                )
        elif ev.action == "CLOSED":
            pid = ev.position_id
            if pid is None and ev.rec_id is not None:
                pos = await self.position_repo.get_position_by_rec_id(ev.rec_id)
                pid = pos.position_id if pos else None
            if pid is not None:
                await self.invalidation_monitor.close_position(pid)

    # ------------------------------------------------------------------
    # Service 7: F07 Outbox Dispatcher, P4 Health Enqueuer & Telegram Bot
    # ------------------------------------------------------------------
    async def _svc_f07_delivery_and_bot(self, stop_event: asyncio.Event) -> None:
        q_health = self.event_bus.subscribe("system.health_alert", "f07_p4_enqueuer")

        ptb_started = False
        if self._ptb_app is not None and self._enable_ptb_polling:
            await self._ptb_app.initialize()
            await self._ptb_app.start()
            await self._ptb_app.updater.start_polling(drop_pending_updates=False)
            ptb_started = True

        try:
            while not stop_event.is_set():
                # Enqueue any EV-014 system health alerts into TBL-15 P4 (AT_LEAST_ONCE)
                while True:
                    try:
                        hev = q_health.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    if isinstance(hev, SystemHealthAlertEvent):
                        now = self.clock.now_utc()
                        await self.trading_repo.enqueue_outbox(
                            OutboxItem(
                                dedup_key=f"p4:{hev.alert_code}:{hev.service_name}:{hev.event_id}",
                                channel_priority="P4",
                                delivery_semantics="AT_LEAST_ONCE",
                                severity=hev.severity,
                                payload={
                                    "alert_code": hev.alert_code,
                                    "service_name": hev.service_name,
                                    "severity": hev.severity,
                                    "detail_zh": hev.detail_zh,
                                    "occurred_at_utc": hev.occurred_at_utc.isoformat(),
                                },
                                next_retry_at_utc=now,
                            ),
                            now_utc=now,
                        )

                await self.outbox_dispatcher.dispatch_batch(limit=10)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=self._outbox_poll_sec)
                except asyncio.TimeoutError:
                    continue
        finally:
            if ptb_started and self._ptb_app is not None:
                await self._ptb_app.updater.stop()
                await self._ptb_app.stop()
                await self._ptb_app.shutdown()

    # ------------------------------------------------------------------
    # Service 8: F09 Dual-Track Tracker/Postmortem + F10 Lease Reclaim & Cleanup
    # ------------------------------------------------------------------
    async def _svc_f09_f10_maintenance(self, stop_event: asyncio.Event) -> None:
        q_candle = self.event_bus.subscribe("market.candle_closed", "f09_tracker")
        reclaim_task = asyncio.create_task(
            run_outbox_lease_reclaimer(
                repo=self.trading_repo,
                clock=self.clock,
                stop_event=stop_event,
                interval_sec=self._lease_reclaim_sec,
                max_retries_at_least_once=self.config.risk_guards.outbox_max_retries_at_least_once,
            ),
            name="f10:lease_reclaimer",
        )
        completed_weekly_marks: set[str] = set()
        completed_cleanup_marks: set[str] = set()

        try:
            while not stop_event.is_set():
                now_utc = self.clock.now_utc()
                # Process 1H/1D bar closes for Track A/B & daily settlement
                ran_1h = False
                ran_1d = False
                while True:
                    try:
                        ev = q_candle.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    if isinstance(ev, CandleClosedEvent):
                        if ev.timeframe == "1H":
                            ran_1h = True
                        elif ev.timeframe == "1D":
                            ran_1d = True
                if ran_1h:
                    await self.mfe_mae_tracker.run_track_a_fill_inference(now_utc)
                    await self.mfe_mae_tracker.run_track_b_missed_click_reminders(now_utc)
                if ran_1d:
                    await self.mfe_mae_tracker.run_daily_mfe_mae_settlement(now_utc)

                # Sunday UTC 22:00 Weekly Postmortem
                iso = now_utc.isocalendar()
                week_key = f"{iso.year}-W{iso.week:02d}"
                if (
                    now_utc.weekday() == 6
                    and now_utc.hour == 22
                    and week_key not in completed_weekly_marks
                ):
                    completed_weekly_marks.add(week_key)
                    await self.postmortem_engine.generate_report(
                        period="7D",
                        now_utc=now_utc,
                        persist_lessons_and_outbox=True,
                    )

                # Sunday UTC 03:00 90-day artifact cleanup (preserves TBL-09..13 permanently)
                if (
                    now_utc.weekday() == 6
                    and now_utc.hour == 3
                    and week_key not in completed_cleanup_marks
                ):
                    completed_cleanup_marks.add(week_key)
                    purge_old_artifacts(self.config.env.data_dir / "charts", 90, now_utc)
                    purge_old_artifacts(self.config.env.data_dir / "pending_jobs", 90, now_utc)

                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
        finally:
            reclaim_task.cancel()
            await asyncio.gather(reclaim_task, return_exceptions=True)

    # ------------------------------------------------------------------
    # Lifecycle Control (Start + 15s 4-Phase Graceful Shutdown)
    # ------------------------------------------------------------------
    async def start(self) -> None:
        await self.initialize()
        self.supervisor.start_all()
        logger.info(
            "TradingBotApplication started all %d supervised services",
            len(self.supervisor.heartbeats),
            extra={"service": "runtime"},
        )

    async def shutdown(self, reason: str = "SIGTERM", grace_timeout_sec: float = 15.0) -> None:
        async def _drain() -> None:
            await self.market_router.close()
            if self.db_manager is not None:
                await self.db_manager.dispose()

        await self.supervisor.shutdown(
            reason=reason,
            grace_timeout_sec=grace_timeout_sec,
            on_drain_complete=_drain,
        )
        logger.info(
            "TradingBotApplication cleanly shut down (reason=%s)",
            reason,
            extra={"service": "runtime"},
        )


async def run_forever(config_dir: Path, check_only: bool = False) -> int:
    config = load_app_config(config_dir=config_dir)
    configure_logging(
        log_dir=config.env.data_dir / "logs",
        level=config.env.log_level,
    )
    app = TradingBotApplication(config=config)
    await app.initialize()

    if check_only:
        logger.info(
            "Startup check-only passed (PG16 + Config + KnowledgeBase + 8 services registered)",
            extra={"service": "runtime"},
        )
        await app.shutdown(reason="CHECK_ONLY", grace_timeout_sec=5.0)
        return 0

    stop_trigger = asyncio.Event()
    shutdown_reason = {"value": "SIGNAL"}

    def _on_sig(sig_name: str) -> None:
        shutdown_reason["value"] = sig_name
        stop_trigger.set()

    loop = asyncio.get_running_loop()
    for sig_name in ("SIGINT", "SIGTERM"):
        sig_obj = getattr(signal, sig_name, None)
        if sig_obj is None:
            continue
        try:
            loop.add_signal_handler(sig_obj, _on_sig, sig_name)
        except NotImplementedError:
            # Windows ProactorEventLoop fallback
            signal.signal(sig_obj, lambda _s, _f, n=sig_name: _on_sig(n))

    app.supervisor.start_all()
    try:
        await stop_trigger.wait()
    except KeyboardInterrupt:
        shutdown_reason["value"] = "SIGINT"
    finally:
        await app.shutdown(reason=shutdown_reason["value"], grace_timeout_sec=15.0)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="US Equity Al Brooks PA + Telegram Macro Bot (V2.2.1)")
    parser.add_argument("--config-dir", type=Path, default=PROJECT_ROOT / "config")
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Validate config, PG16 migrations, and service wiring, then exit cleanly.",
    )
    args = parser.parse_args(argv)
    return asyncio.run(run_forever(config_dir=args.config_dir, check_only=args.check_only))


if __name__ == "__main__":
    raise SystemExit(main())

"""F07-P07: All 8 Admin Active Telegram Commands (UI-CMD-01 .. UI-CMD-08).

Commands:
- /macro
- /analyze <SYM> [--force]
- /positions
- /review [7d|30d|all]
- /mute <1h|4h|12h|off>
- /health
- /watchlist [add|remove <SYM>]
- /log <rec_id> <entered|skipped|closed> [price]
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional
from uuid import uuid4
from zoneinfo import ZoneInfo

from src.core.clock import Clock, SystemClock
from src.core.event_bus import EventBus
from src.core.events import ManualAnalyzeRequestEvent, UserActionFeedbackEvent
from src.delivery.callbacks import AdminAuthGuard, BotInteractionStore, CallbackActionResult
from src.delivery.formatter import InlineButtonSpec, encode_callback, escape_html
from src.delivery.outbox_dispatcher import MuteController
from src.macro.score_chart import (
    MacroScorePoint,
    build_macro_chart_caption,
    build_macro_timeline_card_html,
    extract_score_points,
    parse_macro_chart_window,
    render_macro_interactive_html,
    render_macro_regime_bar_chart,
    render_macro_score_trend_chart,
    window_hours_from_delta,
    window_spec_from_hours,
)
from src.macro.store import MacroRepository

UTC = timezone.utc
ANALYZE_SYM_RE = re.compile(r"^[A-Z.\-]{1,8}$")

# Friendly company-name / futures-shorthand alias resolution for `/analyze`
SYMBOL_ALIASES: dict[str, str] = {
    "AMAZON": "AMZN",
    "NVIDIA": "NVDA",
    "TESLA": "TSLA",
    "APPLE": "AAPL",
    "GOOGLE": "GOOGL",
    "ALPHABET": "GOOGL",
    "MICROSOFT": "MSFT",
    "COREWEAVE": "CRWV",
    "NEBIUS": "NBIS",
    "PALANTIR": "PLTR",
    "ORACLE": "ORCL",
    "SPACEX": "SPCX",
    "ANTHROPIC": "ANT",
    "BROADCOM": "AVGO",
    "NQ": "QQQ",
    "NASDAQ": "QQQ",
    "NDX": "QQQ",
    "ES": "SPY",
    "SPX": "SPY",
    "SP500": "SPY",
}

_BIAS_ZH_MAP: dict[str, str] = {
    "RISK_ON": "🟢 偏多（RISK_ON）",
    "RISK_OFF": "🔴 偏空避险（RISK_OFF）",
    "MIXED": "🟡 多空交织（MIXED）",
    "EVENT_PENDING": "⏳ 重磅数据前观望（EVENT_PENDING）",
    "NEUTRAL": "⚪ 中性（NEUTRAL）",
}

_SECTOR_ZH_MAP: dict[str, str] = {
    "TECH": "大科技",
    "SEMIS": "半导体/AI",
    "FINANCE": "金融",
    "ENERGY": "能源",
    "HEALTHCARE": "医疗",
    "CONSUMER": "消费",
    "INDUSTRIAL": "工业",
    "MACRO_RATES": "美股大盘",
}


def _fmt_local_ts(raw_ts: Any, tz: ZoneInfo) -> str:
    if isinstance(raw_ts, datetime):
        dt = raw_ts.replace(tzinfo=UTC) if raw_ts.tzinfo is None else raw_ts.astimezone(UTC)
        return dt.astimezone(tz).strftime("%m-%d %H:%M")
    if isinstance(raw_ts, str) and raw_ts.strip():
        try:
            dt = datetime.fromisoformat(raw_ts.strip().replace("Z", "+00:00"))
            dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
            return dt.astimezone(tz).strftime("%m-%d %H:%M")
        except ValueError:
            return ""
    return ""


def _clean_sentence(text: str, max_len: int = 160) -> str:
    """Trim cleanly on sentence boundary so Telegram cards never stop mid-phrase."""
    cleaned = re.sub(
        r"^(?:(?:重要|快讯|突发|重磅)\s*)?(?:\d{1,2}-\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?\s*)?",
        "",
        text.strip(),
    ).strip()
    if len(cleaned) <= max_len:
        return cleaned
    cand = cleaned[:max_len]
    min_cut = max(24, int(max_len * 0.45))
    for sep in ("。", "！", "？", "；", ". "):
        pos = cand.rfind(sep)
        if pos >= min_cut:
            return cand[: pos + len(sep)].strip()
    for sep in ("，", ","):
        pos = cand.rfind(sep)
        if pos >= min_cut:
            return cand[:pos].rstrip("，, ") + "…"
    return cand.rstrip() + "…"


def _dedup_display_events(events: list[Any], limit: int = 5) -> list[Any]:
    """Fold same-topic & near-duplicate headlines cleanly using canonical topic signatures + containment."""
    from src.macro.scoring import _cjk_bigrams, _topic_signature

    kept: list[Any] = []
    kept_meta: list[tuple[Optional[str], set[str]]] = []
    for ev in events:
        raw_txt = getattr(ev, "concise_summary_zh", None)
        if raw_txt is None and isinstance(ev, dict):
            raw_txt = ev.get("summary_zh", "")
        txt = _clean_sentence(str(raw_txt or ""), 160)
        us_dir = (
            (getattr(ev, "direction_by_asset", None) or {}).get("us_equity", "NEUTRAL")
            if not isinstance(ev, dict)
            else str(ev.get("direction", "NEUTRAL"))
        )
        sig = _topic_signature(txt, us_dir)
        grams = _cjk_bigrams(txt)
        is_dup = False
        for prev_sig, prev_g in kept_meta:
            if sig is not None and prev_sig == sig:
                is_dup = True
                break
            inter = len(grams & prev_g)
            union = len(grams | prev_g)
            min_len = min(len(grams), len(prev_g))
            if union > 0 and (inter / union >= 0.40 or (min_len >= 6 and inter / min_len >= 0.55)):
                is_dup = True
                break
        if not is_dup:
            kept.append(ev)
            kept_meta.append((sig, grams))
        if len(kept) >= limit:
            break
    return kept


@dataclass
class CommandResponse:
    authorized: bool
    text_html: str = ""
    buttons: list[list[InlineButtonSpec]] | None = None
    deferred_html_coro: Optional[Callable[[], Awaitable[str]]] = None
    photo_path: Optional[str] = None
    document_path: Optional[str] = None
    document_filename: Optional[str] = None


class AdminCommandRouter:
    """Routes all admin commands with strict whitelist enforcement and concurrency dedup."""

    def __init__(
        self,
        auth: AdminAuthGuard,
        event_bus: EventBus,
        mute_controller: MuteController,
        clock: Optional[Clock] = None,
        macro_repo: Optional[MacroRepository] = None,
        interaction_store: Optional[BotInteractionStore] = None,
        positions_provider: Optional[Callable[[], Awaitable[list[dict[str, Any]]]]] = None,
        review_provider: Optional[Callable[[str], Awaitable[str]]] = None,
        health_provider: Optional[Callable[[], Awaitable[dict[str, Any]]]] = None,
        macro_refresh_handler: Optional[Callable[[], Awaitable[str]]] = None,
        qa_handler: Optional[Callable[[str], Awaitable[str]]] = None,
        scan_handler: Optional[Callable[[], Awaitable[str]]] = None,
        watchlist_symbols: Optional[list[str]] = None,
        on_watchlist_change: Optional[Callable[[str, str], Awaitable[str]]] = None,
        tz_name: str = "Asia/Shanghai",
        chart_output_dir: Optional[Path] = None,
    ):
        self._auth = auth
        self._event_bus = event_bus
        self._mute = mute_controller
        self._clock = clock or SystemClock()
        self._macro_repo = macro_repo
        self._interaction_store = interaction_store
        self._positions_provider = positions_provider
        self._review_provider = review_provider
        self._health_provider = health_provider
        self._macro_refresh_handler = macro_refresh_handler
        self._qa_handler = qa_handler
        self._scan_handler = scan_handler
        self._watchlist = list(watchlist_symbols or [])
        self._on_watchlist_change = on_watchlist_change
        self._tz_name = tz_name
        self._chart_output_dir = Path(chart_output_dir) if chart_output_dir is not None else Path("data/charts/macro")
        self._inflight_analyze: dict[str, datetime] = {}
        self._inflight_macro_now: Optional[datetime] = None

    async def dispatch(
        self,
        chat_id: Optional[int],
        command: str,
        args: list[str],
    ) -> CommandResponse:
        if not self._auth.is_authorized(chat_id, source=f"cmd:{command}"):
            return CommandResponse(authorized=False)

        cmd = command.strip().lstrip("/").lower().split("@")[0]
        handlers = {
            "macro": self._cmd_macro,
            "macro_chart": self._cmd_macro_chart,
            "analyze": self._cmd_analyze,
            "scan": self._cmd_scan,
            "ask": self._cmd_ask,
            "positions": self._cmd_positions,
            "review": self._cmd_review,
            "mute": self._cmd_mute,
            "health": self._cmd_health,
            "watchlist": self._cmd_watchlist,
            "log": self._cmd_log,
        }
        handler = handlers.get(cmd)
        if handler is None:
            return CommandResponse(
                authorized=True,
                text_html=(
                    "可用指令与直接交互：\n"
                    "• <code>/macro</code> — 实时汇总 11 频道 + 美联储鹰鸽指数的最新美股宏观研判（加 <code>fast</code> 仅看缓存）\n"
                    "• <code>/macro_chart [24h|3d|7d|30d]</code> — 0-Token 宏观评分拐点时间线（附一键红绿柱图 &amp; 交互网页图按钮）\n"
                    "• <code>/scan</code> — 0-Token 一键扫描全自选池，排榜最接近入场/条件埋伏的 Top 5 标的\n"
                    "• <code>/analyze &lt;代码&gt;</code> — 1D→1H 多周期看图 + 深度 PA 研判与条件埋伏计划（支持任意美股）\n"
                    "• <b>直接发任意 K 线截图</b>（可附问题或复盘价位）— Friday 风格看图拆解/交易复盘\n"
                    "• <b>直接发文字提问</b>（或 <code>/ask 问题</code>）— 个股实盘盘面精答或阿布笔记问答\n"
                    "• <code>/positions</code> / <code>/review</code> / <code>/mute</code> / <code>/health</code> / <code>/watchlist</code>"
                ),
            )
        return await handler(args)

    async def render_macro_card_html(self) -> str:
        if self._macro_repo is None:
            return "ℹ️ 宏观仓储尚未初始化。"
        now = self._clock.now_utc()
        tz = ZoneInfo(self._tz_name)
        tz_abbr = now.astimezone(tz).tzname() or self._tz_name.split("/")[-1]
        board = await self._macro_repo.get_latest_state_board("us_equity")
        raw_events = await self._macro_repo.list_active_macro_events(
            now_utc=now, board_scope="us_equity", min_impact=3, limit=15
        )
        events = _dedup_display_events(raw_events, limit=5)
        windows = await self._macro_repo.list_upcoming_risk_windows(
            now_utc=now, horizon_hours=24, board_scope="us_equity"
        )

        meta = dict(board.analysis_meta or {}) if board is not None else {}
        qscore = meta.get("quant_score") if isinstance(meta.get("quant_score"), dict) else {}
        bias_zh = _BIAS_ZH_MAP.get(board.net_bias, escape_html(board.net_bias)) if board else "⚪ 中性（NEUTRAL）"
        score_badge = ""
        if qscore.get("total_score") is not None:
            t_sc = float(qscore["total_score"])
            d_sc = qscore.get("delta_score")
            delta_part = f" ｜ 较上版 {float(d_sc):+.1f}" if d_sc is not None and abs(float(d_sc)) >= 0.05 else ""
            score_badge = f"（{t_sc:+.1f}分{delta_part}）"
        lines = [f"🌍 <b>美股宏观研判 · {bias_zh}{score_badge}</b>"]

        if board is not None:
            local_ts = board.updated_at_utc.astimezone(tz).strftime("%m-%d %H:%M")
            sub_bits = [f"{local_ts} ({escape_html(tz_abbr)})", f"v{board.snapshot_version}"]
            session_zh = str(meta.get("market_session_zh") or "").strip()
            if session_zh:
                sub_bits.append(escape_html(session_zh))
            lines.append(" ｜ ".join(sub_bits))
            breakdown_line = str(qscore.get("breakdown_line_zh") or "").strip()
            if breakdown_line:
                lines.append(f"🔢 评分构成：{escape_html(breakdown_line)}（满±10，正多负空）")
            anchor_line = str(meta.get("market_anchor_line_zh") or "").strip()
            if anchor_line:
                lines.append(f"📈 {escape_html(anchor_line)}")
            fed_line = str(meta.get("fed_anchor_line_zh") or "").strip()
            if fed_line:
                lines.append(f"🏛️ {escape_html(fed_line)}")
            lines.append("━━━━━━━━━━━━━━━━━━")

            lines.append(f"⚖️ <b>宏观终裁</b>\n{escape_html(_clean_sentence(board.dominant_narrative, 275))}")

            delta_zh = str(meta.get("delta_since_prev_zh") or "").strip()
            if delta_zh:
                lines.append(f"\n🔄 <b>边际变化</b>\n{escape_html(delta_zh)}")

            bull_pts = [str(p).strip() for p in (meta.get("bull_thesis_points") or []) if str(p).strip()]
            if bull_pts:
                lines.append("\n🐂 <b>多头论据</b>\n" + "\n".join(f"• {escape_html(p)}" for p in bull_pts[:2]))

            bear_pts = [str(p).strip() for p in (meta.get("bear_thesis_points") or []) if str(p).strip()]
            if bear_pts:
                lines.append("\n🐻 <b>空头反驳</b>\n" + "\n".join(f"• {escape_html(p)}" for p in bear_pts[:2]))

            sector_scores_map = qscore.get("sector_scores") if isinstance(qscore.get("sector_scores"), dict) else {}
            sector_tags: list[str] = []
            sec_order = ("MACRO_RATES", "TECH", "SEMIS", "FINANCE", "ENERGY", "HEALTHCARE", "CONSUMER", "INDUSTRIAL")
            ordered_secs = [s for s in sec_order if s in (board.sector_bias or {})] + [
                s for s in (board.sector_bias or {}) if s not in sec_order
            ]
            for sec in ordered_secs:
                sb = (board.sector_bias or {}).get(sec)
                sc_val = sector_scores_map.get(sec)
                s_zh = _SECTOR_ZH_MAP.get(sec, sec)
                if sb in ("BULLISH", "BEARISH"):
                    icon = "🟢偏多" if sb == "BULLISH" else "🔴偏空"
                    sc_str = f" {float(sc_val):+.1f}" if sc_val is not None else ""
                    sector_tags.append(f"{s_zh} {icon}{sc_str}")
                elif sb == "NEUTRAL" and sec in ("MACRO_RATES", "TECH", "SEMIS") and sc_val is not None:
                    sector_tags.append(f"{s_zh} ⚪中性 {float(sc_val):+.1f}")
            sec_impl = str(meta.get("sector_implications_zh") or "").strip()
            anchors_zh = str(meta.get("key_watch_anchors_zh") or meta.get("trading_guidance_zh") or "").strip()
            if sector_tags or sec_impl or anchors_zh:
                block = ["\n🎯 <b>观察锚点与板块分化</b>"]
                if sector_tags:
                    block.append("· " + " ｜ ".join(sector_tags))
                if sec_impl:
                    block.append(f"• 板块分化：{escape_html(sec_impl)}")
                if anchors_zh:
                    block.append(f"• 验证锚点：{escape_html(anchors_zh)}")
                lines.append("\n".join(block))
        else:
            lines.append("━━━━━━━━━━━━━━━━━━")
            lines.append("当前暂无高权重美股宏观事件，市场以纯技术结构主导。")

        drivers_to_show: list[dict[str, Any]] = []
        if board is not None and board.key_drivers:
            ev_lookup = {ev.id: ev for ev in raw_events if ev.id is not None}
            for d in board.key_drivers[:5]:
                ev_obj = ev_lookup.get(d.get("event_id"))
                pub_raw = d.get("published_at_utc") or (
                    (ev_obj.ext_meta.get("published_at_utc") or ev_obj.created_at_utc) if ev_obj else None
                )
                ch_alias = d.get("channel_alias") or (
                    ev_obj.ext_meta.get("channel_alias", "") if ev_obj else ""
                )
                logic = d.get("impact_logic_zh") or (
                    ev_obj.ext_meta.get("impact_logic_zh", "") if ev_obj else ""
                )
                drivers_to_show.append(
                    {
                        "direction": d.get("direction", "NEUTRAL"),
                        "impact_score": int(d.get("impact_score", 3)),
                        "corroboration_count": int(d.get("corroboration_count", 1)),
                        "summary_zh": str(d.get("summary_zh", "")),
                        "impact_logic_zh": str(logic or ""),
                        "pub_str": _fmt_local_ts(pub_raw, tz),
                        "channel_alias": str(ch_alias or ""),
                    }
                )
        elif events:
            for ev in events:
                pub_raw = ev.ext_meta.get("published_at_utc") or ev.created_at_utc
                drivers_to_show.append(
                    {
                        "direction": (ev.direction_by_asset or {}).get("us_equity", "NEUTRAL"),
                        "impact_score": ev.impact_score,
                        "corroboration_count": ev.corroboration_count,
                        "summary_zh": ev.concise_summary_zh,
                        "impact_logic_zh": str(ev.ext_meta.get("impact_logic_zh") or ""),
                        "pub_str": _fmt_local_ts(pub_raw, tz),
                        "channel_alias": str(ev.ext_meta.get("channel_alias") or ""),
                    }
                )

        if drivers_to_show:
            drivers_to_show = _dedup_display_events(drivers_to_show, limit=5)
            lines.append("")
            lines.append("📊 <b>重点快讯财经研判</b>")
            for idx, item in enumerate(drivers_to_show, 1):
                us_dir = item["direction"]
                dir_tag = {"BULLISH": "🟢利多", "BEARISH": "🔴利空", "MIXED": "🟡多空"}.get(
                    us_dir, "⚪中性"
                )
                lvl_tag = "重磅" if item["impact_score"] >= 5 else ("高优" if item["impact_score"] == 4 else "关注")
                corr_str = f"·{item['corroboration_count']}家共振" if item["corroboration_count"] > 1 else ""
                meta_bits = [b for b in (item["pub_str"], item["channel_alias"]) if b]
                meta_str = f"  {' · '.join(escape_html(b) for b in meta_bits)}" if meta_bits else ""
                summary = escape_html(_clean_sentence(item["summary_zh"], 150))
                block = f"\n<b>{idx}. [{dir_tag}·{lvl_tag}{corr_str}]</b>{meta_str}\n{summary}"
                if item["impact_logic_zh"]:
                    block += f"\n<blockquote><b>研判</b>：{escape_html(item['impact_logic_zh'])}</blockquote>"
                lines.append(block)

        if windows:
            lines.append("")
            lines.append("🚨 <b>未来 24h 重大数据静音窗</b>")
            for w in windows[:3]:
                st = w.start_utc.astimezone(tz).strftime("%m-%d %H:%M")
                ed = w.end_utc.astimezone(tz).strftime("%H:%M")
                lines.append(f"• {escape_html(w.event_name)}（{st} ~ {ed}）")

        return "\n".join(lines)

    async def _cmd_macro(self, args: list[str]) -> CommandResponse:
        if self._macro_repo is None:
            return CommandResponse(authorized=True, text_html="ℹ️ 宏观仓储尚未初始化。")

        sub = args[0].strip().lower() if args else ""
        if sub in ("chart", "trend", "plot", "graph", "图", "折线图"):
            return await self._cmd_macro_chart(args[1:])

        # `/macro cache` or `/macro fast` returns latest persisted snapshot immediately without fetching
        if sub in ("cache", "fast", "cached") or self._macro_refresh_handler is None:
            return CommandResponse(authorized=True, text_html=await self.render_macro_card_html())

        # Default `/macro` (and `/macro now`) always fetches all channels & runs latest AI synthesis
        now = self._clock.now_utc()
        if self._inflight_macro_now is not None and (now - self._inflight_macro_now) < timedelta(seconds=15):
            return CommandResponse(
                authorized=True,
                text_html="⏳ 正在更新最新宏观研判，请稍候几秒…",
            )
        self._inflight_macro_now = now
        return CommandResponse(
            authorized=True,
            text_html="⏳ 正在汇总全部频道最新消息并更新研判…",
            deferred_html_coro=self._macro_refresh_handler,
        )

    async def _load_macro_score_points(
        self,
        delta: Optional[timedelta],
        window_label: str,
    ) -> tuple[list[MacroScorePoint], str]:
        assert self._macro_repo is not None
        now = self._clock.now_utc()
        since_utc = (now - delta) if delta is not None else None
        boards = await self._macro_repo.list_state_board_history(
            board_scope="us_equity",
            since_utc=since_utc,
            limit=800,
        )
        points = extract_score_points(boards)
        effective_label = window_label

        # If the selected short window has <2 scored points (e.g. quiet weekend), fall back to recent history
        if len(points) < 2 and since_utc is not None:
            all_boards = await self._macro_repo.list_state_board_history(
                board_scope="us_equity",
                since_utc=None,
                limit=300,
            )
            fallback_pts = extract_score_points(all_boards)
            if len(fallback_pts) > len(points):
                points = fallback_pts
                effective_label = f"{window_label}无变化·展示近期历史"
        return points, effective_label

    @staticmethod
    def _build_macro_chart_buttons(hours_code: int) -> list[list[InlineButtonSpec]]:
        win_specs = [(24, "24h"), (72, "3d"), (168, "7d"), (720, "30d")]
        win_row = [
            InlineButtonSpec(
                text=f"✓ {lbl}" if h == hours_code else lbl,
                callback_data=encode_callback("mch", h, "LINE"),
            )
            for h, lbl in win_specs
        ]
        return [
            [
                InlineButtonSpec("🌐 交互式网页版", encode_callback("mch", hours_code, "HTML")),
                InlineButtonSpec("📝 文字时间线", encode_callback("mch", hours_code, "TXT")),
                InlineButtonSpec("📊 红绿柱图", encode_callback("mch", hours_code, "BAR")),
            ],
            win_row,
        ]

    async def _cmd_macro_chart(self, args: list[str]) -> CommandResponse:
        if self._macro_repo is None:
            return CommandResponse(authorized=True, text_html="ℹ️ 宏观仓储尚未初始化。")

        mode = "line"
        raw_window = ""
        for tok in args:
            low = tok.strip().lower()
            if low in ("line", "trend", "折线", "折线图"):
                mode = "line"
            elif low in ("bar", "柱图", "柱状图"):
                mode = "bar"
            elif low in ("html", "web", "interactive", "网页"):
                mode = "html"
            elif low in ("txt", "text", "timeline", "文字"):
                mode = "txt"
            elif not raw_window:
                raw_window = tok

        delta, window_label = parse_macro_chart_window(raw_window)
        hours_code = window_hours_from_delta(delta)
        points, effective_label = await self._load_macro_score_points(delta, window_label)
        if not points:
            return CommandResponse(
                authorized=True,
                text_html="ℹ️ 暂未累积到带量化评分的历史快照，请先发送 <code>/macro</code> 生成快照后再查看走势。",
            )

        now = self._clock.now_utc()
        buttons = self._build_macro_chart_buttons(hours_code)

        if mode == "txt":
            timeline_html = build_macro_timeline_card_html(
                points,
                tz_name=self._tz_name,
                window_label=effective_label,
            )
            return CommandResponse(
                authorized=True,
                text_html=timeline_html,
                buttons=buttons,
            )

        if mode == "bar":
            fname = f"macro_bar_{now.strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}.png"
            out_path = self._chart_output_dir / fname
            render_macro_regime_bar_chart(
                points,
                output_path=out_path,
                tz_name=self._tz_name,
                window_label=effective_label,
            )
            caption = build_macro_chart_caption(
                points,
                tz_name=self._tz_name,
                window_label=effective_label,
            )
            return CommandResponse(
                authorized=True,
                text_html=caption,
                photo_path=str(out_path),
                buttons=buttons,
            )

        if mode == "html":
            fname = f"macro_score_{hours_code}h_{now.strftime('%Y%m%d_%H%M%S')}.html"
            out_path = self._chart_output_dir / fname
            render_macro_interactive_html(
                points,
                output_path=out_path,
                tz_name=self._tz_name,
                window_label=effective_label,
            )
            caption = (
                f"🌐 <b>美股宏观评分交互看板（{escape_html(effective_label)} · {len(points)} 快照）</b>\n"
                "点开用浏览器查看：支持折线/红绿柱图切换、压缩停机空白、悬停/手指滑动查看任意时刻分项与主导叙事。"
            )
            return CommandResponse(
                authorized=True,
                text_html=caption,
                document_path=str(out_path),
                document_filename=fname,
            )

        # Default: Sleek dark-slate aesthetic line chart PNG + interactive web & timeframe buttons below
        fname = f"macro_score_{now.strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}.png"
        out_path = self._chart_output_dir / fname
        render_macro_score_trend_chart(
            points,
            output_path=out_path,
            tz_name=self._tz_name,
            window_label=effective_label,
        )
        caption = build_macro_chart_caption(
            points,
            tz_name=self._tz_name,
            window_label=effective_label,
        )
        return CommandResponse(
            authorized=True,
            text_html=caption,
            photo_path=str(out_path),
            buttons=buttons,
        )

    async def handle_macro_chart_callback(
        self,
        hours_code: int,
        action: str,
    ) -> CallbackActionResult:
        """Handle inline buttons from `/macro_chart`: LINE (in-place photo), HTML (web file), TXT, BAR."""
        if self._macro_repo is None:
            return CallbackActionResult(authorized=True, handled=False, toast_text="宏观仓储尚未初始化")

        delta, window_label = window_spec_from_hours(hours_code)
        points, effective_label = await self._load_macro_score_points(delta, window_label)
        if not points:
            return CallbackActionResult(
                authorized=True,
                handled=False,
                toast_text="暂无带评分的历史快照",
            )

        now = self._clock.now_utc()
        buttons = self._build_macro_chart_buttons(hours_code)

        if action == "LINE":
            fname = f"macro_score_{now.strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}.png"
            out_path = self._chart_output_dir / fname
            render_macro_score_trend_chart(
                points,
                output_path=out_path,
                tz_name=self._tz_name,
                window_label=effective_label,
            )
            caption = build_macro_chart_caption(
                points,
                tz_name=self._tz_name,
                window_label=effective_label,
            )
            return CallbackActionResult(
                authorized=True,
                handled=True,
                toast_text=f"📈 已切换至 {effective_label}",
                photo_path=str(out_path),
                edit_media_photo=True,
                locked_buttons=buttons,
                followup_html=caption,
            )

        if action == "TXT":
            timeline_html = build_macro_timeline_card_html(
                points,
                tz_name=self._tz_name,
                window_label=effective_label,
            )
            return CallbackActionResult(
                authorized=True,
                handled=True,
                toast_text=f"📝 已生成 {effective_label} 拐点文字版",
                followup_html=timeline_html,
            )

        if action == "BAR":
            fname = f"macro_bar_{now.strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}.png"
            out_path = self._chart_output_dir / fname
            render_macro_regime_bar_chart(
                points,
                output_path=out_path,
                tz_name=self._tz_name,
                window_label=effective_label,
            )
            caption = build_macro_chart_caption(
                points,
                tz_name=self._tz_name,
                window_label=effective_label,
            )
            return CallbackActionResult(
                authorized=True,
                handled=True,
                toast_text="📊 极简红绿柱图已生成",
                photo_path=str(out_path),
                edit_media_photo=True,
                locked_buttons=buttons,
                followup_html=caption,
            )

        if action == "HTML":
            fname = f"macro_score_{hours_code}h_{now.strftime('%Y%m%d_%H%M%S')}.html"
            out_path = self._chart_output_dir / fname
            render_macro_interactive_html(
                points,
                output_path=out_path,
                tz_name=self._tz_name,
                window_label=effective_label,
            )
            caption = (
                f"🌐 <b>美股宏观评分交互看板（{escape_html(effective_label)} · {len(points)} 快照）</b>\n"
                "点开即可在手机/电脑浏览器查看：可切换折线/红绿柱图、悬停看盘面/联储/快讯明细与主导叙事。"
            )
            return CallbackActionResult(
                authorized=True,
                handled=True,
                toast_text="🌐 交互式网页版已生成",
                document_path=str(out_path),
                document_filename=fname,
                followup_html=caption,
            )

        return CallbackActionResult(authorized=True, handled=False, toast_text="未知图表操作")

    async def _cmd_analyze(self, args: list[str]) -> CommandResponse:
        if not args:
            return CommandResponse(
                authorized=True,
                text_html=(
                    "<b>用法</b>：<code>/analyze &lt;代码&gt; [--force]</code>\n"
                    "• 常规扫描：<code>/analyze NVDA</code>（未进战区时直接告知观望原因）\n"
                    "• 强制出图：<code>/analyze NVDA --force</code>（无论是否观望都输出 4 张高清图）"
                ),
            )
        raw_input = args[0].strip().upper()
        sym = SYMBOL_ALIASES.get(raw_input, raw_input)
        alias_note = f"（已自动识别 {escape_html(raw_input)} → <b>{sym}</b>）" if sym != raw_input else ""
        force = "--force" in [a.lower() for a in args[1:]]
        if not ANALYZE_SYM_RE.match(sym):
            return CommandResponse(
                authorized=True,
                text_html=f"⚠️ 无法识别美股代码：<code>{escape_html(raw_input)}</code>，请输入如 <code>NVDA</code>、<code>AMZN</code>、<code>QQQ</code>。",
            )

        now = self._clock.now_utc()
        prev = self._inflight_analyze.get(sym)
        if prev is not None and (now - prev) < timedelta(seconds=15):
            return CommandResponse(
                authorized=True,
                text_html=f"⏳ <b>{sym}</b> 正在扫描中，请稍等几秒查看下方结果。",
            )
        self._inflight_analyze[sym] = now

        req_id = f"man-{uuid4().hex[:10]}"
        self._event_bus.publish(
            ManualAnalyzeRequestEvent(
                occurred_at_utc=now,
                request_id=req_id,
                symbol=sym,
                force_stage2=force,
                requested_by_chat_id=self._auth.admin_chat_id,
            )
        )
        return CommandResponse(
            authorized=True,
            text_html=(
                f"⏳ 正在扫描并看图研判 <b>{sym}</b>{alias_note}，请稍候几秒…"
            ),
        )

    async def _cmd_scan(self, args: list[str]) -> CommandResponse:
        if self._scan_handler is None:
            return CommandResponse(
                authorized=True,
                text_html="⚠️ 自选池雷达扫描服务尚未初始化。",
            )
        return CommandResponse(
            authorized=True,
            text_html="📡 正在扫描全自选池 1D→1H 结构并筛选最接近扳机的标的…",
            deferred_html_coro=self._scan_handler,
        )

    async def _cmd_ask(self, args: list[str]) -> CommandResponse:
        q = " ".join(args).strip()
        if not q:
            return CommandResponse(
                authorized=True,
                text_html=(
                    "<b>用法</b>：直接发送文字提问或 <code>/ask 什么是收盘价缺口？</code>\n"
                    "也可以直接发送任意 K 线截图（可附问题或复盘价位）。"
                ),
            )
        if self._qa_handler is None:
            return CommandResponse(
                authorized=True,
                text_html="⚠️ PA 笔记问答引擎当前未启用，请检查 GEMINI_API_KEY 配置。",
            )
        return CommandResponse(
            authorized=True,
            text_html="",
            deferred_html_coro=lambda: self._qa_handler(q),  # type: ignore[misc,return-value]
        )

    async def _cmd_positions(self, args: list[str]) -> CommandResponse:
        positions = await self._positions_provider() if self._positions_provider else []
        if not positions:
            return CommandResponse(
                authorized=True,
                text_html="📋 当前无活跃监控持仓。点击开仓建议卡片上的「✅ 我已入场」即可开启 0-Token 结构监控。",
            )
        lines = [f"📋 <b>活跃持仓结构监控 ({len(positions)})</b>", "━━━━━━━━━━━━━━━━━━"]
        buttons: list[list[InlineButtonSpec]] = []
        for p in positions:
            pid = int(p["position_id"])
            sym = escape_html(p["symbol"])
            d_zh = "多" if p["direction"] == "LONG" else "空"
            swing_lbl = "MHL" if p["direction"] == "LONG" else "MLH"
            entry_p = p.get("actual_entry_price") or p.get("entry_ref_price")
            lines.append(
                f"• <b>#{pid} {sym} ({d_zh} · {escape_html(p['monitor_timeframe'])})</b>\n"
                f"  入场参考/实际：{float(entry_p):.2f} | 初始失效：{float(p['initial_invalidation_level']):.2f} | "
                f"动态 {swing_lbl}：{float(p['current_major_swing_level']):.2f}"
            )
            buttons.append(
                [InlineButtonSpec(f"🏁 平仓 #{pid} {p['symbol']}", encode_callback("pos", pid, "CLS"))]
            )
        return CommandResponse(authorized=True, text_html="\n".join(lines), buttons=buttons)

    async def _cmd_review(self, args: list[str]) -> CommandResponse:
        period = (args[0].lower() if args else "7d")
        if period not in ("7d", "30d", "all"):
            return CommandResponse(
                authorized=True, text_html="用法：<code>/review [7d|30d|all]</code>"
            )
        if self._review_provider is not None:
            summary = await self._review_provider(period.upper())
            return CommandResponse(authorized=True, text_html=summary)
        return CommandResponse(
            authorized=True,
            text_html=f"📊 双轨复盘模块（<code>{period.upper()}</code>）将于 Phase 4 F09 接入完整 MFE/MAE 统计。",
        )

    async def _cmd_mute(self, args: list[str]) -> CommandResponse:
        if not args:
            if self._mute.is_muted():
                until = self._mute.muted_until_utc.astimezone(ZoneInfo(self._tz_name)).strftime("%m-%d %H:%M")  # type: ignore[union-attr]
                return CommandResponse(
                    authorized=True,
                    text_html=f"🔕 当前静音生效至 <b>{until}</b>（持仓红警 P2 与系统故障 P4 仍强制穿透响铃）。",
                )
            return CommandResponse(
                authorized=True,
                text_html="🔔 当前未静音。用法：<code>/mute &lt;1h|4h|12h|off&gt;</code>",
            )
        opt = args[0].strip().lower()
        if opt == "off":
            self._mute.clear_mute()
            return CommandResponse(authorized=True, text_html="🔔 已取消静音，所有通道恢复正常推送。")
        hour_map = {"1h": 1, "4h": 4, "12h": 12}
        if opt not in hour_map:
            return CommandResponse(
                authorized=True,
                text_html="⚠️ 仅支持 <code>/mute 1h</code>、<code>4h</code>、<code>12h</code> 或 <code>off</code>。",
            )
        until_utc = self._mute.set_mute_hours(hour_map[opt])
        until_local = until_utc.astimezone(ZoneInfo(self._tz_name)).strftime("%m-%d %H:%M")
        return CommandResponse(
            authorized=True,
            text_html=(
                f"🔕 静音已生效至 <b>{until_local}</b>（{self._tz_name}）。\n"
                "⚠️ 明确声明：<b>持仓硬失效红警 (P2-RED)</b> 与 <b>致命系统故障 (P4-CRIT)</b> 仍将强制穿透响铃！"
            ),
        )

    async def _cmd_health(self, args: list[str]) -> CommandResponse:
        info = await self._health_provider() if self._health_provider else {}
        muted_str = "是" if self._mute.is_muted() else "否"
        lines = [
            "🩺 <b>系统运行健康状态 (F10/F07)</b>",
            "━━━━━━━━━━━━━━━━━━",
            f"• 数据库 PostgreSQL 16：{escape_html(info.get('db_status', 'HEALTHY'))}",
            f"• 宏观 AI 引擎：{escape_html(info.get('macro_ai_status', '0-Token 本地规则'))}",
            f"• PA 看图与笔记引擎：{escape_html(info.get('pa_ai_status', '离线占位模式'))}",
            f"• 发件箱 PENDING / TIMEOUT：{info.get('outbox_pending', 0)} / {info.get('outbox_timeout', 0)}",
            f"• 最新行情心跳 (SPY)：{escape_html(info.get('spy_last_bar', 'N/A'))}",
            f"• 今日外部 LLM 费用：${float(info.get('daily_spend_usd', 0.0)):.3f} / ${float(info.get('daily_budget_usd', 5.0)):.2f}",
            f"• 当前静音状态：{muted_str}",
        ]
        return CommandResponse(authorized=True, text_html="\n".join(lines))

    async def _cmd_watchlist(self, args: list[str]) -> CommandResponse:
        if not args:
            syms = ", ".join(self._watchlist) if self._watchlist else "（空）"
            return CommandResponse(
                authorized=True,
                text_html=(
                    f"👁️ <b>当前美股自选池 ({len(self._watchlist)})</b>\n"
                    f"<code>{escape_html(syms)}</code>\n"
                    "支持：<code>/watchlist add &lt;SYM&gt;</code> 或 <code>/watchlist remove &lt;SYM&gt;</code>"
                ),
            )
        action = args[0].lower()
        if action not in ("add", "remove") or len(args) < 2:
            if len(args) == 1 and ANALYZE_SYM_RE.match(args[0].strip().upper()):
                s_hint = escape_html(args[0].strip().upper())
                return CommandResponse(
                    authorized=True,
                    text_html=(
                        f"如需将 <b>{s_hint}</b> 加入自选池，请发送：<code>/watchlist add {s_hint}</code>\n"
                        f"或直接发送 <code>/analyze {s_hint}</code> 自动拉取行情并看图。"
                    ),
                )
            return CommandResponse(
                authorized=True,
                text_html="用法：<code>/watchlist [add|remove &lt;SYM&gt;]</code>",
            )
        sym = args[1].strip().upper()
        if not ANALYZE_SYM_RE.match(sym):
            return CommandResponse(
                authorized=True, text_html=f"⚠️ 非法美股代码：<code>{escape_html(sym)}</code>"
            )
        if action == "add":
            if sym not in self._watchlist:
                self._watchlist.append(sym)
            msg = (
                await self._on_watchlist_change("add", sym)
                if self._on_watchlist_change
                else f"✅ 已添加 <b>{sym}</b> 至自选池并触发同步。"
            )
            return CommandResponse(authorized=True, text_html=msg)
        else:
            if sym in self._watchlist:
                self._watchlist.remove(sym)
            msg = (
                await self._on_watchlist_change("remove", sym)
                if self._on_watchlist_change
                else f"🗑️ 已从自选池移除 <b>{sym}</b>。"
            )
            return CommandResponse(authorized=True, text_html=msg)

    async def _cmd_log(self, args: list[str]) -> CommandResponse:
        """UI-CMD-08: `/log <rec_id> <entered|skipped|closed> [price]` manual backfill."""
        if len(args) < 2 or not args[0].isdigit():
            return CommandResponse(
                authorized=True,
                text_html="用法：<code>/log &lt;rec_id&gt; &lt;entered|skipped|closed&gt; [price]</code>",
            )
        rec_id = int(args[0])
        act = args[1].strip().lower()
        act_map = {"entered": "ENTERED", "skipped": "SKIPPED", "closed": "CLOSED"}
        if act not in act_map:
            return CommandResponse(
                authorized=True,
                text_html="⚠️ 动作仅支持 <code>entered</code>、<code>skipped</code> 或 <code>closed</code>。",
            )
        custom_price: Optional[float] = None
        if len(args) >= 3:
            try:
                custom_price = float(args[2])
                if custom_price <= 0:
                    raise ValueError("non-positive")
            except ValueError:
                return CommandResponse(
                    authorized=True,
                    text_html="⚠️ 可选成交价必须为正数（例：<code>/log 42 entered 132.45</code>）。",
                )

        mapped = act_map[act]
        if self._interaction_store is not None and mapped in ("ENTERED", "SKIPPED"):
            ok = await self._interaction_store.set_recommendation_feedback(rec_id, mapped)
            if not ok:
                return CommandResponse(
                    authorized=True, text_html=f"⚠️ 未找到建议单 #{rec_id}。"
                )

        ev = UserActionFeedbackEvent(
            occurred_at_utc=self._clock.now_utc(),
            callback_query_id=f"cmd-log-{rec_id}-{uuid4().hex[:8]}",
            rec_id=rec_id,
            action=mapped,  # type: ignore[arg-type]
            custom_price=custom_price,
            note="manual /log backfill",
        )
        self._event_bus.publish(ev)
        price_str = f"（成交价 {custom_price:.2f}）" if custom_price is not None else ""
        return CommandResponse(
            authorized=True,
            text_html=f"✅ 已通过 <code>/log</code> 补录建议单 <b>#{rec_id}</b> 状态为 <b>{mapped}</b>{price_str}。",
        )

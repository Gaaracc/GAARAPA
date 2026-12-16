"""F10-P01: Fail-Fast unified configuration loader & validator (.env + config/*.yaml).

Raises `ConfigValidationError` (ERR-F10-001) immediately on startup if any
required key, regex, timezone, or risk-guard bound is invalid.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal, Optional
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ConfigValidationError(RuntimeError):
    """Raised on startup configuration validation failure (ERR-F10-001)."""

    error_code = "ERR-F10-001"


SYMBOL_RE = re.compile(r"^[A-Z.\-^]{1,10}$")
BOT_TOKEN_RE = re.compile(r"^\d+:[A-Za-z0-9_-]{35,}$")


class EnvSettings(BaseSettings):
    """Environment settings loaded from `.env` and OS environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Literal["local", "docker", "test"] = "local"
    app_timezone: str = "Asia/Shanghai"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    data_dir: Path = Path("data")

    database_url: str = "postgresql+asyncpg://pa_app:change_me@127.0.0.1:5432/trading_pa"
    database_ro_url: Optional[str] = None
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=10, ge=0, le=100)

    inference_mode: Literal["antigravity_native", "external_api", "offline"] = "antigravity_native"
    llm_daily_budget_usd: float = Field(default=5.0, ge=0.0)
    gemini_api_key: Optional[str] = None
    google_api_key: Optional[str] = None
    anthropic_api_key: Optional[str] = None
    openai_api_key: Optional[str] = None
    macro_llm_enabled: bool = True
    macro_extract_model: str = "gemini-3.5-flash-lite"
    macro_synthesis_model: str = "gemini-3.5-flash-lite"
    macro_synthesis_fallback_model: str = "gemini-4-hydrogen"
    macro_synthesis_debounce_sec: int = Field(default=20, ge=0, le=600)
    pa_vision_enabled: bool = True
    pa_vision_model: str = "gemini-3.5-flash-lite"
    pa_vision_fallback_model: str = "gemini-4-hydrogen"
    # V3.1 M3/M5 Governance Switches (7x24 auto-scan stays 100% deterministic by default)
    pa_v3_annotation_mode: Literal["off", "manual_only"] = "manual_only"
    pa_pass2_vision_mode: Literal["data_only", "verified_chart"] = "data_only"
    pa_auto_scan_verified_types: list[str] = Field(default_factory=list)

    @property
    def effective_gemini_api_key(self) -> Optional[str]:
        return self.gemini_api_key or self.google_api_key

    alpaca_api_key: Optional[str] = None
    alpaca_secret_key: Optional[str] = None
    finnhub_api_key: Optional[str] = None
    polygon_api_key: Optional[str] = None

    tg_bot_token: Optional[str] = None
    tg_admin_chat_id: Optional[int] = None
    tg_api_id: Optional[int] = None
    tg_api_hash: Optional[str] = None
    tg_session_name: Path = Path("data/tg_readonly_session")
    http_proxy: Optional[str] = None

    @field_validator("app_timezone")
    @classmethod
    def _validate_tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except Exception as exc:
            raise ValueError(f"Invalid IANA timezone: {v}") from exc
        return v

    @field_validator("tg_bot_token")
    @classmethod
    def _validate_bot_token(cls, v: Optional[str]) -> Optional[str]:
        if v is None or v == "":
            return None
        if not BOT_TOKEN_RE.match(v):
            raise ValueError("TG_BOT_TOKEN does not match official Telegram Bot token format")
        return v

    @field_validator("tg_admin_chat_id", "tg_api_id", mode="before")
    @classmethod
    def _empty_str_to_none(cls, v: object) -> object:
        if isinstance(v, str) and v.strip() == "":
            return None
        return v

    @field_validator("tg_admin_chat_id")
    @classmethod
    def _validate_admin_chat_id(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and v == 0:
            raise ValueError("TG_ADMIN_CHAT_ID must be a non-zero integer")
        return v


class WatchlistItem(BaseModel):
    symbol: str
    name: str = ""
    is_etf: bool = False
    sector: Literal[
        "TECH",
        "SEMIS",
        "FINANCE",
        "ENERGY",
        "HEALTHCARE",
        "CONSUMER",
        "INDUSTRIAL",
        "MACRO_RATES",
        "OTHER",
    ] = "OTHER"
    enabled: bool = True

    @field_validator("symbol")
    @classmethod
    def _validate_symbol(cls, v: str) -> str:
        s = v.strip().upper()
        if not SYMBOL_RE.match(s):
            raise ValueError(f"Invalid US equity symbol format: {v}")
        return s


class WatchlistConfig(BaseModel):
    provider_priority: list[Literal["alpaca", "polygon", "twelvedata", "yfinance"]] = Field(
        default_factory=lambda: ["alpaca", "polygon", "yfinance"],
        min_length=1,
    )
    earnings_provider_priority: list[Literal["finnhub", "nasdaq", "yfinance"]] = Field(
        default_factory=lambda: ["finnhub", "nasdaq", "yfinance"],
        min_length=1,
    )
    benchmarks: list[str] = Field(default_factory=lambda: ["SPY", "QQQ", "^VIX"])
    concurrency_limit: int = Field(default=4, ge=1, le=10)
    request_jitter_ms: tuple[int, int] = (150, 450)
    cross_check_max_diff_pct: float = Field(default=0.003, gt=0.0, le=0.05)
    cross_check_max_hl_diff_pct: float = Field(default=0.006, gt=0.0, le=0.10)
    watchlist: list[WatchlistItem] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_benchmarks_and_uniqueness(self) -> "WatchlistConfig":
        for req in ("SPY", "QQQ", "^VIX"):
            if req not in self.benchmarks:
                raise ValueError(f"Mandatory benchmark missing from benchmarks: {req}")
        lo, hi = self.request_jitter_ms
        if lo < 0 or hi < lo:
            raise ValueError("request_jitter_ms must satisfy 0 <= min <= max")
        seen: set[str] = set()
        for item in self.watchlist:
            if item.symbol in seen:
                raise ValueError(f"Duplicate watchlist symbol: {item.symbol}")
            seen.add(item.symbol)
        return self


class TelegramGlobalSettings(BaseModel):
    lookback_minutes_on_startup: int = Field(default=60, ge=1, le=240)
    max_backfill_per_channel: int = Field(default=30, ge=1, le=100)
    dedup_window_hours: int = Field(default=4, ge=1, le=24)
    simhash_hamming_threshold: int = Field(default=6, ge=1, le=12)
    min_text_length: int = Field(default=18, ge=5, le=100)
    max_messages_per_minute_llm: int = Field(default=20, ge=1, le=60)
    ad_block_patterns: list[str] = Field(default_factory=list)
    hard_macro_keywords: list[str] = Field(min_length=1)

    @field_validator("ad_block_patterns")
    @classmethod
    def _compile_regexes(cls, patterns: list[str]) -> list[str]:
        for pat in patterns:
            try:
                re.compile(pat)
            except re.error as exc:
                raise ValueError(f"Invalid regex in ad_block_patterns '{pat}': {exc}") from exc
        return patterns


class TelegramChannelItem(BaseModel):
    id: str
    alias: str = Field(min_length=1, max_length=40)
    access_mode: Literal["public_web", "rsshub", "private_telethon"] = "public_web"
    poll_interval_sec: int = Field(default=45, ge=15, le=300)
    tier: Literal["tier1_wire", "tier2_research", "tier3_alpha"] = "tier1_wire"
    weight: float = Field(default=1.0, ge=0.5, le=2.0)
    asset_hints: list[Literal["us_equity", "fx_gold", "crypto"]] = Field(
        default_factory=lambda: ["us_equity"]
    )
    language: Literal["zh", "en", "mixed"] = "zh"
    enabled: bool = True

    @field_validator("id")
    @classmethod
    def _validate_channel_id(cls, v: str) -> str:
        s = v.strip()
        if not (s.startswith("@") or re.match(r"^-100\d+$", s)):
            raise ValueError(f"Telegram channel id must start with '@' or '-100': {v}")
        return s


class TelegramChannelsConfig(BaseModel):
    global_settings: TelegramGlobalSettings
    channels: list[TelegramChannelItem] = Field(default_factory=list)


class RiskGuardsConfig(BaseModel):
    """Hard bounds strictly matching DD-F10 §3.2."""

    min_with_trend_net_rr: float = Field(default=1.0, ge=0.8, le=3.0)
    min_swing_net_rr: float = Field(default=2.0, ge=1.5)
    allow_scalp: bool = False
    min_sl_atr: float = Field(default=0.3, ge=0.1, le=6.0)
    max_sl_atr: float = Field(default=3.8, ge=0.1, le=6.0)
    spike_max_sl_atr: float = Field(default=5.5, ge=0.1, le=10.0)
    max_entry_offset_atr: float = Field(default=2.2, ge=0.5, le=4.0)
    earnings_block_days_before: int = Field(default=3, ge=0)
    earnings_block_days_after: int = Field(default=1, ge=0)
    macro_window_minutes_before: int = Field(default=30, ge=5)
    macro_window_minutes_after: int = Field(default=15, ge=5)
    max_pa_attempts: int = Field(default=2, ge=1, le=2)
    signal_dedup_overlap_threshold: float = Field(default=0.70, ge=0.50, le=0.95)
    scan_cooldown_minutes_1h: int = Field(default=60, ge=1, le=1440)
    outbox_lease_seconds: int = Field(default=45, ge=10, le=300)
    outbox_max_retries_at_least_once: int = Field(default=3, ge=1, le=10)

    @model_validator(mode="after")
    def _validate_bounds(self) -> "RiskGuardsConfig":
        if not (0.1 <= self.min_sl_atr < self.max_sl_atr <= 6.0):
            raise ValueError(
                f"Must satisfy 0.1 <= min_sl_atr ({self.min_sl_atr}) < max_sl_atr ({self.max_sl_atr}) <= 6.0"
            )
        if self.spike_max_sl_atr < self.max_sl_atr:
            raise ValueError(
                f"spike_max_sl_atr ({self.spike_max_sl_atr}) must be >= max_sl_atr ({self.max_sl_atr})"
            )
        return self


class AppConfig(BaseModel):
    env: EnvSettings
    watchlist: WatchlistConfig
    telegram: TelegramChannelsConfig
    risk_guards: RiskGuardsConfig


def _load_yaml(path: Path) -> dict:
    if not path.exists():
        raise ConfigValidationError(f"[{ConfigValidationError.error_code}] Missing config file: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ConfigValidationError(
            f"[{ConfigValidationError.error_code}] Failed to parse YAML {path}: {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise ConfigValidationError(
            f"[{ConfigValidationError.error_code}] YAML root must be a mapping: {path}"
        )
    return data


def load_app_config(
    config_dir: Path | str = Path("config"),
    env_settings: EnvSettings | None = None,
    ensure_data_dirs: bool = True,
) -> AppConfig:
    """Load and strictly validate all configs (Fail-Fast ERR-F10-001)."""
    cfg_dir = Path(config_dir)
    try:
        env = env_settings if env_settings is not None else EnvSettings()
        watchlist = WatchlistConfig.model_validate(_load_yaml(cfg_dir / "watchlist.yaml"))
        telegram = TelegramChannelsConfig.model_validate(
            _load_yaml(cfg_dir / "telegram_channels.yaml")
        )
        risk_guards = RiskGuardsConfig.model_validate(_load_yaml(cfg_dir / "risk_guards.yaml"))
    except ConfigValidationError:
        raise
    except Exception as exc:
        raise ConfigValidationError(
            f"[{ConfigValidationError.error_code}] Startup config validation failed: {exc}"
        ) from exc

    # Cross-check: if any private_telethon channel is enabled, require TG_API_ID/HASH
    has_private_tg = any(
        c.enabled and c.access_mode == "private_telethon" for c in telegram.channels
    )
    if has_private_tg and (not env.tg_api_id or not env.tg_api_hash):
        raise ConfigValidationError(
            f"[{ConfigValidationError.error_code}] Enabled private_telethon channel requires TG_API_ID and TG_API_HASH"
        )

    if ensure_data_dirs:
        for sub in ("candles", "charts", "pending_jobs", "logs", "backups"):
            target = env.data_dir / sub
            try:
                target.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ConfigValidationError(
                    f"[{ConfigValidationError.error_code}] Cannot create data directory {target}: {exc}"
                ) from exc

    return AppConfig(
        env=env,
        watchlist=watchlist,
        telegram=telegram,
        risk_guards=risk_guards,
    )

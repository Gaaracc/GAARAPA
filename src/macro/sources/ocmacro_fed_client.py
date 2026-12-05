"""Official Open Public Data Adapter for MacroMargin Fed Hawk-Dove Index.

Endpoint: https://ocmacro.com/data/fed-hawk-dove.json (schema: macromargin.fed-hawk-dove/v1)
License / Attribution notice from source:
    免费开放，可跨域读取，随网站更新。引用请注明出处：宏观边际。

Provides:
- 30-minute polite refresh with E-drive JSON cache fallback (zero crashes offline)
- Structured `FedHawkDoveSnapshot` extraction (index, stance, flow, dispersion,
  change since last meeting, next FOMC countdown, official & SEP risk balance)
- 0-Token T0 prompt anchor for `GeminiMacroBoardSynthesizer`
- Compact 1-line Telegram `/macro` header anchor with attribution (`来源：宏观边际`)
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Optional

import httpx

logger = logging.getLogger(__name__)
UTC = timezone.utc

OCMACRO_FED_JSON_URL = "https://ocmacro.com/data/fed-hawk-dove.json"
DEFAULT_REFRESH_INTERVAL_SEC = 1800.0  # 30 minutes (polite, updates on FOMC speeches/meetings)

_DECISION_ZH: dict[str, str] = {
    "hold": "按兵不动",
    "hike": "加息",
    "cut": "降息",
}


FedLagRegime = Literal[
    "HAWKISH_HEADWIND",
    "LAGGED_HAWKISH_OVERHANG",
    "DOVISH_TAILWIND",
    "LAGGED_DOVISH_FADING",
    "NEUTRAL",
]

_LAG_REGIME_META: dict[FedLagRegime, tuple[str, str]] = {
    "HAWKISH_HEADWIND": (
        "强转鹰滞后逆风",
        "鹰鸽领先风险资产约3个月，中期流动性逆风压顶：做多只博低位/早落袋，忌高位追突破。",
    ),
    "LAGGED_HAWKISH_OVERHANG": (
        "转鸽初期余威滞后",
        "联储口风虽有边际缓和，但3个月前的高鹰派峰值仍在滞后传导，警惕最后一跌与反复震荡。",
    ),
    "DOVISH_TAILWIND": (
        "转鸽滞后顺风",
        "鹰鸽领先风险资产约3个月，中期流动性转向宽松顺风，低位多头回调承接胜率提升。",
    ),
    "LAGGED_DOVISH_FADING": (
        "转鹰初期宽松退潮",
        "联储边际转鹰但前期宽松余温尚存，后续1~3个月逆风将逐步显性化，高位注意防派发。",
    ),
    "NEUTRAL": (
        "中性平稳",
        "近3个月联储鹰鸽斜率平稳，暂无显著滞后流动性单边冲击。",
    ),
}


def _classify_lag_regime(
    *,
    index: float,
    change_3m: Optional[float],
    trailing_3m_avg: Optional[float],
    trailing_3m_peak: Optional[float],
    trailing_3m_trough: Optional[float],
) -> FedLagRegime:
    c3 = change_3m if change_3m is not None else 0.0
    avg3 = trailing_3m_avg if trailing_3m_avg is not None else index
    pk3 = trailing_3m_peak if trailing_3m_peak is not None else index
    tr3 = trailing_3m_trough if trailing_3m_trough is not None else index

    if index >= 1.8 and (c3 >= 0.5 or avg3 >= 2.0):
        return "HAWKISH_HEADWIND"
    if pk3 >= 2.0 and c3 <= -0.5:
        return "LAGGED_HAWKISH_OVERHANG"
    if index <= -1.0 and (c3 <= -0.5 or avg3 <= -1.2):
        return "DOVISH_TAILWIND"
    if tr3 <= -1.0 and c3 >= 0.5:
        return "LAGGED_DOVISH_FADING"
    return "NEUTRAL"


@dataclass(frozen=True)
class FedHawkDoveSnapshot:
    as_of_date: str
    index: float
    stance: str
    flow: Optional[float]
    dispersion: Optional[float]
    change_since_last_meeting: Optional[float]
    last_meeting_date: str
    last_meeting_decision: str
    last_meeting_index: Optional[float]
    next_meeting_date: str
    official_risk_balance: Optional[float]
    sep_risk_balance: Optional[float]
    index_3m_ago: Optional[float] = None
    change_3m: Optional[float] = None
    trailing_3m_avg: Optional[float] = None
    trailing_3m_peak: Optional[float] = None
    trailing_3m_trough: Optional[float] = None
    lead_window_end_ym: str = ""
    lag_regime: FedLagRegime = "NEUTRAL"
    attribution: str = "宏观边际"

    @property
    def lag_regime_label_zh(self) -> str:
        return _LAG_REGIME_META[self.lag_regime][0]

    @property
    def lag_guidance_zh(self) -> str:
        return _LAG_REGIME_META[self.lag_regime][1]

    def days_to_next_meeting(self, now_utc: datetime) -> Optional[int]:
        if not self.next_meeting_date:
            return None
        try:
            target = date.fromisoformat(self.next_meeting_date[:10])
            today = now_utc.date()
            return (target - today).days
        except ValueError:
            return None

    def to_prompt_block(self, now_utc: datetime) -> str:
        """Rich T0 quantitative Fed policy anchor injected into Gemini macro synthesis."""
        dec_zh = _DECISION_ZH.get(self.last_meeting_decision.lower(), self.last_meeting_decision or "未知")
        days_left = self.days_to_next_meeting(now_utc)
        next_str = self.next_meeting_date or "未知"
        if days_left is not None:
            if days_left > 0:
                quiet = "（静默期）" if days_left <= 11 else ""
                next_str = f"{self.next_meeting_date}（还有 {days_left} 天{quiet}）"
            elif days_left == 0:
                next_str = f"{self.next_meeting_date}（议息日当天）"

        parts = [
            f"【T0 美联储定量鹰鸽锚点（来源：宏观边际 MacroMargin，截至 {self.as_of_date}）】",
            (
                f"- 综合鹰鸽指数：{self.index:+.2f}（{self.stance}；区间 -10~+10，正值偏鹰/负值偏鸽，按票权与职务加权）"
                + (
                    f" | 较上次会议（{self.last_meeting_date} {dec_zh}，指数 {self.last_meeting_index:+.2f}）变化 {self.change_since_last_meeting:+.2f}"
                    if self.change_since_last_meeting is not None and self.last_meeting_index is not None
                    else ""
                )
            ),
        ]
        sub_metrics: list[str] = []
        if self.flow is not None:
            sub_metrics.append(f"流量法(近期新讲话信号) {self.flow:+.2f}")
        if self.dispersion is not None:
            div_note = "分歧偏大" if self.dispersion >= 1.5 else "立场较集中"
            sub_metrics.append(f"分歧指数 {self.dispersion:.2f}({div_note})")
        if self.official_risk_balance is not None:
            rb_note = "明显偏向通胀上行风险" if self.official_risk_balance >= 1.0 else (
                "偏向失业率上行风险" if self.official_risk_balance <= -1.0 else "通胀与就业风险相对均衡"
            )
            sub_metrics.append(f"官员风险权衡 {self.official_risk_balance:+.2f}({rb_note})")
        if self.sep_risk_balance is not None:
            sub_metrics.append(f"SEP风险权衡 {self.sep_risk_balance:+.2f}")
        if sub_metrics:
            parts.append("- 边际细分：" + " | ".join(sub_metrics))

        if self.index_3m_ago is not None or self.trailing_3m_avg is not None:
            lag_bits: list[str] = []
            if self.index_3m_ago is not None and self.change_3m is not None:
                lag_bits.append(f"3个月前 {self.index_3m_ago:+.2f} → 当前 {self.index:+.2f}（Δ3M {self.change_3m:+.2f}）")
            if self.trailing_3m_avg is not None:
                lag_bits.append(f"近3月均值 {self.trailing_3m_avg:+.2f}")
            if self.trailing_3m_peak is not None:
                lag_bits.append(f"近3月峰值 {self.trailing_3m_peak:+.2f}")
            win_str = f"（滞后传导窗口至 ~{self.lead_window_end_ym}）" if self.lead_window_end_ym else ""
            parts.append(
                f"- 3个月领先滞后因子（鹰鸽领先风险资产约3个月）：{' | '.join(lag_bits)}；"
                f"状态={self.lag_regime_label_zh}{win_str} — {self.lag_guidance_zh}"
            )
        parts.append(f"- 下次 FOMC 议息：{next_str}")
        return "\n".join(parts)

    def to_compact_line_zh(self, now_utc: datetime) -> str:
        """Concise 1-line summary displayed on `/macro` Telegram header with attribution."""
        bits = [f"鹰鸽 {self.index:+.2f}({self.stance})"]
        if self.change_since_last_meeting is not None:
            bits.append(f"较上会{self.change_since_last_meeting:+.2f}")
        if self.change_3m is not None:
            short_win = self.lead_window_end_ym[2:] if len(self.lead_window_end_ym) >= 7 else self.lead_window_end_ym
            tag = ""
            if self.lag_regime == "HAWKISH_HEADWIND":
                tag = f"·滞后逆风至{short_win}" if short_win else "·滞后逆风"
            elif self.lag_regime == "LAGGED_HAWKISH_OVERHANG":
                tag = "·高鹰余威"
            elif self.lag_regime == "DOVISH_TAILWIND":
                tag = f"·滞后顺风至{short_win}" if short_win else "·滞后顺风"
            elif self.lag_regime == "LAGGED_DOVISH_FADING":
                tag = "·转鹰预警"
            bits.append(f"3月{self.change_3m:+.2f}{tag}")
        if self.flow is not None:
            bits.append(f"流量{self.flow:+.2f}")
        if self.dispersion is not None:
            bits.append(f"分歧{self.dispersion:.2f}")
        if self.official_risk_balance is not None:
            rb_lbl = "偏通胀" if self.official_risk_balance >= 0.3 else ("偏就业" if self.official_risk_balance <= -0.3 else "均衡")
            bits.append(f"风险{rb_lbl}{self.official_risk_balance:+.2f}")
        days_left = self.days_to_next_meeting(now_utc)
        if self.next_meeting_date and days_left is not None and days_left >= 0:
            mm_dd = self.next_meeting_date[5:10]
            bits.append(f"距{mm_dd}议息{days_left}天")
        return f"美联储{' ｜ '.join(bits)}（来源：{self.attribution}）"


def parse_ocmacro_fed_payload(payload: dict[str, Any]) -> Optional[FedHawkDoveSnapshot]:
    """Parse `macromargin.fed-hawk-dove/v1` JSON payload into `FedHawkDoveSnapshot` (with 3M lead-lag factor)."""
    if not isinstance(payload, dict):
        return None
    latest = payload.get("latest")
    if not isinstance(latest, dict) or latest.get("index") is None:
        return None

    last_m = latest.get("lastMeeting") if isinstance(latest.get("lastMeeting"), dict) else {}
    series = payload.get("series") if isinstance(payload.get("series"), list) else []

    latest_official_rb: Optional[float] = None
    latest_sep_rb: Optional[float] = None
    dated_indices: list[tuple[date, float]] = []

    for row in series:
        if not isinstance(row, dict):
            continue
        d_raw = row.get("date")
        idx_raw = row.get("index")
        if isinstance(d_raw, str) and len(d_raw) >= 10 and idx_raw is not None:
            try:
                dated_indices.append((date.fromisoformat(d_raw[:10]), float(idx_raw)))
            except (TypeError, ValueError):
                pass

    for row in reversed(series):
        if not isinstance(row, dict):
            continue
        if latest_official_rb is None and row.get("officialRiskBalance") is not None:
            try:
                latest_official_rb = float(row["officialRiskBalance"])
            except (TypeError, ValueError):
                pass
        if latest_sep_rb is None and row.get("sepRiskBalance") is not None:
            try:
                latest_sep_rb = float(row["sepRiskBalance"])
            except (TypeError, ValueError):
                pass
        if latest_official_rb is not None and latest_sep_rb is not None:
            break

    def _opt_float(val: Any) -> Optional[float]:
        if val is None:
            return None
        try:
            return float(val)
        except (TypeError, ValueError):
            return None

    as_of_str = str(latest.get("date") or payload.get("asOf") or "")
    cur_idx = float(latest["index"])

    # Compute 3-month (~90 days) leading/lagged liquidity transmission metrics from `series`
    index_3m_ago: Optional[float] = None
    change_3m: Optional[float] = None
    trailing_3m_avg: Optional[float] = None
    trailing_3m_peak: Optional[float] = None
    trailing_3m_trough: Optional[float] = None
    lead_window_end_ym = ""

    ref_date: Optional[date] = None
    if len(as_of_str) >= 10:
        try:
            ref_date = date.fromisoformat(as_of_str[:10])
        except ValueError:
            ref_date = None
    if ref_date is None and dated_indices:
        ref_date = dated_indices[-1][0]

    if ref_date is not None:
        lead_end = ref_date + timedelta(days=90)
        lead_window_end_ym = lead_end.strftime("%Y-%m")
        if dated_indices:
            dated_indices.sort(key=lambda x: x[0])
            target_3m = ref_date - timedelta(days=90)
            window_vals = [v for d, v in dated_indices if target_3m <= d <= ref_date]
            if window_vals:
                trailing_3m_avg = round(sum(window_vals) / len(window_vals), 2)
                trailing_3m_peak = round(max(window_vals), 2)
                trailing_3m_trough = round(min(window_vals), 2)

            # Closest observation around 90 days ago (prefer <= target_3m within 45d, else closest in [60d..135d])
            lo_bound = ref_date - timedelta(days=135)
            hi_bound = ref_date - timedelta(days=60)
            candidates_3m = [(d, v) for d, v in dated_indices if lo_bound <= d <= hi_bound]
            if candidates_3m:
                best_d, best_v = min(candidates_3m, key=lambda x: abs((x[0] - target_3m).days))
                _ = best_d
                index_3m_ago = round(best_v, 2)
                change_3m = round(cur_idx - index_3m_ago, 2)

    lag_regime = _classify_lag_regime(
        index=cur_idx,
        change_3m=change_3m,
        trailing_3m_avg=trailing_3m_avg,
        trailing_3m_peak=trailing_3m_peak,
        trailing_3m_trough=trailing_3m_trough,
    )

    return FedHawkDoveSnapshot(
        as_of_date=as_of_str,
        index=cur_idx,
        stance=str(latest.get("stance") or ("鹰" if cur_idx >= 0 else "鸽")),
        flow=_opt_float(latest.get("flow")),
        dispersion=_opt_float(latest.get("dispersion")),
        change_since_last_meeting=_opt_float(latest.get("changeSinceLastMeeting")),
        last_meeting_date=str(last_m.get("date") or ""),
        last_meeting_decision=str(last_m.get("decision") or ""),
        last_meeting_index=_opt_float(last_m.get("index")),
        next_meeting_date=str(latest.get("nextMeeting") or ""),
        official_risk_balance=latest_official_rb,
        sep_risk_balance=latest_sep_rb,
        index_3m_ago=index_3m_ago,
        change_3m=change_3m,
        trailing_3m_avg=trailing_3m_avg,
        trailing_3m_peak=trailing_3m_peak,
        trailing_3m_trough=trailing_3m_trough,
        lead_window_end_ym=lead_window_end_ym,
        lag_regime=lag_regime,
        attribution="宏观边际",
    )


class OCMacroFedHawkDoveClient:
    """Async polite fetcher + local disk cache for MacroMargin's open Fed Hawk-Dove JSON."""

    def __init__(
        self,
        *,
        url: str = OCMACRO_FED_JSON_URL,
        cache_path: Optional[Path] = None,
        refresh_interval_sec: float = DEFAULT_REFRESH_INTERVAL_SEC,
        timeout_sec: float = 12.0,
        proxy_url: Optional[str] = None,
    ):
        self._url = url
        self._cache_path = Path(cache_path) if cache_path is not None else None
        self._refresh_interval_sec = refresh_interval_sec
        self._timeout_sec = timeout_sec
        self._proxy_url = proxy_url
        self._snapshot: Optional[FedHawkDoveSnapshot] = None
        self._last_fetch_mono: float = 0.0
        self._load_disk_cache()

    def _load_disk_cache(self) -> None:
        if self._cache_path is None or not self._cache_path.exists():
            return
        try:
            data = json.loads(self._cache_path.read_text(encoding="utf-8"))
            snap = parse_ocmacro_fed_payload(data)
            if snap is not None:
                self._snapshot = snap
        except Exception as exc:
            logger.debug("Ignoring unreadable OCMacro disk cache: %s", exc)

    def _save_disk_cache(self, raw_text: str) -> None:
        if self._cache_path is None:
            return
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            self._cache_path.write_text(raw_text, encoding="utf-8")
        except OSError as exc:
            logger.debug("Ignoring OCMacro disk cache write error: %s", exc)

    @property
    def latest_snapshot(self) -> Optional[FedHawkDoveSnapshot]:
        return self._snapshot

    async def refresh_if_stale(self, *, force: bool = False) -> Optional[FedHawkDoveSnapshot]:
        """Fetch latest JSON if TTL expired (or `force=True`); silently keep cached copy on failure."""
        now_m = time.monotonic()
        if (
            not force
            and self._snapshot is not None
            and (now_m - self._last_fetch_mono) < self._refresh_interval_sec
        ):
            return self._snapshot

        try:
            client_kwargs: dict[str, Any] = {
                "timeout": self._timeout_sec,
                "follow_redirects": True,
                "headers": {"User-Agent": "PriceActionMacroBot/2.2 (+ocmacro-open-json)"},
            }
            if self._proxy_url:
                client_kwargs["proxy"] = self._proxy_url
            async with httpx.AsyncClient(**client_kwargs) as client:
                resp = await client.get(self._url)
                resp.raise_for_status()
                raw_text = resp.text
                payload = resp.json()
            snap = parse_ocmacro_fed_payload(payload)
            if snap is not None:
                self._snapshot = snap
                self._last_fetch_mono = now_m
                self._save_disk_cache(raw_text)
                logger.info(
                    "OCMacro Fed Hawk-Dove updated: %+.2f (%s, flow=%s, next=%s)",
                    snap.index,
                    snap.stance,
                    snap.flow,
                    snap.next_meeting_date,
                    extra={"service": "f01_ocmacro_fed"},
                )
        except Exception as exc:
            logger.warning(
                "OCMacro Fed Hawk-Dove fetch failed (using cached=%s): %s",
                self._snapshot is not None,
                exc,
                extra={"service": "f01_ocmacro_fed"},
            )
        return self._snapshot

    def get_cached_context(self, now_utc: Optional[datetime] = None) -> dict[str, Any]:
        """Zero-latency synchronous context provider for `GeminiMacroBoardSynthesizer`."""
        if self._snapshot is None:
            return {"prompt_block": "", "compact_line": "", "as_of_date": ""}
        ts = now_utc or datetime.now(UTC)
        return {
            "prompt_block": self._snapshot.to_prompt_block(ts),
            "compact_line": self._snapshot.to_compact_line_zh(ts),
            "as_of_date": self._snapshot.as_of_date,
            "index": self._snapshot.index,
            "flow": self._snapshot.flow,
            "dispersion": self._snapshot.dispersion,
            "official_risk_balance": self._snapshot.official_risk_balance,
            "index_3m_ago": self._snapshot.index_3m_ago,
            "change_3m": self._snapshot.change_3m,
            "trailing_3m_avg": self._snapshot.trailing_3m_avg,
            "trailing_3m_peak": self._snapshot.trailing_3m_peak,
            "trailing_3m_trough": self._snapshot.trailing_3m_trough,
            "lead_window_end_ym": self._snapshot.lead_window_end_ym,
            "lag_regime": self._snapshot.lag_regime,
            "lag_regime_label_zh": self._snapshot.lag_regime_label_zh,
            "lag_guidance_zh": self._snapshot.lag_guidance_zh,
            "stance": self._snapshot.stance,
            "next_meeting_date": self._snapshot.next_meeting_date,
        }

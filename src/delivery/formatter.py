"""F07-P03: Safe HTML Card Formatter, <=950-char Caption Splitter, <=64B Callback Codec & Retry Tagging.

Enforces DD-F07 §1.2, §2.1 & §3 invariants:
- Every dynamic field is escaped via `html.escape(s, quote=False)` for `ParseMode.HTML`.
- Media caption strictly <= 950 characters; overflow splits cleanly into continuation text messages.
- All `callback_data` payloads strictly <= 64 UTF-8 bytes (`{domain}:{id}:{action}`).
- P2 / P4 retries (`retry_count >= 1`) automatically prepend `（重发 #n）` to the header line.
- Zero unauthorized auto-order / auto-SL / auto-TP phrasing.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

UTC = timezone.utc
MAX_CAPTION_CHARS = 950
MAX_CALLBACK_BYTES = 64

# DD-F07 §1.2 forbidden unauthorized execution phrases
FORBIDDEN_AUTOTRADE_PHRASES: tuple[str, ...] = (
    "自动平半仓",
    "强制移保本",
    "已自动为您下止损单",
    "已为您自动下单",
    "系统已自动平仓",
)

CallbackDomain = Literal["rec", "trc", "pos", "alt", "mch"]
VALID_DOMAIN_ACTIONS: dict[str, set[str]] = {
    "rec": {"ENT", "SKP", "FLS", "LENT", "LSKP"},
    "trc": {"V"},
    "pos": {"CLS"},
    "alt": {"HLD", "FAL"},
    "mch": {"LINE", "BAR", "HTML"},
}


@dataclass(frozen=True)
class InlineButtonSpec:
    text: str
    callback_data: str


@dataclass(frozen=True)
class FormattedTelegramMessage:
    """Rendered Telegram message ready for transport delivery."""

    caption_html: str
    continuation_htmls: list[str]
    photo_paths: list[str]
    buttons: list[list[InlineButtonSpec]]
    disable_notification: bool
    parse_mode: str = "HTML"


def escape_html(value: Any) -> str:
    """Escape dynamic text safely for Telegram ParseMode.HTML (DD-F07 §6)."""
    return html.escape(str(value), quote=False)


def encode_callback(domain: CallbackDomain, obj_id: int, action: str) -> str:
    """Encode compact `{domain}:{id}:{action}` callback_data guaranteed <= 64 UTF-8 bytes."""
    act = action.strip().upper()
    if domain not in VALID_DOMAIN_ACTIONS or act not in VALID_DOMAIN_ACTIONS[domain]:
        raise ValueError(f"Unsupported callback tuple: ({domain}, {act})")
    if obj_id <= 0:
        raise ValueError(f"obj_id must be positive int, got {obj_id}")
    encoded = f"{domain}:{obj_id}:{act}"
    if len(encoded.encode("utf-8")) > MAX_CALLBACK_BYTES:
        raise ValueError(f"callback_data exceeds {MAX_CALLBACK_BYTES} bytes: {encoded}")
    return encoded


def decode_callback(raw: str) -> Optional[tuple[CallbackDomain, int, str]]:
    """Parse `{domain}:{id}:{action}` callback_data. Returns None if malformed (ERR-F07-004)."""
    if not raw or len(raw.encode("utf-8")) > MAX_CALLBACK_BYTES:
        return None
    parts = raw.split(":")
    if len(parts) != 3:
        return None
    domain, id_str, action = parts
    if domain not in VALID_DOMAIN_ACTIONS:
        return None
    if action not in VALID_DOMAIN_ACTIONS[domain]:
        return None
    if not id_str.isdigit():
        return None
    obj_id = int(id_str)
    if obj_id <= 0:
        return None
    return domain, obj_id, action  # type: ignore[return-value]


def build_p1_buttons(rec_id: int) -> list[list[InlineButtonSpec]]:
    return [
        [
            InlineButtonSpec("✅ 我已入场", encode_callback("rec", rec_id, "ENT")),
            InlineButtonSpec("⏭️ 不跟", encode_callback("rec", rec_id, "SKP")),
        ],
        [
            InlineButtonSpec("❌ 误判", encode_callback("rec", rec_id, "FLS")),
            InlineButtonSpec("🔍 完整 Trace", encode_callback("trc", rec_id, "V")),
        ],
    ]


def build_p2_buttons(position_id: int, alert_id: int) -> list[list[InlineButtonSpec]]:
    return [
        [
            InlineButtonSpec("🏁 我已平仓", encode_callback("pos", position_id, "CLS")),
            InlineButtonSpec("👀 继续持有观察", encode_callback("alt", alert_id, "HLD")),
        ],
        [
            InlineButtonSpec("❌ 误报标注", encode_callback("alt", alert_id, "FAL")),
        ],
    ]


def build_missed_click_buttons(rec_id: int) -> list[list[InlineButtonSpec]]:
    return [
        [
            InlineButtonSpec("✅ 补记已入场", encode_callback("rec", rec_id, "LENT")),
            InlineButtonSpec("⏭️ 确认未跟", encode_callback("rec", rec_id, "LSKP")),
        ]
    ]


def split_caption_and_continuations(
    full_text: str,
    max_caption_chars: int = MAX_CAPTION_CHARS,
    max_continuation_chars: int = 3800,
) -> tuple[str, list[str]]:
    """Split HTML text cleanly by lines so main caption is strictly <= `max_caption_chars`."""
    if len(full_text) <= max_caption_chars:
        return full_text, []

    lines = full_text.splitlines(keepends=True)
    caption_parts: list[str] = []
    cur_len = 0
    split_idx = 0

    for idx, ln in enumerate(lines):
        if cur_len + len(ln) <= max_caption_chars - 24:
            caption_parts.append(ln)
            cur_len += len(ln)
            split_idx = idx + 1
        else:
            break

    if not caption_parts:
        # Single huge line fallback (cut safely without splitting an HTML entity `&...;`)
        cut = max_caption_chars - 24
        head = full_text[:cut]
        amp = head.rfind("&")
        semi = head.rfind(";")
        if amp > semi and amp >= cut - 10:
            head = head[:amp]
        remainder = full_text[len(head) :]
        caption = head.rstrip() + "\n…（续下条）"
        chunks = _chunk_text(remainder.lstrip(), max_continuation_chars)
        return caption, chunks

    caption = "".join(caption_parts).rstrip() + "\n…（续下条）"
    remainder = "".join(lines[split_idx:]).lstrip()
    chunks = _chunk_text(remainder, max_continuation_chars) if remainder else []
    assert len(caption) <= max_caption_chars
    return caption, chunks


_TG_HTML_TAG_RE = re.compile(r"<(/?)(b|i|u|s|code|pre|blockquote)\b[^>]*>", re.IGNORECASE)


def truncate_html_safe(html_text: str, max_chars: int = MAX_CAPTION_CHARS) -> str:
    """Safely truncate Telegram ParseMode.HTML text <= `max_chars` without breaking entities or leaving unclosed tags."""
    if not html_text or len(html_text) <= max_chars:
        return html_text
    # Reserve room for ellipsis + potential closing tags
    budget = max(16, max_chars - 36)
    head = html_text[:budget]
    # Avoid cutting inside an open HTML tag `<...`
    last_lt = head.rfind("<")
    last_gt = head.rfind(">")
    if last_lt > last_gt:
        head = head[:last_lt]
    # Avoid cutting inside an HTML entity `&...;`
    last_amp = head.rfind("&")
    last_semi = head.rfind(";")
    if last_amp > last_semi and last_amp >= len(head) - 10:
        head = head[:last_amp]
    # Prefer cutting at newline if reasonable
    nl = head.rfind("\n")
    if nl >= int(len(head) * 0.65):
        head = head[:nl]
    head = head.rstrip()

    # Close any still-open Telegram HTML tags in LIFO order
    stack: list[str] = []
    for m in _TG_HTML_TAG_RE.finditer(head):
        closing = bool(m.group(1))
        tag = m.group(2).lower()
        if not closing:
            stack.append(tag)
        elif stack and stack[-1] == tag:
            stack.pop()
    closing_tags = "".join(f"</{t}>" for t in reversed(stack))
    res = f"{head}…{closing_tags}"
    return res if len(res) <= max_chars else f"{head[: max(0, max_chars - len(closing_tags) - 1)]}…{closing_tags}"


def _chunk_text(text: str, limit: int) -> list[str]:
    if not text:
        return []
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for ln in text.splitlines(keepends=True):
        if len(ln) > limit:
            if cur:
                chunks.append("".join(cur).strip())
                cur, cur_len = [], 0
            start = 0
            while start < len(ln):
                chunks.append(ln[start : start + limit].strip())
                start += limit
            continue
        if cur_len + len(ln) > limit and cur:
            chunks.append("".join(cur).strip())
            cur, cur_len = [ln], len(ln)
        else:
            cur.append(ln)
            cur_len += len(ln)
    if cur:
        chunks.append("".join(cur).strip())
    return [c for c in chunks if c]


def _retry_prefix(priority: str, retry_count: int) -> str:
    """DD-F07 §3.3: P2/P4 retries prepend `（重发 #n）`."""
    if priority in ("P2", "P4") and retry_count >= 1:
        return f"（重发 #{retry_count}）"
    return ""


def _fmt_local_time(iso_or_dt: Any, tz_name: str = "Asia/Shanghai") -> str:
    if iso_or_dt is None:
        return "N/A"
    if isinstance(iso_or_dt, datetime):
        dt = iso_or_dt
    else:
        try:
            dt = datetime.fromisoformat(str(iso_or_dt).replace("Z", "+00:00"))
        except Exception:
            return escape_html(str(iso_or_dt))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    local_dt = dt.astimezone(ZoneInfo(tz_name))
    return local_dt.strftime("%m-%d %H:%M")


def _assert_no_autotrade_wording(text: str) -> None:
    for bad in FORBIDDEN_AUTOTRADE_PHRASES:
        if bad in text:
            raise ValueError(f"Forbidden unauthorized execution phrase detected: {bad}")


def format_p1_recommendation(
    payload: dict[str, Any],
    tz_name: str = "Asia/Shanghai",
) -> FormattedTelegramMessage:
    """Format UI-CARD-P1 opening recommendation card (<= 950 caption + continuation)."""
    sym = escape_html(payload.get("symbol", "UNKNOWN"))
    direction = str(payload.get("direction", "LONG")).upper()
    tf = escape_html(payload.get("execution_timeframe", "1H"))
    verdict = str(payload.get("verdict", "APPROVE_FULL"))
    size = float(payload.get("suggested_size_factor", 1.0))
    setup_name = escape_html(payload.get("setup_name", "Al Brooks Setup"))
    macro_align = escape_html(payload.get("macro_alignment", "NEUTRAL"))
    macro_rat = escape_html(payload.get("macro_rationale_zh", ""))
    rr = float(payload.get("computed_net_rr", 0.0))
    e_lo = float(payload.get("entry_zone_low", 0.0))
    e_hi = float(payload.get("entry_zone_high", 0.0))
    inv_lvl = float(payload.get("initial_invalidation_level", 0.0))
    tp1 = float(payload.get("magnet_target_1", 0.0))
    tp2 = payload.get("magnet_target_2")
    inv_cond = escape_html(payload.get("invalidation_condition_zh", f"收盘跌破/突破 {inv_lvl:.2f}"))
    rec_id = int(payload.get("rec_id") or 0)
    run_id = escape_html(payload.get("run_id", "N/A"))
    stale_warn = bool(payload.get("macro_board_stale", False))

    icon = "🟢" if direction == "LONG" else "🔴"
    dir_zh = "做多" if direction == "LONG" else "做空"
    verdict_badge = {
        "APPROVE_FULL": f"参考仓位 {size:.1f}x",
        "APPROVE_REDUCED": f"⚠️ 逆风缩仓参考 {size:.1f}x",
        "WAIT": "⏳ 观望 WAIT (0.0x)",
    }.get(verdict, verdict)

    da_reasons = payload.get("da_reasons") or []

    chart_paths_map = payload.get("chart_paths") or {}
    preferred_order = ("1w_macro", "1d_ctx", "1d_micro", "1h_drill", "macro", "context", "micro")
    photos: list[str] = []
    if isinstance(chart_paths_map, dict):
        for k in preferred_order:
            if k in chart_paths_map and chart_paths_map[k]:
                photos.append(str(chart_paths_map[k]))
    elif isinstance(chart_paths_map, list):
        photos = [str(p) for p in chart_paths_map if p]

    buttons = build_p1_buttons(rec_id) if rec_id > 0 else []

    friday_html = str(payload.get("friday_html") or "").strip()
    if friday_html:
        fusion_hdr = f"{verdict_badge} · {macro_align}"
        if stale_warn:
            fusion_hdr += "（⚠️宏观板可能陈旧）"
        macro_line = str(payload.get("macro_overlay_line_zh") or "").strip() or str(
            payload.get("macro_rationale_zh") or ""
        ).strip()
        quote_lines = [f"<b>宏观融合</b>（{escape_html(fusion_hdr)}）"]
        if macro_line:
            quote_lines.append(escape_html(macro_line))
        if da_reasons:
            quote_lines.append("<b>反证风险</b>：")
            for reason in da_reasons[:3]:
                quote_lines.append(f"• {escape_html(reason)}")
        quote_body = "\n".join(quote_lines)
        footer_lines = [
            f"<blockquote>{quote_body}</blockquote>",
            f"🆔 建议单 #{rec_id} ｜ 下单/SL/TP 均由您自主决策",
        ]
        full_html = friday_html + "\n" + "\n".join(footer_lines)
        _assert_no_autotrade_wording(full_html)
        max_cap = MAX_CAPTION_CHARS if len(photos) == 1 else 3800
        caption, conts = split_caption_and_continuations(full_html, max_caption_chars=max_cap)
        return FormattedTelegramMessage(
            caption_html=caption,
            continuation_htmls=conts,
            photo_paths=photos[:4],
            buttons=buttons,
            disable_notification=False,
        )

    lines = [
        f"{icon} <b>[{sym} | 1D→{tf}] {dir_zh}开仓建议 · {escape_html(verdict_badge)}</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"📌 形态模型：{setup_name}",
        f"🧭 宏观与大盘：{macro_align}{'（⚠️宏观板可能陈旧）' if stale_warn else ''}",
        f"📊 验算净盈亏空间：{rr:.2f}R",
        "",
        "🎯 <b>结构参考位（下单/SL/TP 均由您自主决策）</b>",
        f"• 建议入场参考区：{e_lo:.2f} ~ {e_hi:.2f}",
        f"• 初始结构失效位：{inv_lvl:.2f}",
        f"• 潜在磁体参考位：{tp1:.2f}" + (f" / {float(tp2):.2f}" if tp2 is not None else ""),
        f"• 失效条件：{inv_cond}",
    ]
    if macro_rat:
        lines.append(f"• 宏观研判：{macro_rat}")
    if da_reasons:
        lines.append("")
        lines.append("🌍 <b>魔鬼代言人反证（必读风险）</b>")
        for idx, reason in enumerate(da_reasons[:4], 1):
            lines.append(f"• ⚠️ 反证{idx}：{escape_html(reason)}")

    lines.append("")
    lines.append(f"🆔 建议单 #{rec_id} | Run: {run_id}")

    full_html = "\n".join(lines)
    _assert_no_autotrade_wording(full_html)
    caption, conts = split_caption_and_continuations(full_html, MAX_CAPTION_CHARS)

    return FormattedTelegramMessage(
        caption_html=caption,
        continuation_htmls=conts,
        photo_paths=photos[:4],
        buttons=buttons,
        disable_notification=False,
    )


def format_p2_invalidation_alert(
    payload: dict[str, Any],
    retry_count: int = 0,
    tz_name: str = "Asia/Shanghai",
) -> FormattedTelegramMessage:
    """Format UI-CARD-P2 post-entry structural invalidation alert (with `（重发 #n）` on retries)."""
    severity = str(payload.get("severity", "RED")).upper()
    sym = escape_html(payload.get("symbol", "UNKNOWN"))
    direction = str(payload.get("direction", "LONG")).upper()
    dir_zh = "多头" if direction == "LONG" else "空头"
    pos_id = int(payload.get("position_id") or 0)
    alert_id = int(payload.get("alert_id") or 0)
    tf = escape_html(payload.get("trigger_timeframe", "1H"))
    rule_id = escape_html(payload.get("inv_rule_id", "INV-UNKNOWN"))
    init_lvl = payload.get("initial_invalidation_level")
    mhl_lvl = payload.get("current_major_swing_level")
    trig_price = payload.get("trigger_price")
    trig_time = _fmt_local_time(payload.get("trigger_bar_close_utc"), tz_name)
    evidence = escape_html(payload.get("evidence_zh", ""))

    sev_icon, sev_label = {
        "RED": ("🔴", "红警 · 硬结构失效"),
        "ORANGE": ("🟠", "橙警 · 结构转弱预警"),
        "YELLOW": ("🟡", "黄警 · 趋势动能提示"),
    }.get(severity, ("🔴", "结构失效预警"))

    resend_tag = _retry_prefix("P2", retry_count)

    lines = [
        f"{sev_icon}{resend_tag} <b>[{sev_label}] {sym} {dir_zh}持仓 #{pos_id} ({tf} 监控)</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"🚨 触发规则：{rule_id}",
        "📉 客观图表/事件证据：",
    ]
    if init_lvl is not None and mhl_lvl is not None:
        swing_lbl = "动态阶梯 MHL" if direction == "LONG" else "动态阶梯 MLH"
        lines.append(f"• 初始失效位：{float(init_lvl):.2f} | {swing_lbl}：{float(mhl_lvl):.2f}")
    if trig_price is not None:
        lines.append(f"• 触发价格：{float(trig_price):.2f}（时刻 {trig_time}）")
    lines.append(f"• {evidence}")
    lines.append("")
    lines.append(
        "💡 提示：原结构假设已发生重要变化，请结合您的持仓成本自主决策是否离场或减仓（系统不自动下单）。"
    )

    full_html = "\n".join(lines)
    _assert_no_autotrade_wording(full_html)
    caption, conts = split_caption_and_continuations(full_html, MAX_CAPTION_CHARS)

    chart_path = payload.get("chart_path")
    photos = [str(chart_path)] if chart_path else []
    buttons = build_p2_buttons(pos_id, alert_id) if (pos_id > 0 and alert_id > 0) else []
    disable_notif = severity == "YELLOW"
    return FormattedTelegramMessage(
        caption_html=caption,
        continuation_htmls=conts,
        photo_paths=photos,
        buttons=buttons,
        disable_notification=disable_notif,
    )


def format_p3_review_report(payload: dict[str, Any]) -> FormattedTelegramMessage:
    """Format UI-CARD-P3 weekly/period postmortem report or silent missed-click reminder."""
    if payload.get("kind") == "missed_click_reminder":
        rec_id = int(payload.get("rec_id") or 0)
        sym = escape_html(payload.get("symbol", "UNKNOWN"))
        direction = str(payload.get("direction", "LONG")).upper()
        dir_zh = "做多" if direction == "LONG" else "做空"
        fill_price = payload.get("inferred_fill_price")
        price_str = f"（1H 行情反推触区价 {float(fill_price):.2f}）" if fill_price is not None else ""
        full_html = (
            f"🔔 <b>补录提醒</b>：建议单 <b>#{rec_id} {sym} {dir_zh}</b> 已触及参考入场区{price_str}超过 2 小时，"
            f"您尚未标记是否跟单，请一键补录（或发送 <code>/log {rec_id} entered &lt;成交价&gt;</code>）："
        )
        buttons = (
            [
                [
                    InlineButtonSpec("✅ 补记已入场", encode_callback("rec", rec_id, "ENT")),
                    InlineButtonSpec("⏭️ 确认未跟", encode_callback("rec", rec_id, "SKP")),
                ]
            ]
            if rec_id > 0
            else []
        )
        return FormattedTelegramMessage(
            caption_html=full_html,
            continuation_htmls=[],
            photo_paths=[],
            buttons=buttons,
            disable_notification=True,
        )

    if payload.get("kind") == "raw_html_card":
        full_html = str(payload.get("html", ""))
        _assert_no_autotrade_wording(full_html)
        chart_paths_map = payload.get("chart_paths") or {}
        preferred_order = ("1w_macro", "1d_ctx", "1d_micro", "1h_drill", "macro", "context", "micro")
        photos: list[str] = []
        if isinstance(chart_paths_map, dict):
            for k in preferred_order:
                if k in chart_paths_map and chart_paths_map[k]:
                    photos.append(str(chart_paths_map[k]))
        max_cap = MAX_CAPTION_CHARS if len(photos) == 1 else 3800
        caption, conts = split_caption_and_continuations(full_html, max_caption_chars=max_cap)
        return FormattedTelegramMessage(
            caption_html=caption,
            continuation_htmls=conts,
            photo_paths=photos[:4],
            buttons=[],
            disable_notification=bool(payload.get("disable_notification", False)),
        )

    title = escape_html(payload.get("title", "周度复盘简报"))
    body = escape_html(payload.get("summary_md", payload.get("text", "")))
    full_html = f"📊 <b>{title}</b>\n━━━━━━━━━━━━━━━━━━\n{body}"
    chart_paths_map = payload.get("chart_paths") or {}
    preferred_order = ("1w_macro", "1d_ctx", "1d_micro", "1h_drill", "macro", "context", "micro")
    photos: list[str] = []
    if isinstance(chart_paths_map, dict):
        for k in preferred_order:
            if k in chart_paths_map and chart_paths_map[k]:
                photos.append(str(chart_paths_map[k]))
    max_cap = MAX_CAPTION_CHARS if len(photos) == 1 else 3800
    caption, conts = split_caption_and_continuations(full_html, max_caption_chars=max_cap)
    return FormattedTelegramMessage(
        caption_html=caption,
        continuation_htmls=conts,
        photo_paths=photos[:4],
        buttons=[],
        disable_notification=True,
    )


def format_p4_health_alert(
    payload: dict[str, Any],
    retry_count: int = 0,
    tz_name: str = "Asia/Shanghai",
) -> FormattedTelegramMessage:
    """Format UI-CARD-P4 system health / budget alert (with `（重发 #n）` on retries)."""
    severity = str(payload.get("severity", "WARN")).upper()
    code = escape_html(payload.get("alert_code", "ERR-SYS"))
    service = escape_html(payload.get("service_name", "runtime"))
    detail = escape_html(payload.get("detail_zh", ""))
    ts = _fmt_local_time(payload.get("occurred_at_utc"), tz_name)
    icon = "🆘" if severity == "CRIT" else "⚠️"
    resend_tag = _retry_prefix("P4", retry_count)

    full_html = (
        f"{icon}{resend_tag} <b>[系统告警 · {severity}] {code} ({service})</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"• 发生时刻：{ts}\n"
        f"• 详情：{detail}"
    )
    caption, conts = split_caption_and_continuations(full_html, max_caption_chars=3800)
    return FormattedTelegramMessage(
        caption_html=caption,
        continuation_htmls=conts,
        photo_paths=[],
        buttons=[],
        disable_notification=(severity != "CRIT"),
    )


def format_outbox_item(
    channel_priority: str,
    payload: dict[str, Any],
    retry_count: int = 0,
    tz_name: str = "Asia/Shanghai",
) -> FormattedTelegramMessage:
    if channel_priority == "P1":
        return format_p1_recommendation(payload, tz_name=tz_name)
    if channel_priority == "P2":
        return format_p2_invalidation_alert(payload, retry_count=retry_count, tz_name=tz_name)
    if channel_priority == "P3":
        return format_p3_review_report(payload)
    return format_p4_health_alert(payload, retry_count=retry_count, tz_name=tz_name)

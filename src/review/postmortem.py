"""F09-P04 ~ F09-P07: Dual-Track Weekly Postmortem Aggregator & 4-Layer Attribution Engine.

Strict Governance Rules (DD-F09 §1.2):
- NEVER auto-modifies knowledge cards, `manifest.yaml`, `validator.py`, or channel weights.
- Only writes structured human-reviewable proposals (`status='PENDING_REVIEW'`) into TBL-13.
- Strictly separates Track A (objective market-inferred) and Track B (manual feedback without
  conflating UNRESPONDED vs SKIPPED), plus VETO Shadow-Order Alpha comparison.
"""

from __future__ import annotations

import logging
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from uuid import uuid4

from src.core.clock import Clock, SystemClock
from src.core.event_bus import EventBus
from src.core.events import ReviewReportReadyEvent
from src.delivery.formatter import escape_html
from src.review.models import (
    AlertQualityStats,
    AttributionLayer,
    CardStatsRow,
    ChannelStatsRow,
    MacroGroupStatsRow,
    MFEMAERecord,
    PostmortemLesson,
    ReviewPeriod,
    TrackableRecommendation,
    WeeklyReviewReport,
)
from src.review.store import ReviewRepository
from src.storage.repositories import OutboxItem

logger = logging.getLogger(__name__)
UTC = timezone.utc


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _median(vals: list[float]) -> float:
    return round(float(statistics.median(vals)), 3) if vals else 0.0


def _mean(vals: list[float]) -> float:
    return round(float(statistics.fmean(vals)), 3) if vals else 0.0


def _iso_week_label(dt: datetime) -> str:
    iso = _ensure_utc(dt).isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def _pick_primary_mfe_map(
    records: list[MFEMAERecord],
    preferred_horizon: int = 10,
) -> dict[int, MFEMAERecord]:
    """Select the primary horizon record per rec_id (prefer 10D, fallback 5D, then 20D)."""
    priority = {preferred_horizon: 0, 5: 1, 20: 2}
    chosen: dict[int, MFEMAERecord] = {}
    for m in records:
        cur = chosen.get(m.rec_id)
        if cur is None or priority.get(m.horizon_days, 9) < priority.get(cur.horizon_days, 9):
            chosen[m.rec_id] = m
    return chosen


def _route_false_signal_layer(
    rec: TrackableRecommendation,
    trace: Optional[dict[str, Any]],
) -> tuple[AttributionLayer, str]:
    """F09-P06: Deterministic 4-layer attribution router for USER_FALSE_SIGNAL samples."""
    note = (rec.user_feedback_note or "").lower()
    if any(k in note for k in ("几何", "通道", "缺口", "barbwire", "中轴", "摆动", "atr", "ema")):
        return "LAYER1_GEOMETRY", "src/bpa_engine.py"
    if any(k in note for k in ("路由", "装包", "陷阱卡", "漏配", "偏见", "router")):
        return "KNOWLEDGE_ROUTER", "src/knowledge/router.py"
    if any(k in note for k in ("校验", "红线", "盈亏比", "财报", "跳空", "validator", "code-")):
        return "LAYER3_VALIDATOR", "src/validator.py"
    if any(k in note for k in ("宏观", "电报", "频道", "假新闻", "噪音")):
        return "MACRO_CHANNEL", "config/telegram_channels.yaml"

    if rec.cited_cards:
        cid = str(rec.cited_cards[0].get("card_id", "")).strip()
        if cid.startswith("CARD-"):
            return "ATOMIC_CARD", f"knowledge/cards/{cid}.md"
    if trace and trace.get("selected_card_ids_json"):
        cid = str(trace["selected_card_ids_json"][0])
        return "ATOMIC_CARD", f"knowledge/cards/{cid}.md"
    return "LAYER3_VALIDATOR", "src/validator.py"


class PostmortemEngine:
    """Computes dual-track periodic reports, generates TBL-13 lessons, and publishes P3 / EV-012."""

    def __init__(
        self,
        repo: ReviewRepository,
        clock: Optional[Clock] = None,
        event_bus: Optional[EventBus] = None,
    ):
        self._repo = repo
        self._clock = clock or SystemClock()
        self._event_bus = event_bus

    async def generate_report(
        self,
        period: ReviewPeriod = "7D",
        now_utc: Optional[datetime] = None,
        persist_lessons_and_outbox: bool = False,
    ) -> WeeklyReviewReport:
        now = _ensure_utc(now_utc or self._clock.now_utc())
        since_utc: Optional[datetime]
        if period == "7D":
            since_utc = now - timedelta(days=7)
        elif period == "30D":
            since_utc = now - timedelta(days=30)
        else:
            since_utc = None

        period_label = _iso_week_label(now) if period == "7D" else f"{period}-{now.strftime('%Y%m%d')}"
        recs = await self._repo.list_recommendations_since(since_utc)
        mfe_rows = await self._repo.list_mfe_mae_records(since_utc=since_utc)
        alerts = await self._repo.list_alerts_since(since_utc)
        existing_lessons = await self._repo.list_existing_lessons(period_label=period_label)

        primary_mfe = _pick_primary_mfe_map(mfe_rows, preferred_horizon=10)
        rec_by_id = {r.rec_id: r for r in recs}

        # 1. Track A Objective Funnel (strictly independent of manual clicks)
        track_a_funnel: dict[str, int] = {
            "INFERRED_FILLED": 0,
            "INFERRED_MISSED_RUNAWAY": 0,
            "INFERRED_FRONT_INVALIDATED": 0,
            "INFERRED_EXPIRED": 0,
            "PENDING": 0,
        }
        # 2. Track B Manual Behavior (strictly separating UNRESPONDED vs SKIPPED)
        track_b_counts: dict[str, int] = {
            "ENTERED": 0,
            "SKIPPED": 0,
            "UNRESPONDED": 0,
            "FALSE_SIGNAL": 0,
        }
        for r in recs:
            track_a_funnel[r.inferred_fill_status] = track_a_funnel.get(r.inferred_fill_status, 0) + 1
            if not r.is_shadow:
                track_b_counts[r.user_feedback] = track_b_counts.get(r.user_feedback, 0) + 1

        resolved_a = (
            track_a_funnel["INFERRED_FILLED"]
            + track_a_funnel["INFERRED_MISSED_RUNAWAY"]
            + track_a_funnel["INFERRED_FRONT_INVALIDATED"]
            + track_a_funnel["INFERRED_EXPIRED"]
        )
        missed_runaway_rate = (
            round(track_a_funnel["INFERRED_MISSED_RUNAWAY"] / resolved_a, 4)
            if resolved_a > 0
            else 0.0
        )

        # Track A vs Track B MFE/MAE headline medians (only INFERRED_FILLED for Track A!)
        track_a_filled_mfe = [
            m
            for m in primary_mfe.values()
            if m.inferred_fill_status == "INFERRED_FILLED"
            and (m.rec_id in rec_by_id and not rec_by_id[m.rec_id].is_shadow)
        ]
        track_b_entered_mfe = [
            m
            for m in primary_mfe.values()
            if m.user_feedback_snapshot == "ENTERED"
        ]

        # Dimension 1: By Atomic Card ID
        card_buckets: dict[str, list[MFEMAERecord]] = {}
        for m in primary_mfe.values():
            parent = rec_by_id.get(m.rec_id)
            if parent is None or parent.is_shadow or m.inferred_fill_status != "INFERRED_FILLED":
                continue
            seen_cids: set[str] = set()
            for c in parent.cited_cards:
                cid = str(c.get("card_id", "")).strip()
                if cid and cid not in seen_cids:
                    seen_cids.add(cid)
                    card_buckets.setdefault(cid, []).append(m)

        card_stats: list[CardStatsRow] = []
        for cid, items in sorted(card_buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            mfe_vals = [x.mfe_r for x in items]
            mae_vals = [x.mae_r for x in items]
            avg_mfe = _mean(mfe_vals)
            avg_mae = _mean(mae_vals)
            r2_rate = round(sum(1 for x in items if x.reached_2r_before_1r_loss) / len(items), 4)
            drift_warn = len(items) >= 5 and avg_mfe < avg_mae
            card_stats.append(
                CardStatsRow(
                    card_id=cid,
                    sample_count=len(items),
                    median_mfe_r=_median(mfe_vals),
                    median_mae_r=_median(mae_vals),
                    avg_mfe_r=avg_mfe,
                    avg_mae_r=avg_mae,
                    reached_2r_rate=r2_rate,
                    negative_drift_warning=drift_warn,
                )
            )

        # Dimension 2: By Macro Alignment & VETO (Shadow) comparison (TC-F09-N03)
        macro_buckets: dict[str, list[MFEMAERecord]] = {
            "ALIGNED": [],
            "NEUTRAL": [],
            "CONFLICT_MINOR": [],
            "VETO (Shadow)": [],
        }
        for m in primary_mfe.values():
            parent = rec_by_id.get(m.rec_id)
            if parent is None:
                continue
            if parent.is_shadow or parent.verdict == "VETO":
                macro_buckets["VETO (Shadow)"].append(m)
            elif parent.macro_alignment in macro_buckets:
                macro_buckets[parent.macro_alignment].append(m)
            else:
                macro_buckets["NEUTRAL"].append(m)

        macro_group_stats: list[MacroGroupStatsRow] = []
        for grp in ("ALIGNED", "NEUTRAL", "CONFLICT_MINOR", "VETO (Shadow)"):
            items = macro_buckets[grp]
            macro_group_stats.append(
                MacroGroupStatsRow(
                    group_label=grp,
                    sample_count=len(items),
                    median_mfe_r=_median([x.mfe_r for x in items]),
                    median_mae_r=_median([x.mae_r for x in items]),
                    reached_2r_rate=(
                        round(sum(1 for x in items if x.reached_2r_before_1r_loss) / len(items), 4)
                        if items
                        else 0.0
                    ),
                )
            )

        # Dimension 3: By Telegram Channel Attribution
        all_macro_event_ids: list[int] = []
        rec_to_macro_ids: dict[int, list[int]] = {}
        for r in recs:
            mids = r.ext_meta.get("cited_macro_event_ids") or []
            if isinstance(mids, list) and mids:
                cleaned = [int(x) for x in mids if str(x).isdigit()]
                if cleaned:
                    rec_to_macro_ids[r.rec_id] = cleaned
                    all_macro_event_ids.extend(cleaned)

        channel_meta = await self._repo.list_macro_event_channels(all_macro_event_ids)
        ch_buckets: dict[str, list[bool]] = {}
        for rec_id, mids in rec_to_macro_ids.items():
            m = primary_mfe.get(rec_id)
            if m is None:
                continue
            favorable = m.mfe_r >= m.mae_r
            seen_ch: set[str] = set()
            for eid in mids:
                info = channel_meta.get(eid)
                if info:
                    alias = str(info["channel_alias"])
                    if alias not in seen_ch:
                        seen_ch.add(alias)
                        ch_buckets.setdefault(alias, []).append(favorable)

        channel_stats = [
            ChannelStatsRow(
                channel_alias=alias,
                linked_recs=len(outcomes),
                aligned_favorable_rate=round(sum(1 for x in outcomes if x) / len(outcomes), 4),
            )
            for alias, outcomes in sorted(ch_buckets.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        ]

        # Dimension 4: Invalidation Alert Quality & Saved Risk
        total_alerts = len(alerts)
        false_alerts = [a for a in alerts if str(a.get("user_ack", "")) == "FALSE_ALERT"]
        saved_r_vals = [
            m.alert_saved_r for m in primary_mfe.values() if m.alert_saved_r is not None
        ]
        alert_quality = AlertQualityStats(
            total_alerts=total_alerts,
            false_alert_count=len(false_alerts),
            false_alert_rate=(
                round(len(false_alerts) / total_alerts, 4) if total_alerts > 0 else 0.0
            ),
            avg_alert_saved_r=_mean(saved_r_vals),
            saved_r_sample_count=len(saved_r_vals),
        )

        # F09-P05 & F09-P06: Anomaly Extraction & 4-Layer Attribution Proposals
        rejected_or_existing_keys = {
            (ls.source_type, ls.target_artifact)
            for ls in existing_lessons
            if ls.status == "REJECTED" or ls.period_label == period_label
        }
        proposed_lessons: list[PostmortemLesson] = []

        def _maybe_add_lesson(lesson: PostmortemLesson) -> None:
            key = (lesson.source_type, lesson.target_artifact)
            if key in rejected_or_existing_keys:
                return
            rejected_or_existing_keys.add(key)
            proposed_lessons.append(lesson)

        # Anomaly 1: USER_FALSE_SIGNAL
        for r in recs:
            if r.user_feedback == "FALSE_SIGNAL":
                trace = await self._repo.get_analysis_run_trace(r.run_id)
                layer, target = _route_false_signal_layer(r, trace)
                note_part = f"（交易员备注：{r.user_feedback_note[:100]}）" if r.user_feedback_note else ""
                _maybe_add_lesson(
                    PostmortemLesson(
                        period_label=period_label,
                        source_type="USER_FALSE_SIGNAL",
                        related_rec_ids=[r.rec_id],
                        attribution_layer=layer,
                        target_artifact=target,
                        diagnosis_zh=(
                            f"建议单 #{r.rec_id} ({r.symbol} {r.direction} {r.setup_name}) "
                            f"被人工标注为 FALSE_SIGNAL{note_part}。"
                        )[:300],
                        proposed_action_zh=(
                            f"请运行 `uv run python tools/replay_run.py --run-id {r.run_id}` 复核冻结快照，"
                            f"检查 {target} 是否需要补充前置过滤或纳入黄金反例库。"
                        ),
                        status="PENDING_REVIEW",
                        created_at_utc=now,
                    )
                )

        # Anomaly 2: USER_FALSE_ALERT
        alerts_by_rule: dict[str, list[dict[str, Any]]] = {}
        for a in false_alerts:
            alerts_by_rule.setdefault(str(a["inv_rule_id"]), []).append(a)
        for rule_id, items in alerts_by_rule.items():
            rel_recs = sorted({int(a["rec_id"]) for a in items if a.get("rec_id") is not None})
            _maybe_add_lesson(
                PostmortemLesson(
                    period_label=period_label,
                    source_type="USER_FALSE_ALERT",
                    related_rec_ids=rel_recs,
                    attribution_layer="LAYER3_VALIDATOR",
                    target_artifact=f"src/invalidation_monitor.py::{rule_id}",
                    diagnosis_zh=(
                        f"失效规则 {rule_id} 本期被交易员标注 {len(items)} 次误报（FALSE_ALERT），"
                        "可能对正常洗盘影线过于敏感。"
                    )[:300],
                    proposed_action_zh=(
                        f"人工复核 {rule_id} 在 `src/invalidation_monitor.py` 中的触碰缓冲阈值或洗盘甄别条件，"
                        "修订后执行全量单测回归。"
                    ),
                    status="PENDING_REVIEW",
                    created_at_utc=now,
                )
            )

        # Anomaly 3: HIGH_MAE_MISS (ENTERED & MAE_R >= 1.5 with zero ORANGE/RED alerts)
        high_mae_miss_recs: list[int] = []
        for m in primary_mfe.values():
            if m.user_feedback_snapshot == "ENTERED" and m.mae_r >= 1.5 and m.first_alert_id is None:
                high_mae_miss_recs.append(m.rec_id)
        if high_mae_miss_recs:
            _maybe_add_lesson(
                PostmortemLesson(
                    period_label=period_label,
                    source_type="HIGH_MAE_MISS",
                    related_rec_ids=sorted(high_mae_miss_recs),
                    attribution_layer="LAYER3_VALIDATOR",
                    target_artifact="src/invalidation_monitor.py",
                    diagnosis_zh=(
                        f"共 {len(high_mae_miss_recs)} 笔已入场持仓（rec_id={sorted(high_mae_miss_recs)[:5]}）"
                        "出现 MAE >= 1.5R 回撤但未触发任何橙/红失效预警，存在 F08 漏检。"
                    )[:300],
                    proposed_action_zh=(
                        "抽检上述持仓的 1H/1D K 线走坏过程，补充对应的结构破位判据到 "
                        "`src/invalidation_monitor.py` 并添加单测用例。"
                    ),
                    status="PENDING_REVIEW",
                    created_at_utc=now,
                )
            )

        # Anomaly 4: NEGATIVE_RULE_DRIFT (card_id >= 5 samples & avg MFE_R < avg MAE_R)
        for cs in card_stats:
            if cs.negative_drift_warning:
                rel_recs = sorted(
                    {
                        m.rec_id
                        for m in card_buckets.get(cs.card_id, [])
                    }
                )
                _maybe_add_lesson(
                    PostmortemLesson(
                        period_label=period_label,
                        source_type="NEGATIVE_RULE_DRIFT",
                        related_rec_ids=rel_recs,
                        attribution_layer="ATOMIC_CARD",
                        target_artifact=f"knowledge/cards/{cs.card_id}.md",
                        diagnosis_zh=(
                            f"原子卡片 {cs.card_id} 近 {cs.sample_count} 笔客观触发呈负期望："
                            f"avg(MFE_R)={cs.avg_mfe_r:.2f} < avg(MAE_R)={cs.avg_mae_r:.2f}。"
                        )[:300],
                        proposed_action_zh=(
                            f"人工审阅 `knowledge/cards/{cs.card_id}.md` 的适用周期与反证边界，"
                            "评估补充前置过滤条件或移入黄金反例题库。"
                        ),
                        status="PENDING_REVIEW",
                        created_at_utc=now,
                    )
                )

        report_id = f"rev-{period_label}-{uuid4().hex[:8]}"
        report = WeeklyReviewReport(
            report_id=report_id,
            period=period,
            period_label=period_label,
            generated_at_utc=now,
            total_recommendations=len(recs),
            track_a_funnel=track_a_funnel,
            missed_runaway_rate=missed_runaway_rate,
            track_b_counts=track_b_counts,
            track_a_median_mfe_r_10d=_median([x.mfe_r for x in track_a_filled_mfe]),
            track_a_median_mae_r_10d=_median([x.mae_r for x in track_a_filled_mfe]),
            track_b_entered_median_mfe_r_10d=_median([x.mfe_r for x in track_b_entered_mfe]),
            track_b_entered_median_mae_r_10d=_median([x.mae_r for x in track_b_entered_mfe]),
            card_stats=card_stats,
            macro_group_stats=macro_group_stats,
            channel_stats=channel_stats,
            alert_quality=alert_quality,
            lessons=proposed_lessons,
        )
        report.summary_md = self.format_markdown_summary(report)

        # F09-P07: Atomic commit TBL-13 + TBL-15 P3 + EV-012
        if persist_lessons_and_outbox:
            outbox_item = OutboxItem(
                dedup_key=f"review:{period}:{period_label}",
                channel_priority="P3",
                delivery_semantics="AT_MOST_ONCE",
                severity="INFO",
                payload={
                    "title": f"美股 PA 双轨复盘简报 ({period_label} · {period})",
                    "summary_md": report.summary_md,
                    "report_id": report.report_id,
                },
                next_retry_at_utc=now,
            )
            lesson_ids, _ = await self._repo.commit_postmortem_report_atomically(
                lessons=proposed_lessons,
                outbox_item=outbox_item,
                now_utc=now,
            )
            for idx, lid in enumerate(lesson_ids):
                report.lessons[idx] = report.lessons[idx].model_copy(update={"lesson_id": lid})

            if self._event_bus is not None:
                self._event_bus.publish(
                    ReviewReportReadyEvent(
                        occurred_at_utc=now,
                        report_id=report.report_id,
                        period=period,
                        summary_md=report.summary_md,
                        lesson_count=len(lesson_ids),
                        proposal_ids=lesson_ids,
                    )
                )

        return report

    @staticmethod
    def format_markdown_summary(report: WeeklyReviewReport) -> str:
        """Render concise dual-track Markdown summary suitable for P3 push & /review."""
        fa = report.track_a_funnel
        fb = report.track_b_counts
        lines = [
            f"周期：{report.period_label} ({report.period}) | 建议总数：{report.total_recommendations}",
            "",
            "【轨道 A · 客观行情反推口径（0 按钮依赖）】",
            f"• 触发 {fa.get('INFERRED_FILLED', 0)} | 踏空跑飞 {fa.get('INFERRED_MISSED_RUNAWAY', 0)} "
            f"(踏空率 {report.missed_runaway_rate * 100:.1f}%) | 先行失效 {fa.get('INFERRED_FRONT_INVALIDATED', 0)} "
            f"| 过期 {fa.get('INFERRED_EXPIRED', 0)} | 待定 {fa.get('PENDING', 0)}",
            f"• 获批触发单中位 MFE / MAE：{report.track_a_median_mfe_r_10d:.2f}R / {report.track_a_median_mae_r_10d:.2f}R",
            "",
            "【轨道 B · 人工实盘行为口径（UNRESPONDED 与 SKIPPED 严格分离）】",
            f"• 已入场 {fb.get('ENTERED', 0)} | 明确跳过 {fb.get('SKIPPED', 0)} | "
            f"未回应 {fb.get('UNRESPONDED', 0)} | 标注误判 {fb.get('FALSE_SIGNAL', 0)}",
            f"• 实盘跟单中位 MFE / MAE：{report.track_b_entered_median_mfe_r_10d:.2f}R / {report.track_b_entered_median_mae_r_10d:.2f}R",
            "",
            "【宏观共振 vs VETO 影子单对比】",
        ]
        for mg in report.macro_group_stats:
            lines.append(
                f"• {mg.group_label} (n={mg.sample_count}): "
                f"MFE {mg.median_mfe_r:.2f}R | MAE {mg.median_mae_r:.2f}R | 先达2R {mg.reached_2r_rate * 100:.0f}%"
            )

        if report.card_stats:
            lines.append("")
            lines.append("【原子卡片表现 Top】")
            for cs in report.card_stats[:6]:
                warn = " ⚠️负期望漂移" if cs.negative_drift_warning else ""
                lines.append(
                    f"• {cs.card_id} (n={cs.sample_count}): "
                    f"med MFE {cs.median_mfe_r:.2f}R / MAE {cs.median_mae_r:.2f}R{warn}"
                )

        if report.channel_stats:
            lines.append("")
            lines.append("【电报频道驱动准确度】")
            for ch in report.channel_stats[:5]:
                lines.append(
                    f"• {ch.channel_alias} (n={ch.linked_recs}): 有利率 {ch.aligned_favorable_rate * 100:.0f}%"
                )

        aq = report.alert_quality
        lines.extend(
            [
                "",
                "【结构失效预警质量 (F08)】",
                f"• 预警总数 {aq.total_alerts} | 误报 {aq.false_alert_count} ({aq.false_alert_rate * 100:.1f}%) "
                f"| 平均避险价值 alert_saved_r = {aq.avg_alert_saved_r:.2f}R (n={aq.saved_r_sample_count})",
            ]
        )

        if report.lessons:
            lines.append("")
            lines.append(f"【待人工审批系统升级提案 ({len(report.lessons)} 条 · PENDING_REVIEW)】")
            for ls in report.lessons[:5]:
                lines.append(
                    f"• [{ls.source_type} -> {ls.attribution_layer}] {ls.target_artifact}: {ls.diagnosis_zh[:90]}"
                )
        else:
            lines.append("")
            lines.append("【待审批提案】本期无新增异常归因提案。")
        return "\n".join(lines)

    async def build_telegram_review_html(self, period: ReviewPeriod = "7D") -> str:
        """Adapter wired into `/review [7d|30d|all]` command handler."""
        report = await self.generate_report(period=period, persist_lessons_and_outbox=False)
        return (
            f"📊 <b>美股 PA 双轨复盘报告 ({escape_html(report.period_label)} · {period})</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"{escape_html(report.summary_md)}"
        )

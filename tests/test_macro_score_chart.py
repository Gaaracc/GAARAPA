"""Unit tests for `/macro_chart` (0-Token US Equity Macro Score Trend Chart & History Store)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from src.core.clock import SimulatedClock
from src.core.event_bus import InProcessEventBus
from src.delivery.callbacks import AdminAuthGuard, CallbackRouter, InMemoryBotInteractionStore
from src.delivery.commands import AdminCommandRouter
from src.delivery.outbox_dispatcher import MuteController
from src.macro.models import MacroStateBoard
from src.macro.score_chart import (
    _build_gap_broken_series,
    _downsample_preserving_extrema,
    _find_true_gaps,
    build_macro_chart_caption,
    build_macro_timeline_card_html,
    extract_score_points,
    parse_macro_chart_window,
    render_macro_interactive_html,
    render_macro_regime_bar_chart,
    render_macro_score_trend_chart,
)
from src.macro.store import InMemoryMacroRepository, PostgreSQLMacroRepository

UTC = timezone.utc


def _make_scored_board(
    ts_utc: datetime,
    *,
    total: float,
    market: float = -3.0,
    fed: float = -4.5,
    events: float = -6.0,
    bias: str = "RISK_OFF",
) -> MacroStateBoard:
    return MacroStateBoard(
        board_scope="us_equity",
        snapshot_version=1,
        net_bias=bias,  # type: ignore[arg-type]
        dominant_narrative="测试宏观快照",
        updated_at_utc=ts_utc,
        analysis_meta={
            "quant_score": {
                "total_score": total,
                "market_score": market,
                "fed_score": fed,
                "events_score": events,
                "ai_calibration": 0.0,
            }
        },
    )


def test_parse_macro_chart_window_variants() -> None:
    d_def, lbl_def = parse_macro_chart_window("")
    assert d_def == timedelta(hours=72)
    assert "72" in lbl_def

    d_24, _ = parse_macro_chart_window("24h")
    assert d_24 == timedelta(hours=24)

    d_7d, lbl_7d = parse_macro_chart_window("7d")
    assert d_7d == timedelta(days=7)
    assert "7" in lbl_7d

    d_all, lbl_all = parse_macro_chart_window("all")
    assert d_all is None
    assert "全部" in lbl_all


async def test_pg_list_state_board_history_uses_typed_dynamic_sql() -> None:
    """Verify PostgreSQLMacroRepository.list_state_board_history avoids asyncpg NULL param traps."""
    t0 = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    executed: list[tuple[str, dict]] = []

    class _FakeResult:
        def fetchall(self):
            return [
                (2, "us_equity", 2, "RISK_OFF", "n2", [], {}, [], None, t0, {"quant_score": {"total_score": -6.9}}),
                (1, "us_equity", 1, "MIXED", "n1", [], {}, [], None, t0 - timedelta(hours=2), {"quant_score": {"total_score": -1.2}}),
            ]

    class _FakeSession:
        async def execute(self, stmt, params):
            executed.append((str(stmt), dict(params)))
            return _FakeResult()

    @asynccontextmanager
    async def _fake_sf():
        yield _FakeSession()

    repo = PostgreSQLMacroRepository(_fake_sf)  # type: ignore[arg-type]

    # Without since_utc
    hist_all = await repo.list_state_board_history("us_equity", since_utc=None, limit=100)
    assert len(hist_all) == 2
    assert hist_all[0].snapshot_version == 1 and hist_all[1].snapshot_version == 2
    sql1, params1 = executed[0]
    assert "IS NULL" not in sql1
    assert "since_utc" not in params1

    # With since_utc
    hist_win = await repo.list_state_board_history("us_equity", since_utc=t0 - timedelta(hours=24), limit=50)
    assert len(hist_win) == 2
    sql2, params2 = executed[1]
    assert "updated_at_utc >= :since_utc" in sql2
    assert params2["since_utc"] is not None


async def test_macro_chart_command_renders_png_and_aliases(tmp_path: Path) -> None:
    t0 = datetime(2026, 12, 5, 15, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    repo = InMemoryMacroRepository()

    # Include 1 legacy unscored board + 12 scored snapshots spanning 48 hours
    await repo.save_state_board(
        MacroStateBoard(
            board_scope="us_equity",
            snapshot_version=1,
            net_bias="NEUTRAL",
            dominant_narrative="legacy unscored",
            updated_at_utc=t0 - timedelta(hours=50),
            analysis_meta={},
        )
    )
    scores = [3.1, 2.4, 1.0, -0.5, -2.3, -4.1, -5.8, -6.9, -7.4, -6.2, -5.5, -6.9]
    for i, sc in enumerate(scores):
        ts = t0 - timedelta(hours=44 - i * 4)
        bias = "RISK_ON" if sc >= 2.2 else ("RISK_OFF" if sc <= -2.2 else "MIXED")
        await repo.save_state_board(
            _make_scored_board(
                ts,
                total=sc,
                market=max(-10.0, sc * 0.7),
                fed=-4.7,
                events=max(-10.0, sc * 1.2),
                bias=bias,
            )
        )

    auth = AdminAuthGuard(admin_chat_id=999111, clock=clock)
    bus = InProcessEventBus()
    router = AdminCommandRouter(
        auth=auth,
        event_bus=bus,
        mute_controller=MuteController(clock),
        clock=clock,
        macro_repo=repo,
        tz_name="Asia/Tokyo",
        chart_output_dir=tmp_path / "charts",
    )
    cb_router = CallbackRouter(
        auth=auth,
        store=InMemoryBotInteractionStore(),
        event_bus=bus,
        clock=clock,
        macro_chart_handler=router.handle_macro_chart_callback,
    )

    # Unauthorized user blocked on both command and callback
    unauth = await router.dispatch(12345, "/macro_chart", [])
    assert unauth.authorized is False
    unauth_cb = await cb_router.handle_callback(12345, "q0", "mch:72:BAR")
    assert unauth_cb.authorized is False

    # Default `/macro_chart` returns sleek dark-slate line chart PNG + 2-row inline buttons
    res = await router.dispatch(999111, "/macro_chart", [])
    assert res.authorized is True
    assert res.photo_path is not None
    png = Path(res.photo_path)
    assert png.exists() and png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert len(png.read_bytes()) > 15_000
    assert "-6.9分" in res.text_html
    assert "+3.1 → -6.9" in res.text_html
    assert "<i>" not in res.text_html
    assert len(res.text_html) <= 950
    assert res.buttons is not None and len(res.buttons) == 2
    assert res.buttons[0][0].callback_data == "mch:72:HTML"
    assert res.buttons[0][1].callback_data == "mch:72:TXT"
    assert res.buttons[0][2].callback_data == "mch:72:BAR"
    assert any(b.callback_data == "mch:24:LINE" for b in res.buttons[1])

    # Clicking [24h] switches the line chart photo in-place via CallbackRouter
    cb_line = await cb_router.handle_callback(999111, "q1", "mch:24:LINE")
    assert cb_line.authorized is True and cb_line.handled is True
    assert cb_line.edit_media_photo is True
    assert cb_line.photo_path is not None and Path(cb_line.photo_path).exists()
    assert cb_line.followup_html is not None and "近 24 小时" in cb_line.followup_html
    assert cb_line.locked_buttons is not None
    assert cb_line.locked_buttons[0][0].callback_data == "mch:24:HTML"

    # Clicking [📝 文字时间线] sends concise inflection timeline card
    cb_txt = await cb_router.handle_callback(999111, "q1b", "mch:72:TXT")
    assert cb_txt.authorized is True and cb_txt.handled is True
    assert cb_txt.followup_html is not None and "-6.9分" in cb_txt.followup_html

    # Clicking [📊 红绿柱图] renders 4:3 red/green bar + heatmap PNG
    cb_bar = await cb_router.handle_callback(999111, "q2", "mch:72:BAR")
    assert cb_bar.authorized is True and cb_bar.handled is True
    assert cb_bar.photo_path is not None
    bar_png = Path(cb_bar.photo_path)
    assert bar_png.exists() and bar_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert len(bar_png.read_bytes()) > 15_000
    assert cb_bar.followup_html is not None and len(cb_bar.followup_html) <= 950

    # Clicking [🌐 交互式网页版] renders zero-CDN self-contained interactive HTML
    cb_html = await cb_router.handle_callback(999111, "q3", "mch:72:HTML")
    assert cb_html.authorized is True and cb_html.handled is True
    assert cb_html.document_path is not None and cb_html.document_filename is not None
    html_file = Path(cb_html.document_path)
    assert html_file.exists()
    html_text = html_file.read_text(encoding="utf-8")
    assert "<!DOCTYPE html>" in html_text
    assert "<canvas id=\"c1\"" in html_text
    assert "let mode = 'line';" in html_text
    assert "https://" not in html_text  # 100% offline, zero external CDN dependencies

    # `/macro chart 24h`, `/macro_chart txt`, `/macro_chart bar`, `/macro_chart html` shortcuts work
    res_alias = await router.dispatch(999111, "/macro", ["chart", "24h"])
    assert res_alias.authorized is True and res_alias.photo_path is not None and "近 24 小时" in res_alias.text_html

    res_txt_dir = await router.dispatch(999111, "/macro_chart", ["txt", "72h"])
    assert res_txt_dir.authorized is True and res_txt_dir.photo_path is None and "-6.9分" in res_txt_dir.text_html

    res_bar_dir = await router.dispatch(999111, "/macro_chart", ["bar", "24h"])
    assert res_bar_dir.authorized is True and res_bar_dir.photo_path is not None and Path(res_bar_dir.photo_path).exists()

    res_html_dir = await router.dispatch(999111, "/macro_chart", ["html", "72h"])
    assert res_html_dir.authorized is True and res_html_dir.document_path is not None and Path(res_html_dir.document_path).exists()

    # High-density downsampling (>200 points) & 1-point edge cases render cleanly across all views
    dense_boards = [
        _make_scored_board(t0 - timedelta(minutes=10 * (240 - k)), total=-5.0 + (k % 11) - 2.0)
        for k in range(240)
    ]
    dense_pts = extract_score_points(dense_boards)
    dense_out = render_macro_score_trend_chart(dense_pts, tmp_path / "dense.png", tz_name="Asia/Tokyo")
    assert dense_out.exists() and dense_out.stat().st_size > 10_000
    bar_out = render_macro_regime_bar_chart(dense_pts, tmp_path / "dense_bar.png", tz_name="Asia/Tokyo")
    assert bar_out.exists() and bar_out.stat().st_size > 15_000
    html_out = render_macro_interactive_html(dense_pts, tmp_path / "dense.html", tz_name="Asia/Tokyo")
    assert html_out.exists() and html_out.stat().st_size > 5_000

    single_out = render_macro_score_trend_chart(dense_pts[:1], tmp_path / "single.png", tz_name="Asia/Tokyo")
    assert single_out.exists() and single_out.stat().st_size > 5_000
    single_bar = render_macro_regime_bar_chart(dense_pts[:1], tmp_path / "single_bar.png", tz_name="Asia/Tokyo")
    assert single_bar.exists() and single_bar.stat().st_size > 5_000
    single_tl = build_macro_timeline_card_html(dense_pts[:1], tz_name="Asia/Tokyo")
    assert "1 快照" in single_tl
    cap_single = build_macro_chart_caption(dense_pts[:1], tz_name="Asia/Tokyo")
    assert "1 个快照" in cap_single


def test_downsample_and_gap_break_preserve_offline_gap_and_cliff(tmp_path: Path) -> None:
    """Replicate 18h offline gap + 2-min cliff: 72h downsampled & 24h raw must preserve exact shape."""
    tz = ZoneInfo("Asia/Tokyo")
    start_utc = datetime(2026, 12, 2, 16, 0, tzinfo=UTC)  # 12-03 01:00 JST
    boards: list[MacroStateBoard] = []

    # 500 continuous snapshots every 6 minutes (~50h active) -> ends 12-05 02:54 JST
    for k in range(500):
        ts = start_utc + timedelta(minutes=6 * k)
        boards.append(
            _make_scored_board(
                ts,
                total=3.0 + (k % 14) * 0.1,
                market=4.2,
                fed=-4.7,
                events=8.0,
                bias="RISK_ON",
            )
        )

    pre_gap_ts = boards[-1].updated_at_utc
    # 18-hour offline gap (bot stopped overnight / daytime)
    restart_pre_cliff_ts = pre_gap_ts + timedelta(hours=18)
    boards.append(
        _make_scored_board(
            restart_pre_cliff_ts,
            total=3.0,
            market=4.2,
            fed=-4.7,
            events=8.0,
            bias="RISK_ON",
        )
    )
    # 2 minutes later: sharp sync cliff (+3.0 -> -6.8)
    cliff_ts = restart_pre_cliff_ts + timedelta(minutes=2)
    boards.append(
        _make_scored_board(
            cliff_ts,
            total=-6.8,
            market=-5.0,
            fed=-4.7,
            events=-10.0,
            bias="RISK_OFF",
        )
    )
    # 40 subsequent snapshots every 6 minutes around -6.8
    for k in range(1, 41):
        ts = cliff_ts + timedelta(minutes=6 * k)
        boards.append(
            _make_scored_board(
                ts,
                total=-6.8 - (k % 2) * 0.1,
                market=-5.0,
                fed=-4.7,
                events=-10.0,
                bias="RISK_OFF",
            )
        )

    pts = extract_score_points(boards)
    true_gaps = _find_true_gaps(pts, gap_hours=2.0)
    assert true_gaps == {(pre_gap_ts, restart_pre_cliff_ts)}

    sampled = _downsample_preserving_extrema(pts, max_points=180, gap_hours=2.0, jump_threshold=0.8)
    sampled_ts = {p.updated_at_utc for p in sampled}
    assert pre_gap_ts in sampled_ts
    assert restart_pre_cliff_ts in sampled_ts
    assert cliff_ts in sampled_ts

    _, totals, _, _, _, gaps, isolated = _build_gap_broken_series(sampled, tz=tz, true_gaps=true_gaps)
    assert len(gaps) == 1
    assert int(np.sum(np.isnan(totals))) == 1
    assert isolated == []

    # Render both 72h (downsampled) and 24h (raw) charts cleanly
    out_72h = render_macro_score_trend_chart(pts, tmp_path / "gap_72h.png", tz_name="Asia/Tokyo", window_label="近 72 小时")
    assert out_72h.exists() and out_72h.stat().st_size > 15_000

    cutoff_24h = pts[-1].updated_at_utc - timedelta(hours=24)
    pts_24h = [p for p in pts if p.updated_at_utc >= cutoff_24h]
    out_24h = render_macro_score_trend_chart(pts_24h, tmp_path / "gap_24h.png", tz_name="Asia/Tokyo", window_label="近 24 小时")
    assert out_24h.exists() and out_24h.stat().st_size > 15_000


def test_30d_continuous_downsampling_does_not_create_false_gaps() -> None:
    """Continuous 30d history downsampled to ~4h spacing must NOT trigger false NaN gap breaks."""
    tz = ZoneInfo("Asia/Tokyo")
    t0 = datetime(2026, 11, 5, 0, 0, tzinfo=UTC)
    boards = [
        _make_scored_board(
            t0 + timedelta(minutes=30 * k),
            total=float(np.sin(k / 60.0) * 5.0),
            market=2.0,
            fed=-3.0,
            events=1.0,
        )
        for k in range(30 * 48)  # 1440 continuous points (every 30 min)
    ]
    pts = extract_score_points(boards)
    true_gaps = _find_true_gaps(pts, gap_hours=2.0)
    assert true_gaps == set()

    sampled = _downsample_preserving_extrema(pts, max_points=180, gap_hours=2.0)
    _, totals, _, _, _, gaps, isolated = _build_gap_broken_series(sampled, tz=tz, true_gaps=true_gaps)
    assert gaps == []
    assert int(np.sum(np.isnan(totals))) == 0
    assert isolated == []


def test_interactive_html_preserves_full_narrative_and_key_drivers(tmp_path: Path) -> None:
    """Ensure full 240-char dominant_narrative and key_drivers are preserved without 140-char clipping."""
    long_narr = (
        "市场目前处于紧缩预期与地缘风险双重压制下的Risk-Off周期。"
        "T0锚点明确显示美联储年内最后一次会议仍将维持强硬立场，叠加中东供应紧张带来的能源通胀担忧，流动性环境持续恶化。"
        "盘面上SMH显著破位，表明资金正在进行避险切换，机构空头头寸的历史高位证实市场对估值重估的共识。"
        "尽管个别科技龙头仍有回购托底，但短线反弹仍应以逢高防御为主。"
    )
    assert len(long_narr) > 160
    t0 = datetime(2026, 12, 6, 9, 57, tzinfo=UTC)
    board = MacroStateBoard(
        board_scope="us_equity",
        snapshot_version=1387,
        net_bias="RISK_OFF",
        dominant_narrative=long_narr,
        key_drivers=[{"summary_zh": "SMH 放量跌破 20 日线，半导体领跌拖累纳指"}],
        updated_at_utc=t0,
        analysis_meta={
            "quant_score": {
                "total_score": -4.0,
                "market_score": -5.0,
                "fed_score": -4.7,
                "events_score": -2.1,
            }
        },
    )
    pts = extract_score_points([board])
    assert pts[0].dominant_narrative == long_narr
    assert pts[0].key_drivers == ("SMH 放量跌破 20 日线，半导体领跌拖累纳指",)

    html_out = render_macro_interactive_html(pts, tmp_path / "full_narr.html", tz_name="Asia/Tokyo")
    html_text = html_out.read_text(encoding="utf-8")
    assert long_narr in html_text
    assert "SMH 放量跌破 20 日线，半导体领跌拖累纳指" in html_text



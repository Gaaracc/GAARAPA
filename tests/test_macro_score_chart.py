"""Unit tests for `/macro_chart` (0-Token US Equity Macro Score Trend Chart & History Store)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from src.core.clock import SimulatedClock
from src.core.event_bus import InProcessEventBus
from src.delivery.callbacks import AdminAuthGuard
from src.delivery.commands import AdminCommandRouter
from src.delivery.outbox_dispatcher import MuteController
from src.macro.models import MacroStateBoard
from src.macro.score_chart import (
    _build_gap_broken_series,
    _downsample_preserving_extrema,
    _find_true_gaps,
    build_macro_chart_caption,
    extract_score_points,
    parse_macro_chart_window,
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
    router = AdminCommandRouter(
        auth=auth,
        event_bus=InProcessEventBus(),
        mute_controller=MuteController(clock),
        clock=clock,
        macro_repo=repo,
        tz_name="Asia/Tokyo",
        chart_output_dir=tmp_path / "charts",
    )

    # Unauthorized user blocked
    unauth = await router.dispatch(12345, "/macro_chart", [])
    assert unauth.authorized is False

    # `/macro_chart` default 72h renders valid PNG + crisp caption
    res = await router.dispatch(999111, "/macro_chart", [])
    assert res.authorized is True
    assert res.photo_path is not None
    png = Path(res.photo_path)
    assert png.exists()
    raw_bytes = png.read_bytes()
    assert raw_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(raw_bytes) > 10_000
    assert "-6.9分" in res.text_html
    assert "+3.1 → -6.9" in res.text_html
    assert "<i>" not in res.text_html
    assert len(res.text_html) <= 950

    # `/macro chart 24h` alias works identically
    res_alias = await router.dispatch(999111, "/macro", ["chart", "24h"])
    assert res_alias.authorized is True
    assert res_alias.photo_path is not None and Path(res_alias.photo_path).exists()
    assert "近 24 小时" in res_alias.text_html

    # High-density downsampling (>200 points) & 1-point edge case both render cleanly
    dense_boards = [
        _make_scored_board(t0 - timedelta(minutes=10 * (240 - k)), total=-5.0 + (k % 11) - 2.0)
        for k in range(240)
    ]
    dense_pts = extract_score_points(dense_boards)
    dense_out = render_macro_score_trend_chart(dense_pts, tmp_path / "dense.png", tz_name="Asia/Tokyo")
    assert dense_out.exists() and dense_out.stat().st_size > 10_000

    single_out = render_macro_score_trend_chart(dense_pts[:1], tmp_path / "single.png", tz_name="Asia/Tokyo")
    assert single_out.exists() and single_out.stat().st_size > 5_000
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


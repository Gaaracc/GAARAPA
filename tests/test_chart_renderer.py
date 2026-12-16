"""Unit tests for the Al Brooks Chart Renderer (V3.0 M1 Deterministic Base + Clean Vision Input)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from src.bpa_engine import analyze_bpa_structure
from src.chart_renderer import (
    render_clean_vision_charts,
    render_three_scale_charts,
    should_plot_pb50,
)
from src.market_data import generate_poc1_golden_cases


def test_render_three_scale_charts_outputs_valid_pngs(tmp_path: Path) -> None:
    meta, df_htf, df_ltf = generate_poc1_golden_cases()[3]  # Head & Shoulders case
    snap = analyze_bpa_structure(df_htf, df_ltf, "SPY")
    paths = render_three_scale_charts(df_htf, df_ltf, snap, tmp_path, case_id=meta.case_id)

    assert set(paths.keys()) == {"macro", "context", "micro", "combined"}
    for key, p in paths.items():
        assert p.exists(), f"Missing {key} chart at {p}"
        with Image.open(p) as img:
            w, h = img.size
            assert w >= 1000 and h >= 500, f"Chart {key} unexpectedly small: {w}x{h}"


def test_should_plot_pb50_is_strictly_on_demand() -> None:
    """50% PB line must only render during an active pullback within 2.5 ATR (never in TR)."""
    cases = {meta.case_id: (meta, htf, ltf) for meta, htf, ltf in generate_poc1_golden_cases()}
    _, h9, l9 = cases["case_09_trap_tr_midline_chop"]
    snap_tr = analyze_bpa_structure(h9, l9, "SPY")
    assert snap_tr.ltf_market_cycle == "TRADING_RANGE"
    assert should_plot_pb50(snap_tr) is False

    snap_near = snap_tr.model_copy(
        update={
            "ltf_market_cycle": "BROAD_BULL_CHANNEL",
            "pullback_bars_count": 4,
            "current_price": 100.0,
            "atr_20_ltf": 1.0,
            "pb_50_price": 99.0,
        }
    )
    assert should_plot_pb50(snap_near) is True

    snap_far = snap_near.model_copy(update={"pb_50_price": 95.0})
    assert should_plot_pb50(snap_far) is False

    snap_no_pb = snap_near.model_copy(update={"pullback_bars_count": 0})
    assert should_plot_pb50(snap_no_pb) is False


def test_render_clean_vision_charts_outputs_unbiased_pngs(tmp_path: Path) -> None:
    """Unbiased clean vision input charts render cleanly with B-k relative coordinates."""
    cases = {meta.case_id: (meta, htf, ltf) for meta, htf, ltf in generate_poc1_golden_cases()}
    _, df_htf, df_ltf = cases["case_03_wide_hl_double_bottom"]
    snap = analyze_bpa_structure(df_htf, df_ltf, "ES")

    clean_paths = render_clean_vision_charts(
        df_1w=df_htf,
        df_1d=df_htf,
        df_1h=df_ltf,
        snapshot_1d=snap,
        snapshot_1h=snap,
        output_dir=tmp_path / "clean",
        case_id="es_test",
    )
    assert set(clean_paths.keys()) == {"1w_macro", "1d_ctx", "1h_drill"}
    for p in clean_paths.values():
        assert p.exists() and p.stat().st_size > 10_240

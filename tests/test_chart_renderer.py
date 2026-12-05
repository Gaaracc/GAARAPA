"""Unit tests for the Three-Scale Chart Pyramid Renderer."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from src.bpa_engine import analyze_bpa_structure
from src.chart_renderer import render_three_scale_charts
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

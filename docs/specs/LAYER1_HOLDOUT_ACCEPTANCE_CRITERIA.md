# Layer-1 Deterministic PA Holdout Acceptance Criteria (Frozen Pre-Annotation)

> **Purpose**: Formal pass/fail contract committed **BEFORE** labeling or evaluating the 25–30 unseen real-market holdout sample set (preventing post-hoc threshold or metric shopping).
> **Scope**: Layer-1 deterministic geometry, market-cycle classification, causal ZigZag, gap detection, and Layer-3 risk-control handoff (`BPA-NEV-003`). The AI Pass-1/Pass-2 layer remains **FROZEN** until Layer-1 passes every gate below.

---

## 1. Holdout Dataset Construction Rules (25–30 Unseen Charts)

1. **Zero Overlap / Time Independence**:
   - None of the 25–30 holdout charts may overlap in `(symbol, timeframe, date_window)` with any chart used during tuning (the 10 POC-1 golden cases, the synthetic TSLA 140-bar case, or the live TSLA 2026-12-16 chart).
   - Must draw from distinct calendar windows and instruments:
     - `ES=F` and `NQ=F` on both `1D` and `1H`
     - High-volatility US equities & core ETFs (e.g., `NVDA`, `META`, `AMD`, `COIN`, `PLTR`, `AAPL`, `MSFT`, `AMZN`, `SPY`, `QQQ`, `IWM`, `TLT`, `GLD`)
2. **Mandatory Adversarial Coverage**:
   - At least **2** sharp V-reversals / inverted-V reversals (must NOT be classified as `TRADING_RANGE`)
   - At least **2** post-gap breakout consolidations / Breakout Pullbacks (must preserve pre-breakout TR edge or major gap)
   - At least **2** tight-noise coincidental double tops/bottoms (must NOT emit directional `DEVELOPING`/`CONFIRMED` reversal)
   - At least **2** expanding trading ranges / range-top rejections
   - At least **2** strong tight trends with deep pullbacks (must NOT be misclassified as `TRADING_RANGE`)
3. **Human-First Blind Labeling Protocol**:
   - Render bare, unannotated OHLC + EMA20 charts first — **zero** engine outputs shown during labeling.
   - Each sample record in `tests/fixtures/holdout_manifest.yaml` specifies:
     - `primary_cycle`: human's primary `MarketCycle` (or `UNCERTAIN`)
     - `acceptable_cycles`: list of acceptable alternative `MarketCycle` labels (recognizing legitimate PA ambiguity)
     - `key_range_low` / `key_range_high` (when in TR)
     - `must_have_objects`: required facts/structures (e.g. major unfilled gap, prior TR edge)
     - `must_not_have_objects`: forbidden false outputs (e.g. `BULLISH_DB_CONFIRMED`, `TRADING_RANGE` on V-reversal)
   - **Intra-rater human baseline**: Re-label a blind subset of 8–10 charts on a separate pass to measure human self-consistency (`H_self`); code targets are evaluated honestly relative to `H_self`.

---

## 2. Frozen Quantitative Pass/Fail Gates (Always Reported as `k / N`)

| Gate ID | Metric | Pass Criterion (on Holdout `N = 25..30`) | Rationale |
|---|---|---|---|
| **G1** | Acceptable-set Cycle Accuracy | `hits / N >= 85%` (e.g. `>= 26 / 30`, or `>= 22 / 25`), AND every miss audited individually | Measures real unseen-chart structural accuracy while respecting PA ambiguity |
| **G2** | `cycle_uncertain` Share Upper Bound | `uncertain / N <= 25%` (e.g. `<= 7 / 30`) | Prevents the engine from degenerating into constant conservative fallback |
| **G3** | Non-Uncertain Stability under Wider Start Shifts (`±5`, `±8` bars) | `flips / N_certain <= 10%` (e.g. `<= 2 / 23`) | Non-tautological check that `cycle_uncertain` actually separates genuinely stable charts from boundary charts |
| **G4** | Non-Uncertain Stability under Endpoint Shifts (`-1`, `-2` bars) | `flips / N_certain <= 10%` (e.g. `<= 2 / 23`) | Verifies labels don't thrash every time a new daily/hourly bar closes |
| **G5** | Decision-Level `BPA-NEV-003` Flip Rate under `±20%` Threshold Perturbation | For EVERY parameter in `EngineThresholds`: `nev003_flips / N <= 5%` (e.g. `<= 1 / 25` or `<= 1 / 30`) | Ensures risk-control decisions are robust to parameter uncertainty |
| **G6** | Must-Not-Have Violation Rate (False Positives) | `0 / N` (`0.0%`) on forbidden directional reversals (`BULLISH_DB_DEVELOPING_OR_CONFIRMED` at TR top, `CANDIDATE` leaking into Pass-2 prompt) | Zero-tolerance precision priority (V3.1 Rule R8) |
| **G7** | Threshold Plumbing & Ablation Audit | Every active threshold in `EngineThresholds` must fire independently (`>= 1` hit on extreme `×0.3/×3` or synthetic unit test); any `or`-paired thresholds (`tr_overlap_min` vs `tr_pullback_min`) must pass ablation proving non-zero marginal utility or be simplified/merged | Eliminates dead or redundant magic numbers |
| **G8** | End-to-End Safety on `UNCERTAIN` & `atr_warmup` | `0` runtime/Pydantic errors across full `/analyze` pipeline; `cycle_uncertain=True` NEVER relaxes R:R or bypasses `BPA-NEV-003` | Guarantees uncertainty degrades strictly toward safety |

---

## 3. Freeze & Promotion Rule

- Only after **G1–G8 ALL PASS** on the frozen unseen holdout set may `fix/pa-v31-layer1-hardening` be merged into `main` and AI-layer (Pass-1/Pass-2 / M4) evaluation resume.
- If any gate fails, the failing charts are analyzed individually **without** tuning thresholds to overfit the holdout set (structural fixes only, documented in git commit history).

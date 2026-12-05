-- 002_macro_board_analysis_meta.sql
-- Additive JSONB column on TBL-04 (`macro_state_snapshots`) to store
-- AI rolling macro commentary metadata (delta since previous snapshot,
-- sector implications, trading guidance, model name & latency) without
-- breaking DD-F01 `dominant_narrative <= 280` or `key_drivers <= 5` invariants.

ALTER TABLE macro_state_snapshots
    ADD COLUMN IF NOT EXISTS analysis_meta_json JSONB NOT NULL DEFAULT '{}'::jsonb;

-- =============================================================================
-- Migration 001: V2.2.1 Production Hardened Core Schema (TBL-01 .. TBL-15)
-- Target Engine: PostgreSQL 16+ (TIMESTAMPTZ, JSONB + GIN, Partial Unique Indexes)
-- Reference: docs/specs/00_README_SPEC_INDEX.md & detail/DD_F01..DD_F10.md
-- =============================================================================

-- TBL-01: 数据库结构版本台账
CREATE TABLE IF NOT EXISTS schema_migrations (
    version         INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    checksum_sha256 TEXT NOT NULL,
    applied_at_utc  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- TBL-02: 电报原始消息流水表 (F01)
CREATE TABLE IF NOT EXISTS tg_raw_messages (
    id                   BIGSERIAL PRIMARY KEY,
    channel_id           TEXT NOT NULL,
    channel_alias        TEXT NOT NULL,
    message_id           BIGINT NOT NULL,
    published_at_utc     TIMESTAMPTZ NOT NULL,
    raw_text             TEXT NOT NULL,
    normalized_text      TEXT NOT NULL,
    content_sha256       TEXT NOT NULL,
    simhash_64           BIGINT NOT NULL DEFAULT 0,
    entity_sig           TEXT,
    filter_status        TEXT NOT NULL CHECK (
        filter_status IN (
            'PASSED', 'DROPPED_AD', 'DROPPED_IRRELEVANT',
            'MERGED_DUP', 'DROPPED_RATE_LIMIT', 'DROPPED_INJECTION'
        )
    ),
    merged_into_event_id BIGINT,
    created_at_utc       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_tg_raw_channel_msg UNIQUE (channel_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_tg_raw_hash_time ON tg_raw_messages (content_sha256, created_at_utc DESC);
CREATE INDEX IF NOT EXISTS idx_tg_raw_created ON tg_raw_messages (created_at_utc DESC);

-- TBL-03: 结构化宏观事件台账 (F01)
CREATE TABLE IF NOT EXISTS macro_events (
    id                   BIGSERIAL PRIMARY KEY,
    first_raw_msg_id     BIGINT NOT NULL REFERENCES tg_raw_messages(id) ON DELETE RESTRICT,
    is_market_relevant   BOOLEAN NOT NULL DEFAULT FALSE,
    asset_classes_json   JSONB NOT NULL DEFAULT '[]'::jsonb,
    symbols_json         JSONB NOT NULL DEFAULT '[]'::jsonb,
    sectors_json         JSONB NOT NULL DEFAULT '[]'::jsonb,
    event_type           TEXT NOT NULL,
    direction_json       JSONB NOT NULL DEFAULT '{}'::jsonb,
    impact_score         INTEGER NOT NULL DEFAULT 1 CHECK (impact_score BETWEEN 1 AND 5),
    corroboration_count  INTEGER NOT NULL DEFAULT 1 CHECK (corroboration_count >= 1),
    weighted_confidence  DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    concise_summary_zh   TEXT NOT NULL,
    expires_at_utc       TIMESTAMPTZ NOT NULL,
    is_expired           BOOLEAN NOT NULL DEFAULT FALSE,
    ext_meta_json        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at_utc       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_macro_exp_imp ON macro_events (is_expired, expires_at_utc, impact_score DESC);
CREATE INDEX IF NOT EXISTS idx_macro_symbols_gin ON macro_events USING GIN (symbols_json);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'fk_tg_raw_merged_event'
    ) THEN
        ALTER TABLE tg_raw_messages
            ADD CONSTRAINT fk_tg_raw_merged_event
            FOREIGN KEY (merged_into_event_id) REFERENCES macro_events(id) ON DELETE SET NULL;
    END IF;
END
$$;

-- TBL-04: 美股宏观状态板快照表 (F01)
CREATE TABLE IF NOT EXISTS macro_state_snapshots (
    id                     BIGSERIAL PRIMARY KEY,
    board_scope            TEXT NOT NULL,
    snapshot_version       INTEGER NOT NULL,
    net_bias               TEXT NOT NULL CHECK (
        net_bias IN ('RISK_ON', 'RISK_OFF', 'NEUTRAL', 'MIXED', 'EVENT_PENDING')
    ),
    dominant_narrative     TEXT NOT NULL,
    key_drivers_json       JSONB NOT NULL DEFAULT '[]'::jsonb,
    sector_bias_json       JSONB NOT NULL DEFAULT '{}'::jsonb,
    active_event_ids_json  JSONB NOT NULL DEFAULT '[]'::jsonb,
    last_high_impact_at_utc TIMESTAMPTZ,
    updated_at_utc         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_msb_scope_version UNIQUE (board_scope, snapshot_version)
);
CREATE INDEX IF NOT EXISTS idx_msb_scope_time ON macro_state_snapshots (board_scope, updated_at_utc DESC);

-- TBL-05: 重大宏观风险静音窗表 (F01)
CREATE TABLE IF NOT EXISTS upcoming_risk_windows (
    id                   BIGSERIAL PRIMARY KEY,
    macro_event_id       BIGINT REFERENCES macro_events(id) ON DELETE SET NULL,
    event_name           TEXT NOT NULL,
    start_utc            TIMESTAMPTZ NOT NULL,
    end_utc              TIMESTAMPTZ NOT NULL,
    affected_assets_json JSONB NOT NULL DEFAULT '["us_equity"]'::jsonb,
    severity             TEXT NOT NULL CHECK (severity IN ('HIGH', 'EXTREME')),
    source               TEXT NOT NULL DEFAULT 'TELEGRAM' CHECK (source IN ('TELEGRAM', 'CALENDAR')),
    created_at_utc       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_risk_window_order CHECK (end_utc > start_utc)
);
CREATE INDEX IF NOT EXISTS idx_risk_win_range ON upcoming_risk_windows (start_utc, end_utc);

-- TBL-06: 标的同步与扫描状态表 (F02 / F03)
CREATE TABLE IF NOT EXISTS instruments_state (
    symbol                   TEXT PRIMARY KEY,
    is_etf                   BOOLEAN NOT NULL DEFAULT FALSE,
    sector                   TEXT NOT NULL DEFAULT 'OTHER',
    last_1w_close_utc        TIMESTAMPTZ,
    last_1d_close_utc        TIMESTAMPTZ,
    last_1h_close_utc        TIMESTAMPTZ,
    data_health              TEXT NOT NULL DEFAULT 'INIT' CHECK (
        data_health IN ('INIT', 'HEALTHY', 'STALE', 'ERROR')
    ),
    stage1_status            TEXT NOT NULL DEFAULT 'IDLE' CHECK (
        stage1_status IN ('IDLE', 'CANDIDATE_ACTIVE', 'BLOCKED_EARNINGS', 'BLOCKED_TRAP')
    ),
    stage1_anchors_json      JSONB,
    last_scan_cooldown_until TIMESTAMPTZ,
    updated_at_utc           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- TBL-07: 美股个股财报日历表 (F02)
CREATE TABLE IF NOT EXISTS earnings_calendar (
    symbol           TEXT NOT NULL,
    earnings_date_et DATE NOT NULL,
    timing           TEXT NOT NULL DEFAULT 'UNKNOWN' CHECK (timing IN ('BMO', 'AMC', 'TNS', 'UNKNOWN')),
    eps_estimate     DOUBLE PRECISION,
    source           TEXT NOT NULL DEFAULT 'finnhub',
    synced_at_utc    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (symbol, earnings_date_et)
);
CREATE INDEX IF NOT EXISTS idx_earn_date ON earnings_calendar (earnings_date_et);

-- TBL-08: 全链路分析 Trace 台账 (F03 - F06)
CREATE TABLE IF NOT EXISTS analysis_runs (
    run_id                  TEXT PRIMARY KEY,
    symbol                  TEXT NOT NULL,
    trigger_source          TEXT NOT NULL CHECK (
        trigger_source IN ('SCHEDULE_1D', 'SCHEDULE_1H', 'MACRO_SURGE', 'MANUAL_CMD')
    ),
    trigger_stage           TEXT NOT NULL CHECK (
        trigger_stage IN ('STAGE1_ONLY', 'STAGE2_1H_DRILL')
    ),
    bar_close_utc           TIMESTAMPTZ NOT NULL,
    snapshot_json           JSONB NOT NULL,
    chart_paths_json        JSONB NOT NULL DEFAULT '{}'::jsonb,
    selected_card_ids_json  JSONB NOT NULL DEFAULT '[]'::jsonb,
    pa_attempts_json        JSONB NOT NULL DEFAULT '[]'::jsonb,
    frozen_pa_json          JSONB,
    frozen_pa_sha256        TEXT,
    macro_review_json       JSONB,
    final_decision          TEXT NOT NULL DEFAULT 'PENDING' CHECK (
        final_decision IN (
            'PENDING', 'NO_TRADE', 'CIRCUIT_BROKEN',
            'APPROVE_FULL', 'APPROVE_REDUCED', 'WAIT', 'VETO'
        )
    ),
    ext_meta_json           JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at_utc          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_run_sym_time ON analysis_runs (symbol, created_at_utc DESC);
-- 持久化防重锁：杜绝重启补拉与多源同分钟并发碰撞（仅手动命令豁免）
CREATE UNIQUE INDEX IF NOT EXISTS uq_analysis_runs_auto_dedup
    ON analysis_runs (symbol, trigger_stage, bar_close_utc)
    WHERE trigger_source <> 'MANUAL_CMD';

-- TBL-09: 开仓建议与 VETO 影子单台账 (F06 / F07 / F09)
CREATE TABLE IF NOT EXISTS pa_recommendations (
    rec_id                     BIGSERIAL PRIMARY KEY,
    run_id                     TEXT NOT NULL UNIQUE REFERENCES analysis_runs(run_id) ON DELETE RESTRICT,
    symbol                     TEXT NOT NULL,
    direction                  TEXT NOT NULL CHECK (direction IN ('LONG', 'SHORT')),
    execution_timeframe        TEXT NOT NULL CHECK (execution_timeframe IN ('1D', '1H')),
    setup_name                 TEXT NOT NULL,
    entry_zone_low             DOUBLE PRECISION NOT NULL,
    entry_zone_high            DOUBLE PRECISION NOT NULL,
    entry_ref_price            DOUBLE PRECISION NOT NULL,
    initial_invalidation_level DOUBLE PRECISION NOT NULL,
    magnet_target_1            DOUBLE PRECISION NOT NULL,
    computed_net_rr            DOUBLE PRECISION NOT NULL,
    verdict                    TEXT NOT NULL CHECK (
        verdict IN ('APPROVE_FULL', 'APPROVE_REDUCED', 'WAIT', 'VETO')
    ),
    suggested_size_factor      DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    macro_alignment            TEXT NOT NULL CHECK (
        macro_alignment IN ('ALIGNED', 'NEUTRAL', 'CONFLICT_MINOR', 'CONFLICT_MAJOR')
    ),
    is_shadow                  BOOLEAN NOT NULL DEFAULT FALSE,
    cited_cards_json           JSONB NOT NULL DEFAULT '[]'::jsonb,
    da_reasons_json            JSONB NOT NULL DEFAULT '[]'::jsonb,
    user_feedback              TEXT NOT NULL DEFAULT 'UNRESPONDED' CHECK (
        user_feedback IN ('UNRESPONDED', 'ENTERED', 'SKIPPED', 'FALSE_SIGNAL')
    ),
    user_feedback_note         TEXT,
    inferred_fill_status       TEXT NOT NULL DEFAULT 'PENDING' CHECK (
        inferred_fill_status IN (
            'PENDING', 'INFERRED_FILLED', 'INFERRED_MISSED_RUNAWAY',
            'INFERRED_FRONT_INVALIDATED', 'INFERRED_EXPIRED'
        )
    ),
    inferred_fill_time_utc     TIMESTAMPTZ,
    inferred_fill_price        DOUBLE PRECISION,
    missed_click_reminded      BOOLEAN NOT NULL DEFAULT FALSE,
    tg_message_id              BIGINT,
    ext_meta_json              JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at_utc             TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_rec_sym_time ON pa_recommendations (symbol, created_at_utc DESC);
CREATE INDEX IF NOT EXISTS idx_rec_verdict ON pa_recommendations (verdict, is_shadow);
CREATE INDEX IF NOT EXISTS idx_rec_cited_cards_gin ON pa_recommendations USING GIN (cited_cards_json);

-- TBL-10: 已入场持仓结构监控台账 (F08)
CREATE TABLE IF NOT EXISTS tracked_positions (
    position_id                BIGSERIAL PRIMARY KEY,
    rec_id                     BIGINT NOT NULL UNIQUE REFERENCES pa_recommendations(rec_id) ON DELETE RESTRICT,
    symbol                     TEXT NOT NULL,
    direction                  TEXT NOT NULL CHECK (direction IN ('LONG', 'SHORT')),
    monitor_timeframe          TEXT NOT NULL CHECK (monitor_timeframe IN ('1H', '1D')),
    entry_ref_price            DOUBLE PRECISION NOT NULL,
    actual_entry_price         DOUBLE PRECISION,
    initial_invalidation_level DOUBLE PRECISION NOT NULL,
    current_major_swing_level  DOUBLE PRECISION NOT NULL,
    signal_bar_extreme         DOUBLE PRECISION NOT NULL,
    origin_setup_type          TEXT NOT NULL,
    origin_card_ids_json       JSONB NOT NULL DEFAULT '[]'::jsonb,
    stop_zone_touch_count      INTEGER NOT NULL DEFAULT 0,
    bars_since_entry           INTEGER NOT NULL DEFAULT 0,
    status                     TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (
        status IN ('ACTIVE', 'CLOSED', 'ARCHIVED')
    ),
    entered_at_utc             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    closed_at_utc              TIMESTAMPTZ,
    last_checked_bar_utc       TIMESTAMPTZ,
    ext_meta_json              JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_pos_status_sym ON tracked_positions (status, symbol);

-- TBL-11: 结构失效预警推送记录表 (F08 / F09)
CREATE TABLE IF NOT EXISTS invalidation_alerts (
    alert_id              BIGSERIAL PRIMARY KEY,
    position_id           BIGINT NOT NULL REFERENCES tracked_positions(position_id) ON DELETE RESTRICT,
    inv_rule_id           TEXT NOT NULL,
    severity              TEXT NOT NULL CHECK (severity IN ('YELLOW', 'ORANGE', 'RED')),
    trigger_timeframe     TEXT NOT NULL CHECK (trigger_timeframe IN ('1H', '1D', 'MACRO', 'EARNINGS')),
    trigger_bar_close_utc TIMESTAMPTZ NOT NULL,
    trigger_price         DOUBLE PRECISION NOT NULL,
    evidence_zh           TEXT NOT NULL,
    cited_cards_json      JSONB NOT NULL DEFAULT '[]'::jsonb,
    chart_path            TEXT,
    user_ack              TEXT NOT NULL DEFAULT 'NONE' CHECK (
        user_ack IN ('NONE', 'CLOSED', 'HOLD_WATCH', 'FALSE_ALERT')
    ),
    tg_message_id         BIGINT,
    created_at_utc        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_inv_alert_dedup UNIQUE (position_id, inv_rule_id, severity, trigger_bar_close_utc)
);
CREATE INDEX IF NOT EXISTS idx_inv_pos_rule_time
    ON invalidation_alerts (position_id, inv_rule_id, created_at_utc DESC);

-- TBL-12: 建议后 5/10/20 交易日双轨 MFE/MAE 统计表 (F09)
CREATE TABLE IF NOT EXISTS mfe_mae_records (
    rec_id                    BIGINT NOT NULL REFERENCES pa_recommendations(rec_id) ON DELETE RESTRICT,
    horizon_days              INTEGER NOT NULL CHECK (horizon_days IN (5, 10, 20)),
    inferred_fill_status      TEXT NOT NULL,
    user_feedback_snapshot    TEXT NOT NULL,
    start_trade_date_et       DATE NOT NULL,
    end_trade_date_et         DATE NOT NULL,
    entry_ref_price           DOUBLE PRECISION NOT NULL,
    risk_unit_price           DOUBLE PRECISION NOT NULL CHECK (risk_unit_price > 0),
    mfe_price                 DOUBLE PRECISION NOT NULL,
    mae_price                 DOUBLE PRECISION NOT NULL,
    mfe_pct                   DOUBLE PRECISION NOT NULL CHECK (mfe_pct >= 0),
    mae_pct                   DOUBLE PRECISION NOT NULL CHECK (mae_pct >= 0),
    mfe_r                     DOUBLE PRECISION NOT NULL CHECK (mfe_r >= 0),
    mae_r                     DOUBLE PRECISION NOT NULL CHECK (mae_r >= 0),
    reached_2r_before_1r_loss BOOLEAN NOT NULL DEFAULT FALSE,
    first_alert_id            BIGINT REFERENCES invalidation_alerts(alert_id) ON DELETE SET NULL,
    alert_saved_r             DOUBLE PRECISION,
    computed_at_utc           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (rec_id, horizon_days)
);

-- TBL-13: 复盘归因与规则迭代提案台账 (F09)
CREATE TABLE IF NOT EXISTS postmortem_lessons (
    lesson_id            BIGSERIAL PRIMARY KEY,
    period_label         TEXT NOT NULL,
    source_type          TEXT NOT NULL CHECK (
        source_type IN (
            'USER_FALSE_SIGNAL', 'USER_FALSE_ALERT',
            'HIGH_MAE_MISS', 'NEGATIVE_RULE_DRIFT'
        )
    ),
    related_rec_ids_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    attribution_layer    TEXT NOT NULL CHECK (
        attribution_layer IN (
            'LAYER1_GEOMETRY', 'KNOWLEDGE_ROUTER', 'ATOMIC_CARD',
            'LAYER3_VALIDATOR', 'MACRO_CHANNEL'
        )
    ),
    target_artifact      TEXT NOT NULL,
    diagnosis_zh         TEXT NOT NULL,
    proposed_action_zh   TEXT NOT NULL,
    status               TEXT NOT NULL DEFAULT 'PENDING_REVIEW' CHECK (
        status IN ('PENDING_REVIEW', 'APPROVED', 'REJECTED', 'IMPLEMENTED')
    ),
    created_at_utc       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    reviewed_at_utc      TIMESTAMPTZ
);

-- TBL-14: LLM 调用 Token 与费用审计台账 (F10)
CREATE TABLE IF NOT EXISTS llm_usage_ledger (
    id                 BIGSERIAL PRIMARY KEY,
    utc_date           DATE NOT NULL,
    run_id             TEXT,
    role               TEXT NOT NULL CHECK (
        role IN ('macro_extract', 'board_synth', 'vision_pa', 'macro_review', 'inv_check')
    ),
    provider           TEXT NOT NULL CHECK (
        provider IN ('antigravity_native', 'google', 'anthropic', 'openai', 'offline')
    ),
    model              TEXT NOT NULL,
    input_tokens       INTEGER NOT NULL DEFAULT 0,
    output_tokens      INTEGER NOT NULL DEFAULT 0,
    latency_ms         INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    created_at_utc     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_llm_date ON llm_usage_ledger (utc_date, provider);

-- TBL-15: 事务性推送发件箱与持久化幂等防重表 (F06 - F10)
CREATE TABLE IF NOT EXISTS notification_outbox (
    outbox_id          BIGSERIAL PRIMARY KEY,
    dedup_key          TEXT NOT NULL UNIQUE,
    channel_priority   TEXT NOT NULL CHECK (channel_priority IN ('P1', 'P2', 'P3', 'P4')),
    delivery_semantics TEXT NOT NULL CHECK (delivery_semantics IN ('AT_MOST_ONCE', 'AT_LEAST_ONCE')),
    severity           TEXT NOT NULL DEFAULT 'INFO' CHECK (
        severity IN ('INFO', 'YELLOW', 'ORANGE', 'RED', 'WARN', 'CRIT')
    ),
    payload_json       JSONB NOT NULL,
    status             TEXT NOT NULL DEFAULT 'PENDING' CHECK (
        status IN (
            'PENDING', 'SENDING', 'SENT',
            'SUPPRESSED_MUTED', 'AMBIGUOUS_TIMEOUT', 'FAILED_EXPIRED'
        )
    ),
    retry_count        INTEGER NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
    locked_until_utc   TIMESTAMPTZ,
    next_retry_at_utc  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    tg_message_id      BIGINT,
    last_error         TEXT,
    created_at_utc     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sent_at_utc        TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_outbox_poll
    ON notification_outbox (status, next_retry_at_utc)
    WHERE status IN ('PENDING', 'SENDING');

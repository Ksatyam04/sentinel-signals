-- Make report scope follow the persisted inference batch, including paced replay.
ALTER TABLE sentinel_inference_batches ADD UNIQUE (tenant_id, id, simulation);
ALTER TABLE sentinel_monitoring_runs
    ADD UNIQUE (tenant_id, job_id),
    ADD FOREIGN KEY (tenant_id, batch_id, simulation)
        REFERENCES sentinel_inference_batches (tenant_id, id, simulation);
CREATE INDEX sentinel_monitoring_scope
    ON sentinel_monitoring_runs (tenant_id, simulation, created_at DESC, id DESC);
CREATE INDEX sentinel_monitoring_accepted_label_history
    ON sentinel_annotations (tenant_id, cycle_id, reviewed_at DESC, id DESC)
    WHERE (status = 'accepted' OR (status = 'superseded' AND superseded_by_annotation_id IS NOT NULL))
        AND reviewed_at IS NOT NULL AND reviewed_by IS NOT NULL;

-- Publication fills the pending payload once. Runtime cannot change the report's identity or scope.
CREATE FUNCTION sentinel_guard_monitoring_snapshot() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.report <> '{}'::jsonb OR NEW.report = '{}'::jsonb OR jsonb_typeof(NEW.report) <> 'object' THEN
        RAISE EXCEPTION 'monitoring snapshots are published once' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER sentinel_monitoring_snapshot BEFORE UPDATE OF report ON sentinel_monitoring_runs
    FOR EACH ROW EXECUTE FUNCTION sentinel_guard_monitoring_snapshot();

DO $$
BEGIN
    EXECUTE format('GRANT UPDATE (report) ON sentinel_monitoring_runs TO %I',
                   current_setting('sentinel.migration_runtime'));
END $$;

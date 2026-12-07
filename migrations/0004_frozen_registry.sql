ALTER TABLE sentinel_models
    ADD COLUMN configuration_sha256 char(64) CHECK (configuration_sha256 ~ '^[0-9a-f]{64}$');

ALTER TABLE sentinel_evaluations
    ADD COLUMN bundle_sha256 char(64) CHECK (bundle_sha256 ~ '^[0-9a-f]{64}$'),
    ADD COLUMN baseline_results jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(baseline_results) = 'array'),
    ADD COLUMN runtime jsonb CHECK (jsonb_typeof(runtime) = 'object');

ALTER TABLE sentinel_deployments ADD COLUMN rollback_target_id uuid;
ALTER TABLE sentinel_deployments ADD CONSTRAINT sentinel_deployment_asset_identity UNIQUE (tenant_id, asset_id, id);
ALTER TABLE sentinel_deployments ADD CONSTRAINT sentinel_rollback_same_asset
    FOREIGN KEY (tenant_id, asset_id, rollback_target_id)
    REFERENCES sentinel_deployments (tenant_id, asset_id, id);

CREATE FUNCTION sentinel_guard_registry_history() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        CASE TG_TABLE_NAME
        WHEN 'sentinel_models' THEN
            IF OLD.frozen_at IS NULL OR
                (to_jsonb(OLD) - 'archived_at') = (to_jsonb(NEW) - 'archived_at') THEN
                RETURN NEW;
            END IF;
        WHEN 'sentinel_evaluations' THEN
            IF OLD.metrics = '{}'::jsonb AND NEW.metrics <> '{}'::jsonb AND
                (to_jsonb(OLD) - ARRAY['metrics', 'baseline_results', 'runtime']) =
                (to_jsonb(NEW) - ARRAY['metrics', 'baseline_results', 'runtime']) THEN
                RETURN NEW;
            END IF;
        WHEN 'sentinel_deployments' THEN
            IF OLD.retired_at IS NULL AND NEW.retired_at >= OLD.activated_at AND
                (to_jsonb(OLD) - 'retired_at') = (to_jsonb(NEW) - 'retired_at') THEN
                RETURN NEW;
            END IF;
        END CASE;
    END IF;
    RAISE EXCEPTION 'registry history is immutable' USING ERRCODE = '23514';
END $$;

CREATE TRIGGER sentinel_frozen_model_immutable BEFORE UPDATE OR DELETE ON sentinel_models
    FOR EACH ROW EXECUTE FUNCTION sentinel_guard_registry_history();
CREATE TRIGGER sentinel_evaluation_immutable BEFORE UPDATE OR DELETE ON sentinel_evaluations
    FOR EACH ROW EXECUTE FUNCTION sentinel_guard_registry_history();
CREATE TRIGGER sentinel_deployment_immutable BEFORE UPDATE OR DELETE ON sentinel_deployments
    FOR EACH ROW EXECUTE FUNCTION sentinel_guard_registry_history();

CREATE FUNCTION sentinel_guard_deployment_insert() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.retired_at IS NOT NULL OR NOT EXISTS (
        SELECT 1 FROM sentinel_assets a
        JOIN sentinel_models m ON m.tenant_id = a.tenant_id AND m.profile_id = a.profile_id
        JOIN sentinel_evaluations e ON e.tenant_id = m.tenant_id AND e.model_id = m.id
        JOIN job_runs j ON (j.tenant_id, j.id) = (e.tenant_id, e.job_id)
        WHERE a.tenant_id = NEW.tenant_id AND a.id = NEW.asset_id AND a.archived_at IS NULL
            AND m.id = NEW.model_id AND m.archived_at IS NULL AND m.frozen_at IS NOT NULL
            AND m.configuration_sha256 IS NOT NULL AND e.id = NEW.evaluation_id AND e.bundle_sha256 IS NOT NULL
            AND e.metrics <> '{}'::jsonb AND j.kind = 'release_evaluation' AND j.status = 'succeeded'
    ) OR (NEW.previous_deployment_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM sentinel_deployments p WHERE p.tenant_id = NEW.tenant_id
            AND p.asset_id = NEW.asset_id AND p.id = NEW.previous_deployment_id AND p.retired_at IS NOT NULL
    )) OR (NEW.rollback_target_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM sentinel_deployments r WHERE r.tenant_id = NEW.tenant_id
            AND r.asset_id = NEW.asset_id AND r.id = NEW.rollback_target_id AND r.retired_at IS NOT NULL
            AND r.model_id = NEW.model_id AND r.evaluation_id = NEW.evaluation_id
    )) THEN
        RAISE EXCEPTION 'invalid evaluated deployment lineage' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER sentinel_deployment_lineage BEFORE INSERT ON sentinel_deployments
    FOR EACH ROW EXECUTE FUNCTION sentinel_guard_deployment_insert();

CREATE FUNCTION sentinel_guard_evaluation_job_payload() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.tenant_id, NEW.id, NEW.kind, NEW.payload, NEW.requested_by) IS DISTINCT FROM
       (OLD.tenant_id, OLD.id, OLD.kind, OLD.payload, OLD.requested_by) THEN
        RAISE EXCEPTION 'release evaluation job lineage is immutable' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER sentinel_evaluation_payload_immutable BEFORE UPDATE ON job_runs
    FOR EACH ROW WHEN (OLD.kind = 'release_evaluation') EXECUTE FUNCTION sentinel_guard_evaluation_job_payload();

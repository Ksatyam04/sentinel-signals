-- Pin requests and annotations to the same persisted cycle as the prediction.
ALTER TABLE sentinel_predictions
    ADD UNIQUE (tenant_id, id, cycle_id);

ALTER TABLE sentinel_label_requests ADD COLUMN cycle_id uuid;
-- The table owner backfills all tenants under the migration's exclusive DDL locks.
ALTER TABLE sentinel_predictions NO FORCE ROW LEVEL SECURITY;
ALTER TABLE sentinel_label_requests NO FORCE ROW LEVEL SECURITY;
UPDATE sentinel_label_requests r SET cycle_id = p.cycle_id
FROM sentinel_predictions p
WHERE (p.tenant_id, p.id) = (r.tenant_id, r.prediction_id);
ALTER TABLE sentinel_predictions FORCE ROW LEVEL SECURITY;
ALTER TABLE sentinel_label_requests FORCE ROW LEVEL SECURITY;
ALTER TABLE sentinel_label_requests
    ALTER COLUMN cycle_id SET NOT NULL,
    ADD UNIQUE (tenant_id, id, cycle_id),
    ADD FOREIGN KEY (tenant_id, prediction_id, cycle_id)
        REFERENCES sentinel_predictions (tenant_id, id, cycle_id);
CREATE INDEX sentinel_label_cycle_history
    ON sentinel_label_requests (tenant_id, cycle_id, created_at DESC, id DESC);

ALTER TABLE sentinel_annotations
    ADD COLUMN review_reason text,
    ADD COLUMN superseded_by_annotation_id uuid,
    ADD UNIQUE (tenant_id, id, cycle_id),
    ADD FOREIGN KEY (tenant_id, label_request_id, cycle_id)
        REFERENCES sentinel_label_requests (tenant_id, id, cycle_id),
    ADD CHECK (superseded_by_annotation_id IS NULL OR
        (status = 'superseded' AND superseded_by_annotation_id <> id));
ALTER TABLE sentinel_annotations
    ADD FOREIGN KEY (tenant_id, superseded_by_annotation_id, cycle_id)
        REFERENCES sentinel_annotations (tenant_id, id, cycle_id);
CREATE INDEX sentinel_annotation_request_history
    ON sentinel_annotations (tenant_id, label_request_id, created_at DESC, id DESC);

CREATE FUNCTION sentinel_guard_annotation_history() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status = 'submitted' AND NEW.reviewed_by IS NULL AND NEW.reviewed_at IS NULL
            AND NEW.review_reason IS NULL AND NEW.superseded_by_annotation_id IS NULL THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'annotations must be submitted before review' USING ERRCODE = '23514';
    END IF;
    IF OLD.status = 'submitted' AND NEW.status IN ('accepted', 'rejected')
        AND NEW.reviewed_by IS NOT NULL AND NEW.reviewed_at IS NOT NULL
        AND nullif(btrim(NEW.review_reason), '') IS NOT NULL
        AND (to_jsonb(OLD) - ARRAY['status', 'reviewed_by', 'reviewed_at', 'review_reason']) =
            (to_jsonb(NEW) - ARRAY['status', 'reviewed_by', 'reviewed_at', 'review_reason']) THEN
        RETURN NEW;
    END IF;
    IF OLD.status = 'accepted' AND NEW.status = 'superseded'
        AND NEW.superseded_by_annotation_id IS NOT NULL
        AND (to_jsonb(OLD) - ARRAY['status', 'superseded_by_annotation_id']) =
            (to_jsonb(NEW) - ARRAY['status', 'superseded_by_annotation_id']) THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'annotation provenance and review history are immutable' USING ERRCODE = '23514';
END $$;

CREATE TRIGGER sentinel_annotation_history BEFORE INSERT OR UPDATE ON sentinel_annotations
    FOR EACH ROW EXECUTE FUNCTION sentinel_guard_annotation_history();

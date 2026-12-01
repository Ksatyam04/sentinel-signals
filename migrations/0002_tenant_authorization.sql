-- Run as the migration owner inside the migration transaction.
-- Only the trusted backend calls this gate and selects the operation for a route.
CREATE FUNCTION sentinel_authorize(
    session_digest text, requested_tenant uuid, operation text,
    csrf_digest text DEFAULT NULL, request_key text DEFAULT NULL
) RETURNS TABLE(actor_id uuid, member_role text)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path FROM CURRENT
AS $$
DECLARE
    session_actor uuid;
    session_csrf text;
    active_role text;
    minimum_role text;
BEGIN
    IF session_digest IS NULL OR session_digest !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'Authentication required' USING ERRCODE = '28000';
    END IF;

    SELECT s.user_id, s.csrf_hash INTO session_actor, session_csrf
    FROM auth_sessions AS s
    JOIN users AS u ON u.id = s.user_id
    WHERE s.token_hash = session_digest::char(64)
      AND s.revoked_at IS NULL AND s.expires_at > clock_timestamp()
      AND u.disabled_at IS NULL;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Authentication required' USING ERRCODE = '28000';
    END IF;

    SELECT m.role INTO active_role FROM memberships AS m
    WHERE m.tenant_id = requested_tenant AND m.user_id = session_actor AND m.active;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Tenant access denied' USING ERRCODE = '42501';
    END IF;

    CASE operation
        WHEN 'read' THEN minimum_role := 'viewer';
        WHEN 'edit', 'submit', 'review' THEN minimum_role := 'editor';
        WHEN 'evaluate', 'promote', 'rollback', 'configure' THEN minimum_role := 'owner';
        ELSE RAISE EXCEPTION 'Unknown authorization operation' USING ERRCODE = '22023';
    END CASE;

    IF (minimum_role = 'owner' AND active_role <> 'owner')
        OR (minimum_role = 'editor' AND active_role = 'viewer') THEN
        RAISE EXCEPTION 'Operation denied' USING ERRCODE = '42501';
    END IF;
    IF operation <> 'read' AND csrf_digest IS DISTINCT FROM session_csrf THEN
        RAISE EXCEPTION 'CSRF verification failed' USING ERRCODE = '42501';
    END IF;
    IF operation IN ('submit', 'review', 'evaluate', 'promote', 'rollback', 'configure')
        AND (request_key IS NULL OR length(request_key) NOT BETWEEN 8 AND 128
             OR btrim(request_key) = '') THEN
        RAISE EXCEPTION 'Idempotency-Key required' USING ERRCODE = '22023';
    END IF;

    PERFORM set_config('app.tenant_id', requested_tenant::text, true);
    RETURN QUERY SELECT session_actor, active_role;
END;
$$;

REVOKE ALL ON FUNCTION sentinel_authorize(text, uuid, text, text, text) FROM PUBLIC;

DO $$
DECLARE
    runtime_role text := current_setting('sentinel.migration_runtime');
    identity_tables text := 'tenants, users, memberships, auth_sessions, preauth_csrf';
    business_tables text :=
        'stored_files, job_runs, job_attempts, idempotency_records, outbox_messages, ' ||
        'tenant_events, audit_events, notifications, sentinel_settings, sentinel_profiles, ' ||
        'sentinel_assets, sentinel_datasets, sentinel_cycles, sentinel_feature_sets, ' ||
        'sentinel_split_protocols, sentinel_experiments, sentinel_models, sentinel_evaluations, ' ||
        'sentinel_evaluation_exposures, sentinel_deployments, sentinel_inference_batches, ' ||
        'sentinel_predictions, sentinel_label_requests, sentinel_annotations, sentinel_monitoring_runs';
    mutable_tables text :=
        'stored_files, job_runs, job_attempts, outbox_messages, notifications, sentinel_settings, ' ||
        'sentinel_assets, sentinel_datasets, sentinel_cycles, sentinel_feature_sets, ' ||
        'sentinel_split_protocols, sentinel_experiments, sentinel_models, sentinel_evaluations, ' ||
        'sentinel_deployments, sentinel_predictions, sentinel_label_requests, sentinel_annotations';
BEGIN
    EXECUTE format('REVOKE ALL ON TABLE %s FROM PUBLIC, %I', identity_tables, runtime_role);
    EXECUTE format('REVOKE ALL ON TABLE %s FROM PUBLIC, %I', business_tables, runtime_role);
    EXECUTE format('REVOKE ALL ON SEQUENCE tenant_events_id_seq FROM PUBLIC, %I', runtime_role);
    EXECUTE format('GRANT SELECT, INSERT ON TABLE %s TO %I', business_tables, runtime_role);
    EXECUTE format('GRANT UPDATE ON TABLE %s TO %I', mutable_tables, runtime_role);
    EXECUTE format('GRANT USAGE ON SEQUENCE tenant_events_id_seq TO %I', runtime_role);
    EXECUTE format('GRANT EXECUTE ON FUNCTION sentinel_authorize(text, uuid, text, text, text) TO %I', runtime_role);
END;
$$;

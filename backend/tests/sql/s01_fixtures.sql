-- Synthetic identities and fixture metadata, only in the disposable S01 schema.
-- Fixture sessions use inert digests. There are no passwords or usable tokens.
INSERT INTO users(id, email, password_hash, disabled_at)
SELECT ('10000000-0000-0000-0000-00000000000' || n)::uuid,
       's01-' || n || '@example.com', 'fixture-disabled-password',
       CASE WHEN n = 5 THEN now() END
FROM generate_series(1, 5) AS n;

INSERT INTO auth_sessions(token_hash, user_id, csrf_hash, expires_at, revoked_at)
SELECT repeat(n::text, 64),
       ('10000000-0000-0000-0000-00000000000' || CASE WHEN n > 5 THEN 1 ELSE n END)::uuid,
       repeat('a', 64),
       now() + (CASE WHEN n = 6 THEN interval '-1 day' ELSE interval '1 day' END),
       CASE WHEN n = 7 THEN now() END
FROM generate_series(1, 7) AS n;

DO $$
DECLARE
    tenant uuid;
    owner_id uuid := '10000000-0000-0000-0000-000000000001';
BEGIN
    FOREACH tenant IN ARRAY ARRAY[
        '20000000-0000-0000-0000-000000000001'::uuid,
        '20000000-0000-0000-0000-000000000002'::uuid
    ] LOOP
        INSERT INTO tenants(id, name) VALUES (tenant, 'S01 synthetic tenant');
        INSERT INTO memberships(tenant_id, user_id, role) VALUES (tenant, owner_id, 'owner');
        PERFORM set_config('app.tenant_id', tenant::text, true);

        INSERT INTO sentinel_settings(id, tenant_id) VALUES (tenant, tenant);
        INSERT INTO sentinel_profiles(id, tenant_id, schema_key, version, duration_seconds, channels)
        VALUES (tenant, tenant, 's01-fixture', 1, 60, '[]');
        INSERT INTO sentinel_assets(id, tenant_id, identifier, name, profile_id, provenance, created_by)
        VALUES (tenant, tenant, 'fixture', 'Synthetic asset', tenant, 'synthetic_demo', owner_id);
        INSERT INTO stored_files(id, tenant_id, storage_key, sha256, mime_type, size_bytes, status, created_by)
        VALUES (tenant, tenant, 'fixtures/s01', repeat('0', 64), 'application/octet-stream', 0, 'available', owner_id);
        INSERT INTO job_runs(id, tenant_id, kind, status, requested_by)
        VALUES (tenant, tenant, 'release_evaluation', 'succeeded', owner_id);
        INSERT INTO job_attempts(tenant_id, job_id, attempt_no, lease_token, worker_id)
        VALUES (tenant, tenant, 1, gen_random_uuid(), 's01-fixture');
        INSERT INTO idempotency_records(tenant_id, principal_id, operation, key, request_hash,
                                        response_status, response_body, expires_at)
        VALUES (tenant, owner_id, 'promote', 's01-replay-key', repeat('0', 64), 200, '{}', now() + interval '1 hour');
        INSERT INTO outbox_messages(tenant_id, topic, logical_event_id, payload)
        VALUES (tenant, 's01.fixture', tenant, '{}');
        INSERT INTO tenant_events(tenant_id, topic, payload) VALUES (tenant, 's01.fixture', '{}');
        INSERT INTO audit_events(tenant_id, actor_id, action, resource_kind, trace_id)
        VALUES (tenant, owner_id, 's01.fixture', 'asset', gen_random_uuid());
        INSERT INTO notifications(tenant_id, user_id, topic, resource_kind)
        VALUES (tenant, owner_id, 's01.fixture', 'asset');
        INSERT INTO sentinel_datasets(id, tenant_id, asset_id, profile_id, file_id, name, format, status,
                                      provenance, source_sha256, validation_job_id, created_by)
        VALUES (tenant, tenant, tenant, tenant, tenant, 'S01 fixture', 'sentinel_long_csv_zip',
                'uploaded', 'synthetic_demo', repeat('0', 64), tenant, owner_id);
        INSERT INTO sentinel_cycles(id, tenant_id, dataset_id, source_cycle_key, raw_locator, validation_status)
        VALUES (tenant, tenant, tenant, 's01', '{}', 'quarantined');
        INSERT INTO sentinel_feature_sets(id, tenant_id, dataset_id, job_id, extractor_version,
                                          configuration, feature_schema, source_sha256)
        VALUES (tenant, tenant, tenant, tenant, 'fixture', '{}', '{}', repeat('0', 64));
        INSERT INTO sentinel_split_protocols(id, tenant_id, dataset_id, assignments_file_id,
                                             assignment_sha256, method, seed, counts)
        VALUES (tenant, tenant, tenant, tenant, repeat('0', 64), 'cycle_stratified', 0, '{}');
        INSERT INTO sentinel_experiments(id, tenant_id, feature_set_id, split_protocol_id, job_id, candidates, resource_budget)
        VALUES (tenant, tenant, tenant, tenant, tenant, '[]', '{}');
        INSERT INTO sentinel_models(id, tenant_id, experiment_id, profile_id, artifact_file_id, name, algorithm,
                                    artifact_sha256, extractor_version, required_channels, validation_scope,
                                    model_card, development_metrics, frozen_at, configuration_sha256)
        VALUES (tenant, tenant, tenant, tenant, tenant, 'S01 fixture metadata', 'dummy', repeat('0', 64),
                'fixture', '[]', 'synthetic_only', '{}', '{}', now(), repeat('0', 64));
        INSERT INTO sentinel_evaluations(id, tenant_id, model_id, split_protocol_id, job_id, scope, limitations,
                                         metrics, bundle_sha256)
        VALUES (tenant, tenant, tenant, tenant, tenant, 'exploratory', 'S01 synthetic fixture metadata',
                '{"catalog_fixture": true}', repeat('0', 64));
        INSERT INTO sentinel_evaluation_exposures(tenant_id, source_family_key, canonical_group_sha256, exposure_kind,
                                                  job_id, recorded_by, provenance)
        VALUES (tenant, 's01-fixture', repeat('0', 64), 'development', tenant, owner_id, '{}');
        INSERT INTO sentinel_deployments(tenant_id, asset_id, model_id, evaluation_id, reason, activated_by)
        VALUES (tenant, tenant, tenant, tenant, 'S01 synthetic fixture metadata', owner_id);
        INSERT INTO sentinel_inference_batches(id, tenant_id, asset_id, dataset_id, model_id, job_id,
                                               mode, simulation, compatibility_report)
        VALUES (tenant, tenant, tenant, tenant, tenant, tenant, 'batch', true, '{}');
        INSERT INTO sentinel_predictions(id, tenant_id, batch_id, dataset_id, cycle_id, predicted_class, probabilities)
        VALUES (tenant, tenant, tenant, tenant, tenant, 0, '{}');
        INSERT INTO sentinel_label_requests(id, tenant_id, prediction_id, cycle_id, question, requested_by)
        VALUES (tenant, tenant, tenant, tenant, 'S01 synthetic fixture', owner_id);
        INSERT INTO sentinel_annotations(tenant_id, cycle_id, label_request_id, target, source, notes, submitted_by)
        VALUES (tenant, tenant, tenant, 0, 'fixture', 'Synthetic fixture stays submitted', owner_id);
        INSERT INTO sentinel_monitoring_runs(tenant_id, batch_id, reference_model_id, job_id, simulation)
        VALUES (tenant, tenant, tenant, tenant, true);
    END LOOP;
END $$;

INSERT INTO memberships(tenant_id, user_id, role, active)
SELECT '20000000-0000-0000-0000-000000000001', id,
       CASE WHEN email = 's01-2@example.com' THEN 'editor' ELSE 'viewer' END,
       email <> 's01-4@example.com'
FROM users WHERE email <> 's01-1@example.com';

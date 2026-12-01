DO $$
DECLARE
    tenant_a constant uuid := '20000000-0000-0000-0000-000000000001';
    tenant_b constant uuid := '20000000-0000-0000-0000-000000000002';
    csrf constant text := repeat('a', 64);
    replay_key constant text := 's01-replay-key';
    relations constant text[] := ARRAY[
        'stored_files', 'job_runs', 'job_attempts', 'idempotency_records', 'outbox_messages',
        'tenant_events', 'audit_events', 'notifications', 'sentinel_settings', 'sentinel_profiles',
        'sentinel_assets', 'sentinel_datasets', 'sentinel_cycles', 'sentinel_feature_sets',
        'sentinel_split_protocols', 'sentinel_experiments', 'sentinel_models', 'sentinel_evaluations',
        'sentinel_evaluation_exposures', 'sentinel_deployments', 'sentinel_inference_batches',
        'sentinel_predictions', 'sentinel_label_requests', 'sentinel_annotations', 'sentinel_monitoring_runs'
    ];
    tc record;
    authorized record;
    rel text;
    visible int;
    affected int;
    tenant uuid;
BEGIN
    FOREACH rel IN ARRAY relations LOOP
        EXECUTE format('SELECT count(*) FROM %I', rel) INTO visible;
        IF visible <> 0 THEN
            RAISE EXCEPTION 'Tenant rows visible before authorization';
        END IF;
    END LOOP;

    FOR tc IN SELECT * FROM (VALUES
        ('1', tenant_a, 'read',      NULL,        NULL,       'owner',  NULL),
        ('2', tenant_a, 'read',      NULL,        NULL,       'editor', NULL),
        ('3', tenant_a, 'read',      NULL,        NULL,       'viewer', NULL),
        ('1', tenant_b, 'read',      NULL,        NULL,       'owner',  NULL),
        ('2', tenant_b, 'read',      NULL,        NULL,       NULL,     '42501'),
        ('4', tenant_a, 'read',      NULL,        NULL,       NULL,     '42501'),
        ('5', tenant_a, 'read',      NULL,        NULL,       NULL,     '28000'),
        ('6', tenant_a, 'read',      NULL,        NULL,       NULL,     '28000'),
        ('7', tenant_a, 'read',      NULL,        NULL,       NULL,     '28000'),
        ('8', tenant_a, 'read',      NULL,        NULL,       NULL,     '28000'),
        (NULL, tenant_a, 'read',     NULL,        NULL,       NULL,     '28000'),
        ('1', tenant_a, 'configure', csrf,        replay_key, 'owner',  NULL),
        ('1', tenant_a, 'evaluate',  csrf,        replay_key, 'owner',  NULL),
        ('1', tenant_a, 'promote',   csrf,        replay_key, 'owner',  NULL),
        ('1', tenant_a, 'rollback',  csrf,        replay_key, 'owner',  NULL),
        ('2', tenant_a, 'configure', csrf,        replay_key, NULL,     '42501'),
        ('2', tenant_a, 'evaluate',  csrf,        replay_key, NULL,     '42501'),
        ('2', tenant_a, 'promote',   csrf,        replay_key, NULL,     '42501'),
        ('2', tenant_a, 'rollback',  csrf,        replay_key, NULL,     '42501'),
        ('2', tenant_a, 'submit',    csrf,        replay_key, 'editor', NULL),
        ('2', tenant_a, 'review',    csrf,        replay_key, 'editor', NULL),
        ('3', tenant_a, 'submit',    csrf,        replay_key, NULL,     '42501'),
        ('3', tenant_a, 'review',    csrf,        replay_key, NULL,     '42501'),
        ('2', tenant_a, 'submit',    NULL,        replay_key, NULL,     '42501'),
        ('2', tenant_a, 'submit',    repeat('b', 64), replay_key, NULL,  '42501'),
        ('1', tenant_a, 'promote',   NULL,        replay_key, NULL,     '42501'),
        ('2', tenant_a, 'submit',    csrf,        NULL,       NULL,     '22023'),
        ('1', tenant_a, 'promote',   csrf,        'short',    NULL,     '22023'),
        ('1', tenant_a, 'unknown',   csrf,        replay_key, NULL,     '22023')
    ) AS cases(digest_digit, tenant_id, operation, csrf_digest, request_key, expected_role, expected_error)
    LOOP
        BEGIN
            SELECT * INTO STRICT authorized FROM sentinel_authorize(
                repeat(tc.digest_digit, 64), tc.tenant_id, tc.operation, tc.csrf_digest, tc.request_key);
            IF tc.expected_error IS NOT NULL OR authorized.member_role IS DISTINCT FROM tc.expected_role
                OR authorized.actor_id IS DISTINCT FROM ('10000000-0000-0000-0000-00000000000' || tc.digest_digit)::uuid
                OR current_setting('app.tenant_id', true) IS DISTINCT FROM tc.tenant_id::text THEN
                RAISE EXCEPTION 'Unexpected authorization result';
            END IF;
        EXCEPTION WHEN SQLSTATE '28000' OR SQLSTATE '42501' OR SQLSTATE '22023' THEN
            IF SQLSTATE IS DISTINCT FROM tc.expected_error THEN
                RAISE;
            END IF;
        END;
    END LOOP;

    FOREACH tenant IN ARRAY ARRAY[tenant_a, tenant_b] LOOP
        PERFORM * FROM sentinel_authorize(repeat('1', 64), tenant, 'read');
        FOREACH rel IN ARRAY relations LOOP
            EXECUTE format('SELECT count(*) FROM %I WHERE tenant_id = $1', rel) INTO visible USING tenant;
            IF visible <> 1 THEN
                RAISE EXCEPTION 'Own tenant fixture row is missing';
            END IF;
            EXECUTE format('SELECT count(*) FROM %I WHERE tenant_id <> $1', rel) INTO visible USING tenant;
            IF visible <> 0 THEN
                RAISE EXCEPTION 'Foreign tenant row is visible';
            END IF;
        END LOOP;
    END LOOP;

    PERFORM * FROM sentinel_authorize(repeat('1', 64), tenant_a, 'configure', csrf, replay_key);
    UPDATE sentinel_settings SET cpu_threads = 1 WHERE id = tenant_a;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Owner could not update settings';
    END IF;
    PERFORM * FROM sentinel_authorize(repeat('2', 64), tenant_a, 'submit', csrf, replay_key);
    UPDATE sentinel_assets SET name = 'Edited by fixture editor' WHERE id = tenant_a;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Editor could not update own asset';
    END IF;
    UPDATE sentinel_assets SET name = 'Wrong tenant' WHERE id = tenant_b;
    GET DIAGNOSTICS affected = ROW_COUNT;
    IF affected <> 0 OR EXISTS (SELECT FROM sentinel_assets WHERE id = tenant_b) THEN
        RAISE EXCEPTION 'Foreign asset reached by ID';
    END IF;
    BEGIN
        UPDATE sentinel_assets SET tenant_id = tenant_b WHERE id = tenant_a;
        RAISE EXCEPTION 'RLS permitted moving an asset into a foreign tenant';
    EXCEPTION WHEN insufficient_privilege THEN
        NULL;
    END;
    BEGIN
        INSERT INTO sentinel_profiles(tenant_id, schema_key, version, duration_seconds, channels)
        VALUES (tenant_b, 'foreign', 1, 60, '[]');
        RAISE EXCEPTION 'RLS permitted inserting into a foreign tenant';
    EXCEPTION WHEN insufficient_privilege THEN
        NULL;
    END;
    BEGIN
        UPDATE sentinel_assets SET profile_id = tenant_b WHERE id = tenant_a;
        RAISE EXCEPTION 'Composite foreign key permitted linking a foreign profile';
    EXCEPTION WHEN foreign_key_violation THEN
        NULL;
    END;
    INSERT INTO tenant_events(tenant_id, topic, payload) VALUES (tenant_a, 's01.runtime-write', '{}');
    IF EXISTS (SELECT FROM sentinel_annotations WHERE status <> 'submitted' OR reviewed_at IS NOT NULL)
        OR EXISTS (SELECT FROM sentinel_split_protocols WHERE holdout_state <> 'sealed')
        OR EXISTS (SELECT FROM sentinel_evaluation_exposures WHERE exposure_kind = 'final') THEN
        RAISE EXCEPTION 'Authorization changed annotation or final evaluation state';
    END IF;
END $$;

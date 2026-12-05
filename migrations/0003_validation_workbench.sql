-- Narrow identity gateway for the local sign-in and validation workbench.
CREATE INDEX sentinel_preauth_expiry ON preauth_csrf(expires_at);

CREATE FUNCTION sentinel_issue_preauth(digest text) RETURNS timestamptz
LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE expiry timestamptz := clock_timestamp() + interval '10 minutes';
BEGIN
    DELETE FROM preauth_csrf WHERE expires_at <= clock_timestamp();
    INSERT INTO preauth_csrf(token_hash, expires_at) VALUES (digest, expiry);
    RETURN expiry;
END $$;

CREATE FUNCTION sentinel_consume_preauth(digest text) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path FROM CURRENT AS $$
    WITH used AS (
        UPDATE preauth_csrf SET consumed_at = clock_timestamp()
        WHERE token_hash = digest AND consumed_at IS NULL AND expires_at > clock_timestamp()
        RETURNING 1
    )
    SELECT EXISTS (SELECT FROM used);
$$;

CREATE FUNCTION sentinel_credentials(login_email text)
RETURNS TABLE(id uuid, password_hash text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path FROM CURRENT AS $$
    SELECT u.id, u.password_hash FROM users u
    WHERE lower(u.email) = lower(login_email) AND u.disabled_at IS NULL;
$$;

CREATE FUNCTION sentinel_start_session(actor uuid, expected_hash text, old_digest text,
                                       new_digest text, csrf_digest text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM users WHERE id = actor AND disabled_at IS NULL
                   AND password_hash = expected_hash) THEN
        RETURN false;
    END IF;
    UPDATE auth_sessions SET revoked_at = clock_timestamp()
    WHERE token_hash = old_digest AND revoked_at IS NULL;
    INSERT INTO auth_sessions(token_hash, user_id, csrf_hash, expires_at)
    VALUES (new_digest, actor, csrf_digest, clock_timestamp() + interval '12 hours');
    RETURN true;
END $$;

CREATE FUNCTION sentinel_session_info(digest text)
RETURNS TABLE(expires_at timestamptz, csrf_hash text, identity jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path FROM CURRENT AS $$
    SELECT s.expires_at, s.csrf_hash::text, jsonb_build_object(
        'user', jsonb_build_object('id', u.id, 'email', u.email),
        'memberships', COALESCE((
            SELECT jsonb_agg(to_jsonb(membership) ORDER BY membership.tenant_id)
            FROM (
                SELECT m.tenant_id, t.name AS tenant_name, m.user_id, m.role, m.active
                FROM memberships m JOIN tenants t ON t.id = m.tenant_id
                WHERE m.user_id = u.id AND m.active
                ORDER BY m.tenant_id LIMIT 100
            ) membership
        ), '[]'::jsonb))
    FROM auth_sessions s JOIN users u ON u.id = s.user_id
    WHERE s.token_hash = digest AND s.revoked_at IS NULL
      AND s.expires_at > clock_timestamp() AND u.disabled_at IS NULL;
$$;

CREATE FUNCTION sentinel_end_session(digest text, csrf_digest text) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path FROM CURRENT AS $$
    WITH ended AS (
        UPDATE auth_sessions SET revoked_at = clock_timestamp()
        WHERE token_hash = digest AND csrf_hash = csrf_digest
          AND revoked_at IS NULL AND expires_at > clock_timestamp()
        RETURNING 1
    )
    SELECT EXISTS (SELECT FROM ended);
$$;

-- The trusted local worker enumerates workspace IDs, then sets a transaction-local
-- tenant context before touching any business table under ordinary runtime RLS.
CREATE FUNCTION sentinel_worker_tenants() RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path FROM CURRENT AS $$
    SELECT id FROM tenants ORDER BY id;
$$;

DO $$
DECLARE
    runtime_role text := current_setting('sentinel.migration_runtime');
    gateways text :=
        'sentinel_issue_preauth(text), sentinel_consume_preauth(text), sentinel_credentials(text), ' ||
        'sentinel_start_session(uuid,text,text,text,text), sentinel_session_info(text), ' ||
        'sentinel_end_session(text,text), sentinel_worker_tenants()';
BEGIN
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', gateways);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO %I', gateways, runtime_role);
END $$;

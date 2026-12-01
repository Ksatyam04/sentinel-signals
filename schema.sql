-- Proposed PostgreSQL 17 domain contract; apply AFTER shared/core.sql.
-- Application transactions enforce state transitions, role checks and immutable
-- model/artifact hashes. This DDL is a design deliverable, not a deployed schema.
BEGIN;

-- Idempotency uses shared idempotency_records; never duplicate that ledger.
CREATE TABLE sentinel_settings (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 max_upload_mb integer NOT NULL DEFAULT 100 CHECK(max_upload_mb BETWEEN 1 AND 500),
 max_expanded_mb integer NOT NULL DEFAULT 2048 CHECK(max_expanded_mb BETWEEN 1 AND 8192),
 retention_days integer NOT NULL DEFAULT 30 CHECK(retention_days BETWEEN 1 AND 365),
 cpu_threads integer NOT NULL DEFAULT 2 CHECK(cpu_threads BETWEEN 1 AND 4),
 max_job_seconds integer NOT NULL DEFAULT 600 CHECK(max_job_seconds BETWEEN 30 AND 3600),
 updated_at timestamptz NOT NULL DEFAULT now(), UNIQUE(tenant_id,id), UNIQUE(tenant_id)
);

CREATE TABLE sentinel_profiles (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 schema_key text NOT NULL, version integer NOT NULL CHECK(version > 0),
 duration_seconds numeric NOT NULL CHECK(duration_seconds > 0),
 channels jsonb NOT NULL CHECK(jsonb_typeof(channels) = 'array'),
 source_url text, license_name text, created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(tenant_id,id), UNIQUE(tenant_id,schema_key,version)
);
CREATE TABLE sentinel_assets (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 identifier text NOT NULL, name text NOT NULL, location_label text,
 profile_id uuid NOT NULL, provenance text NOT NULL CHECK(provenance IN ('reference_uci447','user_declared','synthetic_demo')),
 domain_notes text NOT NULL DEFAULT '', archived_at timestamptz,
 created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(tenant_id,id), UNIQUE(tenant_id,identifier),
 FOREIGN KEY(tenant_id,profile_id) REFERENCES sentinel_profiles(tenant_id,id),
 FOREIGN KEY(tenant_id,created_by) REFERENCES memberships(tenant_id,user_id)
);
CREATE TABLE sentinel_datasets (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 asset_id uuid NOT NULL, profile_id uuid NOT NULL, file_id uuid NOT NULL,
 name text NOT NULL, format text NOT NULL CHECK(format IN ('uci447_zip','sentinel_long_csv_zip')),
 status text NOT NULL CHECK(status IN ('uploaded','validating','valid','invalid','quarantined','deleted')),
 provenance text NOT NULL CHECK(provenance IN ('reference_uci447','user_declared','synthetic_demo')),
 manifest jsonb NOT NULL DEFAULT '{}', validation_report jsonb NOT NULL DEFAULT '{}',
 source_sha256 char(64) NOT NULL CHECK(source_sha256 ~ '^[0-9a-f]{64}$'),
 validation_job_id uuid, created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(tenant_id,id),
 FOREIGN KEY(tenant_id,asset_id) REFERENCES sentinel_assets(tenant_id,id),
 FOREIGN KEY(tenant_id,profile_id) REFERENCES sentinel_profiles(tenant_id,id),
 FOREIGN KEY(tenant_id,file_id) REFERENCES stored_files(tenant_id,id),
 FOREIGN KEY(tenant_id,validation_job_id) REFERENCES job_runs(tenant_id,id),
 FOREIGN KEY(tenant_id,created_by) REFERENCES memberships(tenant_id,user_id)
);
CREATE TABLE sentinel_cycles (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 dataset_id uuid NOT NULL, source_cycle_key text NOT NULL, raw_locator jsonb NOT NULL,
 validation_status text NOT NULL CHECK(validation_status IN ('valid','quarantined')),
 findings jsonb NOT NULL DEFAULT '[]', reference_target smallint CHECK(reference_target IN (0,1,2)),
 metadata jsonb NOT NULL DEFAULT '{}',
 UNIQUE(tenant_id,id), UNIQUE(tenant_id,dataset_id,id), UNIQUE(tenant_id,dataset_id,source_cycle_key),
 FOREIGN KEY(tenant_id,dataset_id) REFERENCES sentinel_datasets(tenant_id,id)
);
CREATE TABLE sentinel_feature_sets (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 dataset_id uuid NOT NULL, job_id uuid NOT NULL, artifact_file_id uuid,
 extractor_version text NOT NULL, configuration jsonb NOT NULL, feature_schema jsonb NOT NULL,
 source_sha256 char(64) NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(tenant_id,id),
 FOREIGN KEY(tenant_id,dataset_id) REFERENCES sentinel_datasets(tenant_id,id),
 FOREIGN KEY(tenant_id,job_id) REFERENCES job_runs(tenant_id,id),
 FOREIGN KEY(tenant_id,artifact_file_id) REFERENCES stored_files(tenant_id,id)
);
CREATE TABLE sentinel_split_protocols (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 dataset_id uuid NOT NULL, assignments_file_id uuid NOT NULL, assignment_sha256 char(64) NOT NULL,
 method text NOT NULL CHECK(method IN ('cycle_stratified','cycle_index_sensitivity','documented_groups')),
 seed integer NOT NULL, counts jsonb NOT NULL, grouping_evidence text,
 holdout_state text NOT NULL DEFAULT 'sealed' CHECK(holdout_state IN ('sealed','evaluated','consumed')),
 created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(tenant_id,id),
 FOREIGN KEY(tenant_id,dataset_id) REFERENCES sentinel_datasets(tenant_id,id),
 FOREIGN KEY(tenant_id,assignments_file_id) REFERENCES stored_files(tenant_id,id),
 CHECK(method <> 'documented_groups' OR length(grouping_evidence) > 0)
);
CREATE TABLE sentinel_experiments (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 feature_set_id uuid NOT NULL, split_protocol_id uuid NOT NULL, job_id uuid NOT NULL,
 candidates jsonb NOT NULL, resource_budget jsonb NOT NULL, development_results jsonb NOT NULL DEFAULT '{}',
 created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(tenant_id,id),
 FOREIGN KEY(tenant_id,feature_set_id) REFERENCES sentinel_feature_sets(tenant_id,id),
 FOREIGN KEY(tenant_id,split_protocol_id) REFERENCES sentinel_split_protocols(tenant_id,id),
 FOREIGN KEY(tenant_id,job_id) REFERENCES job_runs(tenant_id,id)
);
CREATE TABLE sentinel_models (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 experiment_id uuid NOT NULL, profile_id uuid NOT NULL, artifact_file_id uuid NOT NULL,
 name text NOT NULL, algorithm text NOT NULL CHECK(algorithm IN ('dummy','logistic_regression','random_forest','hist_gradient_boosting')),
 artifact_sha256 char(64) NOT NULL, extractor_version text NOT NULL, required_channels jsonb NOT NULL,
 validation_scope text NOT NULL CHECK(validation_scope IN
  ('single_reference_rig','user_declared_unvalidated','synthetic_only','mixed_unvalidated')),
 model_card jsonb NOT NULL,
 development_metrics jsonb NOT NULL, frozen_at timestamptz, archived_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(tenant_id,id),
 FOREIGN KEY(tenant_id,experiment_id) REFERENCES sentinel_experiments(tenant_id,id),
 FOREIGN KEY(tenant_id,profile_id) REFERENCES sentinel_profiles(tenant_id,id),
 FOREIGN KEY(tenant_id,artifact_file_id) REFERENCES stored_files(tenant_id,id)
);
CREATE TABLE sentinel_evaluations (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 model_id uuid NOT NULL, split_protocol_id uuid NOT NULL, job_id uuid NOT NULL,
 scope text NOT NULL CHECK(scope IN ('confirmatory','exploratory')),
 metrics jsonb NOT NULL DEFAULT '{}', limitations text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(tenant_id,id),
 FOREIGN KEY(tenant_id,model_id) REFERENCES sentinel_models(tenant_id,id),
 FOREIGN KEY(tenant_id,split_protocol_id) REFERENCES sentinel_split_protocols(tenant_id,id),
 FOREIGN KEY(tenant_id,job_id) REFERENCES job_runs(tenant_id,id)
);
-- A failed technical attempt resumes the same evaluation row/job lineage.
CREATE UNIQUE INDEX sentinel_one_confirmatory_protocol ON sentinel_evaluations(tenant_id,split_protocol_id)
 WHERE scope = 'confirmatory';
-- Canonical native-cycle groups persist across archive/reseed/registry changes.
CREATE TABLE sentinel_evaluation_exposures (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 source_family_key text NOT NULL CHECK(length(source_family_key) BETWEEN 1 AND 300),
 canonical_group_sha256 char(64) NOT NULL CHECK(canonical_group_sha256 ~ '^[0-9a-f]{64}$'),
 exposure_kind text NOT NULL CHECK(exposure_kind IN ('development','inspection','final')),
 job_id uuid, recorded_by uuid NOT NULL, evaluation_bundle_sha256 char(64),
 provenance jsonb NOT NULL CHECK(jsonb_typeof(provenance)='object'),
 created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(tenant_id,id),
 FOREIGN KEY(tenant_id,job_id) REFERENCES job_runs(tenant_id,id),
 FOREIGN KEY(tenant_id,recorded_by) REFERENCES memberships(tenant_id,user_id),
 CHECK(exposure_kind='inspection' OR job_id IS NOT NULL),
 CHECK((exposure_kind='final') = (evaluation_bundle_sha256 IS NOT NULL)),
 CHECK(evaluation_bundle_sha256 IS NULL OR evaluation_bundle_sha256 ~ '^[0-9a-f]{64}$')
);
CREATE UNIQUE INDEX sentinel_one_final_group
 ON sentinel_evaluation_exposures(tenant_id,source_family_key,canonical_group_sha256)
 WHERE exposure_kind='final';
CREATE INDEX sentinel_exposure_lookup
 ON sentinel_evaluation_exposures(tenant_id,source_family_key,canonical_group_sha256,exposure_kind);
CREATE FUNCTION sentinel_reject_exposure_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 RAISE EXCEPTION 'evaluation exposure history is immutable' USING ERRCODE='23514';
END $$;
CREATE TRIGGER sentinel_exposure_immutable BEFORE UPDATE OR DELETE ON sentinel_evaluation_exposures
 FOR EACH ROW EXECUTE FUNCTION sentinel_reject_exposure_change();
CREATE TABLE sentinel_deployments (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 asset_id uuid NOT NULL, model_id uuid NOT NULL, evaluation_id uuid NOT NULL,
 previous_deployment_id uuid, reason text NOT NULL CHECK(length(reason) > 0),
 activated_by uuid NOT NULL, activated_at timestamptz NOT NULL DEFAULT now(), retired_at timestamptz,
 UNIQUE(tenant_id,id),
 FOREIGN KEY(tenant_id,asset_id) REFERENCES sentinel_assets(tenant_id,id),
 FOREIGN KEY(tenant_id,model_id) REFERENCES sentinel_models(tenant_id,id),
 FOREIGN KEY(tenant_id,evaluation_id) REFERENCES sentinel_evaluations(tenant_id,id),
 FOREIGN KEY(tenant_id,previous_deployment_id) REFERENCES sentinel_deployments(tenant_id,id),
 FOREIGN KEY(tenant_id,activated_by) REFERENCES memberships(tenant_id,user_id)
);
CREATE UNIQUE INDEX sentinel_one_active_deployment ON sentinel_deployments(tenant_id,asset_id) WHERE retired_at IS NULL;
CREATE TABLE sentinel_inference_batches (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 asset_id uuid NOT NULL, dataset_id uuid NOT NULL, model_id uuid NOT NULL, job_id uuid NOT NULL,
 mode text NOT NULL CHECK(mode IN ('batch','paced_replay')), simulation boolean NOT NULL DEFAULT false,
 compatibility_report jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(tenant_id,id), UNIQUE(tenant_id,id,dataset_id),
 FOREIGN KEY(tenant_id,asset_id) REFERENCES sentinel_assets(tenant_id,id),
 FOREIGN KEY(tenant_id,dataset_id) REFERENCES sentinel_datasets(tenant_id,id),
 FOREIGN KEY(tenant_id,model_id) REFERENCES sentinel_models(tenant_id,id),
 FOREIGN KEY(tenant_id,job_id) REFERENCES job_runs(tenant_id,id)
);
CREATE TABLE sentinel_predictions (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 batch_id uuid NOT NULL, dataset_id uuid NOT NULL, cycle_id uuid NOT NULL,
 predicted_class smallint NOT NULL CHECK(predicted_class IN (0,1,2)), probabilities jsonb NOT NULL,
 scope_warning text, explanation jsonb, acknowledged_by uuid, acknowledged_at timestamptz, acknowledgement_note text,
 created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(tenant_id,id), UNIQUE(tenant_id,batch_id,cycle_id),
 FOREIGN KEY(tenant_id,batch_id,dataset_id) REFERENCES sentinel_inference_batches(tenant_id,id,dataset_id),
 FOREIGN KEY(tenant_id,dataset_id,cycle_id) REFERENCES sentinel_cycles(tenant_id,dataset_id,id),
 FOREIGN KEY(tenant_id,acknowledged_by) REFERENCES memberships(tenant_id,user_id),
 CHECK((acknowledged_by IS NULL) = (acknowledged_at IS NULL))
);
CREATE TABLE sentinel_label_requests (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 prediction_id uuid NOT NULL, question text NOT NULL, requested_by uuid NOT NULL,
 status text NOT NULL DEFAULT 'open' CHECK(status IN ('open','submitted','resolved','cancelled')),
 created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(tenant_id,id),
 FOREIGN KEY(tenant_id,prediction_id) REFERENCES sentinel_predictions(tenant_id,id),
 FOREIGN KEY(tenant_id,requested_by) REFERENCES memberships(tenant_id,user_id)
);
CREATE TABLE sentinel_annotations (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 cycle_id uuid NOT NULL, label_request_id uuid, target smallint NOT NULL CHECK(target IN (0,1,2)),
 source text NOT NULL, notes text NOT NULL, submitted_by uuid NOT NULL,
 status text NOT NULL DEFAULT 'submitted' CHECK(status IN ('submitted','accepted','rejected','superseded')),
 reviewed_by uuid, reviewed_at timestamptz, created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(tenant_id,id),
 FOREIGN KEY(tenant_id,cycle_id) REFERENCES sentinel_cycles(tenant_id,id),
 FOREIGN KEY(tenant_id,label_request_id) REFERENCES sentinel_label_requests(tenant_id,id),
 FOREIGN KEY(tenant_id,submitted_by) REFERENCES memberships(tenant_id,user_id),
 FOREIGN KEY(tenant_id,reviewed_by) REFERENCES memberships(tenant_id,user_id)
);
CREATE UNIQUE INDEX sentinel_one_accepted_cycle_label ON sentinel_annotations(tenant_id,cycle_id) WHERE status = 'accepted';
CREATE TABLE sentinel_monitoring_runs (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 batch_id uuid NOT NULL, reference_model_id uuid NOT NULL, job_id uuid NOT NULL,
 simulation boolean NOT NULL, report jsonb NOT NULL DEFAULT '{}', created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(tenant_id,id),
 FOREIGN KEY(tenant_id,batch_id) REFERENCES sentinel_inference_batches(tenant_id,id),
 FOREIGN KEY(tenant_id,reference_model_id) REFERENCES sentinel_models(tenant_id,id),
 FOREIGN KEY(tenant_id,job_id) REFERENCES job_runs(tenant_id,id)
);
CREATE INDEX sentinel_dataset_asset ON sentinel_datasets(tenant_id,asset_id,created_at DESC,id);
CREATE INDEX sentinel_cycle_dataset ON sentinel_cycles(tenant_id,dataset_id,source_cycle_key,id);
CREATE INDEX sentinel_prediction_batch ON sentinel_predictions(tenant_id,batch_id,created_at,id);
CREATE INDEX sentinel_unreviewed ON sentinel_predictions(tenant_id,created_at,id) WHERE acknowledged_at IS NULL;
CREATE INDEX sentinel_label_queue ON sentinel_label_requests(tenant_id,status,created_at,id);

-- Transaction invariants tested in the service layer:
-- experiment feature-set and split must refer to the SAME dataset;
-- deployment evaluation must belong to its model and a completed job;
-- rollback target must have been promoted for the SAME asset;
-- annotation request and cycle must refer to the SAME prediction cycle;
-- inference dataset must belong to the selected asset; cross-asset reuse needs
-- a separate explicitly synthetic import, not silent reassignment;
-- reference_uci447 is granted only by trusted import plus verified source/member
-- hashes; user-declared provenance cannot grant it. Model validation_scope is
-- derived from actual verified training provenance, never a default or client value;
-- serialize canonical cycle-group keys before development/inspection or final
-- reservation; inspect all exposure kinds across protocols/reimports, then commit
-- the complete frozen bundle and all final reservations with its job atomically;
-- only the same job/bundle can resume; changing seed/UUID cannot restore freshness;
-- this internal ledger cannot detect external label viewing or prove independence;
-- frozen model files/configurations are immutable; replacement creates a version;
-- ordinary DB connection must not use a superuser in authorization tests.
DO $$
DECLARE relation_name text;
BEGIN
 FOREACH relation_name IN ARRAY ARRAY[
  'sentinel_settings','sentinel_profiles','sentinel_assets','sentinel_datasets',
  'sentinel_cycles','sentinel_feature_sets','sentinel_split_protocols',
  'sentinel_experiments','sentinel_models','sentinel_evaluations','sentinel_evaluation_exposures',
  'sentinel_deployments','sentinel_inference_batches','sentinel_predictions',
  'sentinel_label_requests','sentinel_annotations','sentinel_monitoring_runs'
 ] LOOP
  EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',relation_name);
  EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY',relation_name);
  EXECUTE format(
   'CREATE POLICY tenant_isolation ON %I USING (tenant_id = NULLIF(current_setting(''app.tenant_id'',true),'''')::uuid) WITH CHECK (tenant_id = NULLIF(current_setting(''app.tenant_id'',true),'''')::uuid)',
   relation_name
  );
 END LOOP;
END $$;
COMMIT;

-- Proposed PostgreSQL 17 anomaly extension. Apply after core.sql and schema.sql.
-- No application or measured model result is supplied by this migration design.
BEGIN;
CREATE TABLE sentinel_detector_runs (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 dataset_id uuid NOT NULL, feature_set_id uuid NOT NULL, split_protocol_id uuid NOT NULL, job_id uuid NOT NULL,
 eligibility text NOT NULL DEFAULT 'pending' CHECK(eligibility IN ('pending','eligible','ineligible')),
 ineligible_reason text, source_verification jsonb NOT NULL DEFAULT '{}',
 cohort_definition text NOT NULL CHECK(cohort_definition='uci447_all_nominal_stable_v1'),
 partition_manifest_file_id uuid, partition_sha256 char(64),
 support jsonb, configuration jsonb NOT NULL, development_results jsonb,
 requested_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(tenant_id,id),
 FOREIGN KEY(tenant_id,dataset_id) REFERENCES sentinel_datasets(tenant_id,id),
 FOREIGN KEY(tenant_id,feature_set_id) REFERENCES sentinel_feature_sets(tenant_id,id),
 FOREIGN KEY(tenant_id,split_protocol_id) REFERENCES sentinel_split_protocols(tenant_id,id),
 FOREIGN KEY(tenant_id,job_id) REFERENCES job_runs(tenant_id,id),
 FOREIGN KEY(tenant_id,partition_manifest_file_id) REFERENCES stored_files(tenant_id,id),
 FOREIGN KEY(tenant_id,requested_by) REFERENCES memberships(tenant_id,user_id),
 CHECK((eligibility='ineligible') = (ineligible_reason IS NOT NULL)),
 CHECK(partition_sha256 IS NULL OR partition_sha256 ~ '^[0-9a-f]{64}$'),
 CHECK((partition_manifest_file_id IS NULL) = (partition_sha256 IS NULL))
);
CREATE TABLE sentinel_detectors (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 run_id uuid NOT NULL, profile_id uuid NOT NULL, artifact_file_id uuid NOT NULL,
 model_version text NOT NULL, algorithm text NOT NULL CHECK(algorithm IN ('mad_distance','isolation_forest')),
 artifact_sha256 char(64) NOT NULL CHECK(artifact_sha256 ~ '^[0-9a-f]{64}$'),
 extractor_version text NOT NULL, feature_schema_sha256 char(64) NOT NULL CHECK(feature_schema_sha256 ~ '^[0-9a-f]{64}$'),
 required_channels jsonb NOT NULL, threshold double precision NOT NULL,
 threshold_rule text NOT NULL CHECK(threshold_rule='calibration_order_statistic_alpha_0.05_strict_gt'),
 calibration_count integer NOT NULL CHECK(calibration_count >= 20),
 validation_scope text NOT NULL CHECK(validation_scope='single_reference_rig'),
 model_card jsonb NOT NULL, development_metrics jsonb NOT NULL,
 frozen_at timestamptz NOT NULL DEFAULT now(), archived_at timestamptz,
 UNIQUE(tenant_id,id), UNIQUE(tenant_id,model_version), UNIQUE(tenant_id,run_id,algorithm),
 FOREIGN KEY(tenant_id,run_id) REFERENCES sentinel_detector_runs(tenant_id,id),
 FOREIGN KEY(tenant_id,profile_id) REFERENCES sentinel_profiles(tenant_id,id),
 FOREIGN KEY(tenant_id,artifact_file_id) REFERENCES stored_files(tenant_id,id),
 CHECK(threshold > '-Infinity'::double precision AND threshold < 'Infinity'::double precision)
);
CREATE TABLE sentinel_detector_evaluations (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 detector_id uuid NOT NULL, split_protocol_id uuid NOT NULL, job_id uuid NOT NULL,
 scope text NOT NULL CHECK(scope IN ('exploratory','confirmatory')),
 evaluation_bundle_sha256 char(64) NOT NULL CHECK(evaluation_bundle_sha256 ~ '^[0-9a-f]{64}$'),
 external_exposure jsonb NOT NULL CHECK(jsonb_typeof(external_exposure)='object'),
 metrics jsonb, limitations text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(tenant_id,id),
 FOREIGN KEY(tenant_id,detector_id) REFERENCES sentinel_detectors(tenant_id,id),
 FOREIGN KEY(tenant_id,split_protocol_id) REFERENCES sentinel_split_protocols(tenant_id,id),
 FOREIGN KEY(tenant_id,job_id) REFERENCES job_runs(tenant_id,id)
);
CREATE UNIQUE INDEX sentinel_detector_one_confirmatory_protocol
 ON sentinel_detector_evaluations(tenant_id,split_protocol_id) WHERE scope='confirmatory';
CREATE TABLE sentinel_detector_selections (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 asset_id uuid NOT NULL, detector_id uuid NOT NULL, previous_selection_id uuid,
 source_scope text NOT NULL CHECK(source_scope IN ('reference_rig','external_domain','synthetic_demo')),
 reason text NOT NULL CHECK(length(btrim(reason))>0), selected_by uuid NOT NULL,
 selected_at timestamptz NOT NULL DEFAULT now(), retired_at timestamptz,
 UNIQUE(tenant_id,id), UNIQUE(tenant_id,id,asset_id,detector_id),
 FOREIGN KEY(tenant_id,asset_id) REFERENCES sentinel_assets(tenant_id,id),
 FOREIGN KEY(tenant_id,detector_id) REFERENCES sentinel_detectors(tenant_id,id),
 FOREIGN KEY(tenant_id,previous_selection_id) REFERENCES sentinel_detector_selections(tenant_id,id),
 FOREIGN KEY(tenant_id,selected_by) REFERENCES memberships(tenant_id,user_id)
);
CREATE UNIQUE INDEX sentinel_detector_active_selection ON sentinel_detector_selections(tenant_id,asset_id)
 WHERE retired_at IS NULL;
CREATE TABLE sentinel_anomaly_batches (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 asset_id uuid NOT NULL, dataset_id uuid NOT NULL, selection_id uuid NOT NULL, detector_id uuid NOT NULL, job_id uuid NOT NULL,
 source_scope text NOT NULL CHECK(source_scope IN ('reference_rig','external_domain','synthetic_demo')),
 simulation boolean NOT NULL, mode text NOT NULL CHECK(mode IN ('batch','paced_replay')),
 compatibility_report jsonb NOT NULL, partition_overlap jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(tenant_id,id), UNIQUE(tenant_id,id,dataset_id),
 FOREIGN KEY(tenant_id,asset_id) REFERENCES sentinel_assets(tenant_id,id),
 FOREIGN KEY(tenant_id,dataset_id) REFERENCES sentinel_datasets(tenant_id,id),
 FOREIGN KEY(tenant_id,selection_id,asset_id,detector_id) REFERENCES sentinel_detector_selections(tenant_id,id,asset_id,detector_id),
 FOREIGN KEY(tenant_id,detector_id) REFERENCES sentinel_detectors(tenant_id,id),
 FOREIGN KEY(tenant_id,job_id) REFERENCES job_runs(tenant_id,id),
 CHECK(simulation = (source_scope='synthetic_demo'))
);
CREATE TABLE sentinel_anomaly_scores (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 batch_id uuid NOT NULL, dataset_id uuid NOT NULL, cycle_id uuid NOT NULL,
 score double precision NOT NULL, threshold double precision NOT NULL, flagged boolean NOT NULL,
 evaluation_role text NOT NULL CHECK(evaluation_role IN ('fit','calibration','comparison','holdout','external')),
 explanation jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(tenant_id,id), UNIQUE(tenant_id,batch_id,cycle_id),
 FOREIGN KEY(tenant_id,batch_id,dataset_id) REFERENCES sentinel_anomaly_batches(tenant_id,id,dataset_id),
 FOREIGN KEY(tenant_id,dataset_id,cycle_id) REFERENCES sentinel_cycles(tenant_id,dataset_id,id),
 CHECK(score > '-Infinity'::double precision AND score < 'Infinity'::double precision),
 CHECK(threshold > '-Infinity'::double precision AND threshold < 'Infinity'::double precision),
 CHECK(flagged = (score > threshold))
);
CREATE TABLE sentinel_anomaly_reviews (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
 score_id uuid NOT NULL, disposition text NOT NULL CHECK(disposition IN ('acknowledged','needs_inspection','dismissed')),
 note text NOT NULL CHECK(length(btrim(note)) BETWEEN 1 AND 2000), reviewed_by uuid NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(tenant_id,id),
 FOREIGN KEY(tenant_id,score_id) REFERENCES sentinel_anomaly_scores(tenant_id,id),
 FOREIGN KEY(tenant_id,reviewed_by) REFERENCES memberships(tenant_id,user_id)
);
CREATE INDEX sentinel_detector_runs_recent ON sentinel_detector_runs(tenant_id,created_at DESC,id);
CREATE INDEX sentinel_anomaly_batch_recent ON sentinel_anomaly_batches(tenant_id,asset_id,created_at DESC,id);
CREATE INDEX sentinel_anomaly_flag_queue ON sentinel_anomaly_scores(tenant_id,batch_id,flagged,created_at,id);
CREATE INDEX sentinel_anomaly_review_history ON sentinel_anomaly_reviews(tenant_id,score_id,created_at DESC,id);

-- Service transaction requirements, beyond FK identity:
-- runs: dataset, feature-set and split use the same verified source bytes/cycles;
-- source_verification/scope/simulation are server-derived, never request claims;
-- register detectors only after eligible completed runs and staged hash verification;
-- detector development, inspection and final requests all reuse
-- sentinel_evaluation_exposures and the SAME sorted advisory group locks;
-- final reservation covers the complete source-family/canonical-cycle bundle
-- across BOTH classification and detector jobs, with same-job/hash retry only;
-- known/uncertain external outcome exposure requires exploratory scope;
-- preserve frozen artifact/configuration/thresholds; do not load user pickles;
-- selection locks the asset and checks expected current selection, detector profile,
-- external-domain acknowledgement and same-asset previous selection;
-- scoring snapshots selection, checks dataset belongs to asset and exact compatibility;
-- score threshold/explanation use the snapshot detector, never the later selection;
-- reviews are append-only; acknowledgement never manufactures accepted labels;
-- lease-token-guarded completion publishes pointers after staged file finalization.
DO $$
DECLARE relation_name text;
BEGIN
 FOREACH relation_name IN ARRAY ARRAY[
  'sentinel_detector_runs','sentinel_detectors','sentinel_detector_evaluations',
  'sentinel_detector_selections','sentinel_anomaly_batches','sentinel_anomaly_scores','sentinel_anomaly_reviews'
 ] LOOP
  EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',relation_name);
  EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY',relation_name);
  EXECUTE format(
   'CREATE POLICY tenant_isolation ON %I USING (tenant_id = NULLIF(current_setting(''app.tenant_id'',true),'''')::uuid) WITH CHECK (tenant_id = NULLIF(current_setting(''app.tenant_id'',true),'''')::uuid)',relation_name);
 END LOOP;
END $$;
COMMIT;

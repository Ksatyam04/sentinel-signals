ALTER TABLE sentinel_datasets ADD UNIQUE (tenant_id, asset_id, id);
ALTER TABLE sentinel_deployments ADD UNIQUE (tenant_id, asset_id, model_id, id);

ALTER TABLE sentinel_inference_batches
    ADD COLUMN deployment_id uuid,
    ADD COLUMN replay_interval_ms integer,
    ADD UNIQUE (tenant_id, id, model_id),
    ADD FOREIGN KEY (tenant_id, asset_id, model_id, deployment_id)
        REFERENCES sentinel_deployments (tenant_id, asset_id, model_id, id),
    ADD CONSTRAINT sentinel_batch_dataset_asset FOREIGN KEY (tenant_id, asset_id, dataset_id)
        REFERENCES sentinel_datasets (tenant_id, asset_id, id) NOT VALID,
    ADD CONSTRAINT sentinel_batch_pacing CHECK (
        deployment_id IS NULL OR CASE WHEN mode = 'paced_replay'
            THEN simulation AND replay_interval_ms IS NOT NULL AND replay_interval_ms BETWEEN 100 AND 5000
            ELSE replay_interval_ms IS NULL END
    );

ALTER TABLE sentinel_predictions
    ADD COLUMN model_id uuid,
    ADD COLUMN ordinal integer,
    ADD UNIQUE (tenant_id, batch_id, ordinal),
    ADD FOREIGN KEY (tenant_id, batch_id, model_id)
        REFERENCES sentinel_inference_batches (tenant_id, id, model_id),
    ADD CONSTRAINT sentinel_prediction_explanation CHECK (
        (ordinal IS NULL AND model_id IS NULL) OR
        (ordinal IS NOT NULL AND ordinal > 0 AND model_id IS NOT NULL AND
            explanation IS NOT NULL AND explanation ?& ARRAY['model_id', 'predicted_class'] AND
            explanation->>'model_id' IS NOT DISTINCT FROM model_id::text AND
            explanation->>'predicted_class' IS NOT DISTINCT FROM predicted_class::text)
    );

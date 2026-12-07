import { useState } from 'react';
import { Link } from 'react-router-dom';
import { JobBadge } from './job-progress';
import { ReadPanel } from './read-state';
import { mutate } from './validation-api';
import type { Asset, Dataset, Receipt } from './validation-api';
import { SubmissionForm } from './validation-forms';
import type { Job, ReadState, Role } from './workflow';

interface Metrics {
  macro_f1: number;
  balanced_accuracy: number;
  cycle_count: number;
  class_metrics: { class_id: number; support: number; precision: number | null; recall: number | null; f1: number | null }[];
  confusion_matrix: number[][];
  latency_ms_p95: number;
  peak_memory_mb: number | null;
  warnings: string[];
}

export interface RegistryModel {
  id: string;
  name: string;
  profile_id: string;
  artifact_sha256: string;
  configuration_sha256: string | null;
  training_source_sha256: string | null;
  training_split_sha256: string | null;
  extractor_version: string;
  validation_scope: 'single_reference_rig' | 'synthetic_only' | 'user_declared_unvalidated' | 'mixed_unvalidated';
  frozen_at: string | null;
  archived_at: string | null;
}

export interface RegistrySplit {
  id: string;
  dataset_id: string;
  holdout_state: 'sealed' | 'evaluated' | 'consumed';
  holdout_cycles: number;
}

export interface Evaluation {
  id: string;
  job_id: string;
  job_status: Job['status'];
  can_retry: boolean;
  scope: 'confirmatory' | 'exploratory';
  limitations: string;
  warning: string | null;
  evaluation_bundle_sha256: string;
  metrics: Metrics | null;
  baseline_results: { model_id: string; metrics: Metrics | null }[];
  external_exposure: { status: 'none_declared' | 'known' | 'uncertain'; notes: string };
}

export interface Deployment {
  id: string;
  model_id: string;
  evaluation_id: string;
  previous_deployment_id: string | null;
  rollback_target_id: string | null;
  reason: string;
  evaluation_scope: Evaluation['scope'];
  warning: string | null;
  activated_at: string;
  retired_at: string | null;
}

const scopeLabels = {
  single_reference_rig: 'Single laboratory reference rig',
  synthetic_only: 'Synthetic data only',
  user_declared_unvalidated: 'User-declared physical domain',
  mixed_unvalidated: 'Mixed, unvalidated physical domain',
};
const exposureLabels = { none_declared: 'None declared', known: 'Known', uncertain: 'Uncertain' };
const evaluationLabels = { exploratory: 'Exploratory', confirmatory: 'Confirmatory protocol' };
const short = (id: string) => id.slice(0, 8);
const versionLabel = (model: RegistryModel) => `${model.name} · ${short(model.id)}`;
const date = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });

function Measured({ metrics }: { metrics: Metrics }) {
  const score = (value: number | null) => value == null
    ? <span aria-label="Unavailable" title="Unavailable">—</span> : value.toFixed(3);
  return <>
    <dl className="facts">
      <div><dt>Held-out cycles</dt><dd>{metrics.cycle_count}</dd></div>
      <div><dt>Macro F1</dt><dd>{metrics.macro_f1.toFixed(3)}</dd></div>
      <div><dt>Balanced accuracy</dt><dd>{metrics.balanced_accuracy.toFixed(3)}</dd></div>
    </dl>
    <p className="muted">Class support · {metrics.class_metrics.map(item =>
      `${item.class_id}: ${item.support}`).join(' · ')}</p>
    {metrics.warnings.map(warning => <p key={warning} className="muted">{warning}</p>)}
    <details className="registry-metrics">
      <summary>Class results and scoring resources</summary>
      <div>
        <table className="values-table registry-class-scores" aria-label="Per-class release evaluation scores">
          <thead><tr><th scope="col">Class</th><th scope="col" aria-label="Support in cycles">Cycles</th><th scope="col">Precision</th>
            <th scope="col">Recall</th><th scope="col">F1</th></tr></thead>
          <tbody>{metrics.class_metrics.map(item => <tr key={item.class_id}>
            <th scope="row">{item.class_id}</th><td>{item.support}</td><td>{score(item.precision)}</td>
            <td>{score(item.recall)}</td><td>{score(item.f1)}</td>
          </tr>)}</tbody>
        </table>
        <table className="values-table" aria-label="Confusion matrix">
          <caption>Confusion matrix · actual rows and predicted columns</caption>
          <thead><tr><th scope="col">Actual class</th>{metrics.class_metrics.map(({ class_id }) =>
            <th key={class_id} scope="col" aria-label={`Predicted class ${class_id}`}>{class_id}</th>)}</tr></thead>
          <tbody>{metrics.confusion_matrix.map((row, actual) => <tr key={actual}>
            <th scope="row">{actual}</th>{row.map((count, predicted) => <td key={predicted}>{count}</td>)}
          </tr>)}</tbody>
        </table>
      </div>
      <dl className="facts">
        <div><dt>Single-cycle p95</dt><dd>{metrics.latency_ms_p95.toFixed(3)} ms</dd></div>
        <div><dt>Process peak working set</dt><dd>{metrics.peak_memory_mb == null
          ? 'Unavailable' : `${metrics.peak_memory_mb.toFixed(1)} MiB`}</dd></div>
      </dl>
    </details>
  </>;
}

function QueueEvaluation({ model, models, splits, datasets, submit }: {
  model: RegistryModel; models: RegistryModel[]; splits: RegistrySplit[]; datasets: Dataset[];
  submit: (body: object, key: string) => Promise<void>;
}) {
  const [scope, setScope] = useState<Evaluation['scope']>('exploratory');
  const [external, setExternal] = useState<Evaluation['external_exposure']['status']>('uncertain');
  const allowed = splits.filter(split => scope === 'exploratory' || split.holdout_state === 'sealed');
  const baselines = models.filter(item => item.id !== model.id && item.profile_id === model.profile_id
    && item.extractor_version === model.extractor_version && item.configuration_sha256 && !item.archived_at);
  return <SubmissionForm title="Request release evaluation" label="Queue evaluation" submit={async (data, key) => {
    await submit({
      split_protocol_id: data.get('split_protocol_id'), scope, limitations: data.get('limitations'),
      external_exposure: { status: external, notes: data.get('external_notes') },
      baseline_model_ids: data.getAll('baseline_model_ids'),
    }, key);
  }}>
    <label>Evaluation scope <select value={scope} onChange={event => setScope(event.target.value as Evaluation['scope'])}>
      <option value="exploratory">Exploratory</option>
      <option value="confirmatory" disabled={model.validation_scope !== 'single_reference_rig'}>Confirmatory</option>
    </select></label>
    <label>Split protocol <select name="split_protocol_id" required defaultValue="">
      <option value="" disabled>Choose a split</option>
      {allowed.map(split => <option key={split.id} value={split.id}>
        {datasets.find(dataset => dataset.id === split.dataset_id)?.name ?? 'Dataset'} · {short(split.id)}
        {' · '}{split.holdout_cycles} held out · {split.holdout_state}
      </option>)}
    </select></label>
    {baselines.length > 0 && <label>Frozen baselines (up to three)
      <select name="baseline_model_ids" multiple size={Math.min(4, Math.max(2, baselines.length))}>
        {baselines.map(item => <option key={item.id} value={item.id}>{versionLabel(item)}</option>)}
      </select>
    </label>}
    <label>External outcome exposure <select value={external}
      onChange={event => setExternal(event.target.value as Evaluation['external_exposure']['status'])}>
      {Object.entries(exposureLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
    </select></label>
    <label>Exposure notes <input name="external_notes" required={external !== 'none_declared'} maxLength={2000} /></label>
    <label>{scope === 'exploratory' ? 'Exploratory rationale' : 'Limitations'}
      <input name="limitations" required={scope === 'exploratory'} maxLength={2000} />
    </label>
    <p className="notice warning form-note">{scope === 'confirmatory'
      ? 'Submitting reserves these holdout groups for this frozen bundle. Recorded exposure persists across copies and splits.'
      : 'Submitting records inspection exposure and consumes the chosen split. Results are exploratory.'}</p>
  </SubmissionForm>;
}

export function ModelRegistry({ base, role, models, model, assets, asset, datasets, splits, evaluations,
  history, select, refresh }: {
  base: string; role: Role; models: ReadState<RegistryModel[]>; model?: RegistryModel;
  assets: ReadState<Asset[]>; asset?: Asset; datasets: Dataset[]; splits: ReadState<RegistrySplit[]>;
  evaluations: ReadState<Evaluation[]>; history: ReadState<Deployment[]>;
  select: (field: 'model' | 'asset', value: string) => void; refresh: () => void;
}) {
  const [message, setMessage] = useState('');
  const modelPath = model && `${base}/models/${model.id}`;
  const assetPath = asset && `${base}/assets/${asset.id}`;
  const isOwner = role === 'owner';
  const compatibleAsset = asset && !asset.archived_at && asset.profile_id === model?.profile_id;

  async function submit(path: string, payload: object, key: string, success: string) {
    const result = await mutate<Receipt | undefined>(path, payload, key);
    refresh();
    setMessage(result?.job_id ? `${success} Open the job below to follow progress.` : success);
  }

  return <div className="registry">
    {message && <p className="notice" role="status">{message}</p>}
    <ReadPanel state={models}>{versions => <>
      {!versions.length && <section className="panel detail">
        <h2>No fitted candidates</h2><p>Complete a development experiment to create model versions.</p>
      </section>}
      {model && modelPath && <>
        <section className="panel detail">
          <div className="detail-title"><h2>Model version</h2>
            <span className="badge neutral">{model.archived_at ? 'Archived' : model.frozen_at ? 'Frozen' : 'Development candidate'}</span>
          </div>
          <label className="registry-picker">Candidate <select value={model.id} onChange={event => select('model', event.target.value)}>
            {versions.map(item => <option key={item.id} value={item.id}>{versionLabel(item)}</option>)}
          </select></label>
          <dl className="facts registry-hashes">
            <div><dt>Validation scope</dt><dd>{scopeLabels[model.validation_scope]}</dd></div>
            <div><dt>Feature extractor</dt><dd>{model.extractor_version}</dd></div>
            <div><dt>Artifact SHA-256</dt><dd><code>{model.artifact_sha256}</code></dd></div>
            {model.configuration_sha256 && <div><dt>Configuration SHA-256</dt><dd><code>{model.configuration_sha256}</code></dd></div>}
            {model.training_source_sha256 && <div><dt>Training source SHA-256</dt><dd><code>{model.training_source_sha256}</code></dd></div>}
            {model.training_split_sha256 && <div><dt>Training split SHA-256</dt><dd><code>{model.training_split_sha256}</code></dd></div>}
          </dl>
        </section>
        {role !== 'viewer' && !model.frozen_at && !model.archived_at &&
          <SubmissionForm title="Freeze candidate" label="Freeze fitted version" submit={(_, key) =>
            submit(`${modelPath}/freeze`, { expected_artifact_sha256: model.artifact_sha256 }, key, 'Model version frozen.')
          }>
            <p className="muted form-note">Freezing fixes the artifact hash, feature lineage and fitted configuration.</p>
          </SubmissionForm>}
        {isOwner && model.configuration_sha256 && !model.archived_at && <ReadPanel state={splits}>{rows =>
          rows.length ? <QueueEvaluation model={model} models={versions} splits={rows} datasets={datasets}
            submit={(body, key) => submit(`${modelPath}/evaluations`, body, key, 'Evaluation queued.')} />
            : <p className="notice">Create a split protocol before requesting evaluation.</p>}
        </ReadPanel>}
        <section className="panel detail">
          <h2>Release evaluations</h2>
          <ReadPanel state={evaluations}>{rows => rows.length ? rows.map(evaluation =>
            <article className="registry-entry" key={evaluation.id}>
              <div className="detail-title">
                <h3>{evaluationLabels[evaluation.scope]}</h3><JobBadge status={evaluation.job_status} />
              </div>
              {evaluation.warning && <p className="notice warning">{evaluation.warning}</p>}
              {evaluation.limitations && <p>{evaluation.limitations}</p>}
              <p>External exposure · {exposureLabels[evaluation.external_exposure.status]}
                {evaluation.external_exposure.notes && <> · {evaluation.external_exposure.notes}</>}
              </p>
              {evaluation.metrics ? <Measured metrics={evaluation.metrics} /> : <p className="muted">Results unavailable.</p>}
              {evaluation.baseline_results.map(baseline =>
                <details key={baseline.model_id}>
                  <summary>Baseline · {versions.find(item => item.id === baseline.model_id)?.name ?? short(baseline.model_id)}</summary>
                  {baseline.metrics ? <Measured metrics={baseline.metrics} /> : <p className="muted">Results unavailable.</p>}
                </details>,
              )}
              <details className="registry-hashes"><summary>Bundle checksum</summary><code>{evaluation.evaluation_bundle_sha256}</code></details>
              <Link to={`/jobs/${evaluation.job_id}`}>Open evaluation job</Link>
              {isOwner && evaluation.can_retry &&
                <SubmissionForm title="Resume failed bundle" label="Retry same evaluation" submit={(data, key) =>
                  submit(`${base}/evaluations/${evaluation.id}/retry`, { reason: data.get('reason') }, key, 'Evaluation retry queued.')
                }><Reason /></SubmissionForm>}
              {isOwner && compatibleAsset && !model.archived_at && evaluation.metrics && evaluation.job_status === 'succeeded' &&
                <SubmissionForm title={`Promote to ${asset.name}`} label="Promote evaluated model" submit={(data, key) =>
                  submit(`${assetPath}/deployments`, { model_id: model.id, evaluation_id: evaluation.id, reason: data.get('reason') },
                    key, 'Deployment activated.')
                }><Reason /></SubmissionForm>}
            </article>) : <p className="muted">No release evaluations for this version.</p>}
          </ReadPanel>
        </section>
      </>}
      <section className="panel detail">
        <h2>Asset deployment history</h2>
        <ReadPanel state={assets}>{equipment => asset ? <>
          <label className="registry-picker">Deployment asset <select value={asset.id}
            onChange={event => select('asset', event.target.value)}>
            {equipment.map(item => <option key={item.id} value={item.id}>{item.name} ({item.identifier})</option>)}
          </select></label>
          <ReadPanel state={history}>{rows => rows.length ? [...rows].sort(
            (a, b) => (a.retired_at === null ? -1 : 0) - (b.retired_at === null ? -1 : 0)
              || b.activated_at.localeCompare(a.activated_at),
          ).map(item => {
            const deployed = versions.find(version => version.id === item.model_id);
            return <article className="registry-entry" key={item.id}>
              <div className="detail-title">
                <h3>{deployed ? versionLabel(deployed) : short(item.model_id)}</h3>
                <span className={item.retired_at ? 'badge neutral' : 'badge success'}>{item.retired_at ? 'Retired' : 'Active'}</span>
              </div>
              <p>{item.rollback_target_id ? 'Rollback' : 'Promotion'} · {date.format(new Date(item.activated_at))}</p>
              {item.warning ? <p className="notice warning">{item.warning}</p> : <p>{evaluationLabels[item.evaluation_scope]}</p>}
              <p>{item.reason}</p>
              {isOwner && item.retired_at && !asset.archived_at && !deployed?.archived_at &&
                <SubmissionForm title="Restore this release" label="Roll back to this version" submit={(data, key) =>
                  submit(`${assetPath}/rollback`, { previous_deployment_id: item.id, reason: data.get('reason') },
                    key, 'Previous release restored.')
                }><Reason /></SubmissionForm>}
            </article>;
          }) : <p className="muted">No deployments for this asset.</p>}</ReadPanel>
        </> : <p className="muted">Register an asset before promoting a model.</p>}</ReadPanel>
      </section>
    </>}</ReadPanel>
  </div>;
}

function Reason() {
  return <label>Reason <input name="reason" minLength={10} maxLength={2000} required /></label>;
}

import { useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { JobBadge, JobProgress } from './job-progress';
import { ReadPanel } from './read-state';
import { mutate } from './validation-api';
import type { Asset, Channel, Dataset, Finding, Receipt } from './validation-api';
import { SubmissionForm } from './validation-forms';
import { datasetLabels } from './workflow';
import type { Job, ReadState } from './workflow';

export interface Compatibility {
  schema_compatible: boolean;
  validated_domain: boolean;
  required_channels: Channel[];
  scope_warning: string | null;
  findings: Finding[];
}

type Mode = 'batch' | 'paced_replay';

export interface Batch {
  id: string;
  asset_id: string;
  dataset_id: string;
  model_id: string;
  job_id: string;
  mode: Mode;
  simulation: boolean;
  compatibility: Compatibility;
  evaluation_scope: 'exploratory' | 'confirmatory' | null;
  replay_interval_ms: number | null;
  prediction_count: number;
  created_at: string;
}

interface Explanation {
  method: 'logistic_score_contribution' | 'perturbation_sensitivity' | 'majority_class_baseline';
  model_id: string;
  predicted_class: number;
  method_version: string;
  features: { feature: string; unit: string; value: number; contribution: number; perturbed_value?: number }[];
  intercept?: number;
  omitted_contribution?: number;
  limitations: string[];
}

export interface Prediction {
  id: string;
  batch_id: string;
  source_cycle_key: string;
  predicted_class: number;
  probabilities: number[];
  explanation: Explanation | null;
  scope_warning: string | null;
  simulation: boolean;
  accepted_label: number | null;
  acknowledged_by: string | null;
  acknowledged_at: string | null;
  acknowledgement_note: string | null;
  created_at: string;
}

export interface PredictionPage {
  items: Prediction[];
  next_cursor: string | null;
}

const modes = { batch: 'Batch inference', paced_replay: 'Paced local replay' };
export const classes = ['0 · None', '1 · Weak', '2 · Severe'];
const methods = {
  logistic_score_contribution: 'Logistic score contributions',
  perturbation_sensitivity: 'Forest perturbation sensitivity',
  majority_class_baseline: 'Majority-class baseline',
};
const date = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'medium' });
const numerical = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 4 });

function CompatibilityDetails({ report }: { report: Compatibility }) {
  return <section className="panel detail">
    <h2>Compatibility report</h2>
    <dl className="facts">
      <div><dt>Native sensor schema</dt><dd>{report.schema_compatible ? 'Compatible' : 'Rejected'}</dd></div>
      <div><dt>Physical scope</dt><dd>{report.validated_domain ? 'Single reference rig' : 'Unvalidated'}</dd></div>
    </dl>
    {report.scope_warning && <p className="scope-note">{report.scope_warning}</p>}
    {report.findings.length > 0 && <ul>{report.findings.map((finding, index) => <li key={index}>
      <code>{finding.code}</code> {finding.message} {finding.sensor_id && <code>{finding.sensor_id}</code>}
    </li>)}</ul>}
    <details>
      <summary>Required native channels ({report.required_channels.length})</summary>
      <ul className="inference-channel-list">{report.required_channels.map(channel => <li key={channel.sensor_id}>
        <strong>{channel.sensor_id}</strong> {channel.unit} · {channel.sample_rate_hz} Hz · {channel.samples_per_cycle} samples
      </li>)}</ul>
    </details>
  </section>;
}

function QueueInference({ base, asset, dataset, model, selectBatch }: {
  base: string; asset: Asset; dataset: Dataset; model: string; selectBatch: (id: string) => void;
}) {
  const [report, setReport] = useState<Compatibility>();
  const [mode, setMode] = useState<Mode>('batch');
  return <>
    <SubmissionForm title="Check selected input" label="Check compatibility" submit={async (_data, key) => {
      setReport(undefined);
      setReport(await mutate<Compatibility>(`${base}/compatibility-checks`,
        { dataset_id: dataset.id, model_id: model }, key));
    }}>
      <p>Active model <Link to={`/models?model=${model}&asset=${asset.id}`}>{model.slice(0, 8)}</Link></p>
    </SubmissionForm>
    {report && <CompatibilityDetails report={report} />}
    {report?.schema_compatible && <SubmissionForm title="Process compatible cycles" label="Start inference"
      submit={async (data, key) => {
        const result = await mutate<Receipt>(`${base}/inference-batches`, {
          asset_id: asset.id, dataset_id: dataset.id, model_id: model, mode,
          ...(mode === 'paced_replay' ? { replay_interval_ms: Number(data.get('interval')) } : {}),
          acknowledge_external_domain: data.has('acknowledge'),
        }, key);
        selectBatch(result.resource_id);
      }}>
      <label>Processing mode <select value={mode} onChange={event => setMode(event.target.value as Mode)}>
        <option value="batch">Batch inference</option><option value="paced_replay">Paced local replay</option>
      </select></label>
      {mode === 'paced_replay' && <>
        <p>Replay publishes completed cycles in source-key order. The source has no verified operating chronology.</p>
        <label>Minimum interval (ms) <input type="number" name="interval" min="100" max="5000"
          defaultValue="200" required /></label>
      </>}
      {!report.validated_domain && <label className="inference-check">
        <input type="checkbox" name="acknowledge" required /> I acknowledge the physical scope warning.
      </label>}
    </SubmissionForm>}
  </>;
}

export function InferenceSelection({ base, assets, datasets, selectBatch }: {
  base: string; assets: Asset[]; datasets: Dataset[]; selectBatch: (id: string) => void;
}) {
  const [assetId, setAssetId] = useState('');
  const [datasetId, setDatasetId] = useState('');
  const assetField = useId();
  const datasetField = useId();
  const eligible = assets.filter(item => !item.archived_at);
  const asset = eligible.find(item => item.id === assetId) ?? eligible.find(item => item.active_model_id) ?? eligible[0];
  if (!asset) return <p className="notice">Register an asset before running inference.</p>;
  const inputs = datasets.filter(item => item.asset_id === asset.id);
  const dataset = inputs.find(item => item.id === datasetId) ?? inputs[0];
  return <>
    <section className="panel detail workflow-form">
      <h2>Batch input</h2>
      <div className="inference-selectors">
        <div className="field">
          <label htmlFor={assetField}>Asset</label>
          <select id={assetField} value={asset.id} onChange={event => setAssetId(event.target.value)}>
            {eligible.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </div>
        <div className="field">
          <label htmlFor={datasetField}>Dataset</label>
          <select id={datasetField} value={dataset?.id ?? ''} disabled={!dataset}
            onChange={event => setDatasetId(event.target.value)}>
            {inputs.map(item => <option key={item.id} value={item.id}>{item.name} · {datasetLabels[item.status]}</option>)}
            {!dataset && <option value="">No imported datasets</option>}
          </select>
        </div>
      </div>
      {!asset.active_model_id && <p>Activate a frozen release for this asset in <Link to="/models">Models</Link>.</p>}
    </section>
    {asset.active_model_id && dataset && <QueueInference key={`${asset.id}/${dataset.id}/${asset.active_model_id}`}
      base={base} asset={asset} dataset={dataset} model={asset.active_model_id} selectBatch={selectBatch} />}
  </>;
}

function PredictionDetails({ prediction }: { prediction: Prediction }) {
  return <details className="inference-prediction">
    <summary><span>Cycle <code>{prediction.source_cycle_key}</code></span><strong>{classes[prediction.predicted_class]}</strong></summary>
    <div>
      <PredictionEvidence prediction={prediction} />
      <Link to={`/review?prediction=${prediction.id}`}>Open prediction review</Link>
    </div>
  </details>;
}

export function PredictionEvidence({ prediction }: { prediction: Prediction }) {
  const { explanation } = prediction;
  return <>
      <p className="muted">Published by this app <time dateTime={prediction.created_at}>
        {date.format(new Date(prediction.created_at))}
      </time></p>
      <dl className="facts">{prediction.probabilities.map((probability, index) =>
        <div key={index}><dt>{classes[index]}</dt><dd>{(probability * 100).toFixed(1)}%</dd></div>)}</dl>
      {explanation && <>
        <h3>{methods[explanation.method]}</h3>
        <p>Model <code>{explanation.model_id.slice(0, 8)}</code> · Method v{explanation.method_version}</p>
        {explanation.limitations.map(limit => <p className="muted" key={limit}>{limit}</p>)}
        {explanation.intercept !== undefined && <p>Class intercept {numerical.format(explanation.intercept)} ·
          Other feature contributions {numerical.format(explanation.omitted_contribution ?? 0)}</p>}
        {explanation.features.length > 0 && <ul className="inference-feature-list">
          {explanation.features.map(feature => <li key={feature.feature}>
            <code>{feature.feature}</code><span>{numerical.format(feature.value)} {feature.unit}
              {feature.perturbed_value !== undefined && <> → {numerical.format(feature.perturbed_value)} {feature.unit}</>}
            </span><span>{explanation.method === 'perturbation_sensitivity' ? 'Probability change' : 'Contribution'}{' '}
              <strong>{numerical.format(feature.contribution)}</strong></span>
          </li>)}
        </ul>}
      </>}
  </>;
}

export function BatchDetails({ base, batch, job, predictions, asset, dataset, back, next, previous }: {
  base: string; batch: Batch; job: ReadState<Job>; predictions: ReadState<PredictionPage>; asset?: Asset; dataset?: Dataset;
  back: boolean; next: (cursor: string) => void; previous: () => void;
}) {
  const [paused, setPaused] = useState<PredictionPage | null>(null);
  const paced = batch.mode === 'paced_replay';
  const page = paused ? { kind: 'ready' as const, data: paused } : predictions;
  return <>
    <section className="panel detail">
      <div className="detail-title"><h2>{modes[batch.mode]}</h2>{batch.simulation && <span className="badge neutral">Simulation</span>}</div>
      <dl className="facts">
        <div><dt>Asset</dt><dd>{asset?.name ?? batch.asset_id}</dd></div>
        <div><dt>Dataset</dt><dd><Link to={`/datasets/${batch.dataset_id}`}>{dataset?.name ?? batch.dataset_id}</Link></dd></div>
        <div><dt>Pinned model</dt><dd><Link to={`/models?model=${batch.model_id}&asset=${batch.asset_id}`}>{batch.model_id.slice(0, 8)}</Link></dd></div>
        <div><dt>Saved predictions</dt><dd>{batch.prediction_count}</dd></div>
      </dl>
      {paced && <p className="scope-note">Local replay of completed cycles.
        {batch.replay_interval_ms != null && <> Minimum publication interval {batch.replay_interval_ms} ms.</>}{' '}
        Source-key order has no verified operating chronology.</p>}
      {batch.compatibility.scope_warning && <p className="scope-note">{batch.compatibility.scope_warning}</p>}
      {batch.evaluation_scope === 'exploratory' && <p className="scope-note">Exploratory model evaluation.</p>}
      <ReadPanel state={job}>{value => <>
        <div className="inference-job"><JobBadge status={value.status} /><Link to={`/jobs/${batch.job_id}`}>Open job</Link></div>
        <JobProgress job={value} worker="unknown" />
      </>}</ReadPanel>
    </section>
    <section className="panel detail">
      <h2>Cycle predictions</h2>
      {batch.prediction_count > 0 && <a href={`${base}/inference-batches/${batch.id}/predictions.csv`} download>
        Download saved predictions (CSV)
      </a>}
      <p className="muted">Model probabilities are uncalibrated. Measuring accuracy requires accepted human labels.</p>
      <ReadPanel state={page}>{data => <>
        {paced && <button type="button" onClick={() => setPaused(paused ? null : data)}>
          {paused ? 'Resume display' : 'Pause display'}
        </button>}
        {paused && <p role="status">Display paused. Job progress still updates.</p>}
        {data.items.length === 0 && <p>{paused ? 'The paused view has no predictions.' :
          'No predictions have been published for this batch.'}</p>}
        {data.items.map(prediction => <PredictionDetails key={prediction.id} prediction={prediction} />)}
        {(back || data.next_cursor) && <div className="inference-pages">
          <button type="button" disabled={!back || !!paused} onClick={previous}>Previous cycles</button>
          <button type="button" disabled={!data.next_cursor || !!paused} onClick={() => {
            if (data.next_cursor) next(data.next_cursor);
          }}>Next cycles</button>
        </div>}
      </>}</ReadPanel>
    </section>
  </>;
}

export function BatchHistory({ batches, selected, select, assets }: {
  batches: Batch[]; selected: string; select: (id: string) => void; assets: Asset[];
}) {
  if (!batches.length) return <p className="notice">No saved inference batches.</p>;
  return <section className="panel detail workflow-form">
    <h2>Saved batches</h2>
    <label>Batch <select value={selected} onChange={event => select(event.target.value)}>
      {!batches.some(batch => batch.id === selected) && <option value={selected}>Selected batch</option>}
      {batches.slice().reverse().map(batch => <option key={batch.id} value={batch.id}>
        {assets.find(asset => asset.id === batch.asset_id)?.name ?? batch.asset_id.slice(0, 8)} · {modes[batch.mode]} · {date.format(new Date(batch.created_at))}
      </option>)}
    </select></label>
  </section>;
}

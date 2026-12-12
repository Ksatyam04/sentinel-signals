import { useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { classes } from './inference';
import type { Batch } from './inference';
import { JobBadge, JobProgress } from './job-progress';
import type { RegistryModel } from './model-registry';
import type { Page } from './prediction-review';
import { ReadPanel } from './read-state';
import { mutate } from './validation-api';
import type { Asset, Dataset, Receipt } from './validation-api';
import { SubmissionForm } from './validation-forms';
import type { Job, ReadState } from './workflow';

interface Distribution {
  feature: string;
  unit: string;
  status: 'available' | 'insufficient_samples' | 'incompatible';
  ks_statistic: number | null;
  batch_count: number | null;
  reference_count: number;
  batch_missing_fraction: number | null;
  reference_missing_fraction: number | null;
  histogram: { edges: number[]; batch: number[]; reference: number[] } | null;
}

export interface MonitoringRun {
  id: string;
  asset_id: string;
  batch_id: string;
  served_model_id: string;
  reference_model_id: string;
  job_id: string;
  job_status: Job['status'];
  created_at: string;
  simulation: boolean;
  perturbation: 'ps1_mean_offset_1_bar' | null;
  distribution_metrics: Distribution[];
  accepted_label_count: number | null;
  label_backed_metrics: {
    accuracy: number;
    correct_count: number;
    class_metrics: { class_id: number; support: number }[];
  } | null;
  label_coverage: {
    fraction: number | null;
    median_review_seconds: number | null;
    sources: { source: string; count: number }[];
    as_of: string;
  } | null;
  quality: {
    accepted_cycles: number;
    quarantined_cycles: number;
    quarantined_fraction: number;
    prediction_count: number;
    predicted_class_counts: number[];
    runtime_seconds: number | null;
    error_attempt_count: number;
    submitted_at: string;
    finished_at: string;
  } | null;
  reference: {
    cycle_count: number;
    minimum_comparison_cycles: number;
    feature_profile: string;
    extractor_version: string;
    validation_scope: string;
    compatibility_codes: string[];
  } | null;
  limitations: string[];
}

const date = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
const number = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 4 });
const percentage = new Intl.NumberFormat(undefined, { style: 'percent', maximumFractionDigits: 1 });
const status = { available: 'Available', insufficient_samples: 'Insufficient samples', incompatible: 'Incompatible schema' };
const formatPercent = (fraction: number | null) => fraction === null ? 'Unavailable' : percentage.format(fraction);
const seconds = (value: number | null) => value === null ? 'Unavailable' : `${number.format(value)} s`;

function AppTime({ value }: { value: string }) {
  return <time dateTime={value}>{date.format(new Date(value))}</time>;
}

export function MonitoringForm({ path, batches, models, assets, datasets, simulation, queued }: {
  path: string; batches: Batch[]; models: RegistryModel[]; assets: Asset[]; datasets: Dataset[];
  simulation: boolean; queued: (id: string) => void;
}) {
  const [assetId, setAssetId] = useState('');
  const [batchId, setBatchId] = useState('');
  const versions = models.filter(model => model.frozen_at && !model.archived_at);
  const equipment = [...new Set(batches.map(batch => batch.asset_id))];
  const asset = equipment.includes(assetId) ? assetId : equipment[0];
  const inputs = batches.filter(batch => batch.asset_id === asset).reverse();
  const batch = inputs.find(item => item.id === batchId) ?? inputs[0];
  if (!batch) return <p className="notice">Finish a {simulation ? 'simulated' : 'measured'} inference batch to create a report.</p>;
  if (!versions.length) return <p className="notice">Freeze a model to use its development reference.</p>;
  const defaultModel = versions.find(model => model.id === batch.model_id) ?? versions[0];
  return <SubmissionForm title="Compare batch with reference" label="Run comparison" submit={async (data, key) => {
    const receipt = await mutate<Receipt>(path, {
      batch_id: batch.id,
      reference_model_id: data.get('reference'),
      ...(data.get('perturbation') ? { perturbation: data.get('perturbation') } : {}),
    }, key);
    queued(receipt.resource_id);
  }}>
    <label>Asset <select value={asset} onChange={event => setAssetId(event.target.value)}>
      {equipment.map(id => <option key={id} value={id}>{assets.find(item => item.id === id)?.name ?? id}</option>)}
    </select></label>
    <label>Completed batch <select value={batch.id} onChange={event => setBatchId(event.target.value)}>
      {inputs.map(item => <option key={item.id} value={item.id}>
        {datasets.find(dataset => dataset.id === item.dataset_id)?.name ?? item.id.slice(0, 8)}
        {' · '}{item.mode === 'paced_replay' ? 'Replay' : 'Batch'}{' · '}{date.format(new Date(item.created_at))}
      </option>)}
    </select></label>
    <label>Reference model <select key={batch.id} name="reference" defaultValue={defaultModel.id}>
      {versions.map(model => <option key={model.id} value={model.id}>{model.name} · {model.id.slice(0, 8)}</option>)}
    </select></label>
    {simulation && <label>Feature perturbation <select name="perturbation">
      <option value="">None</option><option value="ps1_mean_offset_1_bar">PS1 mean +1 bar</option>
    </select></label>}
  </SubmissionForm>;
}

export function MonitoringHistory({ page, selected, select }: {
  page: Page<MonitoringRun>; selected?: string; select: (id: string) => void;
}) {
  return <section className="panel detail">
    <h2>Saved reports</h2>
    {page.items.length === 0 ? <p>No reports in this view.</p> : <ul className="monitoring-history">
      {page.items.map(report => <li key={report.id}>
        <button type="button" aria-pressed={report.id === selected} onClick={() => select(report.id)}>
          <AppTime value={report.created_at} /> · {report.id.slice(0, 8)}
        </button><JobBadge status={report.job_status} />
      </li>)}
    </ul>}
  </section>;
}

function FeatureComparison({ features, minimum }: { features: Distribution[]; minimum: number }) {
  const featureId = useId();
  const [name, setName] = useState('PS1__mean');
  const feature = features.find(item => item.feature === name) ?? features[0];
  if (!feature) return null;
  const histogram = feature.histogram;
  const largest = histogram && Math.max(1, ...histogram.batch, ...histogram.reference);
  return <section className="panel detail monitoring-feature">
    <h2>Feature distribution</h2>
    <div className="monitoring-feature-control">
      <label htmlFor={featureId}>Feature</label>
      <select id={featureId} value={feature.feature} onChange={event => setName(event.target.value)}>
        {features.map(item => <option key={item.feature} value={item.feature}>
          {item.feature.replace('__', ' · ')} ({item.unit})
        </option>)}
      </select>
    </div>
    <dl className="facts">
      <div><dt>Batch samples</dt><dd>{feature.batch_count ?? 'Unavailable'}</dd></div>
      <div><dt>Reference samples</dt><dd>{feature.reference_count}</dd></div>
      <div><dt>Batch missing</dt><dd>{formatPercent(feature.batch_missing_fraction)}</dd></div>
      <div><dt>Reference missing</dt><dd>{formatPercent(feature.reference_missing_fraction)}</dd></div>
      <div><dt>KS distance</dt><dd>{feature.ks_statistic === null ? status[feature.status] : number.format(feature.ks_statistic)}</dd></div>
    </dl>
    {feature.status === 'insufficient_samples' && <p>KS distance requires {minimum} finite cycles in each sample.</p>}
    {histogram && largest && <table className="monitoring-histogram">
      <caption>Cycle count per bin</caption>
      <thead><tr><th scope="col">Range ({feature.unit})</th><th scope="col">Batch</th><th scope="col">Reference</th></tr></thead>
      <tbody>{histogram.reference.map((reference, i) => {
        const low = histogram.edges[i];
        const high = histogram.edges[i + 1];
        return <tr key={i}>
          <th scope="row">{low === high ? number.format(low) : `${number.format(low)} to ${number.format(high)}`}</th>
          {[histogram.batch[i], reference].map((count, cohort) => <td key={cohort}>
            <span aria-hidden="true" className={cohort ? 'reference-bar' : 'batch-bar'}
              style={{ width: `${100 * count / largest}%` }} />
            <span>{count}</span>
          </td>)}
        </tr>;
      })}</tbody>
    </table>}
  </section>;
}

function Performance({ report }: { report: MonitoringRun }) {
  const metrics = report.label_backed_metrics;
  const coverage = report.label_coverage;
  return <section className="panel detail">
    <h2>Accepted-label accuracy</h2>
    <dl className="facts">
      <div><dt>Accuracy</dt><dd>{metrics ? formatPercent(metrics.accuracy) : 'Unavailable'}</dd></div>
      <div><dt>Accepted labels</dt><dd>{report.accepted_label_count} of {report.quality?.prediction_count} predictions</dd></div>
      <div><dt>Label coverage</dt><dd>{formatPercent(coverage?.fraction ?? null)}</dd></div>
      {metrics && coverage && <>
        <div><dt>Correct predictions</dt><dd>{metrics.correct_count}</dd></div>
        <div><dt>Median review delay</dt><dd>{seconds(coverage.median_review_seconds)}</dd></div>
      </>}
    </dl>
    {!metrics && <p>No accepted labels from measured inference were available for this snapshot.</p>}
    {metrics && coverage && <>
      <p>Reviewed class support</p>
      <ul>{metrics.class_metrics.map(item => <li key={item.class_id}>{classes[item.class_id]} · {item.support}</li>)}</ul>
      <p>Evidence sources</p>
      <ul>{coverage.sources.map(item => <li key={item.source}>{item.source} · {item.count}</li>)}</ul>
    </>}
    {coverage && <p className="muted">Labels as of <AppTime value={coverage.as_of} /></p>}
  </section>;
}

export function MonitoringReport({ report, job }: { report: MonitoringRun; job: ReadState<Job> }) {
  const { quality, reference } = report;
  return <>
    <section className="panel detail monitoring-record">
      <div className="detail-title"><h2>{report.simulation ? 'Simulation comparison' : 'Measured comparison'}</h2>
        <JobBadge status={report.job_status} /></div>
      <div className="monitoring-links">
        <Link to={`/inference?batch=${report.batch_id}`}>Inference batch</Link>
        <Link to={`/models?asset=${report.asset_id}&model=${report.served_model_id}`}>Served model</Link>
        <Link to={`/models?model=${report.reference_model_id}`}>Reference model</Link>
        <Link to={`/jobs/${report.job_id}`}>Report job</Link>
      </div>
      {report.perturbation && reference && <p className="scope-note">{reference.compatibility_codes.length > 0
        ? 'PS1 mean offset unavailable for this reference schema.' : 'Simulation offset · PS1 mean +1 bar'}</p>}
      {!quality && <ReadPanel state={job}>{data => <JobProgress job={data} worker="unknown" />}</ReadPanel>}
      {quality && reference && <>
        <dl className="facts">
          <div><dt>Validated cycles</dt><dd>{quality.accepted_cycles}</dd></div>
          <div><dt>Quarantined cycles</dt><dd>{quality.quarantined_cycles} ({formatPercent(quality.quarantined_fraction)})</dd></div>
          <div><dt>Saved predictions</dt><dd>{quality.prediction_count}</dd></div>
          <div><dt>Inference runtime</dt><dd>{seconds(quality.runtime_seconds)}</dd></div>
          <div><dt>Inference attempt errors</dt><dd>{quality.error_attempt_count}</dd></div>
          <div><dt>Development reference</dt><dd>{reference.cycle_count} cycles</dd></div>
        </dl>
        <p>Predicted class counts · {quality.predicted_class_counts.map((count, i) => `${classes[i]} (${count})`).join(', ')}</p>
        <p>Reference {report.reference_model_id.slice(0, 8)} · {reference.feature_profile} · {reference.extractor_version}</p>
        <p className="muted">App processing finished <AppTime value={quality.finished_at} /></p>
        {reference.compatibility_codes.length > 0 && <p className="scope-note">Schema findings · {reference.compatibility_codes.join(', ')}</p>}
      </>}
    </section>
    {quality && !report.simulation && <Performance report={report} />}
    {reference && <FeatureComparison features={report.distribution_metrics} minimum={reference.minimum_comparison_cycles} />}
    {report.limitations.length > 0 && <section className="panel detail">
      <h2>Scope and limitations</h2><ul>{report.limitations.map(item => <li key={item}>{item}</li>)}</ul>
    </section>}
  </>;
}

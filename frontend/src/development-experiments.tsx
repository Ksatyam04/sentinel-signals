import { Link } from 'react-router-dom';
import { JobBadge, JobProgress } from './job-progress';
import { ReadPanel } from './read-state';
import { mutate } from './validation-api';
import type { Dataset, Receipt } from './validation-api';
import { SubmissionForm } from './validation-forms';
import type { Job, ReadState } from './workflow';

export interface DevelopmentSplit {
  id: string;
  dataset_id: string;
  feature_set_id: string;
  holdout_state: string;
  development_cycles: number;
  holdout_cycles: number;
  assignment_sha256: string;
  limitations: string[];
}

interface CandidateMetrics {
  configuration: { algorithm: string };
  metrics: {
    macro_f1: number;
    balanced_accuracy: number;
    class_metrics: { class_id: number; support: number }[];
  };
}

export interface DevelopmentExperiment {
  id: string;
  job_id: string;
  split_protocol_id: string;
  candidate_model_ids: string[];
  development_report: {
    candidates: CandidateMetrics[];
    usage: { wall_seconds: number; peak_memory_mb: number | null; fits: number };
  } | null;
}

const candidates = [
  { algorithm: 'dummy' },
  { algorithm: 'logistic_regression', regularization_c: 1 },
  { algorithm: 'random_forest', n_estimators: 24, max_depth: 4 },
];
const labels: Record<string, string> = {
  dummy: 'Majority-class dummy',
  logistic_regression: 'Standardized logistic regression',
  random_forest: 'Small random forest',
};

function Result({ experiment }: { experiment: DevelopmentExperiment }) {
  const report = experiment.development_report;
  if (!report) return <p className="muted">Results appear after the worker completes the development fits.</p>;
  return <section className="panel detail">
    <h2>Development results</h2>
    <p>Out-of-fold scores for pump leakage classes 0, 1 and 2. Release evaluation is handled separately.</p>
    <table className="record-table development-scores" role="table" aria-label="Development candidate scores">
        <thead role="rowgroup"><tr role="row"><th scope="col" role="columnheader">Candidate</th>
          <th scope="col" role="columnheader">Macro F1</th><th scope="col" role="columnheader">Balanced accuracy</th>
          <th scope="col" role="columnheader">Cycle support (0 / 1 / 2)</th></tr></thead>
        <tbody role="rowgroup">{report.candidates.map((candidate, index) => {
          const model = experiment.candidate_model_ids[index];
          const { configuration, metrics } = candidate;
          const name = labels[configuration.algorithm] ?? configuration.algorithm;
          return <tr key={model ?? configuration.algorithm} role="row">
            <th scope="row" role="rowheader">{model ? <Link to={`/models?model=${model}`}>{name}</Link> : name}</th>
            <td role="cell"><span className="cell-label" aria-hidden="true">Macro F1</span>{metrics.macro_f1.toFixed(3)}</td>
            <td role="cell"><span className="cell-label" aria-hidden="true">Balanced accuracy</span>
              {metrics.balanced_accuracy.toFixed(3)}</td>
            <td role="cell"><span className="cell-label" aria-hidden="true">Cycle support (0 / 1 / 2)</span>
              {metrics.class_metrics.map(item => item.support).join(' / ')}</td>
          </tr>;
        })}</tbody>
    </table>
    <p>{report.usage.fits} completed fits · {report.usage.wall_seconds.toFixed(2)} s
      {report.usage.peak_memory_mb === null ? '' : ` · ${report.usage.peak_memory_mb.toFixed(2)} MiB peak`}</p>
  </section>;
}

export function DevelopmentExperiments({ base, canWrite, datasets, dataset, splits, split, experiments,
  experiment, job, selectDataset, selectSplit, selectExperiment, queue }: {
  base: string; canWrite: boolean; datasets: ReadState<Dataset[]>; dataset?: Dataset;
  splits: ReadState<DevelopmentSplit[]>; split?: DevelopmentSplit;
  experiments: ReadState<DevelopmentExperiment[]>; experiment?: DevelopmentExperiment;
  job?: ReadState<Job>; selectDataset: (id: string) => void; selectSplit: (id: string) => void;
  selectExperiment: (id: string) => void; queue: (receipt: Receipt, experimentId?: string) => void;
}) {
  return <>
    <section className="panel detail">
      <h2>Development dataset</h2>
      <ReadPanel state={datasets}>{rows => dataset ? <label>Validated dataset <select value={dataset.id}
        onChange={event => selectDataset(event.target.value)}>
        {rows.filter(item => item.status === 'valid').map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label> : <p>Upload a compatible archive with pump leakage labels to begin.</p>}</ReadPanel>
    </section>
    {canWrite && dataset && <>
      <SubmissionForm key={`features/${dataset.id}`} title="Feature extraction" label="Extract native features" submit={async (_, key) => {
        queue(await mutate<Receipt>(`${base}/datasets/${dataset.id}/features`,
          { extractor_version: 'hydraulic-features-v1', profile: 'low_memory_v1' }, key));
      }}><p>Use the five required native channels and their recorded units.</p></SubmissionForm>
      <SubmissionForm key={`split/${dataset.id}`} title="Cycle partition" label="Seal cycle split" submit={async (_, key) => {
        const data = await mutate<DevelopmentSplit>(`${base}/split-protocols`, {
          dataset_id: dataset.id, method: 'cycle_stratified', seed: 447, holdout_fraction: 0.2, cv_folds: 3,
        }, key);
        selectSplit(data.id);
      }}><p>Run feature extraction first. This split reserves 20% of each supported class and uses three development folds.</p></SubmissionForm>
    </>}
    {dataset && <section className="panel detail">
      <h2>Split protocol</h2>
      <ReadPanel state={splits}>{rows => split ? <>
        <label>Cycle split <select value={split.id} onChange={event => selectSplit(event.target.value)}>
          {rows.map(item => <option key={item.id} value={item.id}>
            {item.id.slice(0, 8)} · {item.holdout_state}
          </option>)}
        </select></label>
        <p>{split.development_cycles} development cycles · {split.holdout_cycles} holdout cycles</p>
        {split.limitations.map(item => <p key={item}>{item}</p>)}
      </> : <p>No cycle split is saved for this dataset.</p>}</ReadPanel>
    </section>}
    {canWrite && split?.holdout_state === 'sealed' &&
      <SubmissionForm key={split.id} title="Bounded candidate comparison" label="Run development experiment" submit={async (_, key) => {
        const receipt = await mutate<Receipt>(`${base}/experiments`, {
          feature_set_id: split.feature_set_id, split_protocol_id: split.id, candidates,
          resource_budget: { cpu_threads: 2, max_seconds: 90, max_candidates: candidates.length },
        }, key);
        queue(receipt, receipt.resource_id);
      }}><p>Compare dummy, logistic regression and a 24-tree random forest. Budget is two CPU threads for up to 90 seconds.</p>
      </SubmissionForm>}
    <section className="panel detail">
      <h2>Experiment history</h2>
      <ReadPanel state={experiments}>{rows => rows.length ? <label>Saved experiment <select value={experiment?.id ?? ''}
        onChange={event => selectExperiment(event.target.value)}>
        <option value="">Choose an experiment</option>
        {rows.map(row => <option key={row.id} value={row.id}>{row.id.slice(0, 8)}</option>)}
      </select></label> : <p>No development experiment has been submitted.</p>}</ReadPanel>
    </section>
    {job && <ReadPanel state={job}>{value =>
      // Publication is atomic, but these browser reads can finish in different orders.
      (value.id !== experiment?.job_id || !experiment.development_report || value.status === 'succeeded') &&
      <section className="panel detail">
        <h2>Development job</h2><JobBadge status={value.status} /><JobProgress job={value} worker="unknown" />
        <Link to={`/jobs/${value.id}`}>Open job</Link>
      </section>
    }</ReadPanel>}
    {experiment && <Result experiment={experiment} />}
  </>;
}

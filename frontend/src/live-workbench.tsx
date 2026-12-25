import { useCallback, useEffect, useState } from 'react';
import { Link, useLocation, useMatch, useSearchParams } from 'react-router-dom';
import { DevelopmentExperiments } from './development-experiments';
import type { DevelopmentExperiment, DevelopmentSplit } from './development-experiments';
import { JobBadge, JobProgress } from './job-progress';
import { BatchDetails, BatchHistory, InferenceSelection } from './inference';
import type { Batch, Prediction, PredictionPage } from './inference';
import { MonitoringForm, MonitoringHistory, MonitoringReport } from './monitoring';
import type { MonitoringRun } from './monitoring';
import { ModelRegistry } from './model-registry';
import type { Deployment, Evaluation, RegistryModel, RegistrySplit } from './model-registry';
import { AnnotationRecord, PredictionList, RequestHeader, RequestLabel, ReviewEvidence, ReviewPages,
  SubmitAnnotation } from './prediction-review';
import type { Annotation, LabelRequest, Page } from './prediction-review';
import { ReadPanel } from './read-state';
import { api, ApiError, mutate, records } from './validation-api';
import type { Asset, Cycle, Dataset, Identity, Membership, Profile } from './validation-api';
import { CancelJob, ErrorMessage, NewAsset, SignIn, UploadArchive } from './validation-forms';
import { Workbench } from './workbench';
import { datasetLabels, provenanceLabels } from './workflow';
import type { AssetRow, Connection, CycleSignals, Job, ReadState } from './workflow';

function useRead<T>(path: string | null, revision: number, onExpired: () => void,
                    load: (path: string, signal: AbortSignal) => Promise<T>) {
  const [result, setResult] = useState<{ path: string; state: ReadState<T> }>();
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    load(path, controller.signal).then(data => {
      if (!controller.signal.aborted) setResult({ path, state: { kind: 'ready', data } });
    }).catch((error: unknown) => {
      if (controller.signal.aborted) return;
      if (error instanceof ApiError && error.status === 401) {
        onExpired();
        return;
      }
      setResult(previous => {
        const state = previous?.path === path ? previous.state : undefined;
        if (error instanceof ApiError && error.status === 403) return { path, state: { kind: 'forbidden' } };
        if (error instanceof ApiError && error.status === 404) {
          return { path, state: { kind: 'empty', message: 'This record is unavailable in the selected workspace.' } };
        }
        if (state?.kind === 'ready' || state?.kind === 'stale') {
          return { path, state: { kind: 'stale', data: state.data } };
        }
        return { path, state: {
          kind: 'error', message: error instanceof ApiError ? error.message : 'The local API is unreachable.',
          requestId: error instanceof ApiError ? error.trace : undefined,
        } };
      });
    });
    return () => controller.abort();
  }, [path, revision, onExpired, load]);

  const state: ReadState<T> = result && result.path === path ? result.state : { kind: 'loading' };
  return state;
}

function record<T>(path: string, signal: AbortSignal) {
  return api<T>(path, { signal });
}

async function cycleSignals(path: string, signal: AbortSignal): Promise<CycleSignals> {
  const { duration_seconds, ...cycle } = await record<Omit<CycleSignals, 'durationSeconds'>
    & { duration_seconds: number }>(path, signal);
  return { ...cycle, durationSeconds: duration_seconds };
}

function available<T>(state: ReadState<T>): T | undefined {
  return state.kind === 'ready' || state.kind === 'stale' ? state.data : undefined;
}

function SelectedBatch({ base, batchId, assets, datasets, revision, onExpired }: {
  base: string; batchId: string; assets: Asset[]; datasets: Dataset[]; revision: number; onExpired: () => void;
}) {
  const [cursors, setCursors] = useState<string[]>([]);
  const batch = useRead<Batch>(`${base}/inference-batches/${encodeURIComponent(batchId)}`, revision, onExpired, record);
  const jobId = available(batch)?.job_id;
  const job = useRead<Job>(jobId ? `${base}/jobs/${jobId}` : null, revision, onExpired, record);
  const params = new URLSearchParams({ batch_id: batchId, limit: '25' });
  if (cursors.length) params.set('cursor', cursors[cursors.length - 1]);
  const predictions = useRead<PredictionPage>(jobId ? `${base}/predictions?${params}` : null, revision, onExpired, record);
  return <ReadPanel state={batch}>{item => <BatchDetails base={base} batch={item} job={job} predictions={predictions}
    asset={assets.find(asset => asset.id === item.asset_id)} dataset={datasets.find(data => data.id === item.dataset_id)}
    back={cursors.length > 0} previous={() => setCursors(cursors.slice(0, -1))}
    next={cursor => setCursors([...cursors, cursor])} />}</ReadPanel>;
}

function InferenceWorkspace({ base, canWrite, revision, refresh, onExpired }: {
  base: string; canWrite: boolean; revision: number; refresh: () => void; onExpired: () => void;
}) {
  const [query, setQuery] = useSearchParams();
  const assets = useRead<Asset[]>(`${base}/assets`, revision, onExpired, records);
  const datasets = useRead<Dataset[]>(`${base}/datasets`, revision, onExpired, records);
  const batches = useRead<Batch[]>(`${base}/inference-batches`, revision, onExpired, records);
  const batchId = query.get('batch') ?? available(batches)?.at(-1)?.id;
  const select = (batch: string) => {
    setQuery({ batch });
    refresh();
  };
  return <div className="inference-layout">
    <div className="inference-controls">
      <ReadPanel state={batches}>{rows => <BatchHistory batches={rows} selected={batchId ?? ''}
        assets={available(assets) ?? []} select={select} />}</ReadPanel>
      {canWrite && <ReadPanel state={assets}>{assetRows => <ReadPanel state={datasets}>{inputRows =>
        <InferenceSelection assets={assetRows} datasets={inputRows} base={base} selectBatch={select} />
      }</ReadPanel>}</ReadPanel>}
    </div>
    <div className="inference-results">
      {batchId && <SelectedBatch key={batchId} base={base} batchId={batchId} assets={available(assets) ?? []}
        datasets={available(datasets) ?? []} revision={revision} onExpired={onExpired} />}
    </div>
  </div>;
}

interface ReviewProps {
  base: string;
  canWrite: boolean;
  revision: number;
  refresh: () => void;
  onExpired: () => void;
}

function MonitoringWorkspace({ base, canWrite, revision, refresh, onExpired, simulation }: ReviewProps & {
  simulation: boolean;
}) {
  const [query, setQuery] = useSearchParams();
  const [cursors, setCursors] = useState<string[]>([]);
  const path = `${base}/monitoring-runs`;
  const scope = `simulation=${simulation}`;
  const cursor = cursors.at(-1);
  const reports = useRead<Page<MonitoringRun>>(`${path}?${scope}${cursor ? `&cursor=${cursor}` : ''}`,
    revision, onExpired, record);
  const id = query.get('report') ?? available(reports)?.items[0]?.id;
  const report = useRead<MonitoringRun>(id ? `${path}/${encodeURIComponent(id)}` : null, revision, onExpired, record);
  const jobId = available(report)?.simulation === simulation ? available(report)?.job_id : undefined;
  const job = useRead<Job>(jobId ? `${base}/jobs/${jobId}` : null, revision, onExpired, record);
  const assets = useRead<Asset[]>(canWrite ? `${base}/assets` : null, revision, onExpired, records);
  const datasets = useRead<Dataset[]>(canWrite ? `${base}/datasets` : null, revision, onExpired, records);
  const batches = useRead<Batch[]>(canWrite ? `${base}/inference-batches?${scope}&completed=true` : null,
    revision, onExpired, records);
  const models = useRead<RegistryModel[]>(canWrite ? `${base}/models` : null, revision, onExpired, records);
  const select = (reportId: string) => setQuery({ simulation: String(simulation), report: reportId });

  return <>
    <nav className="monitoring-tabs" aria-label="Monitoring scope">
      <Link to="/monitoring" aria-current={simulation ? undefined : 'page'}>Measured monitoring</Link>
      <Link to="/monitoring?simulation=true" aria-current={simulation ? 'page' : undefined}>Simulation reports</Link>
    </nav>
    {simulation && <p className="notice scope-note"><strong>Simulation only.</strong> These reports are excluded from measured totals.</p>}
    <div className="inference-layout">
      <div className="inference-controls">
        <ReadPanel state={reports}>{page => <>
          <MonitoringHistory page={page} selected={id} select={select} />
          <ReviewPages cursors={cursors} setCursors={next => {
            setCursors(next);
            setQuery({ simulation: String(simulation) });
          }} next={page.next_cursor} name="reports" />
        </>}</ReadPanel>
        {canWrite && <ReadPanel state={batches}>{rows => <ReadPanel state={models}>{versions =>
          <MonitoringForm path={path} batches={rows} models={versions} assets={available(assets) ?? []}
            datasets={available(datasets) ?? []} simulation={simulation} queued={reportId => {
              setCursors([]);
              select(reportId);
              refresh();
            }} />
        }</ReadPanel>}</ReadPanel>}
      </div>
      <div className="inference-results">
        {id && <ReadPanel state={report}>{item => item.simulation === simulation
          ? <MonitoringReport key={item.id} report={item} job={job} />
          : <p className="notice">Open this report in its <Link to={`/monitoring?simulation=${item.simulation}&report=${item.id}`}>
            {item.simulation ? 'simulation' : 'measured'} view</Link>.</p>}</ReadPanel>}
      </div>
    </div>
  </>;
}

function RequestAnnotations({ base, canWrite, revision, refresh, onExpired, request }: ReviewProps & {
  request: LabelRequest;
}) {
  const [cursors, setCursors] = useState<string[]>([]);
  const path = `${base}/label-requests/${request.id}/annotations`;
  const params = new URLSearchParams({ limit: '10' });
  if (cursors.length) params.set('cursor', cursors[cursors.length - 1]);
  const history = useRead<Page<Annotation>>(`${path}?${params}`, revision, onExpired, record);
  return <ReadPanel state={history}>{data => <>
    {canWrite && history.kind === 'ready' && request.status === 'open' && !cursors.length &&
      <SubmitAnnotation path={path} refresh={refresh} />}
    {data.items.length === 0 && <p>No annotation has been submitted for this request.</p>}
    {data.items.map(annotation => <AnnotationRecord key={annotation.id} annotation={annotation} base={base}
      canReview={canWrite && history.kind === 'ready' && request.status === 'submitted'} refresh={refresh} />)}
    <ReviewPages cursors={cursors} setCursors={setCursors} next={data.next_cursor} name="annotations" />
  </>}</ReadPanel>;
}

function SelectedPrediction({ predictionId, ...props }: ReviewProps & { predictionId: string }) {
  const { base, canWrite, revision, refresh, onExpired } = props;
  const [cursors, setCursors] = useState<string[]>([]);
  const [requestId, setRequestId] = useState('');
  const path = `${base}/predictions/${encodeURIComponent(predictionId)}`;
  const prediction = useRead<Prediction>(path, revision, onExpired, record);
  const params = new URLSearchParams({ prediction_id: predictionId, limit: '10' });
  if (cursors.length) params.set('cursor', cursors[cursors.length - 1]);
  const requests = useRead<Page<LabelRequest>>(available(prediction) ? `${base}/label-requests?${params}` : null,
    revision, onExpired, record);
  return <>
    <p><Link to="/review">All predictions</Link></p>
    <ReadPanel state={prediction}>{item => <div className="review-layout">
      <div><ReviewEvidence prediction={item} path={path} canWrite={canWrite && prediction.kind === 'ready'}
        refresh={refresh} /></div>
      <div><ReadPanel state={requests}>{page => {
        const request = page.items.find(row => row.id === requestId) ?? page.items[0];
        const writable = canWrite && requests.kind === 'ready';
        const active = page.items.some(row => row.status === 'open' || row.status === 'submitted');
        return <>
          {writable && !cursors.length && !active &&
            <RequestLabel path={path} correction={item.accepted_label !== null} refresh={() => {
              setRequestId('');
              refresh();
            }} />}
          <section className="panel detail workflow-form review-record">
            <h2>Label history</h2>
            {!request && <p>No label requests for this cycle.</p>}
            {request && <>
              {page.items.length > 1 && <label>Label request <select value={request.id}
                onChange={event => setRequestId(event.target.value)}>
                {page.items.map(row => <option key={row.id} value={row.id}>{row.question.slice(0, 90)}
                  {' · '}{new Date(row.created_at).toLocaleString()}</option>)}
              </select></label>}
              <RequestHeader request={request} prediction={predictionId} />
              <RequestAnnotations key={request.id} {...props} canWrite={writable} request={request} />
            </>}
            <ReviewPages cursors={cursors} setCursors={value => {
              setCursors(value);
              setRequestId('');
            }} next={page.next_cursor} name="requests" />
          </section>
        </>;
      }}</ReadPanel></div>
    </div>}</ReadPanel>
  </>;
}

function ReviewWorkspace({ base, revision, onExpired, ...actions }: ReviewProps) {
  const [query] = useSearchParams();
  const predictionId = query.get('prediction');
  const [filter, setFilter] = useState('');
  const [cursors, setCursors] = useState<string[]>([]);
  const params = new URLSearchParams({ limit: '25' });
  if (filter) params.set('acknowledged', filter);
  if (cursors.length) params.set('cursor', cursors[cursors.length - 1]);
  const predictions = useRead<PredictionPage>(predictionId ? null : `${base}/predictions?${params}`,
    revision, onExpired, record);
  if (predictionId) return <SelectedPrediction key={predictionId} predictionId={predictionId} base={base}
    revision={revision} onExpired={onExpired} {...actions} />;
  return <section className="panel detail workflow-form">
    <h2>Saved predictions</h2>
    <label>Acknowledgement status <select value={filter} onChange={event => {
      setFilter(event.target.value);
      setCursors([]);
    }}>
      <option value="">All predictions</option>
      <option value="false">Unread</option>
      <option value="true">Acknowledged</option>
    </select></label>
    <ReadPanel state={predictions}>{page => <>
      <PredictionList items={page.items} />
      <ReviewPages cursors={cursors} setCursors={setCursors} next={page.next_cursor} name="predictions" />
    </>}</ReadPanel>
  </section>;
}

function assetRow(asset: Asset, profiles: Profile[]): AssetRow {
  const profile = profiles.find(entry => entry.id === asset.profile_id);
  return { id: asset.id, name: asset.name, location: asset.location_label || 'Unspecified',
    profile: profile ? `${profile.schema_key} · v${profile.version}` : 'Unavailable',
    provenance: asset.provenance, archived: !!asset.archived_at };
}

function useEvents(base: string, refresh: () => void) {
  const [connection, setConnection] = useState<Connection>('connecting');
  useEffect(() => {
    let events: EventSource;
    let fallback: number | undefined;
    let restart: number | undefined;
    function connect() {
      const stream = new EventSource(`${base}/events`);
      events = stream;
      stream.onopen = () => {
        window.clearInterval(fallback);
        fallback = undefined;
        setConnection('streaming');
        refresh();
      };
      stream.onerror = () => {
        setConnection('polling');
        if (fallback === undefined) {
          refresh();
          fallback = window.setInterval(refresh, 2500);
        }
        if (stream.readyState === EventSource.CLOSED) {
          // An HTTP failure can end native reconnects. A new stream takes a fresh snapshot.
          window.clearTimeout(restart);
          restart = window.setTimeout(connect, 5000);
        }
      };
      for (const event of ['asset.created', 'job.updated', 'registry.updated', 'review.updated', 'resync_required']) {
        stream.addEventListener(event, refresh);
      }
    }
    connect();
    // Reconcile even if an intermediary leaves the connection open without delivering events.
    const reconcile = window.setInterval(refresh, 15000);
    return () => {
      events.close();
      window.clearTimeout(restart);
      window.clearInterval(fallback);
      window.clearInterval(reconcile);
    };
  }, [base, refresh]);
  return connection;
}

function DatasetDetails({ apiBase, state, cycles, job }: {
  apiBase: string;
  state: ReadState<Dataset>; cycles: ReadState<Cycle[]>; job: ReadState<Job>;
}) {
  const { search } = useLocation();
  return <>
    <Link className="back-link" to={{ pathname: '/datasets', search }}>Back to datasets</Link>
    <ReadPanel state={state}>{dataset => <>
      <section className="panel detail">
        <div className="detail-title"><h2>{dataset.name}</h2><span className="badge neutral">{datasetLabels[dataset.status]}</span></div>
        <dl className="facts">
          <div><dt>Provenance</dt><dd>{provenanceLabels[dataset.provenance]}</dd></div>
          <div><dt>Original SHA-256</dt><dd><code>{dataset.source_sha256}</code></dd></div>
        </dl>
        {dataset.archive_file_id && <div className="validation-job">
          <a href={apiBase + '/files/' + encodeURIComponent(dataset.archive_file_id)} download>
            Download validated archive
          </a>
        </div>}
        {dataset.validation_job_id && <div className="validation-job">
          <Link to={`/jobs/${dataset.validation_job_id}`}>Open validation job</Link>
          <ReadPanel state={job}>{value => <><JobBadge status={value.status} /><JobProgress job={value} worker="unknown" /></>}</ReadPanel>
        </div>}
      </section>
      {dataset.validation && <section className="panel detail validation-report">
        <h2>Validation findings</h2>
        <dl className="facts">
          <div><dt>Schema</dt><dd>{dataset.validation.schema_compatible ? 'Compatible' : 'Rejected'}</dd></div>
          <div><dt>Accepted cycles</dt><dd>{dataset.validation.accepted_cycles}</dd></div>
          <div><dt>Identified quarantined cycles</dt><dd>{dataset.validation.quarantined_cycles}</dd></div>
        </dl>
        {dataset.native_schema && <details className="native-channels">
          <summary>Validated native channels ({dataset.native_schema.channels.length})</summary>
          <p className="muted">{dataset.native_schema.duration_seconds}-second cycles</p>
          <table className="values-table" aria-label="Validated native channels">
            <thead><tr>
              <th scope="col">Channel</th><th scope="col">Unit</th><th scope="col">Rate (Hz)</th><th scope="col">Samples per cycle</th>
            </tr></thead>
            <tbody>{dataset.native_schema.channels.map(channel => <tr key={channel.sensor_id}>
              <th scope="row">{channel.sensor_id}</th><td>{channel.unit}</td>
              <td>{channel.sample_rate_hz}</td><td>{channel.samples_per_cycle}</td>
            </tr>)}</tbody>
          </table>
        </details>}
        <ul>{dataset.validation.findings.map((finding, index) => <li key={index}>
          <strong>{finding.severity === 'error' ? 'Error' : 'Warning'} <code>{finding.code}</code></strong>
          {' '}{finding.message}
          {finding.cycle_key && <> Cycle <code>{finding.cycle_key}</code>.</>}
          {finding.sensor_id && <> Channel <code>{finding.sensor_id}</code>.</>}
        </li>)}</ul>
        <ReadPanel state={cycles}>{rows => rows.length > 0 && <details>
          <summary>Cycle records ({rows.length})</summary>
          <ul>{rows.map(cycle => <li key={cycle.id}>
            {dataset.status === 'valid' && cycle.validation_status === 'valid'
              ? <Link to={{ pathname: `/datasets/cycles/${cycle.id}`, search: new URLSearchParams({ dataset: dataset.id }).toString() }}>
                Inspect cycle <code>{cycle.source_cycle_key}</code>
              </Link>
              : <><code>{cycle.source_cycle_key}</code> · Quarantined</>}
          </li>)}</ul>
        </details>}</ReadPanel>
      </section>}
    </>}</ReadPanel>
  </>;
}

function Workspace({ membership, memberships, select, signOut, onExpired }: {
  membership: Membership; memberships: Membership[]; select: (tenant: string) => void;
  signOut: () => Promise<void>; onExpired: () => void;
}) {
  const { pathname } = useLocation();
  const datasetId = useMatch('/datasets/:datasetId')?.params.datasetId;
  const cycleId = useMatch('/datasets/cycles/:cycleId')?.params.cycleId;
  const assetId = useMatch('/assets/:assetId')?.params.assetId;
  const jobId = useMatch('/jobs/:jobId')?.params.jobId;
  const listRoute = pathname.replace(/\/$/, '').toLowerCase();
  const [registryQuery, setRegistryQuery] = useSearchParams();
  const base = `/api/v1/tenants/${membership.tenant_id}`;
  const canWrite = membership.role !== 'viewer';
  const [revision, setRevision] = useState(0);
  const [logoutError, setLogoutError] = useState<unknown>(null);
  const refresh = useCallback(() => setRevision(current => current + 1), []);
  const signals = useRead<CycleSignals>(cycleId ? `${base}/cycles/${encodeURIComponent(cycleId)}/signals` : null,
    0, onExpired, cycleSignals);
  const connection = useEvents(base, refresh);
  const needsAssets = ['', '/assets', '/datasets'].includes(listRoute);
  const profiles = useRead<Profile[]>(needsAssets || assetId ? `${base}/profiles` : null, revision, onExpired, records);
  const assets = useRead<Asset[]>(needsAssets ? `${base}/assets` : null, revision, onExpired, records);
  const registryOpen = listRoute === '/models';
  const experimentsOpen = listRoute === '/experiments';
  const registryAssets = useRead<Asset[]>(registryOpen ? `${base}/assets` : null, revision, onExpired, records);
  const registryModels = useRead<RegistryModel[]>(registryOpen ? `${base}/models` : null, revision, onExpired, records);
  const versions = available(registryModels) ?? [];
  const equipment = available(registryAssets) ?? [];
  const registryModel = versions.find(model => model.id === registryQuery.get('model')) ?? versions[0];
  const registryAsset = equipment.find(asset => asset.id === registryQuery.get('asset')) ?? equipment[0];
  const registrySplits = useRead<RegistrySplit[]>(registryOpen && membership.role === 'owner' && registryModel?.configuration_sha256
    ? `${base}/split-protocols` : null, revision, onExpired, records);
  const evaluations = useRead<Evaluation[]>(registryOpen && registryModel
    ? `${base}/models/${registryModel.id}/evaluations` : null, revision, onExpired, records);
  const deployments = useRead<Deployment[]>(registryOpen && registryAsset
    ? `${base}/assets/${registryAsset.id}/deployments` : null, revision, onExpired, records);
  const datasets = useRead<Dataset[]>(listRoute === '/datasets' || registryOpen || experimentsOpen
    ? `${base}/datasets` : null, revision, onExpired, records);
  const validDatasets = (available(datasets) ?? []).filter(item => item.status === 'valid');
  const selectedDataset = validDatasets.find(item => item.id === registryQuery.get('dataset')) ?? validDatasets[0];
  const developmentSplits = useRead<DevelopmentSplit[]>(experimentsOpen && selectedDataset
    ? `${base}/split-protocols?dataset_id=${selectedDataset.id}` : null, revision, onExpired, records);
  const splitOptions = available(developmentSplits) ?? [];
  const activeSplit = splitOptions.find(item => item.id === registryQuery.get('split')) ?? splitOptions[0];
  const experiments = useRead<DevelopmentExperiment[]>(experimentsOpen ? `${base}/experiments` : null,
    revision, onExpired, records);
  const experiment = available(experiments)?.find(item => item.id === registryQuery.get('experiment'));
  const developmentJobId = registryQuery.get('job') ?? experiment?.job_id;
  const developmentJob = useRead<Job>(experimentsOpen && developmentJobId
    ? `${base}/jobs/${encodeURIComponent(developmentJobId)}` : null, revision, onExpired, record);
  const jobs = useRead<Job[]>(listRoute === '/jobs' ? `${base}/jobs` : null, revision, onExpired, records);
  const asset = useRead<Asset>(assetId ? `${base}/assets/${encodeURIComponent(assetId)}` : null, revision, onExpired, record);
  const datasetPath = datasetId ? `${base}/datasets/${encodeURIComponent(datasetId)}` : null;
  const dataset = useRead<Dataset>(datasetPath, revision, onExpired, record);
  const linkedJob = jobId ?? available(dataset)?.validation_job_id;
  const job = useRead<Job>(linkedJob ? `${base}/jobs/${encodeURIComponent(linkedJob)}` : null, revision, onExpired, record);
  const cycles = useRead<Cycle[]>(datasetPath && available(dataset)?.validation ? `${datasetPath}/cycles` : null,
    revision, onExpired, records);
  const knownProfiles = available(profiles);
  const knownAssets = available(assets);

  function displayAssets(state: ReadState<Asset[]>): ReadState<AssetRow[]> {
    if (state.kind !== 'ready' && state.kind !== 'stale') return state;
    return { ...state, data: state.data.map(item => assetRow(item, knownProfiles ?? [])) };
  }
  const assetState: ReadState<Asset[]> = asset.kind === 'ready' || asset.kind === 'stale'
    ? { ...asset, data: [asset.data] } : asset;
  const jobState: ReadState<Job[]> = job.kind === 'ready' || job.kind === 'stale' ? { ...job, data: [job.data] } : job;

  return <Workbench mode="live" connection={connection} role={membership.role}
    workspaceControl={<>
      <label className="workspace-select">Workspace <select value={membership.tenant_id} onChange={event => select(event.target.value)}>
        {memberships.map(item => <option value={item.tenant_id} key={item.tenant_id}>{item.tenant_name}</option>)}
      </select></label>
      <button type="button" onClick={() => {
        setLogoutError(null);
        void signOut().catch(setLogoutError);
      }}>Sign out</button>
      <ErrorMessage error={logoutError} />
    </>}
    source={{ assets: displayAssets(assetId ? assetState : assets), datasets, jobs: jobId ? jobState : jobs,
      signals: () => signals }}
    assetForm={canWrite && knownProfiles && <NewAsset base={base} profiles={knownProfiles} refresh={refresh} />}
    uploadForm={canWrite && knownProfiles && knownAssets &&
      <UploadArchive base={base} profiles={knownProfiles} assets={knownAssets} refresh={refresh} />}
    datasetDetail={<DatasetDetails apiBase={base} state={dataset} cycles={cycles} job={job} />}
    experiments={experimentsOpen && <DevelopmentExperiments base={base} canWrite={canWrite}
      datasets={datasets} dataset={selectedDataset} splits={selectedDataset
        ? developmentSplits : { kind: 'ready', data: [] }} split={activeSplit}
      experiments={experiments} experiment={experiment} job={developmentJobId ? developmentJob : undefined}
      selectDataset={id => setRegistryQuery({ dataset: id })}
      selectSplit={id => {
        if (selectedDataset) setRegistryQuery({ dataset: selectedDataset.id, split: id });
        refresh();
      }}
      selectExperiment={id => {
        const next = new URLSearchParams(registryQuery);
        next.delete('job');
        if (id) next.set('experiment', id);
        else next.delete('experiment');
        setRegistryQuery(next);
      }}
      queue={(receipt, experimentId) => {
        const next = new URLSearchParams(registryQuery);
        if (selectedDataset) next.set('dataset', selectedDataset.id);
        if (experimentId) next.set('experiment', experimentId);
        else next.delete('experiment');
        next.set('job', receipt.job_id);
        setRegistryQuery(next);
        refresh();
      }} />}
    registry={<ModelRegistry key={`${base}/${registryModel?.id}/${registryAsset?.id}`} base={base}
      role={membership.role} models={registryModels} model={registryModel} assets={registryAssets} asset={registryAsset}
      datasets={available(datasets) ?? []} splits={registrySplits} evaluations={evaluations} history={deployments}
      select={(field, value) => setRegistryQuery(previous => {
        const next = new URLSearchParams(previous);
        next.set(field, value);
        return next;
      })} refresh={refresh} />}
    inference={listRoute === '/inference' && <InferenceWorkspace base={base} canWrite={canWrite} revision={revision}
      onExpired={onExpired} refresh={refresh} />}
    review={listRoute === '/review' && <ReviewWorkspace base={base} canWrite={canWrite} revision={revision}
      onExpired={onExpired} refresh={refresh} />}
    monitoring={listRoute === '/monitoring' && <MonitoringWorkspace key={String(registryQuery.get('simulation') === 'true')}
      base={base} canWrite={canWrite} revision={revision} onExpired={onExpired} refresh={refresh}
      simulation={registryQuery.get('simulation') === 'true'} />}
    cancelForm={canWrite && jobId && ['validate_dataset', 'inference_batch', 'monitoring_run',
      'extract_features', 'development_experiment'].includes(available(job)?.kind ?? '') &&
      !available(job)?.cancel_requested &&
      ['queued', 'running'].includes(available(job)?.status ?? '') &&
      <CancelJob key={jobId} path={`${base}/jobs/${encodeURIComponent(jobId)}/cancel`}
        action={available(job)?.kind === 'monitoring_run' ? 'monitoring' :
          available(job)?.kind === 'inference_batch' ? 'inference' :
            available(job)?.kind === 'validate_dataset' ? 'validation' : 'development job'} refresh={refresh} />} />;
}

export function LiveWorkbench() {
  const [identity, setIdentity] = useState<Identity | null>();
  const [error, setError] = useState<unknown>(null);
  const [choice, select] = useState(() => sessionStorage.getItem('sentinel-workspace') ?? '');
  const onExpired = useCallback(() => setIdentity(null), []);
  const restore = useCallback(async (signal?: AbortSignal) => {
    setError(null);
    try {
      const result = await api<Identity>('/api/v1/me', { signal });
      if (!signal?.aborted) setIdentity(result);
    } catch (failure) {
      if (signal?.aborted) return;
      if (!(failure instanceof ApiError && failure.status === 401)) setError(failure);
      setIdentity(null);
    }
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    void restore(controller.signal);
    return () => controller.abort();
  }, [restore]);
  async function signOut() {
    try {
      await mutate('/api/v1/auth/logout', null);
    } catch (failure) {
      if (!(failure instanceof ApiError && failure.status === 401)) throw failure;
    }
    onExpired();
  }
  const membership = identity?.memberships.find(item => item.tenant_id === choice) ?? identity?.memberships[0];
  if (!identity || !membership) return <Workbench mode="standalone" signIn={
    identity === undefined ? <p role="status">Checking your local session…</p> :
      identity ? <div className="panel detail"><p>This account has no active workspace membership.</p>
        <button type="button" onClick={() => { void signOut().catch(setError); }}>Sign out</button>
        <ErrorMessage error={error} />
      </div> : <>
        <ErrorMessage error={error} />
        {error ? <button type="button" onClick={() => { void restore(); }}>Retry connection</button> :
          <SignIn onSignIn={setIdentity} />}
      </>
  } />;
  return <Workspace key={membership.tenant_id} membership={membership} memberships={identity.memberships}
    onExpired={onExpired} signOut={signOut} select={tenant => {
      sessionStorage.setItem('sentinel-workspace', tenant);
      select(tenant);
    }} />;
}

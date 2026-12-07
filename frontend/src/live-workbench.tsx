import { useCallback, useEffect, useState } from 'react';
import { Link, useLocation, useMatch, useSearchParams } from 'react-router-dom';
import { JobBadge, JobProgress } from './job-progress';
import { ModelRegistry } from './model-registry';
import type { Deployment, Evaluation, RegistryModel, RegistrySplit } from './model-registry';
import { ReadPanel } from './read-state';
import { api, ApiError, mutate, records } from './validation-api';
import type { Asset, Cycle, Dataset, Identity, Membership, Profile } from './validation-api';
import { CancelValidation, ErrorMessage, NewAsset, SignIn, UploadArchive } from './validation-forms';
import { Workbench } from './workbench';
import { datasetLabels, provenanceLabels } from './workflow';
import type { AssetRow, Connection, Job, ReadState } from './workflow';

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

function available<T>(state: ReadState<T>): T | undefined {
  return state.kind === 'ready' || state.kind === 'stale' ? state.data : undefined;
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
      for (const event of ['asset.created', 'job.updated', 'registry.updated', 'resync_required']) {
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

function DatasetDetails({ state, cycles, job }: {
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
            <code>{cycle.source_cycle_key}</code> · {cycle.validation_status === 'valid' ? 'Valid' : 'Quarantined'}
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
  const assetId = useMatch('/assets/:assetId')?.params.assetId;
  const jobId = useMatch('/jobs/:jobId')?.params.jobId;
  const listRoute = pathname.replace(/\/$/, '').toLowerCase();
  const [registryQuery, setRegistryQuery] = useSearchParams();
  const base = `/api/v1/tenants/${membership.tenant_id}`;
  const canWrite = membership.role !== 'viewer';
  const [revision, setRevision] = useState(0);
  const [logoutError, setLogoutError] = useState<unknown>(null);
  const refresh = useCallback(() => setRevision(current => current + 1), []);
  const connection = useEvents(base, refresh);
  const needsAssets = ['', '/assets', '/datasets'].includes(listRoute);
  const profiles = useRead<Profile[]>(needsAssets || assetId ? `${base}/profiles` : null, revision, onExpired, records);
  const assets = useRead<Asset[]>(needsAssets ? `${base}/assets` : null, revision, onExpired, records);
  const registryOpen = listRoute === '/models';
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
  const datasets = useRead<Dataset[]>(listRoute === '/datasets' || registryOpen
    ? `${base}/datasets` : null, revision, onExpired, records);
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
      signals: () => ({ kind: 'empty', message: 'Native signal inspection becomes available in a later milestone.' }) }}
    assetForm={canWrite && knownProfiles && <NewAsset base={base} profiles={knownProfiles} refresh={refresh} />}
    uploadForm={canWrite && knownProfiles && knownAssets &&
      <UploadArchive base={base} profiles={knownProfiles} assets={knownAssets} refresh={refresh} />}
    datasetDetail={<DatasetDetails state={dataset} cycles={cycles} job={job} />}
    registry={<ModelRegistry key={`${base}/${registryModel?.id}/${registryAsset?.id}`} base={base}
      role={membership.role} models={registryModels} model={registryModel} assets={registryAssets} asset={registryAsset}
      datasets={available(datasets) ?? []} splits={registrySplits} evaluations={evaluations} history={deployments}
      select={(field, value) => setRegistryQuery(previous => {
        const next = new URLSearchParams(previous);
        next.set(field, value);
        return next;
      })} refresh={refresh} />}
    cancelForm={canWrite && jobId && available(job)?.kind === 'validate_dataset' && !available(job)?.cancel_requested &&
      ['queued', 'running'].includes(available(job)?.status ?? '') &&
      <CancelValidation key={jobId} path={`${base}/jobs/${encodeURIComponent(jobId)}/cancel`} refresh={refresh} />} />;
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

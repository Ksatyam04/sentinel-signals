import {
  Activity, Archive, ArrowDownRight, ArrowLeft, ArrowRight, Boxes, Cable, ChartNoAxesCombined,
  ClipboardCheck, Database, FlaskConical, Gauge, Layers3, ListTodo, Menu, Play, Settings2,
} from 'lucide-react';
import { lazy, Suspense, useEffect, useRef } from 'react';
import type { ReactNode } from 'react';
import {
  Link, NavLink, Route, Routes, useLocation, useMatch, useParams,
} from 'react-router-dom';
import { JobBadge, jobLabels, JobProgress } from './job-progress';
import { ReadPanel } from './read-state';
import { RecordTable } from './record-table';
import { datasetLabels, provenanceLabels } from './workflow';
import type {
  AssetRow, Connection, CycleSignals, DatasetRow, Job, ReadState, Role, WorkerAvailability,
} from './workflow';

const SignalPanel = lazy(async () => ({ default: (await import('./signal-panel')).SignalPanel }));
const nav = [
  { path: '/', title: 'Overview', description: 'Find the assets, datasets and jobs that need attention.', icon: Gauge },
  { path: '/assets', title: 'Assets', description: 'Browse equipment records and their declared sensor profiles.', icon: Boxes },
  { path: '/datasets', title: 'Datasets', description: 'Inspect hydraulic cycle imports and validation status.', icon: Database },
  { path: '/experiments', title: 'Experiments', description: 'Compare pump-leakage candidates on development data.', icon: FlaskConical },
  { path: '/models', title: 'Models', description: 'Inspect immutable versions, evaluation scope and deployment history.', icon: Layers3 },
  { path: '/inference', title: 'Inference', description: 'Score completed hydraulic cycles or replay their processing locally.', icon: Play },
  { path: '/review', title: 'Review', description: 'Inspect model predictions and human annotation history.', icon: ClipboardCheck },
  { path: '/monitoring', title: 'Monitoring', description: 'Inspect processed batches and human-labeled performance when available.', icon: ChartNoAxesCombined },
  { path: '/jobs', title: 'Jobs', description: 'Inspect background work, progress and failure details.', icon: ListTodo },
  { path: '/settings', title: 'Settings', description: 'Inspect workspace access and configuration.', icon: Settings2 },
] as const;

const connectionLabels: Record<Connection, string> = {
  disconnected: 'Not connected', connecting: 'Connecting', streaming: 'Streaming',
  polling: 'Polling', reconnecting: 'Reconnecting',
};
const roleLabels: Record<Role, string> = { owner: 'Owner', editor: 'Editor', viewer: 'Viewer' };
const timeFormat = new Intl.DateTimeFormat('en-GB', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC' });
const disconnected = { kind: 'disconnected' } as const;

interface WorkbenchSource {
  assets: ReadState<readonly AssetRow[]>;
  datasets: ReadState<readonly DatasetRow[]>;
  jobs: ReadState<readonly Job[]>;
  signals: (cycleId: string) => ReadState<CycleSignals>;
}

type WorkbenchProps =
  | { mode: 'standalone'; signIn?: ReactNode }
  | {
    mode: 'fixture';
    source: WorkbenchSource;
    role: Role;
    workspaceControl: ReactNode;
    fixtureControls: ReactNode;
    connection: Connection;
    worker: WorkerAvailability;
  }
  | {
    mode: 'live';
    source: WorkbenchSource;
    role: Role;
    workspaceControl: ReactNode;
    connection: Connection;
    assetForm: ReactNode;
    uploadForm: ReactNode;
    datasetDetail: ReactNode;
    cancelForm: ReactNode;
    experiments: ReactNode;
    registry: ReactNode;
    inference: ReactNode;
    review: ReactNode;
    monitoring: ReactNode;
  };

function Brand() {
  return <Link to="/" className="brand">
    <span className="brand-mark"><Activity size={21} aria-hidden="true" /></span>
    <span>Sentinel Signals</span>
  </Link>;
}

function Navigation({ onNavigate }: { onNavigate?: (path: string) => void }) {
  return (
    <nav aria-label="Main navigation">
      {nav.map(({ path, title, icon: Icon }) => <NavLink key={path} to={path} end={path === '/'} onClick={event => {
        if (event.button === 0 && !event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey) onNavigate?.(path);
      }}>
        <Icon size={18} aria-hidden="true" /> {title}
      </NavLink>)}
    </nav>
  );
}

function BackLink({ to, children }: { to: string; children: ReactNode }) {
  const { search } = useLocation();
  return <Link className="back-link" to={{ pathname: to, search }}><ArrowLeft size={16} aria-hidden="true" />{children}</Link>;
}

function RecordMissing() {
  return <ReadPanel state={{ kind: 'empty', message: 'This record is unavailable in the selected workspace.' }}>{() => null}</ReadPanel>;
}

function AssetList({ assets }: { assets: readonly AssetRow[] }) {
  const { search } = useLocation();
  return <RecordTable title="Asset records" records={assets}
    searchText={row => `${row.name} ${row.location} ${row.profile}`}
    status={{ options: { active: 'Active', archived: 'Archived' }, value: row => row.archived ? 'archived' : 'active' }}
    columns={[
      { heading: 'Asset', cell: row => <Link to={{ pathname: `/assets/${row.id}`, search }}>{row.name}</Link> },
      { heading: 'Location', cell: row => row.location },
      { heading: 'Profile', cell: row => <code>{row.profile}</code> },
      { heading: 'Provenance', cell: row => provenanceLabels[row.provenance] },
      { heading: 'Status', cell: row => <span className={`badge ${row.archived ? 'neutral' : 'success'}`}>
        {row.archived ? 'Archived' : 'Active'}
      </span> },
    ]}
  />;
}

function AssetDetail({ assets }: { assets: readonly AssetRow[] }) {
  const { assetId } = useParams();
  const asset = assets.find(row => row.id === assetId);
  return <>
    <BackLink to="/assets">Back to assets</BackLink>
    {asset ? <section className="panel detail">
      <h2>{asset.name}</h2>
      <dl className="facts">
        <div><dt>Location</dt><dd>{asset.location}</dd></div>
        <div><dt>Schema profile</dt><dd><code>{asset.profile}</code></dd></div>
        <div><dt>Provenance</dt><dd>{provenanceLabels[asset.provenance]}</dd></div>
        <div><dt>Status</dt><dd>{asset.archived ? 'Archived' : 'Active'}</dd></div>
      </dl>
    </section> : <RecordMissing />}
  </>;
}

function DatasetList({ datasets, live }: { datasets: readonly DatasetRow[]; live: boolean }) {
  const { search } = useLocation();
  return <RecordTable title="Dataset records" records={datasets} searchText={row => row.name}
    status={{ options: datasetLabels, value: row => row.status }}
    columns={[
      { heading: 'Dataset', cell: row => live ? <Link to={{ pathname: `/datasets/${row.id}`, search }}>{row.name}</Link>
        : <strong>{row.name}</strong> },
      { heading: 'Provenance', cell: row => provenanceLabels[row.provenance] },
      { heading: 'Status', cell: row => <span className="badge neutral">{datasetLabels[row.status]}</span> },
      ...(!live ? [{ heading: 'Cycle', cell: (row: DatasetRow) => row.cycleId
        ? <Link to={{ pathname: `/datasets/cycles/${row.cycleId}`, search }} aria-label={`Inspect ${row.name} cycle`}>Inspect cycle</Link>
        : 'Unavailable' }] : []),
    ]}
  />;
}

function CycleDetail({ source }: { source?: WorkbenchSource }) {
  const { cycleId } = useParams();
  const { search } = useLocation();
  const dataset = new URLSearchParams(search).get('dataset');
  const state = source && cycleId ? source.signals(cycleId) : disconnected;
  return <>
    <BackLink to={dataset ? `/datasets/${encodeURIComponent(dataset)}` : '/datasets'}>
      {dataset ? 'Back to validation findings' : 'Back to datasets'}
    </BackLink>
    <ReadPanel state={state}>{cycle =>
      <Suspense fallback={<p role="status">Loading signal workbench…</p>}>
        <SignalPanel key={cycle.cycle_id} cycle={cycle} />
      </Suspense>
    }</ReadPanel>
  </>;
}

function JobList({ jobs }: { jobs: readonly Job[] }) {
  const { search } = useLocation();
  return <RecordTable title="Job queue" records={jobs} searchText={job => `${job.id} ${job.kind} ${job.stage}`}
    status={{ options: jobLabels, value: job => job.status }}
    columns={[
      { heading: 'Job', cell: job => <Link to={{ pathname: `/jobs/${job.id}`, search }}>{job.kind}</Link> },
      { heading: 'Status', cell: job => <JobBadge status={job.status} /> },
      { heading: 'Stage', cell: job => job.stage },
      { heading: 'Updated (UTC)', cell: job => <time dateTime={job.updated_at}>{timeFormat.format(new Date(job.updated_at))}</time> },
    ]}
  />;
}

function JobDetail({ jobs, worker }: { jobs: readonly Job[]; worker: WorkerAvailability }) {
  const { jobId } = useParams();
  const job = jobs.find(row => row.id === jobId);
  return <>
    <BackLink to="/jobs">Back to jobs</BackLink>
    {job ? <section className="panel detail">
      <div className="detail-title"><h2>{job.kind}</h2><JobBadge status={job.status} /></div>
      <p className="muted">Job <code>{job.id}</code></p>
      <JobProgress job={job} worker={worker} />
    </section> : <RecordMissing />}
  </>;
}

function Overview({ assets, fixture }: { assets: ReadState<readonly AssetRow[]>; fixture: boolean }) {
  return <ReadPanel state={assets}>{rows =>
    <section className="panel overview-panel" aria-labelledby="attention-heading">
      <div className="records-header"><h2 id="attention-heading">Workspace activity</h2></div>
      <Link to="/assets"><Boxes aria-hidden="true" /> <span>Asset records<small>{rows.length} {fixture ? 'synthetic records' : 'registered assets'}</small></span><ArrowRight size={18} aria-hidden="true" /></Link>
      <Link to="/datasets"><Archive aria-hidden="true" /> <span>Dataset validation<small>{fixture ? 'Inspect fixture datasets and cycle signals' : 'Upload an archive or inspect its validation report'}</small></span><ArrowRight size={18} aria-hidden="true" /></Link>
      <Link to="/jobs"><ListTodo aria-hidden="true" /> <span>Job queue<small>{fixture ? 'Inspect fixture stages and outcomes' : 'Track background validation'}</small></span><ArrowRight size={18} aria-hidden="true" /></Link>
    </section>
  }</ReadPanel>;
}

export function Workbench(props: WorkbenchProps) {
  const location = useLocation();
  const lastPath = useRef(location.pathname);
  const heading = useRef<HTMLHeadingElement>(null);
  const menu = useRef<HTMLDetailsElement>(null);
  const fixture = props.mode === 'fixture' ? props : undefined;
  const live = props.mode === 'live' ? props : undefined;
  const connected = live ?? fixture;
  const source = connected?.source;
  const assetDetail = useMatch('/assets/:assetId');
  const jobDetail = useMatch('/jobs/:jobId');
  const cycleDetail = useMatch('/datasets/cycles/:cycleId');
  const datasetDetail = useMatch('/datasets/:datasetId');
  const sectionPath = location.pathname.replace(/(.+)\/$/, '$1').toLowerCase();
  const page = assetDetail ? { title: 'Asset details', description: 'Inspect the recorded asset and its sensor profile.' }
    : jobDetail ? { title: 'Job details', description: 'Inspect status and stages reported for this job.' }
    : cycleDetail ? { title: 'Cycle workbench', description: 'Inspect channel samples at their recorded rates and units.' }
    : datasetDetail ? { title: 'Dataset details', description: 'Inspect the stored archive and its validation findings.' }
    : nav.find(item => item.path === sectionPath)
      ?? { title: 'Page unavailable', description: 'Choose a workspace section from the navigation.' };

  useEffect(() => {
    document.title = `${page.title} | Sentinel Signals`;
    if (location.pathname === lastPath.current) return;
    lastPath.current = location.pathname;
    if (menu.current) menu.current.open = false;
    heading.current?.focus();
    window.scrollTo(0, 0);
  }, [location.pathname, page.title]);

  const placeholder = (message: string) => <ReadPanel state={connected
    ? { kind: 'empty', message }
    : disconnected}>{() => null}</ReadPanel>;

  return (
    <div className="app">
      <a className="skip-link" href="#main-content" onClick={event => {
        event.preventDefault();
        heading.current?.focus();
        heading.current?.scrollIntoView({ block: 'nearest' });
      }}>Skip to content</a>
      <aside className="sidebar">
        <Brand />
        <Navigation />
      </aside>
      <div className="workspace">
        <header className="workspace-header">
          <div className="mobile-bar">
            <Brand />
            <details ref={menu} className="mobile-menu">
              <summary><Menu size={19} aria-hidden="true" /> Menu</summary>
              <Navigation onNavigate={path => {
                if (path !== sectionPath) return;
                if (menu.current) menu.current.open = false;
                heading.current?.focus();
              }} />
            </details>
          </div>
          <div className="workspace-context">
            <div className="identity">
              {connected?.workspaceControl ?? <span><Boxes size={17} aria-hidden="true" /> No workspace</span>}
              <span className="badge neutral">{connected ? roleLabels[connected.role] : 'Signed out'}</span>
            </div>
            <div className="connection" aria-label="Service status">
              <span><Cable size={16} aria-hidden="true" /> API · {connectionLabels[connected?.connection ?? 'disconnected']}</span>
              {fixture && <span>Worker · {fixture.worker}</span>}
            </div>
          </div>
        </header>
        <main id="main-content" className="workspace-content">
          {fixture && <div className="notice fixture-notice">
            <div><strong>Test-only fixtures</strong><p>Synthetic examples for component testing. API, worker and database integration are outside this preview.</p></div>
            {fixture.fixtureControls}
          </div>}
          <div className="page-heading">
            <h1 ref={heading} tabIndex={-1}>{page.title}</h1>
            <p>{page.description}</p>
          </div>
          {props.mode === 'standalone' && props.signIn}
          <Routes>
            <Route path="/" element={<Overview assets={source?.assets ?? disconnected} fixture={!!fixture} />} />
            <Route path="/assets" element={<>{live?.assetForm}<ReadPanel state={source?.assets ?? disconnected}>{rows => <AssetList assets={rows} />}</ReadPanel></>} />
            <Route path="/assets/:assetId" element={<ReadPanel state={source?.assets ?? disconnected}>{rows => <AssetDetail assets={rows} />}</ReadPanel>} />
            <Route path="/datasets" element={<>{live?.uploadForm}<ReadPanel state={source?.datasets ?? disconnected}>{rows => <DatasetList datasets={rows} live={!!live} />}</ReadPanel></>} />
            <Route path="/datasets/:datasetId" element={live?.datasetDetail ?? placeholder('Open a dataset to inspect its validation report.')} />
            <Route path="/datasets/cycles/:cycleId" element={<CycleDetail source={source} />} />
            <Route path="/experiments" element={live?.experiments ?? placeholder('Sign in to run development experiments.')} />
            <Route path="/models" element={live?.registry ?? placeholder('Sign in to inspect the model registry.')} />
            <Route path="/inference" element={live?.inference ?? placeholder('Sign in to inspect inference batches.')} />
            <Route path="/review" element={live?.review ?? placeholder('Sign in to review saved predictions.')} />
            <Route path="/monitoring" element={live?.monitoring ?? placeholder('Sign in to inspect monitoring reports.')} />
            <Route path="/jobs" element={<ReadPanel state={source?.jobs ?? disconnected}>{jobs => <JobList jobs={jobs} />}</ReadPanel>} />
            <Route path="/jobs/:jobId" element={<>
              <ReadPanel state={source?.jobs ?? disconnected}>{jobs => <JobDetail jobs={jobs} worker={fixture?.worker ?? 'unknown'} />}</ReadPanel>
              {live?.cancelForm}
            </>} />
            <Route path="/settings" element={placeholder('Workspace configuration is unavailable in this version.')} />
            <Route path="*" element={<Link className="back-link" to="/"><ArrowDownRight size={18} aria-hidden="true" /> Open overview</Link>} />
          </Routes>
        </main>
      </div>
    </div>
  );
}

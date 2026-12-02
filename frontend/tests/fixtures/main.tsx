import { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { HashRouter, useSearchParams } from 'react-router-dom';
import { Workbench } from '../../src/workbench';
import type { ReadState } from '../../src/workflow';
import { assets, cycle, datasets, jobs } from './data';
import '../../src/workbench.css';

const views = {
  ready: 'Populated',
  loading: 'Loading',
  empty: 'Empty',
  stale: 'Reconnecting',
  forbidden: 'Permission denied',
  error: 'Failure',
} as const;

function Fixtures() {
  const [params, setParams] = useSearchParams();
  const [workspace, setWorkspace] = useState('test-rig');
  const requestedView = params.get('view') ?? 'ready';
  const view = Object.hasOwn(views, requestedView) ? requestedView as keyof typeof views : 'ready';
  const isEmptyWorkspace = workspace === 'empty-lab';

  function selectView(value: string) {
    const next = new URLSearchParams(params);
    if (value === 'ready') next.delete('view');
    else next.set('view', value);
    setParams(next);
  }

  function state<T>(data: T, emptyMessage: string): ReadState<T> {
    switch (view) {
      case 'loading': return { kind: 'loading' };
      case 'forbidden': return { kind: 'forbidden' };
      case 'error': return {
        kind: 'error',
        message: 'The synthetic request failed. Retry to restore the populated fixture.',
        requestId: 'fixture-request-01',
        retry: () => selectView('ready'),
      };
      default:
        if (view === 'empty' || isEmptyWorkspace) return { kind: 'empty', message: emptyMessage };
        return { kind: view, data };
    }
  }

  return <Workbench
    mode="fixture"
    role={isEmptyWorkspace ? 'viewer' : 'owner'}
    connection={view === 'stale' ? 'reconnecting' : 'disconnected'}
    worker={isEmptyWorkspace ? 'unknown' : 'unavailable'}
    source={{
      assets: state(assets, 'Asset records appear after an owner registers equipment.'),
      datasets: state(datasets, 'Datasets appear after an archive is imported.'),
      jobs: state(jobs, 'Jobs appear when work is submitted to the queue.'),
      signals: id => id === cycle.cycle_id
        ? state(cycle, 'Cycle signals appear after validation.')
        : { kind: 'empty', message: 'This cycle is unavailable in the selected workspace.' },
    }}
    workspaceControl={<div className="field workspace-select">
      <label htmlFor="fixture-workspace">Workspace</label>
      <select id="fixture-workspace" value={workspace} onChange={event => setWorkspace(event.target.value)}>
        <option value="test-rig">Hydraulics lab fixture</option>
        <option value="empty-lab">Empty workspace fixture</option>
      </select>
    </div>}
    fixtureControls={<div className="field">
      <label htmlFor="fixture-state">Fixture state</label>
      <select id="fixture-state" value={view} onChange={event => selectView(event.target.value)}>
        {Object.entries(views).map(([value, name]) => <option value={value} key={value}>{name}</option>)}
      </select>
    </div>}
  />;
}

createRoot(document.getElementById('root')!).render(
  <HashRouter>
    <Fixtures />
  </HashRouter>,
);

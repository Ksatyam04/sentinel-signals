import type { ReactNode } from 'react';
import { CircleAlert, Database, Inbox, LoaderCircle, LockKeyhole, WifiOff } from 'lucide-react';
import type { ReadState } from './workflow';

function Message({ title, children, icon, role }: {
  title: string;
  children: ReactNode;
  icon: ReactNode;
  role?: 'status' | 'alert';
}) {
  return (
    <section className="panel state-panel" role={role} aria-label={title}>
      <span className="state-icon" aria-hidden="true">{icon}</span>
      <h2>{title}</h2>
      <div className="state-body">{children}</div>
    </section>
  );
}

export function ReadPanel<T>({ state, children }: {
  state: ReadState<T>;
  children: (data: T) => ReactNode;
}) {
  switch (state.kind) {
    case 'disconnected':
      return <Message title="Workspace disconnected" icon={<Database />}>
        <p>Connect the application API and sign in to load workspace records.</p>
      </Message>;
    case 'loading':
      return <Message title="Loading records" icon={<LoaderCircle />} role="status">
        <p>Waiting for the workspace response.</p>
      </Message>;
    case 'empty':
      return <Message title="No records yet" icon={<Inbox />}>
        <p>{state.message}</p>
      </Message>;
    case 'forbidden':
      return <Message title="Permission denied" icon={<LockKeyhole />} role="alert">
        <p>Check your workspace membership or contact a workspace owner.</p>
      </Message>;
    case 'error':
      return <Message title="Could not load records" icon={<CircleAlert />} role="alert">
        <p>{state.message}</p>
        {state.requestId && <p>Request ID <code>{state.requestId}</code></p>}
        {state.retry && <button type="button" onClick={state.retry}>Retry</button>}
      </Message>;
    case 'stale':
      return <>
        <p className="notice warning" role="status"><WifiOff aria-hidden="true" /> Reconnecting. Showing the last available records.</p>
        {children(state.data)}
      </>;
    case 'ready':
      return children(state.data);
  }
}

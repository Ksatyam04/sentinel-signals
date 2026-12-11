import { useRef, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { ApiError, mutate } from './validation-api';
import type { Asset, Identity, Profile, Receipt } from './validation-api';

export function ErrorMessage({ error }: { error: unknown }) {
  return error ? <p className="text-danger" role="alert">
    {error instanceof ApiError ? error.message : 'The local API is unreachable. Try again.'}
    {error instanceof ApiError && error.trace && <> Request ID <code>{error.trace}</code></>}
  </p> : null;
}

export function SubmissionForm({ title, label, children, submit }: {
  title: string;
  label: string;
  children: ReactNode;
  submit: (data: FormData, key: string) => Promise<void>;
}) {
  const key = useRef<string | undefined>(undefined);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const data = new FormData(event.currentTarget);
    key.current ??= crypto.randomUUID();
    setError(null);
    setBusy(true);
    try {
      await submit(data, key.current);
      key.current = undefined;
    } catch (failure) {
      setError(failure);
    } finally {
      setBusy(false);
    }
  }

  return <form className="panel detail workflow-form" onSubmit={send} onChange={() => { key.current = undefined; }}>
    <h2>{title}</h2>
    <fieldset disabled={busy}>
      {children}
      <button type="submit">{busy ? 'Sending…' : label}</button>
    </fieldset>
    <ErrorMessage error={error} />
  </form>;
}

export function SignIn({ onSignIn }: { onSignIn: (identity: Identity) => void }) {
  return <SubmissionForm title="Sign in to your workspace" label="Sign in" submit={async data => {
    const identity = await mutate<Identity>('/api/v1/auth/login', Object.fromEntries(data));
    onSignIn(identity);
  }}>
    <label>Email <input name="email" type="email" autoComplete="username" required maxLength={254} /></label>
    <label>Password <input name="password" type="password" autoComplete="current-password" required
      maxLength={128} /></label>
  </SubmissionForm>;
}

export function NewAsset({ base, profiles, refresh }: {
  base: string; profiles: Profile[]; refresh: () => void;
}) {
  const navigate = useNavigate();
  if (!profiles.length) return <p className="notice">An approved sensor profile is required to register an asset.</p>;
  return <SubmissionForm title="Register an asset" label="Create asset" submit={async (data, key) => {
    const asset = await mutate<Asset>(`${base}/assets`, Object.fromEntries(data), key);
    refresh();
    navigate(`/assets/${asset.id}`);
  }}>
    <label>Asset identifier <input name="identifier" maxLength={80} required /></label>
    <label>Asset name <input name="name" maxLength={160} required /></label>
    <label>Location <input name="location_label" maxLength={160} /></label>
    <label>Sensor profile <select name="profile_id">
      {profiles.map(profile => <option key={profile.id} value={profile.id}>{profile.schema_key} · v{profile.version}</option>)}
    </select></label>
    <label>Provenance <select name="provenance">
      <option value="user_declared">User declared</option>
      <option value="synthetic_demo">Synthetic</option>
    </select></label>
    <label>Domain notes <input name="domain_notes" maxLength={2000} /></label>
  </SubmissionForm>;
}

export function UploadArchive({ base, profiles, assets, refresh }: {
  base: string; profiles: Profile[]; assets: Asset[]; refresh: () => void;
}) {
  const navigate = useNavigate();
  const [assetId, setAssetId] = useState('');
  const eligible = assets.filter(asset => !asset.archived_at && profiles.some(profile => profile.id === asset.profile_id));
  const selected = eligible.find(asset => asset.id === assetId) ?? eligible[0];
  const profile = profiles.find(profile => profile.id === selected?.profile_id);
  if (!selected || !profile) return <p className="notice">Register an active asset with a sensor profile before uploading.</p>;

  return <SubmissionForm title="Upload sensor archive" label="Upload and validate" submit={async (data, key) => {
    data.set('profile_id', profile.id);
    const result = await mutate<Receipt>(`${base}/datasets`, data, key);
    refresh();
    navigate(`/datasets/${result.resource_id}`);
  }}>
    <label>Asset <select name="asset_id" value={selected.id} onChange={event => setAssetId(event.target.value)}>
      {eligible.map(asset => <option key={asset.id} value={asset.id}>{asset.name} ({asset.identifier})</option>)}
    </select></label>
    <label>Dataset name <input name="name" maxLength={160} required /></label>
    <label>Archive format <select name="format">
      <option value="sentinel_long_csv_zip">Exchange ZIP</option>
      <option value="uci447_zip">Hydraulic matrix ZIP</option>
    </select></label>
    <label>ZIP archive <input name="archive" type="file" accept=".zip,application/zip" required /></label>
    <p className="muted form-note">
      {profile.duration_seconds}-second cycles · {profile.channels.map(channel =>
        `${channel.sensor_id} ${channel.sample_rate_hz} Hz (${channel.unit})`).join(', ')}.
      The original stays in local storage. The worker checks compatibility and quarantines rejected archives.
    </p>
  </SubmissionForm>;
}

export function CancelJob({ path, refresh, action }: { path: string; refresh: () => void; action: string }) {
  return <SubmissionForm title={`Cancel ${action}`} label="Request cancellation" submit={async (data, key) => {
    await mutate(path, { reason: data.get('reason') }, key);
    refresh();
  }}>
    <label>Reason <input name="reason" maxLength={500} required /></label>
  </SubmissionForm>;
}

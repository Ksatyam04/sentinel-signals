import type { DatasetRow, Provenance } from './workflow';

export interface Membership {
  tenant_id: string;
  tenant_name: string;
  role: 'owner' | 'editor' | 'viewer';
}

export interface Identity {
  user: { id: string; email: string };
  memberships: Membership[];
}

export interface Channel {
  sensor_id: string;
  sample_rate_hz: number;
  unit: string;
  samples_per_cycle: number;
}

export interface Profile {
  id: string;
  schema_key: string;
  version: number;
  duration_seconds: number;
  channels: Channel[];
}

export interface Asset {
  id: string;
  identifier: string;
  name: string;
  location_label: string;
  profile_id: string;
  provenance: Provenance;
  archived_at: string | null;
  active_model_id: string | null;
}

export interface Finding {
  code: string;
  message: string;
  severity: 'warning' | 'error';
  cycle_key: string | null;
  sensor_id: string | null;
}

export interface Dataset extends DatasetRow {
  asset_id: string;
  source_sha256: string;
  archive_file_id?: string | null;
  validation_job_id: string | null;
  native_schema: {
    schema_key: string;
    schema_version: number;
    duration_seconds: number;
    channels: Channel[];
  } | null;
  validation: {
    accepted_cycles: number;
    quarantined_cycles: number;
    schema_compatible: boolean;
    findings: Finding[];
  } | null;
}

export interface Cycle {
  id: string;
  source_cycle_key: string;
  validation_status: 'valid' | 'quarantined';
}

export interface Receipt {
  resource_id: string;
  job_id: string;
}

export class ApiError extends Error {
  constructor(public status: number, message: string, public trace?: string) {
    super(message);
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  if (!response.ok) {
    const problem = await response.json().catch(() => null);
    throw new ApiError(response.status, problem?.detail ?? 'The local API could not complete the request.',
      problem?.trace_id);
  }
  return response.status === 204 ? undefined as T : response.json();
}

export async function mutate<T>(path: string, data: object | FormData | null, key?: string): Promise<T> {
  const { csrf_token } = await api<{ csrf_token: string }>('/api/v1/auth/csrf');
  const headers = new Headers({ 'X-CSRF-Token': csrf_token });
  if (key) headers.set('Idempotency-Key', key);
  const isForm = data instanceof FormData;
  if (data && !isForm) headers.set('Content-Type', 'application/json');
  return api(path, { method: 'POST', headers, body: isForm ? data : data ? JSON.stringify(data) : null });
}

export async function records<T>(path: string, signal: AbortSignal): Promise<T[]> {
  const items: T[] = [];
  const params = new URLSearchParams({ limit: '100' });
  const separator = path.includes('?') ? '&' : '?';
  do {
    const result = await api<{ items: T[]; next_cursor: string | null }>(`${path}${separator}${params}`, { signal });
    items.push(...result.items);
    if (!result.next_cursor) return items;
    params.set('cursor', result.next_cursor);
  } while (true);
}

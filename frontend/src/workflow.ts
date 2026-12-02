export type Role = 'owner' | 'editor' | 'viewer';

export type ReadState<T> =
  | { kind: 'disconnected' }
  | { kind: 'loading' }
  | { kind: 'empty'; message: string }
  | { kind: 'ready'; data: T }
  | { kind: 'stale'; data: T }
  | { kind: 'forbidden' }
  | { kind: 'error'; message: string; requestId?: string; retry?: () => void };

export type Connection = 'disconnected' | 'connecting' | 'streaming' | 'polling' | 'reconnecting';
export type WorkerAvailability = 'unknown' | 'available' | 'unavailable';

export const jobStatuses = ['queued', 'running', 'succeeded', 'failed', 'cancelled', 'dead_letter'] as const;
export type JobStatus = (typeof jobStatuses)[number];

// View model for the domain job response. Unknown totals make progress indeterminate.
export interface Job {
  id: string;
  kind: string;
  status: JobStatus;
  progress: number | null;
  stage: string;
  completed_items: number;
  total_items: number | null;
  cancel_requested: boolean;
  error_code: string | null;
  updated_at: string;
}

export type Provenance = 'reference_uci447' | 'user_declared' | 'synthetic_demo';
export type DatasetStatus = 'uploaded' | 'validating' | 'valid' | 'invalid' | 'quarantined' | 'deleted';

export interface AssetRow {
  id: string;
  name: string;
  location: string;
  profile: string;
  provenance: Provenance;
  archived: boolean;
}

export interface DatasetRow {
  id: string;
  name: string;
  status: DatasetStatus;
  provenance: Provenance;
  cycleId?: string;
}

export interface SignalPoint {
  t_seconds: number;
  value: number;
}

export interface SignalSeries {
  sensor_id: string;
  unit: string;
  sample_rate_hz: number;
  sample_count: number;
  downsampled_for_display: boolean;
  display_method: string;
  points: readonly SignalPoint[];
}

export interface CycleSignals {
  cycle_id: string;
  // Supplied by the cycle's schema profile, independently of sample coverage.
  durationSeconds: number;
  series: readonly SignalSeries[];
}

export const provenanceLabels: Record<Provenance, string> = {
  reference_uci447: 'Verified reference',
  user_declared: 'User declared',
  synthetic_demo: 'Synthetic',
};

export const datasetLabels: Record<DatasetStatus, string> = {
  uploaded: 'Uploaded',
  validating: 'Validating',
  valid: 'Valid',
  invalid: 'Invalid',
  quarantined: 'Quarantined',
  deleted: 'Deleted',
};

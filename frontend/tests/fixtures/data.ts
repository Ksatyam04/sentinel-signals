import type { AssetRow, CycleSignals, DatasetRow, Job } from '../../src/workflow';

export const assets: readonly AssetRow[] = Array.from({ length: 29 }, (_, index) => ({
  id: `asset-${String(index + 1).padStart(2, '0')}`,
  name: `Synthetic rig ${String(index + 1).padStart(2, '0')}`,
  location: index < 20 ? 'Hydraulics bench' : 'Test workshop',
  profile: 'hydraulic-cycle-v1',
  provenance: 'synthetic_demo',
  archived: index >= 25,
}));

export const datasets: readonly DatasetRow[] = [
  { id: 'dataset-1', name: 'Native-rate display fixture', status: 'valid', provenance: 'synthetic_demo', cycleId: 'fixture-cycle-01' },
  { id: 'dataset-2', name: 'Wrong unit fixture', status: 'quarantined', provenance: 'synthetic_demo' },
  { id: 'dataset-3', name: 'Queued archive fixture', status: 'uploaded', provenance: 'synthetic_demo' },
];

const baseJob = {
  kind: 'Archive validation',
  progress: 0,
  stage: 'Waiting for lease',
  completed_items: 0,
  total_items: null,
  cancel_requested: false,
  error_code: null,
  updated_at: '2026-01-01T00:00:00Z',
};

export const jobs: readonly Job[] = [
  { ...baseJob, id: 'job-01', status: 'queued' },
  { ...baseJob, id: 'job-02', kind: 'Feature extraction', status: 'running', stage: 'Extracting features', completed_items: 3, total_items: 10, progress: 30 },
  { ...baseJob, id: 'job-03', kind: 'Candidate fit', status: 'running', stage: 'Fitting baseline', completed_items: 2, progress: 0, cancel_requested: true },
  { ...baseJob, id: 'job-04', kind: 'Inference batch', status: 'succeeded', stage: 'Published result', completed_items: 8, total_items: 8, progress: 100 },
  { ...baseJob, id: 'job-05', kind: 'Schema validation', status: 'failed', stage: 'Checking units', error_code: 'UNIT_MISMATCH' },
  { ...baseJob, id: 'job-06', kind: 'Local replay', status: 'cancelled', stage: 'Stopped at checkpoint' },
  { ...baseJob, id: 'job-07', kind: 'Artifact reconciliation', status: 'dead_letter', stage: 'Retries exhausted', error_code: 'RETRIES_EXHAUSTED' },
];

const temperaturePoints = Array.from({ length: 60 }, (_, seconds) => ({
  t_seconds: seconds,
  value: Number((43.2 + seconds * 0.027 + 0.2 * Math.sin(seconds / 7)).toFixed(3)),
})).filter(point => point.t_seconds !== 12 && point.t_seconds !== 13 && point.t_seconds < 58);

export const cycle: CycleSignals = {
  cycle_id: 'fixture-cycle-01',
  durationSeconds: 60,
  series: [
    {
      sensor_id: 'PS1', unit: 'bar', sample_rate_hz: 100, sample_count: 6000,
      downsampled_for_display: true, display_method: 'Every 25th sample',
      points: Array.from({ length: 240 }, (_, displayIndex) => {
        const seconds = displayIndex / 4;
        const pressure = 125 + 11 * Math.sin(seconds * 0.29) + 4 * Math.sin(seconds * 1.24);
        return { t_seconds: seconds, value: Number(pressure.toFixed(3)) };
      }),
    },
    {
      sensor_id: 'TS1', unit: '°C', sample_rate_hz: 1, sample_count: temperaturePoints.length,
      downsampled_for_display: false, display_method: 'Native samples',
      points: temperaturePoints,
    },
    {
      sensor_id: 'EPS1', unit: 'W', sample_rate_hz: 100, sample_count: 0,
      downsampled_for_display: false, display_method: 'Native samples', points: [],
    },
  ],
};

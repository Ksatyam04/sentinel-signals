import { useId } from 'react';
import type { Job, JobStatus, WorkerAvailability } from './workflow';

export const jobLabels: Record<JobStatus, string> = {
  queued: 'Queued',
  running: 'Running',
  succeeded: 'Succeeded',
  failed: 'Failed',
  cancelled: 'Cancelled',
  dead_letter: 'Dead letter',
};

const tones: Record<JobStatus, string> = {
  queued: 'neutral', running: 'info', succeeded: 'success',
  failed: 'danger', cancelled: 'neutral', dead_letter: 'danger',
};

export function JobBadge({ status }: { status: JobStatus }) {
  return <span className={`badge ${tones[status]}`}>{jobLabels[status]}</span>;
}

export function JobProgress({ job, worker }: { job: Job; worker: WorkerAvailability }) {
  const descriptionId = useId();
  const progress = job.total_items !== null && job.total_items > 0 ? job.progress : null;
  return (
    <div className="job-progress">
      {job.stage && <p>Stage <strong>{job.stage}</strong></p>}
      {job.status === 'queued' && worker === 'unavailable' && <p className="text-warning">Queued; worker unavailable.</p>}
      {job.status === 'running' && <>
        <progress aria-label="Job progress" aria-describedby={descriptionId} value={progress ?? undefined} max={100} />
        <p id={descriptionId}>
          {progress === null ? 'Progress percentage unavailable.' : `${progress}% complete.`}
          {' '}{job.total_items === null
            ? `${job.completed_items} processed. Total unknown.`
            : `${job.completed_items} of ${job.total_items} processed.`}
        </p>
      </>}
      {(job.status === 'queued' || job.status === 'running') && job.cancel_requested &&
        <p className="text-warning">Cancellation requested. Waiting for a worker checkpoint.</p>}
      {job.status === 'failed' && <p className="text-danger">
        Job failed.{job.error_code && <> <code>{job.error_code}</code></>}
      </p>}
      {job.status === 'dead_letter' && <p className="text-danger">
        Job needs operator review.{job.error_code && <> <code>{job.error_code}</code></>}
      </p>}
    </div>
  );
}

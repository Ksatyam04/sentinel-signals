import { Link } from 'react-router-dom';
import { classes, PredictionEvidence } from './inference';
import type { Prediction } from './inference';
import { mutate } from './validation-api';
import { SubmissionForm } from './validation-forms';

export interface Page<T> {
  items: T[];
  next_cursor: string | null;
}

export interface LabelRequest {
  id: string;
  prediction_id: string;
  question: string;
  requested_by: string;
  status: 'open' | 'submitted' | 'resolved' | 'cancelled';
  created_at: string;
}

export interface Annotation {
  id: string;
  target: number;
  source: string;
  notes: string;
  status: 'submitted' | 'accepted' | 'rejected' | 'superseded';
  submitted_by: string;
  created_at: string;
  reviewed_by: string | null;
  reviewed_at: string | null;
  review_reason: string | null;
  superseded_by_annotation_id: string | null;
}

const requestStatus = { open: 'Label requested', submitted: 'Awaiting review', resolved: 'Resolved', cancelled: 'Cancelled' };
const annotationStatus = { submitted: 'Submitted', accepted: 'Accepted', rejected: 'Rejected', superseded: 'Superseded' };
const date = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'medium' });

function RecordTime({ value }: { value: string }) {
  return <time dateTime={value}>{date.format(new Date(value))}</time>;
}

export function PredictionList({ items }: { items: Prediction[] }) {
  if (items.length === 0) return <p className="notice">No saved predictions match this filter.</p>;
  return <ul className="review-list">{items.map(item => <li key={item.id}>
    <Link to={`/review?prediction=${item.id}`}>Cycle {item.source_cycle_key}</Link>
    <span>{classes[item.predicted_class]}</span>
    <span>{item.acknowledged_at ? 'Acknowledged' : 'Unread'}</span>
    <span>{item.accepted_label === null ? 'No accepted label' : `Accepted label ${classes[item.accepted_label]}`}</span>
    <span>{item.simulation ? 'Simulation · ' : ''}<RecordTime value={item.created_at} /></span>
  </li>)}</ul>;
}

export function ReviewPages({ cursors, setCursors, next, name }: {
  cursors: string[]; setCursors: (value: string[]) => void; next: string | null; name: string;
}) {
  if (!cursors.length && !next) return null;
  return <nav className="inference-pages" aria-label={`Browse ${name}`}>
    <button type="button" disabled={!cursors.length} onClick={() => setCursors(cursors.slice(0, -1))}>
      Previous {name}
    </button>
    <button type="button" disabled={!next} onClick={() => next && setCursors([...cursors, next])}>
      Next {name}
    </button>
  </nav>;
}

export function ReviewEvidence({ prediction, path, canWrite, refresh }: {
  prediction: Prediction; path: string; canWrite: boolean; refresh: () => void;
}) {
  return <>
    <section className="panel detail review-record">
      <div className="detail-title">
        <h2>Cycle {prediction.source_cycle_key}</h2>
        {prediction.simulation && <span className="badge neutral">Simulation</span>}
      </div>
      <Link to={`/inference?batch=${prediction.batch_id}`}>Open inference batch</Link>
      {prediction.scope_warning && <p className="scope-note">{prediction.scope_warning}</p>}
      <dl className="facts">
        <div><dt>Predicted pump leakage</dt><dd>{classes[prediction.predicted_class]}</dd></div>
        <div><dt>Accepted pump leakage label</dt>
          <dd>{prediction.accepted_label === null ? 'No accepted label' : classes[prediction.accepted_label]}</dd></div>
        <div><dt>Acknowledgement</dt>
          <dd>{prediction.acknowledged_at ? 'Acknowledged' : 'Unread'}</dd></div>
      </dl>
      <details className="inference-prediction">
        <summary>Prediction evidence</summary>
        <div><PredictionEvidence prediction={prediction} /></div>
      </details>
      {prediction.acknowledged_at && <div className="review-provenance">
        <p>Acknowledged <RecordTime value={prediction.acknowledged_at} /> by <code>{prediction.acknowledged_by}</code></p>
        {prediction.acknowledgement_note && <p>{prediction.acknowledgement_note}</p>}
      </div>}
    </section>
    {canWrite && !prediction.acknowledged_at && <SubmissionForm title="Acknowledgement" label="Acknowledge prediction"
      submit={async (data, key) => {
        await mutate(`${path}/acknowledgements`, Object.fromEntries(data), key);
        refresh();
      }}>
      <p>Mark this prediction as seen. The accepted label stays unchanged.</p>
      <label>Acknowledgement note <textarea name="note" rows={2} maxLength={2000} /></label>
    </SubmissionForm>}
  </>;
}

export function RequestLabel({ path, correction, refresh }: { path: string; correction: boolean; refresh: () => void }) {
  return <SubmissionForm title={correction ? 'Label correction' : 'Request a human label'} label="Create label request"
    submit={async (data, key) => {
      await mutate(`${path}/label-requests`, Object.fromEntries(data), key);
      refresh();
    }}>
    <label>Question and requested evidence <textarea name="question" rows={3} required maxLength={2000} /></label>
  </SubmissionForm>;
}

export function RequestHeader({ request, prediction }: { request: LabelRequest; prediction: string }) {
  return <div className="review-provenance">
    <h3>{requestStatus[request.status]}</h3>
    <p>{request.question}</p>
    <p className="muted">Requested <RecordTime value={request.created_at} /> by <code>{request.requested_by}</code></p>
    {request.prediction_id !== prediction &&
      <Link to={`/review?prediction=${request.prediction_id}`}>Prediction that opened this request</Link>}
  </div>;
}

export function SubmitAnnotation({ path, refresh }: { path: string; refresh: () => void }) {
  return <SubmissionForm title="Human annotation" label="Submit annotation" submit={async (data, key) => {
    await mutate(path, { ...Object.fromEntries(data), target: Number(data.get('target')) }, key);
    refresh();
  }}>
    <label>Pump leakage class <select name="target" defaultValue="" required>
      <option value="" disabled>Select a class</option>
      {classes.map((label, target) => <option value={target} key={target}>{label}</option>)}
    </select></label>
    <label>Evidence source <input name="source" required maxLength={500} /></label>
    <label>Annotation notes <textarea name="notes" rows={3} maxLength={2000} /></label>
  </SubmissionForm>;
}

export function AnnotationRecord({ annotation, base, canReview, refresh }: {
  annotation: Annotation; base: string; canReview: boolean; refresh: () => void;
}) {
  return <article className="review-provenance review-annotation">
    <h3>{annotationStatus[annotation.status]} · {classes[annotation.target]}</h3>
    <dl>
      <dt>Evidence source</dt><dd>{annotation.source}</dd>
      {annotation.notes && <><dt>Notes</dt><dd>{annotation.notes}</dd></>}
      <dt>Submitted</dt><dd><RecordTime value={annotation.created_at} /> by <code>{annotation.submitted_by}</code></dd>
      {annotation.reviewed_at && <>
        <dt>{annotation.status === 'superseded' ? 'Originally accepted' : 'Reviewed'}</dt>
        <dd><RecordTime value={annotation.reviewed_at} /> by <code>{annotation.reviewed_by}</code></dd>
      </>}
      {annotation.review_reason && <><dt>Review reason</dt><dd>{annotation.review_reason}</dd></>}
      {annotation.superseded_by_annotation_id && <>
        <dt>Replacement annotation</dt><dd><code>{annotation.superseded_by_annotation_id}</code></dd>
      </>}
    </dl>
    {canReview && annotation.status === 'submitted' && <SubmissionForm title="Review this annotation"
      label="Record review decision" submit={async (data, key) => {
        await mutate(`${base}/annotations/${annotation.id}/review`, Object.fromEntries(data), key);
        refresh();
      }}>
      <label>Review decision <select name="decision" defaultValue="" required>
        <option value="" disabled>Select a decision</option>
        <option value="accepted">Accept as ground truth</option>
        <option value="rejected">Reject and reopen request</option>
      </select></label>
      <label>Review reason <textarea name="reason" rows={3} required maxLength={2000} /></label>
    </SubmissionForm>}
  </article>;
}

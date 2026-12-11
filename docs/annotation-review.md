# Prediction acknowledgement and annotation review

Open **Review** and select a saved prediction, or follow **Open prediction review** from **Inference**. Use the acknowledgement filter to find unread predictions. The detail links back to the inference batch and shows the frozen model's explanation, the predicted pump leakage class, the current accepted label, and any simulation or physical scope warning.

| Action | Recorded effect |
| --- | --- |
| Acknowledge prediction | Records who marked this prediction as seen, when, and an optional note. Leaves the accepted label unchanged. |
| Create label request | Saves a question and requested evidence for the prediction's cycle. Only one request for the cycle can be open or awaiting review at a time. |
| Submit annotation | Records pump leakage class 0 (none), 1 (weak) or 2 (severe), the human-entered evidence source, notes, the submitter and submission time. The request moves to **Awaiting review**. |
| Reject annotation | Records the reviewer, time and reason. Keeps the rejected annotation and reopens the request so a new annotation can be submitted. |
| Accept annotation | Records the reviewer, time and reason, resolves the request and sets the accepted label for the cycle. If a prior accepted label exists, that annotation retains its original source and review and links to the replacement. |

Owners and editors can take these actions. Viewers can read predictions and history. Acceptance requires an explicit decision and reason. The same authorized editor or owner can submit and review as separate actions. The evidence source is a human declaration and stays within the workspace. Review does not verify a referenced document. To correct an accepted annotation, create a new request and submit the revised evidence for review. The current label remains available while a correction awaits review.

## Persistence and evaluation

Migration 0006 backfills request cycle IDs from saved predictions. Composite tenant foreign keys keep the prediction, request and annotation on the same persisted cycle. The accepted label follows that cycle across inference runs. The existing partial unique index allows one current accepted annotation per cycle. A trigger requires new annotation rows to start in the submitted state and protects the original source, notes, actor, target and review metadata during status changes. A superseded annotation keeps its original review and adds the replacement ID.

The API checks tenant membership, the editor or owner role, CSRF and the idempotency key before any mutation or replay. The tenant event lock serializes competing requests and review decisions. Review, the idempotency receipt, audit and a content-free `review.updated` event commit together. The browser refetches authorized data on updates and can reconcile by polling. See [the API contract](../API.yaml) for request and history pagination.

Filtered queues keep their page position when an anchor record changes status. The next page applies the requested filter to current rows and uses the anchor's saved sort position within the same tenant and resource scope.

Review leaves source targets, model outputs, split state and the one-time release exposure ledger intact. An accepted annotation is operational evidence for its cycle. It supplies no new release evaluation and gives no validation credit to a simulation. See the [evaluation protocol](../ML_EVALUATION.md).

## Verification

Build with `npm.cmd run build`, then run `python -m scripts.project review-test --browser`. Run `review-test` without the flag for PostgreSQL and HTTP checks. The suite uses the configured migration and ordinary application roles on native PostgreSQL 17. It seeds generated prediction records in a disposable schema. It preserves the installed development schema. The browser uses the built workbench and the real local API. No archive download or new model fit is needed for this focused check.

- The clean migration chain and authorization checks passed on PostgreSQL 17.12. A separate disposable upgrade from the S08 checkpoint backfilled requests for two synthetic tenants, preserved their annotation source and pending state, and matched all migration hashes on rerun.
- PostgreSQL and HTTP verified that acknowledging an unlabeled prediction leaves its accepted label null and creates zero annotations, even when its cycle has a source target. Acknowledging another prediction for an already reviewed cycle preserves the existing accepted label. Exact retries preserve the first acknowledgement.
- A pending submission retained its declared source, actor and timestamp with no accepted label. Two concurrent acceptance requests produced one successful decision. Rejection reopened the request, and a later acceptance stored the correction with the original annotation and review intact after an API restart. History pagination passed, including paging from a formerly unread prediction and from a request that moved out of the open queue. Cross-tenant requests, viewer mutation denials, CSRF and authorization on replay were checked separately. PostgreSQL rejected direct insertion of an accepted annotation and provenance rewrites through the runtime login.
- Chromium exercised the unread filter, model evidence, acknowledgement and submission before a separate owner session accepted the annotation. A viewer session saw the persisted result and provenance, including after refresh. The test captured the synthetic view at 390, 768, 1440 and 1920 pixels without horizontal page overflow. Captures stay in ignored local storage.

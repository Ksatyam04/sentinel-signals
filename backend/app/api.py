"""Sentinel HTTP API and built workbench on the native loopback origin."""

from hashlib import file_digest
from pathlib import Path
from stat import S_ISREG
from threading import Lock
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from psycopg import Error as DatabaseError
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.datastructures import UploadFile

from backend.app.archives import EXCHANGE_FORMAT, MATRIX_FORMAT
from backend.app.auth import Auth, authorize
from backend.app.events import parse_cursor, read_events, stream
from backend.app.experiment_artifacts import FORMATS, artifact_path
from backend.app.experiment_config import ExperimentRequest, FeatureRequest, SplitRequest
from backend.app.experiment_store import create_split, read_records, submit_experiment, submit_features
from backend.app.registry_config import DeploymentRequest, EvaluationRequest, FreezeRequest, ReasonRequest, RollbackRequest
from backend.app import inference_store, monitoring_store, registry_store, review_store
from backend.app.inference_store import CompatibilityRequest, InferenceRequest
from backend.app.monitoring_store import MonitoringRequest
from backend.app.review_store import Acknowledgement, AnnotationInput, AnnotationReview, LabelRequest, LabelStatus
from backend.app.signals import read_signals, signal_source
from backend.app.store import Store
from backend.app.validation_store import (
    MIB, Problem, cancel_validation, create_asset, fetch_one, fetch_page, file_for_download, not_found,
    stage_archive, submit_archive,
)
from scripts.runtime import ROOT

ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
PageSize = Annotated[int, Query(ge=1, le=100)]
ARTIFACT_EXTENSIONS = {"application/zip": "zip", **{mime: ext for ext, mime in FORMATS.items()}}


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_max_length=2000)


class Credentials(StrictInput):
    email: Annotated[str, StringConstraints(strip_whitespace=True, max_length=254,
                                           pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")]
    password: str = Field(min_length=12, max_length=128)


class AssetInput(StrictInput):
    identifier: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    name: ShortText
    location_label: str = Field(default="", max_length=160)
    profile_id: UUID
    provenance: Literal["user_declared", "synthetic_demo"]
    domain_notes: str = ""


class UploadInput(StrictInput):
    asset_id: UUID
    profile_id: UUID
    name: ShortText
    format: Literal[EXCHANGE_FORMAT, MATRIX_FORMAT]


class CancelInput(StrictInput):
    reason: str = Field(max_length=500)


def problem_response(error: Problem) -> JSONResponse:
    return JSONResponse(status_code=error.status, media_type="application/problem+json", content={
        "type": "about:blank", "title": error.code.replace("_", " ").title(), "status": error.status,
        "detail": error.detail, "code": error.code, "trace_id": str(uuid4()),
    })


def check_body_length(request: Request, limit: int) -> None:
    length = request.headers.get("content-length", "")
    if not length.isascii() or not length.isdigit() or len(length) > 10:
        raise Problem(411, "CONTENT_LENGTH_REQUIRED", "Send a request with a valid Content-Length.")
    if int(length) > limit:
        raise Problem(413, "UPLOAD_LIMIT", "The request exceeds the permitted size.")


def ready(store: Store) -> None:
    with store.transaction() as conn:
        conn.execute("SELECT * FROM sentinel_worker_tenants() LIMIT 1")


def build_app(store: Store, dist: Path = ROOT / "dist") -> FastAPI:
    app = FastAPI(title="Sentinel Signals", docs_url=None, redoc_url=None)
    auth = Auth(store)
    tenant_api = APIRouter(prefix="/api/v1/tenants/{tenant_id}")
    signal_reader = Lock()

    @app.middleware("http")
    async def private_responses(request: Request, call_next):
        try:
            if request.method == "POST" and request.url.path.startswith("/api/"):
                # The upload route applies the workspace-specific cap before multipart parsing.
                check_body_length(request, 500 * MIB + 64 * 1024
                                  if request.url.path.endswith("/datasets") else 16 * 1024)
            response = await call_next(request)
        except Problem as error:
            response = problem_response(error)
        if request.url.path.startswith(("/api/", "/health/")):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    @app.exception_handler(Problem)
    async def handle_problem(_request, error):
        return problem_response(error)

    @app.exception_handler(RequestValidationError)
    async def handle_input(_request, _error):
        return problem_response(Problem(422, "INVALID_INPUT", "Check the required fields and their values."))

    @app.exception_handler(HTTPException)
    async def handle_http(_request, error):
        return problem_response(Problem(error.status_code, "HTTP_REQUEST_FAILED", "This request could not be processed."))

    @app.exception_handler(DatabaseError)
    @app.exception_handler(OSError)
    async def handle_dependency(_request, _error):
        return problem_response(Problem(503, "SERVICE_UNAVAILABLE", "Local storage is temporarily unavailable."))

    @app.get("/health/live")
    def liveness():
        return {"status": "ok"}

    @app.get("/health/ready")
    def readiness():
        ready(store)
        return {"status": "ok"}

    @app.get("/api/v1/auth/csrf")
    def csrf(request: Request, response: Response):
        return auth.csrf(request, response)

    @app.post("/api/v1/auth/login")
    def login(body: Credentials, request: Request, response: Response):
        return auth.login(request, response, body.email, body.password)

    @app.get("/api/v1/me")
    def me(request: Request):
        return auth.me(request)

    @app.post("/api/v1/auth/logout", status_code=204)
    def logout(request: Request, response: Response):
        auth.logout(request, response)

    def page(request, tenant, relation, cursor, limit, **filters):
        with store.transaction() as conn:
            authorize(conn, request, tenant)
            return fetch_page(conn, tenant, relation, cursor, limit, **filters)

    def detail(request, tenant, relation, record):
        with store.transaction() as conn:
            authorize(conn, request, tenant)
            return fetch_one(conn, tenant, relation, record)

    @tenant_api.get("/profiles")
    def profiles(request: Request, tenant_id: UUID, cursor: UUID | None = None, limit: PageSize = 25):
        return page(request, tenant_id, "profiles", cursor, limit)

    @tenant_api.get("/assets")
    def assets(request: Request, tenant_id: UUID, cursor: UUID | None = None, limit: PageSize = 25):
        return page(request, tenant_id, "assets", cursor, limit)

    @tenant_api.get("/assets/{asset_id}")
    def asset(request: Request, tenant_id: UUID, asset_id: UUID):
        return detail(request, tenant_id, "assets", asset_id)

    @tenant_api.post("/assets", status_code=201)
    def register_asset(request: Request, tenant_id: UUID, body: AssetInput):
        with store.transaction() as conn:
            principal = authorize(conn, request, tenant_id, "submit")
            return create_asset(conn, tenant_id, principal["actor_id"], principal["key"], body.model_dump(mode="json"))

    @tenant_api.get("/datasets")
    def datasets(request: Request, tenant_id: UUID, cursor: UUID | None = None,
                 limit: PageSize = 25, asset_id: UUID | None = None):
        return page(request, tenant_id, "datasets", cursor, limit, asset=asset_id)

    @tenant_api.get("/datasets/{dataset_id}")
    def dataset(request: Request, tenant_id: UUID, dataset_id: UUID):
        return detail(request, tenant_id, "datasets", dataset_id)

    @tenant_api.get("/datasets/{dataset_id}/cycles")
    def cycles(request: Request, tenant_id: UUID, dataset_id: UUID, cursor: UUID | None = None,
               limit: PageSize = 25):
        return page(request, tenant_id, "cycles", cursor, limit, dataset=dataset_id)

    @tenant_api.get("/cycles/{cycle_id}/signals")
    def cycle_signals(request: Request, tenant_id: UUID, cycle_id: UUID,
                      max_points: Annotated[int, Query(ge=100, le=6000)] = 1500):
        with store.transaction() as conn:
            authorize(conn, request, tenant_id)
            source = signal_source(conn, tenant_id, cycle_id)
        if not signal_reader.acquire(blocking=False):
            raise Problem(429, "SIGNAL_READER_BUSY", "Another cycle is loading. Retry in a moment.")
        try:
            return read_signals(store, tenant_id, cycle_id, source, max_points)
        finally:
            signal_reader.release()

    @tenant_api.get("/files/{file_id}", operation_id="getArtifact", response_class=FileResponse,
                    responses={200: {"content": {"application/octet-stream": {
                        "schema": {"type": "string", "format": "binary"},
                    }}}})
    def download_artifact(request: Request, tenant_id: UUID, file_id: UUID):
        with store.transaction() as conn:
            authorize(conn, request, tenant_id)
            file = file_for_download(conn, tenant_id, file_id)
        if file is None or file["mime_type"] not in ARTIFACT_EXTENSIONS:
            raise not_found()

        extension = ARTIFACT_EXTENSIONS[file["mime_type"]]
        path = artifact_path(store, tenant_id, file_id, extension)
        expected = store.artifacts.resolve() / str(tenant_id) / path.name
        try:
            if path.resolve(strict=True) != expected:
                raise Problem(409, "ARTIFACT_UNAVAILABLE", "The stored artifact is unavailable.")
            info = path.stat()
            if not S_ISREG(info.st_mode):
                raise Problem(409, "ARTIFACT_UNAVAILABLE", "The stored artifact is unavailable.")
            with path.open("rb") as handle:
                if info.st_size != file["size_bytes"] or file_digest(handle, "sha256").hexdigest() != file["sha256"]:
                    raise Problem(409, "ARTIFACT_HASH_MISMATCH", "The stored artifact failed its integrity check.")
        except FileNotFoundError:
            raise Problem(409, "ARTIFACT_UNAVAILABLE", "The stored artifact is unavailable.") from None
        return FileResponse(path, stat_result=info, filename=path.name, media_type="application/octet-stream")

    def upload_allowance(request, tenant):
        with store.transaction() as conn:
            authorize(conn, request, tenant, "submit")
            configured = conn.execute("SELECT max_upload_mb FROM sentinel_settings WHERE tenant_id = %s",
                                      (tenant,)).fetchone()
            return (configured["max_upload_mb"] if configured else 100) * MIB

    def submit(request, tenant, body, source, limit):
        archive = stage_archive(store, tenant, source, limit)
        try:
            with store.transaction() as conn:
                principal = authorize(conn, request, tenant, "submit")
                result, created = submit_archive(conn, tenant, principal["actor_id"], principal["key"],
                                                 body.model_dump(mode="json"), archive)
        except Problem:
            archive.path.unlink(missing_ok=True)
            raise
        # A database connection failure during commit can leave an unreferenced artifact.
        # Preserve it for reconciliation because a committed row could already reference it.
        if not created:
            archive.path.unlink(missing_ok=True)
        return result

    @tenant_api.post("/datasets", status_code=202)
    async def upload(request: Request, tenant_id: UUID):
        limit = await run_in_threadpool(upload_allowance, request, tenant_id)
        check_body_length(request, limit + 64 * 1024)
        if not request.headers.get("content-type", "").lower().startswith("multipart/form-data;"):
            raise Problem(415, "MULTIPART_REQUIRED", "Send the archive as multipart form data.")
        async with request.form(max_files=1, max_fields=4, max_part_size=8192) as form:
            archive = form.get("archive")
            fields = {name: value for name, value in form.multi_items() if name != "archive"}
            if len(form) != 5 or len(form.multi_items()) != 5 or not isinstance(archive, UploadFile):
                raise Problem(422, "INVALID_UPLOAD", "Select an asset, sensor profile, format and archive.")
            try:
                body = UploadInput.model_validate(fields)
            except ValueError:
                raise Problem(422, "INVALID_UPLOAD", "Check the archive name, asset, profile and format.") from None
            return await run_in_threadpool(submit, request, tenant_id, body, archive.file, limit)

    @tenant_api.get("/jobs")
    def jobs(request: Request, tenant_id: UUID, cursor: UUID | None = None, limit: PageSize = 25):
        return page(request, tenant_id, "jobs", cursor, limit)

    @tenant_api.get("/jobs/{job_id}")
    def job(request: Request, tenant_id: UUID, job_id: UUID):
        return detail(request, tenant_id, "jobs", job_id)

    @tenant_api.post("/datasets/{dataset_id}/features", status_code=202)
    def extract_features(request: Request, tenant_id: UUID, dataset_id: UUID, body: FeatureRequest):
        with store.transaction() as conn:
            principal = authorize(conn, request, tenant_id, "submit")
            return submit_features(conn, tenant_id, principal["actor_id"], principal["key"], dataset_id,
                                   body.model_dump(mode="json"))

    @tenant_api.post("/split-protocols", status_code=201)
    def split(request: Request, tenant_id: UUID, body: SplitRequest):
        with store.transaction() as conn:
            principal = authorize(conn, request, tenant_id, "submit")
            return create_split(store, conn, tenant_id, principal["actor_id"], principal["key"],
                                body.model_dump(mode="json"))

    @tenant_api.post("/experiments", status_code=202)
    def experiment(request: Request, tenant_id: UUID, body: ExperimentRequest):
        with store.transaction() as conn:
            principal = authorize(conn, request, tenant_id, "submit")
            return submit_experiment(conn, tenant_id, principal["actor_id"], principal["key"],
                                     body.model_dump(mode="json"))

    def read_development(request, tenant, relation, **query):
        with store.transaction() as conn:
            authorize(conn, request, tenant)
            return read_records(conn, tenant, relation, **query)

    @tenant_api.get("/feature-sets/{feature_set_id}")
    def feature_set(request: Request, tenant_id: UUID, feature_set_id: UUID):
        return read_development(request, tenant_id, "feature-sets", record=feature_set_id)

    @tenant_api.get("/split-protocols")
    def splits(request: Request, tenant_id: UUID, dataset_id: UUID | None = None,
               cursor: UUID | None = None, limit: PageSize = 25):
        return read_development(request, tenant_id, "split-protocols", dataset=dataset_id, cursor=cursor, limit=limit)

    @tenant_api.get("/experiments")
    def experiments(request: Request, tenant_id: UUID, cursor: UUID | None = None, limit: PageSize = 25):
        return read_development(request, tenant_id, "experiments", cursor=cursor, limit=limit)

    @tenant_api.get("/experiments/{experiment_id}")
    def get_experiment(request: Request, tenant_id: UUID, experiment_id: UUID):
        return read_development(request, tenant_id, "experiments", record=experiment_id)

    @tenant_api.get("/models")
    def models(request: Request, tenant_id: UUID, cursor: UUID | None = None, limit: PageSize = 25):
        return read_development(request, tenant_id, "models", cursor=cursor, limit=limit)

    @tenant_api.get("/models/{model_id}")
    def model(request: Request, tenant_id: UUID, model_id: UUID):
        return read_development(request, tenant_id, "models", record=model_id)

    @tenant_api.post("/models/{model_id}/freeze")
    def freeze_model(request: Request, tenant_id: UUID, model_id: UUID, body: FreezeRequest):
        with store.transaction() as conn:
            actor = authorize(conn, request, tenant_id, "submit")
            return registry_store.freeze(store, conn, tenant_id, actor["actor_id"], actor["key"], model_id,
                                         body.expected_artifact_sha256)

    @tenant_api.get("/models/{model_id}/evaluations")
    def list_evaluations(request: Request, tenant_id: UUID, model_id: UUID,
                         cursor: UUID | None = None, limit: PageSize = 25):
        with store.transaction() as conn:
            authorize(conn, request, tenant_id)
            return registry_store.read_evaluations(conn, tenant_id, model=model_id, cursor=cursor, limit=limit)

    @tenant_api.post("/models/{model_id}/evaluations", status_code=202)
    def evaluate_model(request: Request, tenant_id: UUID, model_id: UUID, body: EvaluationRequest):
        with store.transaction() as conn:
            actor = authorize(conn, request, tenant_id, "evaluate")
            return registry_store.schedule_evaluation(store, conn, tenant_id, actor["actor_id"], actor["key"],
                                                      model_id, body.model_dump(mode="json"))

    @tenant_api.get("/evaluations/{evaluation_id}")
    def evaluation(request: Request, tenant_id: UUID, evaluation_id: UUID):
        with store.transaction() as conn:
            authorize(conn, request, tenant_id)
            return registry_store.read_evaluations(conn, tenant_id, record=evaluation_id)

    @tenant_api.post("/evaluations/{evaluation_id}/retry", status_code=202)
    def retry_evaluation(request: Request, tenant_id: UUID, evaluation_id: UUID, body: ReasonRequest):
        with store.transaction() as conn:
            actor = authorize(conn, request, tenant_id, "evaluate")
            return registry_store.retry_evaluation(conn, tenant_id, actor["actor_id"], actor["key"],
                                                   evaluation_id, body.reason)

    @tenant_api.post("/split-protocols/{split_protocol_id}/holdout/inspect")
    def inspect_holdout(request: Request, tenant_id: UUID, split_protocol_id: UUID, body: ReasonRequest):
        with store.transaction() as conn:
            actor = authorize(conn, request, tenant_id, "evaluate")
            return registry_store.inspect_holdout(store, conn, tenant_id, actor["actor_id"], actor["key"],
                                                  split_protocol_id, body.reason)

    @tenant_api.get("/assets/{asset_id}/deployments")
    def deployment_history(request: Request, tenant_id: UUID, asset_id: UUID,
                           cursor: UUID | None = None, limit: PageSize = 25):
        with store.transaction() as conn:
            authorize(conn, request, tenant_id)
            return registry_store.deployments(conn, tenant_id, asset_id, cursor, limit)

    @tenant_api.post("/assets/{asset_id}/deployments", status_code=201)
    def promote(request: Request, tenant_id: UUID, asset_id: UUID, body: DeploymentRequest):
        with store.transaction() as conn:
            actor = authorize(conn, request, tenant_id, "promote")
            return registry_store.activate(store, conn, tenant_id, actor["actor_id"], actor["key"], asset_id,
                                           body.model_dump(mode="json"))

    @tenant_api.post("/assets/{asset_id}/rollback", status_code=201)
    def rollback(request: Request, tenant_id: UUID, asset_id: UUID, body: RollbackRequest):
        with store.transaction() as conn:
            actor = authorize(conn, request, tenant_id, "rollback")
            return registry_store.activate(store, conn, tenant_id, actor["actor_id"], actor["key"], asset_id,
                                           body.model_dump(mode="json"), rollback=True)

    @tenant_api.post("/compatibility-checks")
    def check_compatibility(tenant_id: UUID, body: CompatibilityRequest, request: Request):
        with store.transaction() as conn:
            actor = authorize(conn, request, tenant_id, "submit")
            return inference_store.preview(conn, tenant_id, actor["actor_id"], actor["key"], body.model_dump(mode="json"))

    @tenant_api.post("/inference-batches", status_code=202)
    def submit_inference(tenant_id: UUID, body: InferenceRequest, request: Request):
        with store.transaction() as conn:
            actor = authorize(conn, request, tenant_id, "submit")
            return inference_store.submit(conn, tenant_id, actor["actor_id"], actor["key"], body.model_dump(mode="json"))

    @tenant_api.get("/inference-batches")
    def inference_batches(request: Request, tenant_id: UUID, cursor: UUID | None = None, limit: PageSize = 25,
                          asset_id: UUID | None = None, simulation: bool | None = None, completed: bool = False):
        with store.transaction() as conn:
            authorize(conn, request, tenant_id)
            return inference_store.read_records(conn, tenant_id, "batches", cursor=cursor, limit=limit,
                                                asset=asset_id, simulation=simulation, completed=completed)

    @tenant_api.get("/inference-batches/{batch_id}")
    def inference_batch(request: Request, tenant_id: UUID, batch_id: UUID):
        with store.transaction() as conn:
            authorize(conn, request, tenant_id)
            return inference_store.read_records(conn, tenant_id, "batches", record=batch_id)

    @tenant_api.get("/inference-batches/{batch_id}/predictions.csv", operation_id="exportBatchPredictions",
                    response_class=Response,
                    responses={200: {"content": {"text/csv": {"schema": {"type": "string"}}}}})
    def export_predictions(request: Request, tenant_id: UUID, batch_id: UUID):
        with store.transaction() as conn:
            authorize(conn, request, tenant_id)
            content = inference_store.prediction_csv(conn, tenant_id, batch_id)
        return Response(content, media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="predictions-{batch_id}.csv"'})

    @tenant_api.get("/predictions")
    def predictions(request: Request, tenant_id: UUID, cursor: UUID | None = None, limit: PageSize = 25,
                    batch_id: UUID | None = None, acknowledged: bool | None = None):
        with store.transaction() as conn:
            authorize(conn, request, tenant_id)
            return inference_store.read_records(conn, tenant_id, "predictions", cursor=cursor, limit=limit,
                                                batch=batch_id, acknowledged=acknowledged)

    @tenant_api.get("/predictions/{prediction_id}")
    def prediction(request: Request, tenant_id: UUID, prediction_id: UUID):
        with store.transaction() as conn:
            authorize(conn, request, tenant_id)
            return inference_store.read_records(conn, tenant_id, "predictions", record=prediction_id)

    @tenant_api.post("/predictions/{prediction_id}/acknowledgements")
    def acknowledge_prediction(request: Request, tenant_id: UUID, prediction_id: UUID, body: Acknowledgement):
        with store.transaction() as conn:
            principal = authorize(conn, request, tenant_id, "review")
            return review_store.apply(conn, tenant_id, principal, review_store.acknowledge, prediction_id, body,
                                      kind="prediction", status=200)

    @tenant_api.post("/predictions/{prediction_id}/label-requests", status_code=201)
    def create_label_request(request: Request, tenant_id: UUID, prediction_id: UUID, body: LabelRequest):
        with store.transaction() as conn:
            principal = authorize(conn, request, tenant_id, "review")
            return review_store.apply(conn, tenant_id, principal, review_store.request_label, prediction_id, body,
                                      kind="label_request", status=201)

    @tenant_api.get("/label-requests")
    def label_requests(request: Request, tenant_id: UUID, prediction_id: UUID | None = None,
                       status: LabelStatus | None = None, cursor: UUID | None = None, limit: PageSize = 25):
        with store.transaction() as conn:
            authorize(conn, request, tenant_id)
            return review_store.label_requests(conn, tenant_id, prediction_id, status, cursor, limit)

    @tenant_api.get("/label-requests/{label_request_id}/annotations")
    def list_annotations(request: Request, tenant_id: UUID, label_request_id: UUID,
                         cursor: UUID | None = None, limit: PageSize = 25):
        with store.transaction() as conn:
            authorize(conn, request, tenant_id)
            return review_store.annotations(conn, tenant_id, label_request_id, cursor, limit)

    @tenant_api.post("/label-requests/{label_request_id}/annotations", status_code=201)
    def submit_annotation(request: Request, tenant_id: UUID, label_request_id: UUID, body: AnnotationInput):
        with store.transaction() as conn:
            principal = authorize(conn, request, tenant_id, "review")
            return review_store.apply(conn, tenant_id, principal, review_store.submit_annotation, label_request_id,
                                      body, kind="annotation", status=201)

    @tenant_api.post("/annotations/{annotation_id}/review")
    def review_annotation(request: Request, tenant_id: UUID, annotation_id: UUID, body: AnnotationReview):
        with store.transaction() as conn:
            principal = authorize(conn, request, tenant_id, "review")
            return review_store.apply(conn, tenant_id, principal, review_store.review_annotation, annotation_id,
                                      body, kind="annotation", status=200)

    @tenant_api.post("/monitoring-runs", status_code=202)
    def submit_monitoring(tenant_id: UUID, body: MonitoringRequest, request: Request):
        with store.transaction() as conn:
            actor = authorize(conn, request, tenant_id, "submit")
            return monitoring_store.submit(conn, tenant_id, actor["actor_id"], actor["key"], body.model_dump(mode="json"))

    @tenant_api.get("/monitoring-runs")
    def monitoring_runs(request: Request, tenant_id: UUID, cursor: UUID | None = None, limit: PageSize = 25,
                        simulation: bool = False):
        with store.transaction() as conn:
            authorize(conn, request, tenant_id)
            return monitoring_store.read(conn, tenant_id, simulation=simulation, cursor=cursor, limit=limit)

    @tenant_api.get("/monitoring-runs/{monitoring_id}")
    def monitoring_run(request: Request, tenant_id: UUID, monitoring_id: UUID):
        with store.transaction() as conn:
            authorize(conn, request, tenant_id)
            return monitoring_store.read(conn, tenant_id, record=monitoring_id)

    @tenant_api.post("/jobs/{job_id}/cancel")
    def cancel(request: Request, tenant_id: UUID, job_id: UUID, body: CancelInput):
        with store.transaction() as conn:
            principal = authorize(conn, request, tenant_id, "submit")
            return cancel_validation(conn, tenant_id, principal["actor_id"], principal["key"], job_id, body.reason)

    @tenant_api.get("/events")
    def events(request: Request, tenant_id: UUID):
        cursor = parse_cursor(request.headers.get("last-event-id"))
        first = read_events(store, request, tenant_id, cursor)
        return StreamingResponse(stream(store, request, tenant_id, cursor, first), media_type="text/event-stream",
                                 headers={"X-Accel-Buffering": "no"})

    app.include_router(tenant_api)
    if (dist / "static").is_dir():
        app.mount("/static", StaticFiles(directory=dist / "static"), name="static-assets")

    @app.get("/{path:path}", include_in_schema=False)
    def frontend(path: str, request: Request):
        if path.startswith(("api/", "health/")):
            raise not_found()
        name = request.url.path.strip("/")
        if name == "health.mjs" and (dist / name).is_file():
            return FileResponse(dist / name, media_type="text/javascript")
        if not (dist / "index.html").is_file():
            raise Problem(503, "FRONTEND_BUILD_REQUIRED", "Build the frontend or start the Vite development server.")
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})

    return app

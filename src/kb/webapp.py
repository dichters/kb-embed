"""FastAPI backend + Web UI static serving + background worker."""

from __future__ import annotations

import functools
import hmac
import os
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .config import Config, load_config
from .errors import (
    EmbeddingError,
    ExtractionError,
    KBError,
    KBValidationError,
    NotFoundError,
    StateError,
    UnsupportedFileError,
)
from .extract import safe_filename
from .service import KnowledgeBaseService
from .util import remove_tree
from .worker import Worker


class QueryRequest(BaseModel):
    kb_id: str
    query: str
    topk: int = 5
    context: int = 0


class MetadataUpdate(BaseModel):
    name: str | None = None
    summary: str | None = None
    doc_version: str | None = None


def _error_status(exc: KBError) -> int:
    if isinstance(exc, NotFoundError):
        return 404
    if isinstance(exc, UnsupportedFileError):
        return 415
    if isinstance(exc, KBValidationError):
        return 400
    if isinstance(exc, StateError):
        return 409
    if isinstance(exc, EmbeddingError):
        return 502
    if isinstance(exc, ExtractionError):
        return 422
    return 500


def create_app(config: Config | None = None, *, embedding_client=None) -> FastAPI:
    config = config or load_config()
    config.ensure_dirs()
    service = KnowledgeBaseService(config, embedding_client=embedding_client)
    stop_event = threading.Event()
    worker = Worker(service)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        service.recover_interrupted_builds()
        stop_event.clear()
        thread = threading.Thread(
            target=worker.run_forever,
            args=(stop_event,),
            name="kb-worker",
            daemon=True,
        )
        thread.start()
        app.state.worker_thread = thread
        try:
            yield
        finally:
            stop_event.set()
            thread.join(timeout=10)
            service.close()

    app = FastAPI(title="Local KB", version=__version__, lifespan=lifespan)
    app.state.config = config
    app.state.service = service

    def check_auth(request: Request) -> None:
        if not config.web_auth_enabled:
            return
        token = request.headers.get("x-kb-token")
        if not token:
            auth = request.headers.get("authorization", "")
            if auth.lower().startswith("bearer "):
                token = auth[7:].strip()
        if not token or not hmac.compare_digest(token, config.web_auth_token):
            raise HTTPException(status_code=401, detail="unauthorized")

    api = APIRouter(prefix="/api", dependencies=[Depends(check_auth)])

    @app.exception_handler(KBError)
    async def kb_error_handler(_request: Request, exc: KBError):
        return JSONResponse(status_code=_error_status(exc), content={"error": exc.to_dict()})

    @api.get("/health")
    def health():
        return {"status": "ok", "version": __version__}

    @api.get("/kbs")
    def list_kbs():
        return service.list_kbs()

    @api.post("/kbs/import")
    async def import_kb(
        name: str = Form(...),
        summary: str = Form(...),
        keep_source: bool = Form(False),
        doc_version: str | None = Form(None),
        url: str | None = Form(None),
        file: UploadFile | None = File(None),
    ):
        if url and url.strip():
            if file is not None and file.filename:
                raise KBValidationError("上传文件和 URL 只能二选一")
            return await run_in_threadpool(
                functools.partial(
                    service.import_kb,
                    "url",
                    url.strip(),
                    name,
                    summary,
                    keep_source=keep_source,
                    doc_version=doc_version,
                )
            )

        if file is None or not file.filename:
            raise KBValidationError("请上传文件或填写 URL")

        upload_dir = config.staging_dir / f"upload-{uuid.uuid4().hex}"
        upload_dir.mkdir(parents=True, exist_ok=True)
        dest = upload_dir / safe_filename(file.filename)
        try:
            total = 0
            with open(dest, "wb") as f:
                while True:
                    chunk = await file.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > config.max_download_bytes:
                        raise KBValidationError(
                            f"上传文件超过大小上限（{config.max_download_bytes} 字节）"
                        )
                    f.write(chunk)
            result = await run_in_threadpool(
                functools.partial(
                    service.import_kb,
                    "path",
                    str(dest),
                    name,
                    summary,
                    keep_source=keep_source,
                    original_name=file.filename,
                    doc_version=doc_version,
                )
            )
        except Exception:
            remove_tree(upload_dir)
            raise
        return result

    @api.get("/kbs/{kb_id}")
    def get_kb(kb_id: str):
        return service.get_kb(kb_id)

    @api.patch("/kbs/{kb_id}")
    def update_kb(kb_id: str, payload: MetadataUpdate):
        kwargs = {}
        for field in ("name", "summary", "doc_version"):
            if field in payload.model_fields_set:
                kwargs[field] = getattr(payload, field)
        return service.update_kb(kb_id, **kwargs)

    @api.delete("/kbs/{kb_id}")
    def delete_kb(kb_id: str):
        return service.delete_to_trash(kb_id)

    @api.get("/trash")
    def list_trash():
        return service.list_trash()

    @api.post("/trash/{kb_id}/restore")
    def restore_kb(kb_id: str):
        return service.restore_trash(kb_id)

    @api.delete("/trash/{kb_id}")
    def purge_kb(kb_id: str):
        return service.purge_trash(kb_id)

    @api.post("/query")
    async def query(payload: QueryRequest):
        return await run_in_threadpool(
            functools.partial(
                service.query,
                payload.kb_id,
                payload.query,
                payload.topk,
                context=payload.context,
            )
        )

    app.include_router(api)

    @app.get("/healthz")
    def healthz():
        """Unauthenticated health probe for monitoring / systemd checks."""
        return {"status": "ok", "version": __version__}

    env_dist = os.environ.get("KB_WEB_DIST")
    if env_dist:
        dist_dir = Path(env_dist)
    else:
        repo_dist = Path(__file__).resolve().parents[2] / "web" / "dist"
        package_dist = Path(__file__).resolve().parent / "web_dist"
        dist_dir = repo_dist if repo_dist.exists() else package_dist
    if (dist_dir / "index.html").exists():
        app.mount("/", StaticFiles(directory=str(dist_dir), html=True), name="static")
    else:

        @app.get("/")
        def placeholder():
            return JSONResponse(
                {
                    "message": "前端尚未构建，请执行: cd web && npm install && npm run build",
                    "dist_dir": str(dist_dir),
                }
            )

    return app


def main() -> None:
    config = load_config()
    app = create_app(config)
    uvicorn.run(app, host=config.web_host, port=config.web_port)


if __name__ == "__main__":
    main()

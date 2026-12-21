"""Background build worker: building -> pending_summary/ready or failed."""

from __future__ import annotations

import logging
import shutil
import threading
from pathlib import Path

from . import vectorstore
from .chunking import chunk_text
from .db import (
    STATUS_BUILDING,
    STATUS_PENDING_SUMMARY,
    STATUS_READY,
    now_iso,
)
from .errors import EmbeddingError, ExtractionError
from .extract import TYPE_TO_EXT, extract_text
from .service import KnowledgeBaseService
from .util import remove_tree, write_lock

logger = logging.getLogger("kb.worker")


class Worker:
    def __init__(self, service: KnowledgeBaseService):
        self.service = service
        self.config = service.config

    # ------------------------------------------------------------- source
    def _resolve_source_file(self, row: dict) -> Path:
        if row.get("source_type") == "url":
            staged_dir = self.config.staging_dir / row["kb_id"]
            if not staged_dir.is_dir():
                raise ExtractionError("URL 下载的临时文件不存在")
            files = [p for p in staged_dir.iterdir() if p.is_file()]
            if not files:
                raise ExtractionError("URL 下载的临时文件不存在")
            return files[0]
        source_path = Path(row["source_ref"])
        if not source_path.exists() or not source_path.is_file():
            raise ExtractionError(f"源文件不存在: {source_path}")
        return source_path

    # ------------------------------------------------------------- process
    def process_next_job(self) -> bool:
        row = self.service.db.next_building()
        if row is None:
            return False
        self.process(row)
        return True

    def process(self, row: dict) -> None:
        kb_id = row["kb_id"]
        config = self.config
        tmp_dir = config.tmp_dir / kb_id
        try:
            source_path = self._resolve_source_file(row)

            text = extract_text(source_path, row["file_type"], ocr_config=config.ocr)
            chunks = chunk_text(
                text,
                step1_max=config.chunk_first_max,
                step2_window=config.chunk_window,
                step2_backoff=config.chunk_backoff,
            )
            texts = [c["text"] for c in chunks]
            if not texts:
                raise ExtractionError("切块结果为空")

            health = self.service.embedding.health()
            dim = int(health.get("dim") or config.embedding_dim)
            if dim != config.embedding_dim:
                raise EmbeddingError(
                    f"embedding 维度不匹配: 期望 {config.embedding_dim}, 服务返回 {dim}"
                )
            model = str(health.get("model") or config.embedding_model)

            vectors = self.service.embedding.embed(texts, kind="passage")
            if len(vectors) != len(texts):
                raise EmbeddingError("embedding 返回数量与切块数不一致")
            for vector in vectors:
                if len(vector) != dim:
                    raise EmbeddingError("embedding 向量维度不一致")

            remove_tree(tmp_dir)
            tmp_dir.mkdir(parents=True, exist_ok=True)
            vectorstore.build_chunk_index(
                tmp_dir / "index.lance",
                texts=texts,
                vectors=vectors,
                embedding_dim=dim,
            )

            if row.get("keep_source"):
                ext = TYPE_TO_EXT.get(row["file_type"], row["file_type"])
                shutil.copy2(source_path, tmp_dir / f"source.{ext}")

            with write_lock(config.data_dir):
                current = self.service.db.get_kb(kb_id, include_trashed=True)
                if (
                    current is None
                    or current["trashed_at"] is not None
                    or current["status"] != STATUS_BUILDING
                ):
                    remove_tree(tmp_dir)
                    if current is not None and current["status"] == STATUS_BUILDING:
                        self.service.db.fail_build(
                            kb_id, "aborted: KB state changed during build"
                        )
                    self.service.cleanup_after_build(row)
                    return

                final_dir = config.data_dir / kb_id
                if final_dir.exists():
                    remove_tree(final_dir)
                shutil.move(str(tmp_dir), str(final_dir))

                summary = (current.get("summary") or "").strip()
                status = STATUS_READY if summary else STATUS_PENDING_SUMMARY
                completed_at = now_iso() if status == STATUS_READY else None
                ok = self.service.db.finish_build(
                    kb_id,
                    status=status,
                    chunk_count=len(texts),
                    embedding_model=model,
                    embedding_dim=dim,
                    completed_at=completed_at,
                )
                if not ok:
                    remove_tree(final_dir)
                    return
                self.service._rebuild_catalog_locked()

            self.service.cleanup_after_build(row)
        except Exception as exc:  # noqa: BLE001
            logger.warning("KB build failed (%s): %s", kb_id, exc)
            with write_lock(config.data_dir):
                try:
                    self.service.db.fail_build(kb_id, str(exc))
                except Exception:
                    logger.exception("failed to mark KB %s failed", kb_id)
            remove_tree(tmp_dir)
            self.service.cleanup_after_build(row)

    # --------------------------------------------------------------- loop
    def run_forever(self, stop_event: threading.Event | None = None) -> None:
        stop_event = stop_event or threading.Event()
        while not stop_event.is_set():
            try:
                processed = self.process_next_job()
            except Exception:  # keep worker alive
                logger.exception("worker loop error")
                processed = False
            if not processed:
                stop_event.wait(self.config.worker_poll_interval)

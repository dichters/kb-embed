"""Core knowledge base operations shared by CLI, MCP, and the Web UI."""

from __future__ import annotations

import logging
import secrets
import shutil
from datetime import datetime
from pathlib import Path

from .config import Config
from .db import (
    MetadataDB,
    STATUS_BUILDING,
    STATUS_FAILED,
    STATUS_PENDING_SUMMARY,
    STATUS_READY,
    now_iso,
)
from .embedding import EmbeddingClient
from .errors import (
    EmbeddingError,
    KBValidationError,
    NotFoundError,
    StateError,
    UnsupportedFileError,
)
from .extract import (
    TYPE_TO_EXT,
    detect_file_type,
    download_url,
    hash_file,
    safe_filename,
)
from .util import is_under, remove_file, remove_tree, write_lock
from . import vectorstore

logger = logging.getLogger("kb.service")

STATUS_VALUES = (STATUS_BUILDING, STATUS_PENDING_SUMMARY, STATUS_READY, STATUS_FAILED)
DOC_VERSION_MAX_LEN = 200
_UNSET = object()


def _normalize_doc_version(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise KBValidationError("doc_version 必须是字符串")
    value = value.strip()
    if not value:
        return None
    if len(value) > DOC_VERSION_MAX_LEN:
        logger.warning(
            "doc_version 超过 %s 字符，已截断: %s", DOC_VERSION_MAX_LEN, value[:40]
        )
        value = value[:DOC_VERSION_MAX_LEN]
    return value


class KnowledgeBaseService:
    def __init__(
        self,
        config: Config,
        *,
        embedding_client: EmbeddingClient | None = None,
    ):
        self.config = config
        self.config.ensure_dirs()
        self.db = MetadataDB(config.data_dir)
        self.embedding = embedding_client or EmbeddingClient(
            config.embedding_url,
            model=config.embedding_model,
            api_key=config.embedding_api_key,
            timeout=config.embedding_timeout,
            batch_size=config.embedding_batch_size,
            expected_dim=config.embedding_dim,
            query_prefix=config.embedding_query_prefix,
            passage_prefix=config.embedding_passage_prefix,
        )

    # ------------------------------------------------------------------ ids
    def _new_kb_id(self) -> str:
        for _ in range(20):
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            candidate = f"{stamp}_{secrets.token_hex(4)}"
            if not self.db.kb_id_exists(candidate):
                return candidate
        raise RuntimeError("failed to generate a unique kb_id")

    def _library_dir(self, kb_id: str) -> Path:
        return self.config.data_dir / kb_id

    def _index_dir(self, kb_id: str) -> Path:
        return self._library_dir(kb_id) / "index.lance"

    # -------------------------------------------------------------- cleaning
    def _cleanup_managed_path(self, path: Path) -> None:
        """Remove a staging temp file/dir if the path lives under .staging."""
        try:
            path = Path(path)
            if not is_under(path, self.config.staging_dir):
                return
            parent = path.parent
            if parent != self.config.staging_dir:
                shutil.rmtree(parent, ignore_errors=True)
        except Exception:
            pass

    def _cleanup_staging_for_row(self, row: dict) -> None:
        kb_id = row["kb_id"]
        if row.get("source_type") == "url":
            remove_tree(self.config.staging_dir / kb_id)
        elif row.get("source_ref") and is_under(Path(row["source_ref"]), self.config.staging_dir):
            self._cleanup_managed_path(Path(row["source_ref"]))

    # ---------------------------------------------------------------- import
    def import_kb(
        self,
        source_type: str,
        source: str,
        name: str,
        summary: str,
        *,
        keep_source: bool = False,
        original_name: str | None = None,
        doc_version: str | None = None,
    ) -> dict:
        if source_type not in ("path", "url"):
            raise KBValidationError("source_type 必须是 path 或 url")
        if not isinstance(name, str) or not name.strip():
            raise KBValidationError("name 必填且不能为空")
        if summary is None:
            raise KBValidationError("summary 字段必填（可为空字符串）")
        if not isinstance(summary, str):
            raise KBValidationError("summary 必须是字符串")
        name = name.strip()
        summary = summary.strip()
        doc_version = _normalize_doc_version(doc_version)

        temp_dir: Path | None = None
        staged_dir: Path | None = None
        managed_path: Path | None = None
        try:
            if source_type == "path":
                if not isinstance(source, str) or not source:
                    raise KBValidationError("source 必须是本地文件的绝对路径")
                local_path = Path(source)
                if not local_path.is_absolute():
                    raise KBValidationError("本地路径必须是绝对路径")
                if not local_path.exists() or not local_path.is_file():
                    raise KBValidationError(f"文件不存在或不是普通文件: {source}")
                source_name = original_name or local_path.name
                file_type = detect_file_type(local_path, name_hint=source_name)
                source_ref = str(local_path)
                if is_under(local_path, self.config.staging_dir):
                    managed_path = local_path
            else:
                if not isinstance(source, str) or not source.strip():
                    raise KBValidationError("source 必须是 http/https URL")
                temp_root = self.config.staging_dir / f"tmp-{secrets.token_hex(6)}"
                temp_root.mkdir(parents=True, exist_ok=True)
                temp_dir = temp_root
                local_path, content_type, url_name = download_url(
                    source.strip(),
                    temp_root,
                    timeout=self.config.embedding_timeout,
                    max_bytes=self.config.max_download_bytes,
                )
                source_name = original_name or url_name
                file_type = detect_file_type(
                    local_path, name_hint=source_name, content_type=content_type
                )
                source_ref = source.strip()

            file_md5 = hash_file(local_path)
            file_size = local_path.stat().st_size

            kb_id = self._new_kb_id()

            if source_type == "url":
                staged_dir = self.config.staging_dir / kb_id
                staged_dir.mkdir(parents=True, exist_ok=True)
                staged_file = staged_dir / safe_filename(source_name)
                shutil.move(str(local_path), str(staged_file))
                remove_tree(temp_dir)
                temp_dir = None
                # after moving, the downloaded file is tracked by staging/<kb_id>

            row, created = self.db.insert_import(
                kb_id=kb_id,
                name=name,
                summary=summary,
                source_type=source_type,
                source_ref=source_ref,
                source_name=source_name,
                file_type=file_type,
                file_md5=file_md5,
                file_size=file_size,
                keep_source=keep_source,
                doc_version=doc_version,
                chunk_strategy="two-step-overlap-v2",
            )

            if not created:
                # duplicate: clean any file we staged for this attempt
                if staged_dir is not None:
                    remove_tree(staged_dir)
                elif managed_path is not None:
                    self._cleanup_managed_path(managed_path)
                if temp_dir is not None:
                    remove_tree(temp_dir)
                return {
                    "kb_id": row["kb_id"],
                    "status": row["status"],
                    "duplicate": True,
                }

            return {
                "kb_id": row["kb_id"],
                "status": row["status"],
                "duplicate": False,
            }
        except Exception:
            if staged_dir is not None:
                remove_tree(staged_dir)
            if temp_dir is not None:
                remove_tree(temp_dir)
            if managed_path is not None:
                self._cleanup_managed_path(managed_path)
            raise

    # ----------------------------------------------------------- reads/queries
    def _public_info(self, row: dict) -> dict:
        return {
            "kb_id": row["kb_id"],
            "name": row["name"],
            "summary": row["summary"],
            "status": row["status"],
            "source_type": row["source_type"],
            "source_ref": row["source_ref"],
            "source_name": row["source_name"],
            "doc_version": row.get("doc_version"),
            "source_doc": row["source_name"],
            "imported_at": row["created_at"],
            "kb_updated_at": row["updated_at"],
            "file_type": row["file_type"],
            "file_size": row["file_size"],
            "chunk_count": row["chunk_count"],
            "keep_source": bool(row["keep_source"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "completed_at": row["completed_at"],
            "error": row["error"],
        }

    def get_kb(self, kb_id: str) -> dict:
        row = self.db.get_kb(kb_id)
        if row is None:
            raise NotFoundError(f"知识库不存在: {kb_id}")
        return self._public_info(row)

    def status(self, kb_id: str) -> dict:
        row = self.db.get_kb(kb_id)
        if row is None:
            raise NotFoundError(f"知识库不存在: {kb_id}")
        return {
            "kb_id": row["kb_id"],
            "status": row["status"],
            "error": row["error"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "completed_at": row["completed_at"],
        }

    def list_kbs(self) -> list[dict]:
        return [
            {
                "kb_id": r["kb_id"],
                "name": r["name"],
                "summary": r["summary"],
                "status": r["status"],
                "chunk_count": r["chunk_count"],
                "source_doc": r["source_name"],
                "doc_version": r.get("doc_version"),
                "updated_at": r["updated_at"],
            }
            for r in self.db.list_kbs()
        ]

    def list_trash(self) -> list[dict]:
        return [
            {
                "kb_id": r["kb_id"],
                "name": r["name"],
                "summary": r["summary"],
                "status": r["status"],
                "trashed_at": r["trashed_at"],
            }
            for r in self.db.list_trash()
        ]

    def find(self, query: str) -> dict:
        if not isinstance(query, str) or not query.strip():
            raise KBValidationError("query 必填")
        results = vectorstore.search_catalog(self.config.data_dir, query.strip())
        if not results:
            confidence = "none"
            reason = "no matching libraries"
        else:
            top_score = results[0]["score"]
            thresholds = self.config.confidence.find
            if top_score >= thresholds.high_threshold:
                confidence = "high"
            elif top_score >= thresholds.low_threshold:
                confidence = "low"
            else:
                confidence = "none"
            reason = (
                "top1 score below confidence low_threshold"
                if confidence == "none"
                else None
            )
        return {"results": results, "confidence": confidence, "reason": reason}

    def query(
        self, kb_id: str, query: str, topk: int = 5, context: int = 0
    ) -> dict:
        if not isinstance(kb_id, str) or not kb_id:
            raise KBValidationError("kb_id 必填")
        if not isinstance(query, str) or not query.strip():
            raise KBValidationError("query 必填")
        if isinstance(topk, bool) or not isinstance(topk, int) or topk < 1:
            raise KBValidationError("topk 必须是正整数")
        if isinstance(context, bool) or not isinstance(context, int) or not 0 <= context <= 50:
            raise KBValidationError("context 必须是 0-50 的整数")

        row = self.db.get_kb(kb_id)
        if row is None:
            raise NotFoundError(f"知识库不存在: {kb_id}")
        if row["status"] != STATUS_READY:
            raise StateError(f"知识库尚未就绪（当前状态: {row['status']}）")

        index_dir = self._index_dir(kb_id)
        if not index_dir.exists():
            raise StateError("知识库索引不存在")

        try:
            vectors = self.embedding.embed([query.strip()], kind="query")
        except EmbeddingError:
            raise
        qvec = vectors[0]
        if len(qvec) != self.config.embedding_dim:
            raise EmbeddingError(
                f"查询向量维度不匹配: 期望 {self.config.embedding_dim}, 实际 {len(qvec)}"
            )

        hits = vectorstore.query_chunks(
            index_dir,
            query_text=query.strip(),
            query_vector=qvec,
            topk=topk,
        )
        results = []
        for hit in hits:
            results.append(
                {
                    "text": hit["text"],
                    "chunk_index": hit["chunk_index"],
                    "score": hit["score"],
                    "kb_id": row["kb_id"],
                    "name": row["name"],
                    "vector_similarity": hit["vector_similarity"],
                }
            )

        if context > 0 and results:
            hit_indexes = {r["chunk_index"] for r in results}
            wanted: set[int] = set()
            for r in results:
                ci = r["chunk_index"]
                wanted.update(range(ci - context, ci))
                wanted.update(range(ci + 1, ci + context + 1))
            texts = vectorstore.fetch_chunk_texts(
                index_dir, sorted(i for i in wanted if i >= 0)
            )
            seen_context: set[int] = set()
            for r in results:
                ci = r["chunk_index"]
                before = []
                for idx in range(ci - context, ci):
                    if idx not in texts:
                        continue
                    if idx not in hit_indexes:
                        if idx in seen_context:
                            continue
                        seen_context.add(idx)
                    before.append({"chunk_index": idx, "text": texts[idx]})
                after = []
                for idx in range(ci + 1, ci + context + 1):
                    if idx not in texts:
                        continue
                    if idx not in hit_indexes:
                        if idx in seen_context:
                            continue
                        seen_context.add(idx)
                    after.append({"chunk_index": idx, "text": texts[idx]})
                r["context_before"] = before
                r["context_after"] = after

        if not results:
            confidence = "none"
            reason = "no results"
        else:
            top_similarity = results[0]["vector_similarity"]
            thresholds = self.config.confidence.query
            if top_similarity >= thresholds.vector_high_threshold:
                confidence = "high"
            elif top_similarity >= thresholds.vector_low_threshold:
                confidence = "low"
            else:
                confidence = "none"
            reason = (
                "top1 vector_similarity below confidence low_threshold"
                if confidence == "none"
                else None
            )

        kb_meta = {
            "kb_id": row["kb_id"],
            "name": row["name"],
            "source_doc": row["source_name"],
            "doc_version": row.get("doc_version"),
            "imported_at": row["created_at"],
            "kb_updated_at": row["updated_at"],
        }
        return {
            "results": results,
            "confidence": confidence,
            "reason": reason,
            "kb_meta": kb_meta,
        }

    # ------------------------------------------------------- webui mutations
    def update_kb(
        self,
        kb_id: str,
        *,
        name: str | None = None,
        summary: str | None = None,
        doc_version: str | None | object = _UNSET,
    ) -> dict:
        if name is None and summary is None and doc_version is _UNSET:
            raise KBValidationError("至少提供 name、summary 或 doc_version")
        if name is not None:
            if not isinstance(name, str) or not name.strip():
                raise KBValidationError("name 不能为空")
            name = name.strip()
        if summary is not None:
            if not isinstance(summary, str):
                raise KBValidationError("summary 必须是字符串")
            summary = summary.strip()
        if doc_version is not _UNSET:
            doc_version = _normalize_doc_version(doc_version)

        with write_lock(self.config.data_dir):
            row = self.db.get_kb(kb_id)
            if row is None:
                raise NotFoundError(f"知识库不存在: {kb_id}")

            new_name = row["name"] if name is None else name
            new_summary = row["summary"] if summary is None else summary
            new_doc_version = (
                row.get("doc_version") if doc_version is _UNSET else doc_version
            )
            status = row["status"]
            error = row["error"]
            completed_at = row["completed_at"]

            if status == STATUS_READY and not new_summary:
                status = STATUS_PENDING_SUMMARY
                completed_at = None
            elif status == STATUS_PENDING_SUMMARY and new_summary:
                status = STATUS_READY
                completed_at = now_iso()
                error = None

            updated = self.db.update_metadata(
                kb_id,
                name=new_name,
                summary=new_summary,
                status=status,
                error=error,
                updated_at=now_iso(),
                completed_at=completed_at,
                doc_version=new_doc_version,
            )
            if not updated:
                raise NotFoundError(f"知识库不存在: {kb_id}")
            self._rebuild_catalog_locked()

        return self.get_kb(kb_id)

    def delete_to_trash(self, kb_id: str) -> dict:
        with write_lock(self.config.data_dir):
            row = self.db.get_kb(kb_id)
            if row is None:
                raise NotFoundError(f"知识库不存在: {kb_id}")

            now = now_iso()
            new_status = None
            error = None
            if row["status"] == STATUS_BUILDING:
                new_status = STATUS_FAILED
                error = "aborted: KB was moved to trash during build"

            src = self._library_dir(kb_id)
            dst = self.config.trash_dir / kb_id
            if src.exists():
                self.config.trash_dir.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    shutil.rmtree(dst, ignore_errors=True)
                shutil.move(str(src), str(dst))

            ok = self.db.mark_trashed(
                kb_id,
                trashed_at=now,
                new_status=new_status,
                error=error,
            )
            if not ok:
                raise NotFoundError(f"知识库不存在: {kb_id}")
            self._rebuild_catalog_locked()
        return {"kb_id": kb_id, "trashed": True}

    def restore_trash(self, kb_id: str) -> dict:
        with write_lock(self.config.data_dir):
            row = self.db.get_kb(kb_id, include_trashed=True)
            if row is None or row["trashed_at"] is None:
                raise NotFoundError(f"回收站中不存在: {kb_id}")

            src = self.config.trash_dir / kb_id
            dst = self._library_dir(kb_id)
            if src.exists():
                if dst.exists():
                    raise StateError(f"目标目录已存在: {kb_id}")
                shutil.move(str(src), str(dst))
            if not self.db.restore_trashed(kb_id):
                raise NotFoundError(f"回收站中不存在: {kb_id}")
            self._rebuild_catalog_locked()
        return self.get_kb(kb_id)

    def purge_trash(self, kb_id: str) -> dict:
        with write_lock(self.config.data_dir):
            row = self.db.get_kb(kb_id, include_trashed=True)
            if row is None or row["trashed_at"] is None:
                raise NotFoundError(f"回收站中不存在: {kb_id}")
            remove_tree(self.config.trash_dir / kb_id)
            remove_tree(self.config.tmp_dir / kb_id)
            remove_tree(self.config.staging_dir / kb_id)
            # stale active dir should not exist for a trashed KB
            remove_tree(self._library_dir(kb_id))
            if not self.db.delete_row(kb_id):
                raise NotFoundError(f"回收站中不存在: {kb_id}")
            self._rebuild_catalog_locked()
        return {"kb_id": kb_id, "purged": True}

    # --------------------------------------------------------------- catalog
    def _rebuild_catalog_locked(self) -> None:
        rows = self.db.list_ready()
        vectorstore.rebuild_catalog(self.config.data_dir, rows)

    def rebuild_catalog(self) -> None:
        with write_lock(self.config.data_dir):
            self._rebuild_catalog_locked()

    # ------------------------------------------------------------ recovery
    def recover_interrupted_builds(self) -> list[str]:
        """Called at service/worker startup: fail leftovers and clean temps."""
        with write_lock(self.config.data_dir):
            rows = self.db.fail_interrupted_builds(
                "interrupted by restart; re-import to rebuild"
            )
            for row in rows:
                kb_id = row["kb_id"]
                remove_tree(self.config.tmp_dir / kb_id)
                self._cleanup_staging_for_row(row)
            if rows:
                self._rebuild_catalog_locked()
        return [r["kb_id"] for r in rows]

    def cleanup_after_build(self, row: dict) -> None:
        """Remove staging artifacts for a finished/failed build."""
        kb_id = row["kb_id"]
        remove_tree(self.config.tmp_dir / kb_id)
        if row.get("source_type") == "url":
            remove_tree(self.config.staging_dir / kb_id)
        elif row.get("source_ref"):
            source_path = Path(row["source_ref"])
            if is_under(source_path, self.config.staging_dir):
                self._cleanup_managed_path(source_path)

    def close(self) -> None:
        try:
            self.embedding.close()
        except Exception:
            pass

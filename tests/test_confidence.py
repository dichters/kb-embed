from __future__ import annotations

import math

import pytest

from kb.config import (
    ConfidenceConfig,
    ConfidenceFindConfig,
    Config,
    load_config,
)
from kb.errors import KBValidationError
from kb.service import KnowledgeBaseService
from kb.worker import Worker


class ControlledEmbedding:
    """Passage vectors have a fixed cosine similarity with the query vector."""

    def __init__(self, cosine: float, dim: int = 512):
        self.cosine = cosine
        self.dim = dim

    def health(self):
        return {"status": "ok", "model": "controlled-bge", "dim": self.dim}

    def embed(self, texts, *, kind="passage"):
        if kind == "query":
            vec = [0.0] * self.dim
            vec[0] = 1.0
        else:
            vec = [0.0] * self.dim
            vec[0] = self.cosine
            vec[1] = math.sqrt(max(0.0, 1.0 - self.cosine * self.cosine))
        return [list(vec) for _ in texts]

    def close(self):
        pass


def _build_library(tmp_path, *, cosine=0.6, text=None, doc_version=None, summary="测试摘要"):
    cfg = Config(
        data_dir=tmp_path / "data",
        embedding_dim=512,
        worker_poll_interval=0.05,
    )
    svc = KnowledgeBaseService(cfg, embedding_client=ControlledEmbedding(cosine))
    worker = Worker(svc)
    doc = tmp_path / "manual.txt"
    doc.write_text(
        text
        or (
            "滚筒洗衣机故障代码E1表示进水超时。请检查进水阀和进水管。\n\n"
            "清洁保养：每月清理滤网。"
        ),
        encoding="utf-8",
    )
    result = svc.import_kb(
        "path", str(doc), "测试说明书", summary, doc_version=doc_version
    )
    assert worker.process_next_job() is True
    assert svc.status(result["kb_id"])["status"] == "ready"
    return svc, result["kb_id"]


@pytest.mark.parametrize(
    ("cosine", "expected"),
    [(0.60, "high"), (0.35, "low"), (0.10, "none")],
)
def test_query_confidence_gate(tmp_path, cosine, expected):
    svc, kb_id = _build_library(tmp_path, cosine=cosine)
    try:
        env = svc.query(kb_id, "故障代码E1", topk=3)
        assert env["confidence"] == expected
        assert env["results"], "results 永远返回原始命中，即使 confidence=none"
        hit = env["results"][0]
        assert math.isclose(hit["vector_similarity"], cosine, abs_tol=1e-6)
        assert env["kb_meta"]["kb_id"] == kb_id
        if expected == "none":
            assert env["reason"]
        else:
            assert env["reason"] is None
    finally:
        svc.close()


def test_query_results_are_not_filtered_when_none(tmp_path):
    svc, kb_id = _build_library(tmp_path, cosine=0.05)
    try:
        env = svc.query(kb_id, "完全无关的查询词语", topk=3)
        assert env["confidence"] == "none"
        assert len(env["results"]) >= 1
    finally:
        svc.close()


def test_find_confidence_thresholds(tmp_path, monkeypatch):
    cfg = Config(
        data_dir=tmp_path / "data",
        confidence=ConfidenceConfig(
            find=ConfidenceFindConfig(high_threshold=8.0, low_threshold=3.0)
        ),
    )
    svc = KnowledgeBaseService(cfg, embedding_client=ControlledEmbedding(0.6))
    try:
        for score, expected in ((9.0, "high"), (4.0, "low"), (1.0, "none")):
            monkeypatch.setattr(
                "kb.vectorstore.search_catalog",
                lambda data_dir, query, score=score: [
                    {"kb_id": "kb1", "name": "n", "summary": "s", "score": score}
                ],
            )
            env = svc.find("q")
            assert env["confidence"] == expected
            assert env["results"][0]["score"] == score
        monkeypatch.setattr("kb.vectorstore.search_catalog", lambda data_dir, query: [])
        env = svc.find("q")
        assert env["confidence"] == "none"
        assert env["results"] == []
        assert env["reason"] == "no matching libraries"
    finally:
        svc.close()


def test_doc_version_and_metadata_aliases(tmp_path):
    svc, kb_id = _build_library(tmp_path, doc_version="  v1.2  ")
    try:
        info = svc.get_kb(kb_id)
        assert info["doc_version"] == "v1.2"
        assert info["source_doc"] == info["source_name"]
        assert info["imported_at"] == info["created_at"]
        assert info["kb_updated_at"] == info["updated_at"]

        listed = svc.list_kbs()
        item = next(x for x in listed if x["kb_id"] == kb_id)
        for field in (
            "kb_id", "name", "summary", "status", "chunk_count",
            "source_doc", "doc_version", "updated_at",
        ):
            assert field in item
        assert item["doc_version"] == "v1.2"

        dup = svc.import_kb(
            "path", str(tmp_path / "manual.txt"), "重复", "重复", doc_version="v2"
        )
        assert dup["duplicate"] is True
        assert svc.get_kb(kb_id)["doc_version"] == "v1.2"

        updated = svc.update_kb(kb_id, doc_version="v2")
        assert updated["doc_version"] == "v2"
        updated = svc.update_kb(kb_id, name="改名后")
        assert updated["doc_version"] == "v2"
        updated = svc.update_kb(kb_id, doc_version="")
        assert updated["doc_version"] is None
        updated = svc.update_kb(kb_id, doc_version="x" * 300)
        assert len(updated["doc_version"]) == 200
    finally:
        svc.close()


def test_query_context_and_validation(tmp_path):
    text = "。".join(
        f"第{i}条说明文字用于测试上下文扩展功能" for i in range(1, 31)
    ) + "。"
    svc, kb_id = _build_library(tmp_path, cosine=0.6, text=text)
    try:
        info = svc.get_kb(kb_id)
        assert info["chunk_count"] >= 5

        env = svc.query(kb_id, "上下文扩展", topk=3, context=0)
        assert all("context_before" not in r and "context_after" not in r
                   for r in env["results"])

        env = svc.query(kb_id, "上下文扩展", topk=3, context=2)
        results = env["results"]
        assert results
        main_indexes = {r["chunk_index"] for r in results}
        seen_context: set[int] = set()
        for result in results:
            before = result["context_before"]
            after = result["context_after"]
            assert [c["chunk_index"] for c in before] == sorted(
                c["chunk_index"] for c in before
            )
            assert [c["chunk_index"] for c in after] == sorted(
                c["chunk_index"] for c in after
            )
            assert len(before) <= 2 and len(after) <= 2
            assert all(c["chunk_index"] < result["chunk_index"] for c in before)
            assert all(c["chunk_index"] > result["chunk_index"] for c in after)
            for context in before + after:
                idx = context["chunk_index"]
                if idx in main_indexes:
                    continue
                assert idx not in seen_context, "非主命中的 context 必须全局去重"
                seen_context.add(idx)

        for bad in (-1, 51, True):
            with pytest.raises(KBValidationError):
                svc.query(kb_id, "上下文", context=bad)
    finally:
        svc.close()


def test_load_confidence_config(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "data_dir: ~/tmp-kb\n"
        "confidence:\n"
        "  query:\n"
        "    vector_high_threshold: 0.5\n"
        "    vector_low_threshold: 0.2\n"
        "    fts_enabled: true\n"
        "  find:\n"
        "    high_threshold: 9\n"
        "    low_threshold: 4\n",
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.confidence.query.vector_high_threshold == 0.5
    assert cfg.confidence.query.vector_low_threshold == 0.2
    assert cfg.confidence.query.fts_enabled is True
    assert cfg.confidence.find.high_threshold == 9.0
    assert cfg.confidence.find.low_threshold == 4.0

    path.write_text(
        "confidence:\n"
        "  query:\n"
        "    vector_high_threshold: 0.2\n"
        "    vector_low_threshold: 0.5\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        load_config(path)

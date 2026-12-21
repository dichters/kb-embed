from __future__ import annotations

import hashlib
import random
from types import SimpleNamespace

import pytest

from kb.config import Config
from kb.errors import EmbeddingError, NotFoundError, StateError
from kb.service import KnowledgeBaseService
from kb.worker import Worker


class FakeEmbedding:
    def __init__(self, dim: int = 512, fail_health: bool = False):
        self.dim = dim
        self.fail_health = fail_health
        self.calls = []

    def health(self):
        if self.fail_health:
            raise EmbeddingError("fake embedding service down")
        return {"status": "ok", "model": "fake-bge", "dim": self.dim}

    def embed(self, texts, *, kind="passage"):
        out = []
        for text in texts:
            seed = int.from_bytes(
                hashlib.sha256((kind + "\0" + text).encode("utf-8")).digest()[:8],
                "big",
            )
            rng = random.Random(seed)
            vec = [rng.uniform(-1.0, 1.0) for _ in range(self.dim)]
            norm = sum(v * v for v in vec) ** 0.5 or 1.0
            out.append([v / norm for v in vec])
        self.calls.append((kind, list(texts)))
        return out

    def close(self):
        pass


@pytest.fixture
def env(tmp_path):
    cfg = Config(
        data_dir=tmp_path / "kb_data",
        embedding_dim=512,
        worker_poll_interval=0.05,
    )
    fake = FakeEmbedding()
    svc = KnowledgeBaseService(cfg, embedding_client=fake)
    worker = Worker(svc)
    doc = tmp_path / "manual.txt"
    doc.write_text(
        "滚筒洗衣机故障代码E1表示进水超时。请检查进水阀和进水管。\n\n"
        "清洁保养：每月清理滤网。\n\n"
        "电视遥控器配对步骤：同时按住两个按键。",
        encoding="utf-8",
    )
    return SimpleNamespace(cfg=cfg, svc=svc, fake=fake, worker=worker, tmp_path=tmp_path, doc=doc)


def _build(svc, worker, doc, *, name="测试说明书", summary="涵盖故障代码E1和清洁保养"):
    result = svc.import_kb("path", str(doc), name, summary)
    assert result["duplicate"] is False
    assert result["status"] == "building"
    assert worker.process_next_job() is True
    return result["kb_id"]


def test_import_build_ready_and_query(env):
    kb_id = _build(env.svc, env.worker, env.doc)

    status = env.svc.status(kb_id)
    assert status["status"] == "ready"
    assert status["error"] is None
    assert status["completed_at"]

    info = env.svc.get_kb(kb_id)
    assert info["kb_id"] == kb_id
    assert info["name"] == "测试说明书"
    assert info["summary"] == "涵盖故障代码E1和清洁保养"
    assert info["chunk_count"] >= 1
    assert info["keep_source"] is False
    assert info["source_type"] == "path"

    listed = env.svc.list_kbs()
    assert any(x["kb_id"] == kb_id and x["status"] == "ready" for x in listed)

    found_env = env.svc.find("故障代码")
    assert found_env["confidence"] in ("high", "low", "none")
    found = found_env["results"]
    assert any(x["kb_id"] == kb_id for x in found)
    hit = next(x for x in found if x["kb_id"] == kb_id)
    assert hit["name"] == "测试说明书"
    assert hit["summary"] == "涵盖故障代码E1和清洁保养"
    assert isinstance(hit["score"], float)

    query_env = env.svc.query(kb_id, "故障代码 E1", topk=3)
    assert query_env["confidence"] in ("high", "low", "none")
    assert query_env["kb_meta"]["kb_id"] == kb_id
    results = query_env["results"]
    assert results
    for item in results:
        assert set(item) == {
            "text", "chunk_index", "score", "kb_id", "name", "vector_similarity"
        }
        assert item["kb_id"] == kb_id
        assert item["name"] == "测试说明书"
        assert isinstance(item["chunk_index"], int)
        assert isinstance(item["score"], float)
        assert 0.0 <= item["vector_similarity"] <= 1.0
    assert any("E1" in item["text"] for item in results)

    fake_kinds = [c[0] for c in env.fake.calls]
    assert "passage" in fake_kinds and "query" in fake_kinds


def test_dedupe_by_type_and_md5(env):
    kb_id = _build(env.svc, env.worker, env.doc)

    duplicate = env.svc.import_kb("path", str(env.doc), "另一个名称", "另一个摘要")
    assert duplicate["duplicate"] is True
    assert duplicate["kb_id"] == kb_id
    assert len(env.svc.list_kbs()) == 1


def test_empty_summary_pending_then_ready(env):
    kb_id = _build(env.svc, env.worker, env.doc, summary="")

    assert env.svc.status(kb_id)["status"] == "pending_summary"
    assert env.svc.status(kb_id)["completed_at"] is None
    assert env.svc.find("故障代码")["results"] == []
    with pytest.raises(StateError):
        env.svc.query(kb_id, "故障代码")

    updated = env.svc.update_kb(kb_id, summary="补充摘要：故障代码与保养")
    assert updated["status"] == "ready"
    assert updated["completed_at"]
    assert any(x["kb_id"] == kb_id for x in env.svc.find("故障代码")["results"])

    # clearing summary makes it incomplete again and removes it from find
    updated = env.svc.update_kb(kb_id, summary="")
    assert updated["status"] == "pending_summary"
    assert env.svc.find("故障代码")["results"] == []
    with pytest.raises(StateError):
        env.svc.query(kb_id, "故障代码")


def test_failed_build_and_retry_via_new_import(env):
    empty = env.tmp_path / "empty.txt"
    empty.write_text("   \n", encoding="utf-8")

    first = env.svc.import_kb("path", str(empty), "空文档", "摘要")
    assert env.worker.process_next_job() is True
    st = env.svc.status(first["kb_id"])
    assert st["status"] == "failed"
    assert st["error"]
    assert env.svc.list_kbs()[0]["status"] == "failed"

    # failed record does not participate in dedupe -> new kb_id
    second = env.svc.import_kb("path", str(empty), "空文档2", "摘要")
    assert second["duplicate"] is False
    assert second["kb_id"] != first["kb_id"]


def test_embedding_failure_marks_failed(env):
    env.fake.fail_health = True
    res = env.svc.import_kb("path", str(env.doc), "测试", "摘要")
    assert env.worker.process_next_job() is True
    st = env.svc.status(res["kb_id"])
    assert st["status"] == "failed"
    assert "embedding" in (st["error"] or "").lower() or "fake embedding" in (st["error"] or "").lower()


def test_delete_restore_purge(env):
    kb_id = _build(env.svc, env.worker, env.doc)

    out = env.svc.delete_to_trash(kb_id)
    assert out["trashed"] is True
    assert env.svc.list_kbs() == []
    assert env.svc.list_trash()[0]["kb_id"] == kb_id
    with pytest.raises(NotFoundError):
        env.svc.get_kb(kb_id)
    with pytest.raises(NotFoundError):
        env.svc.query(kb_id, "故障")
    assert env.svc.find("故障代码")["results"] == []

    restored = env.svc.restore_trash(kb_id)
    assert restored["kb_id"] == kb_id
    assert restored["status"] == "ready"
    assert any(x["kb_id"] == kb_id for x in env.svc.find("故障代码")["results"])

    env.svc.delete_to_trash(kb_id)
    env.svc.purge_trash(kb_id)
    assert env.svc.list_trash() == []
    with pytest.raises(NotFoundError):
        env.svc.get_kb(kb_id)


def test_interrupted_build_recovery(env):
    res = env.svc.import_kb("path", str(env.doc), "中断测试", "摘要")
    ids = env.svc.recover_interrupted_builds()
    assert res["kb_id"] in ids
    st = env.svc.status(res["kb_id"])
    assert st["status"] == "failed"
    assert "interrupted" in (st["error"] or "")


def test_keep_source_stores_original(env):
    kb_id = _build(env.svc, env.worker, env.doc)
    # build again with keep_source=True on a copy (new md5 content)
    copy = env.tmp_path / "manual2.txt"
    copy.write_text(env.doc.read_text(encoding="utf-8") + "\n\n额外内容：脱水转速设置。", encoding="utf-8")
    res = env.svc.import_kb("path", str(copy), "带原文", "摘要", keep_source=True)
    env.worker.process_next_job()
    lib = env.cfg.data_dir / res["kb_id"]
    assert (lib / "index.lance").exists()
    assert (lib / "source.txt").exists()
    assert (lib / "source.txt").read_text(encoding="utf-8") == copy.read_text(encoding="utf-8")

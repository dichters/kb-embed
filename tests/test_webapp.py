from __future__ import annotations

import hashlib
import random
import time

from fastapi.testclient import TestClient

from kb.config import Config
from kb.errors import EmbeddingError
from kb.webapp import create_app


class FakeEmbedding:
    def __init__(self, dim: int = 512):
        self.dim = dim

    def health(self):
        return {"status": "ok", "model": "fake-bge", "dim": self.dim}

    def embed(self, texts, *, kind="passage"):
        out = []
        for text in texts:
            seed = int.from_bytes(
                hashlib.sha256((kind + "\0" + text).encode("utf-8")).digest()[:8], "big"
            )
            rng = random.Random(seed)
            vec = [rng.uniform(-1, 1) for _ in range(self.dim)]
            norm = sum(v * v for v in vec) ** 0.5 or 1.0
            out.append([v / norm for v in vec])
        return out

    def close(self):
        pass


def _wait_ready(client, kb_id, timeout=10.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        r = client.get(f"/api/kbs/{kb_id}")
        assert r.status_code == 200, r.text
        last = r.json()
        if last["status"] in ("ready", "failed"):
            return last
        time.sleep(0.05)
    raise AssertionError(f"timeout waiting build: {last}")


def test_web_flow(tmp_path):
    cfg = Config(data_dir=tmp_path / "data", worker_poll_interval=0.05, embedding_dim=512)
    app = create_app(cfg, embedding_client=FakeEmbedding())
    sample = ("滚筒洗衣机故障代码E1表示进水超时。请检查进水阀。\n\n"
              "清洁保养：每月清理滤网。").encode("utf-8")

    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert client.get("/api/health").json()["status"] == "ok"

        r = client.post(
            "/api/kbs/import",
            data={
                "name": "WebUI说明书",
                "summary": "故障代码E1和清洁保养",
                "keep_source": "false",
                "doc_version": "v1.2",
            },
            files={"file": ("manual.txt", sample, "text/plain")},
        )
        assert r.status_code == 200, r.text
        kb_id = r.json()["kb_id"]
        assert r.json()["status"] == "building"

        st = _wait_ready(client, kb_id)
        assert st["status"] == "ready", st
        assert st["chunk_count"] >= 1
        assert st["doc_version"] == "v1.2"

        r = client.get("/api/kbs")
        assert r.status_code == 200
        items = r.json()
        assert any(x["kb_id"] == kb_id and x["status"] == "ready" for x in items)
        item = next(x for x in items if x["kb_id"] == kb_id)
        assert item["doc_version"] == "v1.2"
        assert "source_doc" in item and "updated_at" in item

        r = client.post("/api/query", json={"kb_id": kb_id, "query": "故障代码E1", "topk": 3})
        assert r.status_code == 200, r.text
        envelope = r.json()
        assert envelope["confidence"] in ("high", "low", "none")
        assert envelope["kb_meta"]["kb_id"] == kb_id
        hits = envelope["results"]
        assert hits and hits[0]["kb_id"] == kb_id
        assert {"text", "chunk_index", "score", "kb_id", "name", "vector_similarity"} <= set(hits[0])

        # clearing summary -> pending_summary -> query blocked; restore summary -> ready
        r = client.patch(f"/api/kbs/{kb_id}", json={"doc_version": "v2"})
        assert r.status_code == 200
        assert r.json()["doc_version"] == "v2"
        r = client.patch(f"/api/kbs/{kb_id}", json={"summary": ""})
        assert r.status_code == 200
        assert r.json()["status"] == "pending_summary"
        assert r.json()["doc_version"] == "v2"
        r = client.post("/api/query", json={"kb_id": kb_id, "query": "故障"})
        assert r.status_code == 409
        r = client.patch(f"/api/kbs/{kb_id}", json={"summary": "补充摘要"})
        assert r.json()["status"] == "ready"

        # upload duplicate -> duplicate true, no new library
        r = client.post(
            "/api/kbs/import",
            data={"name": "重复", "summary": "重复", "keep_source": "false"},
            files={"file": ("manual2.txt", sample, "text/plain")},
        )
        assert r.status_code == 200
        assert r.json()["duplicate"] is True
        assert r.json()["kb_id"] == kb_id

        r = client.delete(f"/api/kbs/{kb_id}")
        assert r.status_code == 200
        assert client.get("/api/kbs").json() == []
        trash = client.get("/api/trash").json()
        assert len(trash) == 1 and trash[0]["kb_id"] == kb_id

        r = client.post(f"/api/trash/{kb_id}/restore")
        assert r.status_code == 200 and r.json()["status"] == "ready"
        r = client.post("/api/query", json={"kb_id": kb_id, "query": "故障"})
        assert r.status_code == 200

        client.delete(f"/api/kbs/{kb_id}")
        r = client.delete(f"/api/trash/{kb_id}")
        assert r.status_code == 200
        assert client.get("/api/trash").json() == []


def test_web_auth(tmp_path):
    cfg = Config(
        data_dir=tmp_path / "data",
        worker_poll_interval=0.05,
        web_auth_enabled=True,
        web_auth_token="secret-token",
    )
    app = create_app(cfg, embedding_client=FakeEmbedding())
    with TestClient(app) as client:
        assert client.get("/api/kbs").status_code == 401
        assert client.get("/api/kbs", headers={"X-KB-Token": "bad"}).status_code == 401
        r = client.get("/api/kbs", headers={"X-KB-Token": "secret-token"})
        assert r.status_code == 200
        r = client.get("/api/kbs", headers={"Authorization": "Bearer secret-token"})
        assert r.status_code == 200
        assert client.get("/").status_code == 200
        assert client.get("/healthz").status_code == 200

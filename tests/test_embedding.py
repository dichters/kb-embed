from __future__ import annotations

import json

import httpx
import pytest

from kb.config import load_config
from kb.embedding import EmbeddingClient
from kb.errors import EmbeddingError


def test_openai_client_batches_prefixes_and_sorts(tmp_path):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path == "/v1/embeddings"
        assert request.headers["authorization"] == "Bearer secret"
        body = json.loads(request.content)
        assert body["model"] == "bge-m3"
        items = body["input"]
        data = [
            {"index": i, "embedding": [float(i + 1), 0.0, 0.0]}
            for i in range(len(items))
        ]
        return httpx.Response(200, json={"data": list(reversed(data))})

    client = EmbeddingClient(
        "http://embedding.local/v1",
        model="bge-m3",
        api_key="secret",
        batch_size=2,
        expected_dim=3,
        query_prefix="query:",
        passage_prefix="passage:",
        transport=httpx.MockTransport(handler),
    )
    vectors = client.embed(["a", "b", "c"], kind="query")
    assert len(vectors) == 3
    # Each batch is sorted by index; values are per-batch index+1.
    assert [v[0] for v in vectors] == [1.0, 2.0, 1.0]
    bodies = [json.loads(req.content) for req in requests]
    assert [b["input"] for b in bodies] == [
        ["query:a", "query:b"],
        ["query:c"],
    ]
    assert [v for v in client.embed(["x", "y"], kind="passage")] == [
        [1.0, 0.0, 0.0],
        [2.0, 0.0, 0.0],
    ]
    client.close()


def test_openai_health_probe_and_full_endpoint():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = json.loads(request.content)
        if request.url.path != "/v1/embeddings":
            return httpx.Response(404)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 0, "embedding": [0.1, 0.2, 0.3]}
                ]
            },
        )

    client = EmbeddingClient(
        "http://embedding.local/v1/embeddings",
        model="bge-m3",
        expected_dim=3,
        transport=httpx.MockTransport(handler),
    )
    health = client.health()
    assert health == {"status": "ok", "model": "bge-m3", "dim": 3}
    assert json.loads(seen[0].content)["input"] == ["kb-embed health check"]
    client.close()


def test_openai_client_errors():
    def wrong_count(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = EmbeddingClient(
        "http://embedding.local/v1",
        model="bge-m3",
        transport=httpx.MockTransport(wrong_count),
    )
    with pytest.raises(EmbeddingError):
        client.embed(["a"])
    client.close()

    def wrong_dim(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"data": [{"index": 0, "embedding": [0.1, 0.2]}]},
        )

    client = EmbeddingClient(
        "http://embedding.local/v1",
        model="bge-m3",
        expected_dim=3,
        transport=httpx.MockTransport(wrong_dim),
    )
    with pytest.raises(EmbeddingError, match="维度"):
        client.embed(["a"])
    client.close()


def test_load_openai_embedding_config(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "data_dir: ~/tmp-kb\n"
        "embedding:\n"
        "  protocol: openai\n"
        "  url: http://127.0.0.1:11434/v1/\n"
        "  model: bge-m3\n"
        "  dim: 1024\n"
        "  api_key: secret\n"
        "  timeout: 30\n"
        "  batch_size: 8\n"
        "  query_prefix: 'Q: '\n"
        "  passage_prefix: 'P: '\n",
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.embedding_protocol == "openai"
    assert cfg.embedding_url == "http://127.0.0.1:11434/v1"
    assert cfg.embedding_model == "bge-m3"
    assert cfg.embedding_dim == 1024
    assert cfg.embedding_api_key == "secret"
    assert cfg.embedding_batch_size == 8
    assert cfg.embedding_query_prefix == "Q: "
    assert cfg.embedding_passage_prefix == "P: "

    path.write_text("embedding:\n  protocol: kb\n", encoding="utf-8")
    with pytest.raises(ValueError, match="openai"):
        load_config(path)


def test_worker_and_query_with_openai_compatible_client(tmp_path):
    from kb.config import Config
    from kb.service import KnowledgeBaseService
    from kb.worker import Worker

    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        body = json.loads(request.content)
        n = len(body["input"])
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": i, "embedding": [1.0, 0.0, 0.0, 0.0]}
                    for i in range(n)
                ]
            },
        )

    cfg = Config(
        data_dir=tmp_path / "data",
        embedding_url="http://mock-embedding/v1",
        embedding_model="test-model",
        embedding_dim=4,
        worker_poll_interval=0.05,
    )
    client = EmbeddingClient(
        cfg.embedding_url,
        model=cfg.embedding_model,
        expected_dim=4,
        transport=httpx.MockTransport(handler),
    )
    svc = KnowledgeBaseService(cfg, embedding_client=client)
    worker = Worker(svc)
    try:
        doc = tmp_path / "manual.txt"
        doc.write_text("滚筒洗衣机故障代码E1表示进水超时。请检查进水阀。", encoding="utf-8")
        res = svc.import_kb("path", str(doc), "测试说明书", "故障代码")
        assert worker.process_next_job() is True
        assert svc.status(res["kb_id"])["status"] == "ready"
        env = svc.query(res["kb_id"], "故障代码E1", topk=2)
        assert env["results"]
        assert env["confidence"] == "high"
        assert env["results"][0]["vector_similarity"] == 1.0
        assert any(req.url.path == "/v1/embeddings" for req in requests)
    finally:
        svc.close()

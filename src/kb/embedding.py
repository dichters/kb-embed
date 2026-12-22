"""OpenAI-compatible embeddings client."""

from __future__ import annotations

from typing import Iterable

import httpx

from .errors import EmbeddingError

_HEALTH_PROBE = "kb-embed health check"


class EmbeddingClient:
    """HTTP client for an OpenAI-compatible embeddings service.

    Contract:
      POST {base_url}/embeddings
        Authorization: Bearer <api_key>   (optional)
        {"model": "...", "input": ["text", ...]}
      -> {"data": [{"index": 0, "embedding": [...]}, ...]}

    ``base_url`` is the OpenAI-compatible base URL, usually ending in ``/v1``.
    Passing the full ``.../embeddings`` URL is also accepted.

    OpenAI's API has no standard health endpoint, so :meth:`health` performs a
    tiny embeddings probe.  ``query_prefix`` / ``passage_prefix`` are optional
    client-side prefixes for models (such as BGE) that require an instruction
    prefix for queries or passages.
    """

    def __init__(
        self,
        base_url: str,
        *,
        model: str,
        api_key: str = "",
        timeout: float = 60.0,
        batch_size: int = 64,
        expected_dim: int | None = None,
        query_prefix: str = "",
        passage_prefix: str = "",
        transport: httpx.BaseTransport | None = None,
    ):
        if not model:
            raise ValueError("embedding model 不能为空")
        if batch_size < 1 or batch_size > 2048:
            raise ValueError("batch_size must be 1..2048")
        self.base_url = base_url.rstrip("/")
        self.embeddings_url = (
            self.base_url
            if self.base_url.endswith("/embeddings")
            else f"{self.base_url}/embeddings"
        )
        self.model = model
        self.batch_size = batch_size
        self.expected_dim = expected_dim
        self.query_prefix = query_prefix or ""
        self.passage_prefix = passage_prefix or ""
        headers = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout),
            headers=headers,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        try:
            response = self._client.post(
                self.embeddings_url,
                json={"model": self.model, "input": texts},
            )
            response.raise_for_status()
            data = response.json()
        except Exception as exc:
            raise EmbeddingError(f"embedding 调用失败: {exc}") from exc
        items = data.get("data")
        if not isinstance(items, list) or len(items) != len(texts):
            raise EmbeddingError("embedding 返回数量与请求不一致")
        try:
            items = sorted(items, key=lambda item: int(item.get("index", 0)))
        except Exception as exc:
            raise EmbeddingError(f"embedding 返回格式异常: {exc}") from exc
        vectors: list[list[float]] = []
        for item in items:
            vec = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(vec, list) or not vec:
                raise EmbeddingError("embedding 返回空向量或格式异常")
            vector = [float(x) for x in vec]
            if self.expected_dim is not None and len(vector) != self.expected_dim:
                raise EmbeddingError(
                    f"embedding 维度不匹配: 期望 {self.expected_dim}, 实际 {len(vector)}"
                )
            vectors.append(vector)
        return vectors

    def health(self) -> dict:
        """Probe the embeddings endpoint; OpenAI-compatible APIs have no /health."""
        try:
            vectors = self._embed_batch([_HEALTH_PROBE])
        except EmbeddingError:
            raise
        if not vectors or not vectors[0]:
            raise EmbeddingError("embedding 服务返回空向量")
        return {
            "status": "ok",
            "model": self.model,
            "dim": len(vectors[0]),
        }

    def embed(self, texts: Iterable[str], *, kind: str = "passage") -> list[list[float]]:
        if kind not in ("passage", "query"):
            raise ValueError("kind must be 'passage' or 'query'")
        items = list(texts)
        if not items:
            return []
        prefix = self.query_prefix if kind == "query" else self.passage_prefix
        if prefix:
            items = [prefix + text for text in items]

        vectors: list[list[float]] = []
        for start in range(0, len(items), self.batch_size):
            batch = items[start : start + self.batch_size]
            vectors.extend(self._embed_batch(batch))
        return vectors

"""Client for the local bge embedding service."""

from __future__ import annotations

from typing import Iterable

import httpx

from .errors import EmbeddingError


class EmbeddingClient:
    """HTTP client for the existing bge-small-zh embedding service.

    Contract:
      GET  /health -> {"status": "ok", "model": "...", "dim": 512, ...}
      POST /embed  {"texts": [...], "type": "query"|"passage"}
                   -> {"embeddings": [[...]], "dim": 512, ...}
    """

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 60.0,
        batch_size: int = 64,
        expected_dim: int | None = None,
        transport: httpx.BaseTransport | None = None,
    ):
        if batch_size < 1 or batch_size > 64:
            raise ValueError("batch_size must be 1..64")
        self.base_url = base_url.rstrip("/")
        self.batch_size = batch_size
        self.expected_dim = expected_dim
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout),
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def health(self) -> dict:
        try:
            response = self._client.get(f"{self.base_url}/health")
            response.raise_for_status()
            data = response.json()
        except Exception as exc:
            raise EmbeddingError(f"embedding 服务不可用: {exc}") from exc
        if data.get("status") != "ok":
            raise EmbeddingError(f"embedding 服务状态异常: {data}")
        if self.expected_dim is not None and int(data.get("dim", 0)) != self.expected_dim:
            raise EmbeddingError(
                f"embedding 维度不匹配: 期望 {self.expected_dim}, 实际 {data.get('dim')}"
            )
        return data

    def embed(self, texts: Iterable[str], *, kind: str = "passage") -> list[list[float]]:
        items = list(texts)
        if kind not in ("passage", "query"):
            raise ValueError("kind must be 'passage' or 'query'")
        if not items:
            return []

        vectors: list[list[float]] = []
        for start in range(0, len(items), self.batch_size):
            batch = items[start : start + self.batch_size]
            try:
                response = self._client.post(
                    f"{self.base_url}/embed",
                    json={"texts": batch, "type": kind},
                )
                response.raise_for_status()
                data = response.json()
            except Exception as exc:
                raise EmbeddingError(f"embedding 调用失败: {exc}") from exc
            batch_vectors = data.get("embeddings")
            if not isinstance(batch_vectors, list) or len(batch_vectors) != len(batch):
                raise EmbeddingError("embedding 返回数量与请求不一致")
            dim = data.get("dim")
            if self.expected_dim is not None and dim is not None and int(dim) != self.expected_dim:
                raise EmbeddingError(
                    f"embedding 维度不匹配: 期望 {self.expected_dim}, 实际 {dim}"
                )
            for vec in batch_vectors:
                if not isinstance(vec, list) or not vec:
                    raise EmbeddingError("embedding 返回空向量")
                vectors.append([float(x) for x in vec])
        return vectors

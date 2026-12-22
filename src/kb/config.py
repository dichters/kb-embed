"""Configuration loading for the local KB."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG_PATH = Path("~/.config/kb/config.yaml")
DEFAULT_DATA_DIR = Path("~/kb_data")


@dataclass
class Config:
    """Runtime configuration. Defaults match config.example.yaml."""

    data_dir: Path = field(default_factory=lambda: DEFAULT_DATA_DIR.expanduser())
    embedding_protocol: str = "openai"
    embedding_url: str = "http://127.0.0.1:8000/v1"
    embedding_model: str = "bge-small-zh-v1.5"
    embedding_dim: int = 512
    embedding_timeout: float = 60.0
    embedding_api_key: str = ""
    embedding_batch_size: int = 64
    embedding_query_prefix: str = ""
    embedding_passage_prefix: str = ""
    web_host: str = "127.0.0.1"
    web_port: int = 8080
    web_auth_enabled: bool = False
    web_auth_token: str = ""
    worker_concurrency: int = 1
    worker_poll_interval: float = 1.0
    chunk_first_max: int = 20
    chunk_window: int = 120
    chunk_backoff: int = 2
    max_download_bytes: int = 100 * 1024 * 1024
    ocr: "OcrConfig" = field(default_factory=lambda: OcrConfig())
    confidence: "ConfidenceConfig" = field(default_factory=lambda: ConfidenceConfig())

    # ----- derived paths -----
    @property
    def meta_db(self) -> Path:
        return self.data_dir / "meta.db"

    @property
    def catalog_dir(self) -> Path:
        return self.data_dir / "catalog.lance"

    @property
    def trash_dir(self) -> Path:
        return self.data_dir / ".trash"

    @property
    def staging_dir(self) -> Path:
        return self.data_dir / ".staging"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / ".tmp"

    @property
    def write_lock_path(self) -> Path:
        return self.data_dir / ".write.lock"

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.trash_dir, self.staging_dir, self.tmp_dir):
            path.mkdir(parents=True, exist_ok=True)


@dataclass
class OcrConfig:
    """CPU OCR settings for PDFs without a usable text layer (Indra OCR)."""

    enabled: bool = True
    # fallback: 先用 PDF 文本层，文本为空/过短时走 OCR
    # always:   所有 PDF 交给 Indra（其 auto 模式：文本层可用则读文本层，否则 OCR）
    mode: str = "fallback"
    threads: int = 2
    dpi: float = 200.0
    math: bool = False
    model_dir: str = ""
    min_text_chars: int = 1


@dataclass
class ConfidenceQueryConfig:
    """Confidence gate for kb query (based on top1 vector cosine similarity)."""

    vector_high_threshold: float = 0.45
    vector_low_threshold: float = 0.30
    # Reserved for a future FTS gate; not used yet.
    fts_enabled: bool = False


@dataclass
class ConfidenceFindConfig:
    """Confidence gate for kb find (based on top1 FTS score)."""

    high_threshold: float = 8.0
    low_threshold: float = 3.0


@dataclass
class ConfidenceConfig:
    query: ConfidenceQueryConfig = field(default_factory=ConfidenceQueryConfig)
    find: ConfidenceFindConfig = field(default_factory=ConfidenceFindConfig)


def _as_str(value: Any, default: str) -> str:
    if value is None:
        return default
    return str(value)


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _as_int(value: Any, default: int) -> int:
    if value is None:
        return default
    return int(value)


def _as_float(value: Any, default: float) -> float:
    if value is None:
        return default
    return float(value)


def load_config(path: str | os.PathLike | None = None) -> Config:
    """Load config YAML.

    Priority: explicit ``path`` > ``$KB_CONFIG`` > ``~/.config/kb/config.yaml``.
    Missing file yields defaults. Unknown keys are ignored.
    """
    cfg_path = Path(path).expanduser() if path else None
    if cfg_path is None:
        env_path = os.environ.get("KB_CONFIG")
        cfg_path = Path(env_path).expanduser() if env_path else DEFAULT_CONFIG_PATH.expanduser()

    data: dict[str, Any] = {}
    if cfg_path.exists():
        loaded = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        if loaded is None:
            loaded = {}
        if not isinstance(loaded, dict):
            raise ValueError(f"配置文件必须是 YAML 对象: {cfg_path}")
        data = loaded

    embedding = data.get("embedding") or {}
    web = data.get("web") or {}
    auth = web.get("auth") or {}
    worker = data.get("worker") or {}
    chunking = data.get("chunking") or {}
    ocr = data.get("ocr") or {}
    confidence = data.get("confidence") or {}
    confidence_query = confidence.get("query") or {}
    confidence_find = confidence.get("find") or {}

    data_dir = data.get("data_dir", DEFAULT_DATA_DIR)
    if isinstance(data_dir, str):
        data_dir = Path(data_dir).expanduser()
    elif isinstance(data_dir, Path):
        data_dir = data_dir.expanduser()
    else:
        raise ValueError("data_dir 必须是路径字符串")

    cfg = Config(
        data_dir=data_dir,
        embedding_protocol=_as_str(embedding.get("protocol"), "openai"),
        embedding_url=_as_str(
            embedding.get("url"), "http://127.0.0.1:8000/v1"
        ).rstrip("/"),
        embedding_model=_as_str(embedding.get("model"), "bge-small-zh-v1.5"),
        embedding_dim=_as_int(embedding.get("dim"), 512),
        embedding_timeout=_as_float(embedding.get("timeout"), 60.0),
        embedding_api_key=_as_str(embedding.get("api_key"), ""),
        embedding_batch_size=_as_int(embedding.get("batch_size"), 64),
        embedding_query_prefix=_as_str(embedding.get("query_prefix"), ""),
        embedding_passage_prefix=_as_str(embedding.get("passage_prefix"), ""),
        web_host=_as_str(web.get("host"), "127.0.0.1"),
        web_port=_as_int(web.get("port"), 8080),
        web_auth_enabled=_as_bool(auth.get("enabled"), False),
        web_auth_token=_as_str(auth.get("token"), ""),
        worker_concurrency=_as_int(worker.get("concurrency"), 1),
        worker_poll_interval=_as_float(worker.get("poll_interval"), 1.0),
        chunk_first_max=_as_int(chunking.get("first_max"), 20),
        chunk_window=_as_int(chunking.get("window"), 120),
        chunk_backoff=_as_int(chunking.get("backoff"), 2),
        max_download_bytes=_as_int(data.get("max_download_bytes"), 100 * 1024 * 1024),
        ocr=OcrConfig(
            enabled=_as_bool(ocr.get("enabled"), True),
            mode=_as_str(ocr.get("mode"), "fallback"),
            threads=_as_int(ocr.get("threads"), 2),
            dpi=_as_float(ocr.get("dpi"), 200.0),
            math=_as_bool(ocr.get("math"), False),
            model_dir=_as_str(ocr.get("model_dir"), ""),
            min_text_chars=_as_int(ocr.get("min_text_chars"), 1),
        ),
        confidence=ConfidenceConfig(
            query=ConfidenceQueryConfig(
                vector_high_threshold=_as_float(
                    confidence_query.get("vector_high_threshold"), 0.45
                ),
                vector_low_threshold=_as_float(
                    confidence_query.get("vector_low_threshold"), 0.30
                ),
                fts_enabled=_as_bool(confidence_query.get("fts_enabled"), False),
            ),
            find=ConfidenceFindConfig(
                high_threshold=_as_float(confidence_find.get("high_threshold"), 8.0),
                low_threshold=_as_float(confidence_find.get("low_threshold"), 3.0),
            ),
        ),
    )
    if cfg.web_auth_enabled and not cfg.web_auth_token:
        raise ValueError("web.auth.enabled 为 true 时必须配置 web.auth.token")
    if cfg.embedding_protocol != "openai":
        raise ValueError("embedding.protocol 目前仅支持 openai")
    if not cfg.embedding_model.strip():
        raise ValueError("embedding.model 不能为空")
    if (
        cfg.embedding_dim <= 0
        or cfg.embedding_timeout <= 0
        or not 1 <= cfg.embedding_batch_size <= 2048
    ):
        raise ValueError(
            "embedding 参数非法: dim>0, timeout>0, batch_size=1..2048"
        )
    if cfg.chunk_first_max < 1 or cfg.chunk_window < 1 or cfg.chunk_backoff < 0:
        raise ValueError("chunking 参数非法: first_max>=1, window>=1, backoff>=0")
    if cfg.ocr.mode not in ("fallback", "always"):
        raise ValueError("ocr.mode 只能是 fallback 或 always")
    if cfg.ocr.threads < 1 or cfg.ocr.dpi <= 0 or cfg.ocr.min_text_chars < 1:
        raise ValueError("ocr 参数非法: threads>=1, dpi>0, min_text_chars>=1")
    if (
        cfg.confidence.query.vector_high_threshold
        < cfg.confidence.query.vector_low_threshold
        or cfg.confidence.query.vector_low_threshold < 0
    ):
        raise ValueError(
            "confidence.query 阈值非法: 需要 vector_high_threshold >= vector_low_threshold >= 0"
        )
    if (
        cfg.confidence.find.high_threshold < cfg.confidence.find.low_threshold
        or cfg.confidence.find.low_threshold < 0
    ):
        raise ValueError(
            "confidence.find 阈值非法: 需要 high_threshold >= low_threshold >= 0"
        )
    return cfg

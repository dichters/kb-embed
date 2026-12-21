"""Indra OCR integration (CPU-only) for PDFs without a usable text layer."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .errors import ExtractionError

if TYPE_CHECKING:  # pragma: no cover
    from .config import OcrConfig

logger = logging.getLogger("kb.ocr")

_converters: dict[tuple, Any] = {}
_converter_lock = threading.Lock()


def _get_converter(config: "OcrConfig"):
    """Lazily create and cache an Indra Converter for the given settings."""
    key = (
        int(config.threads),
        float(config.dpi),
        bool(config.math),
        str(Path(config.model_dir).expanduser()) if config.model_dir else "",
    )
    with _converter_lock:
        converter = _converters.get(key)
        if converter is not None:
            return converter
        try:
            import indra_ocr
        except Exception as exc:  # pragma: no cover - dependency is declared
            raise ExtractionError("未安装 indra-ocr（请重新执行 uv sync）") from exc
        kwargs: dict[str, Any] = {
            "threads": config.threads,
            "dpi": config.dpi,
            "mode": "auto",  # 文本层可用就读文本层，否则 OCR
            "math": config.math,
        }
        if config.model_dir:
            kwargs["path"] = str(Path(config.model_dir).expanduser())
        try:
            logger.info("loading Indra OCR model (threads=%s, dpi=%s, math=%s)",
                        config.threads, config.dpi, config.math)
            converter = indra_ocr.load(**kwargs)
        except Exception as exc:
            raise ExtractionError(f"加载 Indra OCR 模型失败: {exc}") from exc
        _converters[key] = converter
        return converter


def extract_pdf_with_indra(path: Path, config: "OcrConfig") -> str:
    """Run Indra OCR over a PDF and return plain text joined per page.

    Indra's auto mode reads the PDF text layer where it is usable and OCRs
    pages (or regions) that need it.  Errors from individual pages are skipped
    with a warning; if no text is produced the call fails.
    """
    converter = _get_converter(config)
    parts: list[str] = []
    try:
        for index, page in converter.convert(str(path)):
            if getattr(page, "source", None) == "error":
                logger.warning("Indra OCR page %s failed: %s", index, getattr(page, "note", ""))
                continue
            text = (getattr(page, "text", None) or "").strip()
            if text:
                parts.append(text)
    except ExtractionError:
        raise
    except Exception as exc:
        raise ExtractionError(f"Indra OCR 处理失败: {exc}") from exc

    if not parts:
        raise ExtractionError("Indra OCR 未提取到文字")
    return "\n\n".join(parts)

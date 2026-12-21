"""Document extraction: PDF/HTML/Markdown/TXT and URL download."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlparse

import httpx

from .errors import (
    ExtractionError,
    KBValidationError,
    UnsupportedFileError,
)
from . import ocr as ocr_support

if TYPE_CHECKING:  # pragma: no cover
    from .config import OcrConfig

SUPPORTED_TYPES = ("pdf", "html", "md", "txt")
EXT_TO_TYPE = {
    ".pdf": "pdf",
    ".html": "html",
    ".htm": "html",
    ".xhtml": "html",
    ".md": "md",
    ".markdown": "md",
    ".txt": "txt",
    ".text": "txt",
}
TYPE_TO_EXT = {"pdf": "pdf", "html": "html", "md": "md", "txt": "txt"}
CONTENT_TYPE_TO_TYPE = {
    "application/pdf": "pdf",
    "text/html": "html",
    "application/xhtml+xml": "html",
    "text/markdown": "md",
    "text/x-markdown": "md",
    "text/plain": "txt",
    "text/*": "txt",
}


def hash_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.md5()
    with open(path, "rb") as f:
        while True:
            block = f.read(chunk_size)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def detect_file_type(
    path: Path,
    *,
    name_hint: str | None = None,
    content_type: str | None = None,
) -> str:
    """Detect one of pdf/html/md/txt; raise UnsupportedFileError if unknown."""
    for hint in (name_hint, str(path)):
        if hint:
            suffix = Path(hint).suffix.lower()
            if suffix in EXT_TO_TYPE:
                return EXT_TO_TYPE[suffix]

    if content_type:
        ctype = content_type.split(";", 1)[0].strip().lower()
        if ctype in CONTENT_TYPE_TO_TYPE:
            return CONTENT_TYPE_TO_TYPE[ctype]
        if ctype.startswith("text/"):
            return "txt"

    try:
        with open(path, "rb") as f:
            head = f.read(4096)
    except OSError as exc:
        raise UnsupportedFileError(f"无法读取文件以判断类型: {exc}") from exc

    if head.startswith(b"%PDF-"):
        return "pdf"
    text_head = head.decode("utf-8", errors="ignore").lstrip().lower()
    if text_head.startswith("<!doctype html") or text_head.startswith("<html") or "<html" in text_head[:512]:
        return "html"
    raise UnsupportedFileError(
        "不支持的文件类型（支持 PDF / HTML / Markdown / TXT）"
    )


def _decode_bytes(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ExtractionError("文本文件解码失败（支持 UTF-8 / GB18030）")


def normalize_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")


def _extract_pdf_with_pdfium(path: Path) -> str:
    """Primary PDF extractor: pypdfium2 (PDFium), CPU-only, pip-installable."""
    try:
        import pypdfium2 as pdfium
    except Exception as exc:  # pragma: no cover - dependency is declared
        raise ExtractionError("pypdfium2 不可用") from exc
    try:
        doc = pdfium.PdfDocument(str(path))
    except Exception as exc:
        raise ExtractionError(f"PDF 打开失败: {exc}") from exc
    parts: list[str] = []
    try:
        for index in range(len(doc)):
            page = doc[index]
            try:
                textpage = page.get_textpage()
                try:
                    parts.append(textpage.get_text_range())
                finally:
                    textpage.close()
            finally:
                page.close()
    finally:
        doc.close()
    return "\n\n".join(parts)


def _extract_pdf_with_pdftotext(path: Path) -> str | None:
    executable = shutil.which("pdftotext")
    if not executable:
        return None
    try:
        proc = subprocess.run(
            [executable, "-layout", str(path), "-"],
            capture_output=True,
            timeout=180,
            check=False,
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", errors="replace").replace("\f", "\n\n")


def _extract_pdf_with_pypdf(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except Exception as exc:  # pragma: no cover - dependency is declared
        raise ExtractionError("pypdf 不可用") from exc
    try:
        reader = PdfReader(str(path))
        pages = [(page.extract_text() or "") for page in reader.pages]
        return "\n\n".join(pages)
    except Exception as exc:
        raise ExtractionError(f"PDF 文本提取失败: {exc}") from exc


def extract_pdf(path: Path, ocr_config: "OcrConfig | None" = None) -> str:
    """Extract PDF text.

    Default: fast text-layer extraction (pypdfium2 -> pdftotext -> pypdf);
    when OCR is enabled and the text layer is empty/shorter than
    ``ocr.min_text_chars`` (or ``ocr.mode == 'always'``), fall back to Indra
    OCR (CPU-only).
    """
    use_ocr = bool(ocr_config is not None and ocr_config.enabled)

    if use_ocr and ocr_config.mode == "always":
        try:
            text = ocr_support.extract_pdf_with_indra(path, ocr_config)
            if text.strip():
                return text
        except Exception as exc:  # noqa: BLE001
            raise ExtractionError(f"Indra OCR 提取失败: {exc}") from exc
        raise ExtractionError("Indra OCR 未提取到文字")

    threshold = ocr_config.min_text_chars if use_ocr and ocr_config else 1
    errors: list[str] = []
    best_text = ""
    for extractor in (
        _extract_pdf_with_pdfium,
        _extract_pdf_with_pdftotext,
        _extract_pdf_with_pypdf,
    ):
        try:
            text = extractor(path)
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))
            continue
        if not text or not text.strip():
            continue
        if len(text.strip()) > len(best_text.strip()):
            best_text = text
        if len(text.strip()) >= threshold:
            return text

    if use_ocr:
        try:
            ocr_text = ocr_support.extract_pdf_with_indra(path, ocr_config)
            if ocr_text.strip():
                return ocr_text
        except Exception as exc:  # noqa: BLE001
            errors.append(f"OCR: {exc}")

    if best_text.strip():
        return best_text

    if use_ocr:
        message = "PDF 未提取到文字（文本层为空，Indra OCR 也未能提取）"
    else:
        message = "PDF 未提取到文字（可能是扫描版 PDF；可启用 ocr.enabled 使用 Indra OCR）"
    detail = f"；错误: {errors[-1]}" if errors else ""
    raise ExtractionError(message + detail)


def extract_html(path: Path) -> str:
    data = path.read_bytes()
    html_text = _decode_bytes(data)
    try:
        import trafilatura

        extracted = trafilatura.extract(html_text)
    except Exception as exc:
        raise ExtractionError(f"HTML 正文提取失败: {exc}") from exc
    if not extracted or not extracted.strip():
        raise ExtractionError("HTML 未提取到正文")
    return extracted


def extract_text(path: Path, file_type: str, ocr_config: "OcrConfig | None" = None) -> str:
    path = Path(path)
    if file_type == "pdf":
        raw = extract_pdf(path, ocr_config)
    elif file_type == "html":
        raw = extract_html(path)
    elif file_type in ("md", "txt"):
        raw = _decode_bytes(path.read_bytes())
    else:
        raise UnsupportedFileError(f"不支持的文件类型: {file_type}")

    text = normalize_text(raw)
    if not text.strip():
        raise ExtractionError("文档未提取到有效文本")
    return text


def safe_filename(name: str, fallback: str = "download") -> str:
    base = Path(name.replace("\\", "/")).name.strip() or fallback
    cleaned = "".join(ch for ch in base if ch not in "\x00\r\n")[:180]
    return cleaned or fallback


def download_url(
    url: str,
    dest_dir: Path,
    *,
    timeout: float = 60.0,
    max_bytes: int = 100 * 1024 * 1024,
) -> tuple[Path, str, str]:
    """Download a URL to dest_dir. Returns (local_path, content_type, filename)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise KBValidationError("URL 只支持 http / https")

    filename = safe_filename(unquote(Path(parsed.path).name) or "download")
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / filename

    try:
        with httpx.Client(
            follow_redirects=True,
            timeout=httpx.Timeout(timeout),
            headers={"User-Agent": "local-kb/0.1"},
        ) as client:
            with client.stream("GET", url) as response:
                response.raise_for_status()
                content_type = response.headers.get("content-type", "")
                total = 0
                with open(dest, "wb") as f:
                    for chunk in response.iter_bytes():
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            raise KBValidationError(
                                f"URL 下载内容超过大小上限（{max_bytes} 字节）"
                            )
                        f.write(chunk)
    except KBValidationError:
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    except Exception as exc:
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        raise KBValidationError(f"URL 下载失败: {exc}") from exc

    return dest, content_type, filename

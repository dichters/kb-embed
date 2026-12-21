from __future__ import annotations

import hashlib
import random
from pathlib import Path

import pytest

from kb.config import Config, OcrConfig, load_config
from kb.errors import ExtractionError
from kb.extract import extract_pdf, extract_text
from kb.service import KnowledgeBaseService
from kb.worker import Worker


def _make_pdf(text: str = "") -> bytes:
    """Minimal one-page PDF; empty text produces a page with no text layer."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    stream = ("BT /F1 12 Tf 20 100 Td (" + text + ") Tj ET").encode("latin-1") if text else b""
    objects.append(
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
    )
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode() + b"0000000000 65535 f \n"
    for off in offsets[1:]:
        out += f"{off:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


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


def test_ocr_fallback_for_pdf_without_text_layer(tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(_make_pdf(""))

    called = []

    def fake_ocr(path, config):
        called.append((Path(path), config))
        return "扫描版说明书文字：故障代码 E1。"

    monkeypatch.setattr("kb.ocr.extract_pdf_with_indra", fake_ocr)
    text = extract_text(pdf, "pdf", ocr_config=OcrConfig(enabled=True, mode="fallback"))
    assert "故障代码 E1" in text
    assert called


def test_ocr_triggered_when_text_layer_below_threshold(tmp_path, monkeypatch):
    pdf = tmp_path / "short.pdf"
    pdf.write_bytes(_make_pdf("Hi"))
    monkeypatch.setattr(
        "kb.ocr.extract_pdf_with_indra",
        lambda path, config: "OCR 结果：这是一段更完整的文字。",
    )
    text = extract_pdf(pdf, OcrConfig(enabled=True, min_text_chars=20))
    assert text.startswith("OCR 结果")
    # below threshold is skipped when disabled
    assert extract_pdf(pdf, OcrConfig(enabled=False)).strip() == "Hi"


def test_ocr_mode_always_uses_indra(tmp_path, monkeypatch):
    pdf = tmp_path / "plain.pdf"
    pdf.write_bytes(_make_pdf("Hello PDF"))
    monkeypatch.setattr("kb.ocr.extract_pdf_with_indra", lambda path, config: "FROM OCR")
    assert extract_pdf(pdf, OcrConfig(enabled=True, mode="always")) == "FROM OCR"


def test_ocr_disabled_blank_pdf_raises(tmp_path):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(_make_pdf(""))
    with pytest.raises(ExtractionError):
        extract_pdf(pdf, OcrConfig(enabled=False))


def test_worker_uses_ocr_fallback(tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(_make_pdf(""))
    monkeypatch.setattr(
        "kb.ocr.extract_pdf_with_indra",
        lambda path, config: "扫描版说明书：滚筒洗衣机故障代码E1表示进水超时。",
    )
    cfg = Config(
        data_dir=tmp_path / "data",
        worker_poll_interval=0.05,
        ocr=OcrConfig(enabled=True, mode="fallback"),
    )
    svc = KnowledgeBaseService(cfg, embedding_client=FakeEmbedding())
    worker = Worker(svc)
    res = svc.import_kb("path", str(pdf), "扫描说明书", "故障代码与保养")
    assert worker.process_next_job() is True
    st = svc.status(res["kb_id"])
    assert st["status"] == "ready", st
    info = svc.get_kb(res["kb_id"])
    assert info["chunk_count"] >= 1
    assert svc.query(res["kb_id"], "故障代码E1", 2)["results"]


def test_load_config_ocr(tmp_path):
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "data_dir: ~/tmp-kb-test\n"
        "ocr:\n"
        "  enabled: true\n"
        "  mode: always\n"
        "  threads: 3\n"
        "  dpi: 150\n"
        "  math: true\n"
        "  model_dir: /tmp/indra-models\n"
        "  min_text_chars: 5\n",
        encoding="utf-8",
    )
    cfg = load_config(cfg_path)
    assert cfg.ocr.enabled is True
    assert cfg.ocr.mode == "always"
    assert cfg.ocr.threads == 3
    assert cfg.ocr.dpi == 150.0
    assert cfg.ocr.math is True
    assert cfg.ocr.model_dir == "/tmp/indra-models"
    assert cfg.ocr.min_text_chars == 5

    cfg_path.write_text("ocr:\n  mode: invalid\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_config(cfg_path)

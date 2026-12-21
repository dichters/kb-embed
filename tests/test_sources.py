from __future__ import annotations

import functools
import hashlib
import random
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from kb.config import Config
from kb.service import KnowledgeBaseService
from kb.worker import Worker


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


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def test_url_import_and_staging_cleanup(tmp_path):
    www = tmp_path / "www"
    www.mkdir()
    (www / "manual.txt").write_text(
        "洗衣机故障代码E1表示进水超时。\n\n清洁保养：清理滤网。", encoding="utf-8"
    )
    handler = functools.partial(QuietHandler, directory=str(www))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/manual.txt"

    try:
        cfg = Config(data_dir=tmp_path / "data", worker_poll_interval=0.05)
        fake = FakeEmbedding()
        svc = KnowledgeBaseService(cfg, embedding_client=fake)
        worker = Worker(svc)

        res = svc.import_kb("url", url, "URL文档", "故障代码与保养")
        assert res["duplicate"] is False
        kb_id = res["kb_id"]
        assert (cfg.staging_dir / kb_id).is_dir()

        assert worker.process_next_job() is True
        assert svc.status(kb_id)["status"] == "ready"
        assert not (cfg.staging_dir / kb_id).exists()

        hits = svc.query(kb_id, "故障代码E1", 2)["results"]
        assert hits

        dup = svc.import_kb("url", url, "重复", "重复")
        assert dup["duplicate"] is True
        assert dup["kb_id"] == kb_id
        assert list(cfg.staging_dir.iterdir()) == []
    finally:
        server.shutdown()
        server.server_close()


def test_unsupported_type_rejected(tmp_path):
    cfg = Config(data_dir=tmp_path / "data")
    svc = KnowledgeBaseService(cfg, embedding_client=FakeEmbedding())
    f = tmp_path / "binary.bin"
    f.write_bytes(b"\x00\x01\x02\x03")
    try:
        try:
            svc.import_kb("path", str(f), "bad", "summary")
        except Exception as exc:  # noqa: BLE001
            from kb.errors import UnsupportedFileError

            assert isinstance(exc, UnsupportedFileError)
        else:
            raise AssertionError("expected UnsupportedFileError")
    finally:
        svc.close()


def _make_simple_pdf(text: str = "Hello PDF E1") -> bytes:
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    stream = ("BT /F1 12 Tf 20 100 Td (" + text + ") Tj ET").encode("latin-1")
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


def test_pdf_import_with_pypdfium2(tmp_path):
    pdf = tmp_path / "manual.pdf"
    pdf.write_bytes(_make_simple_pdf("Hello PDF E1"))
    cfg = Config(data_dir=tmp_path / "data", worker_poll_interval=0.05)
    svc = KnowledgeBaseService(cfg, embedding_client=FakeEmbedding())
    worker = Worker(svc)
    res = svc.import_kb("path", str(pdf), "PDF说明书", "PDF 故障代码")
    assert worker.process_next_job() is True
    st = svc.status(res["kb_id"])
    assert st["status"] == "ready", st
    hits = svc.query(res["kb_id"], "E1", 2)["results"]
    assert hits and "E1" in hits[0]["text"]

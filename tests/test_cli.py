from __future__ import annotations

import json

from kb import cli


def _config(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        f"data_dir: {tmp_path / 'data'}\n"
        "embedding:\n"
        "  url: http://127.0.0.1:9\n",
        encoding="utf-8",
    )
    return path


def test_cli_list_empty_exit_zero(tmp_path, capsys):
    cfg = _config(tmp_path)
    rc = cli.main(["--config", str(cfg), "list", "--json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out) == []


def test_cli_find_no_match_exit_one_envelope(tmp_path, capsys):
    cfg = _config(tmp_path)
    rc = cli.main(["--config", str(cfg), "find", "不存在的术语", "--json"])
    assert rc == 1
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["confidence"] == "none"
    assert data["results"] == []
    assert captured.err == ""


def test_cli_missing_kb_error_exit_two_json_stderr(tmp_path, capsys):
    cfg = _config(tmp_path)
    rc = cli.main(["--config", str(cfg), "query", "missing", "q", "--json"])
    assert rc == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    data = json.loads(captured.err)
    assert data["error"]["code"] == "NOT_FOUND"


def test_cli_get_missing_exit_two(tmp_path, capsys):
    cfg = _config(tmp_path)
    rc = cli.main(["--config", str(cfg), "get", "missing", "--json"])
    assert rc == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["code"] == "NOT_FOUND"


def test_cli_query_none_exit_one_with_results(monkeypatch, capsys):
    class DummyService:
        def query(self, kb_id, query, topk=5, context=0):
            return {
                "results": [
                    {
                        "text": "低分内容",
                        "chunk_index": 0,
                        "score": 0.01,
                        "kb_id": kb_id,
                        "name": "n",
                        "vector_similarity": 0.1,
                    }
                ],
                "confidence": "none",
                "reason": "top1 vector_similarity below confidence low_threshold",
                "kb_meta": {"kb_id": kb_id},
            }

        def close(self):
            pass

    monkeypatch.setattr(cli, "load_config", lambda path: object())
    monkeypatch.setattr(cli, "KnowledgeBaseService", lambda cfg: DummyService())
    rc = cli.main(["--config", "ignored", "query", "kb1", "q", "--json"])
    assert rc == 1
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["confidence"] == "none"
    assert data["results"]
    assert captured.err == ""


def test_cli_import_doc_version_passed(monkeypatch, capsys):
    seen = {}

    class DummyService:
        def import_kb(self, source_type, source, name, summary, **kwargs):
            seen.update(kwargs)
            return {"kb_id": "kb1", "status": "building", "duplicate": False}

        def close(self):
            pass

    monkeypatch.setattr(cli, "load_config", lambda path: object())
    monkeypatch.setattr(cli, "KnowledgeBaseService", lambda cfg: DummyService())
    rc = cli.main(
        [
            "--config",
            "ignored",
            "import",
            "--source-type",
            "path",
            "--source",
            "/tmp/x.pdf",
            "--name",
            "n",
            "--summary",
            "s",
            "--doc-version",
            "v1.2",
            "--json",
        ]
    )
    assert rc == 0
    assert seen["doc_version"] == "v1.2"
    assert json.loads(capsys.readouterr().out)["kb_id"] == "kb1"


def test_cli_skill_path_and_install(tmp_path, capsys):
    rc = cli.main(["skill", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["path"].endswith("SKILL.md")

    target = tmp_path / "agent-skills" / "kb"
    rc = cli.main(["skill", "--install", str(target), "--json"])
    assert rc == 0
    installed = json.loads(capsys.readouterr().out)["installed"]
    assert installed == str(target / "SKILL.md")
    content = (target / "SKILL.md").read_text(encoding="utf-8")
    assert "name: kb-embed" in content

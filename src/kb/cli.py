"""Command line interface for the local KB."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from .config import load_config
from .errors import KBError
from .service import KnowledgeBaseService


def _print_json(obj, *, file=None) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2), file=file or sys.stdout)


def _short(text: str | None, width: int = 60) -> str:
    text = (text or "").replace("\n", " ").strip()
    return text if len(text) <= width else text[: width - 1] + "…"


def _skill_path() -> Path:
    package_path = Path(__file__).resolve().parent / "skills" / "kb" / "SKILL.md"
    if package_path.exists():
        return package_path
    repo_path = Path(__file__).resolve().parents[2] / "skills" / "kb" / "SKILL.md"
    if repo_path.exists():
        return repo_path
    raise KBError("未找到内置 SKILL.md")


def _run_skill_command(args) -> int:
    path = _skill_path()
    if args.print_content:
        content = path.read_text(encoding="utf-8")
        if args.json:
            _print_json({"path": str(path), "content": content})
        else:
            sys.stdout.write(content)
        return 0
    if args.install:
        target = Path(args.install).expanduser()
        target.mkdir(parents=True, exist_ok=True)
        destination = target / "SKILL.md"
        shutil.copy2(path, destination)
        result = {"installed": str(destination)}
    else:
        result = {"path": str(path)}
    if args.json:
        _print_json(result)
    else:
        print(result.get("installed") or result["path"])
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kb", description="本地通用知识库（LanceDB 混合检索）")
    parser.add_argument("--config", help="配置文件路径（默认 $KB_CONFIG 或 ~/.config/kb/config.yaml）")
    sub = parser.add_subparsers(dest="command", required=True)

    p_import = sub.add_parser("import", help="提交异步建库任务")
    p_import.add_argument("--source-type", choices=["path", "url"], required=True)
    p_import.add_argument("--source", required=True, help="本地绝对路径或可下载 URL")
    p_import.add_argument("--name", required=True, help="知识库名称")
    p_import.add_argument("--summary", required=True, help="库摘要（可为空字符串）")
    p_import.add_argument("--keep-source", action="store_true", help="在库目录保存原始文件")
    p_import.add_argument("--doc-version", default=None, help="可选：文档版本（最多 200 字符）")
    p_import.add_argument("--json", action="store_true", help="以 JSON 输出")

    p_status = sub.add_parser("status", help="查看建库状态")
    p_status.add_argument("kb_id")
    p_status.add_argument("--json", action="store_true")

    p_list = sub.add_parser("list", help="列出全部知识库（含构建状态）")
    p_list.add_argument("--json", action="store_true")

    p_find = sub.add_parser("find", help="按名称+摘要 FTS 选择知识库")
    p_find.add_argument("query")
    p_find.add_argument("--json", action="store_true")

    p_query = sub.add_parser("query", help="在指定知识库内混合检索")
    p_query.add_argument("kb_id")
    p_query.add_argument("query")
    p_query.add_argument("--topk", type=int, default=5)
    p_query.add_argument("--context", type=int, default=0, help="附加前后各 N 个相邻块（0-50）")
    p_query.add_argument("--json", action="store_true")

    p_get = sub.add_parser("get", help="查看知识库基本信息")
    p_get.add_argument("kb_id")
    p_get.add_argument("--json", action="store_true")

    p_skill = sub.add_parser("skill", help="定位或安装内置 agent skill（SKILL.md）")
    skill_group = p_skill.add_mutually_exclusive_group()
    skill_group.add_argument("--print", dest="print_content", action="store_true", help="输出 SKILL.md 内容")
    skill_group.add_argument("--install", metavar="DIR", help="复制 SKILL.md 到 DIR/SKILL.md")
    p_skill.add_argument("--json", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    service = None
    try:
        if args.command == "skill":
            return _run_skill_command(args)

        config = load_config(args.config)
        service = KnowledgeBaseService(config)

        if args.command == "import":
            result = service.import_kb(
                args.source_type,
                args.source,
                args.name,
                args.summary,
                keep_source=args.keep_source,
                doc_version=args.doc_version,
            )
            if args.json:
                _print_json(result)
            elif result.get("duplicate"):
                print(f"文档已存在：{result['kb_id']}（status={result['status']}）")
            else:
                print(f"已提交建库：{result['kb_id']}（status={result['status']}）")
            return 0

        if args.command == "status":
            result = service.status(args.kb_id)
            if args.json:
                _print_json(result)
            else:
                print(f"kb_id: {result['kb_id']}")
                print(f"status: {result['status']}")
                if result.get("error"):
                    print(f"error: {result['error']}")
                print(f"created_at: {result['created_at']}")
                print(f"updated_at: {result['updated_at']}")
                print(f"completed_at: {result['completed_at']}")
            return 0

        if args.command == "list":
            items = service.list_kbs()
            if args.json:
                _print_json(items)
            else:
                if not items:
                    print("（暂无知识库）")
                else:
                    for item in items:
                        print(
                            f"{item['kb_id']}  [{item['status']}]  {item['name']}\n"
                            f"    {_short(item['summary'])}"
                        )
            return 0

        if args.command == "find":
            envelope = service.find(args.query)
            results = envelope["results"]
            if args.json:
                _print_json(envelope)
            else:
                print(f"confidence={envelope['confidence']}")
                if not results:
                    print("未找到匹配的知识库")
                elif envelope.get("reason"):
                    print(f"reason: {envelope['reason']}")
                for r in results:
                    print(f"{r['kb_id']}  score={r['score']:.4f}  {r['name']}")
                    print(f"    {_short(r['summary'])}")
            return 1 if envelope["confidence"] == "none" else 0

        if args.command == "query":
            envelope = service.query(
                args.kb_id, args.query, args.topk, context=args.context
            )
            results = envelope["results"]
            if args.json:
                _print_json(envelope)
            else:
                print(f"confidence={envelope['confidence']}")
                if envelope.get("reason"):
                    print(f"reason: {envelope['reason']}")
                if not results:
                    print("未检索到结果")
                for i, r in enumerate(results, 1):
                    print(
                        f"[{i}] chunk_index={r['chunk_index']} "
                        f"score={r['score']:.4f} "
                        f"vector_similarity={r.get('vector_similarity', 0.0):.4f}"
                    )
                    for c in r.get("context_before") or []:
                        print(f"  [before #{c['chunk_index']}] {c['text']}")
                    print(r["text"])
                    for c in r.get("context_after") or []:
                        print(f"  [after #{c['chunk_index']}] {c['text']}")
                    print()
            return 1 if envelope["confidence"] == "none" else 0

        if args.command == "get":
            result = service.get_kb(args.kb_id)
            if args.json:
                _print_json(result)
            else:
                for key, value in result.items():
                    if key == "summary":
                        value = _short(value, 200)
                    print(f"{key}: {value}")
            return 0

        return 2
    except KBError as exc:
        if getattr(args, "json", False):
            _print_json({"error": exc.to_dict()}, file=sys.stderr)
        else:
            print(f"错误[{exc.code}]: {exc.message}", file=sys.stderr)
        return 2
    finally:
        if service is not None:
            service.close()


if __name__ == "__main__":
    raise SystemExit(main())

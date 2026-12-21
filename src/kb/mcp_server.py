"""MCP stdio server exposing the generic KB interfaces."""

from __future__ import annotations

import argparse
import os
import threading

from mcp.server import MCPServer

from .config import load_config
from .errors import KBError
from .service import KnowledgeBaseService

mcp = MCPServer(
    "local-kb",
    instructions=(
        "本地通用知识库。使用 kb_find 按摘要/名称选择知识库，再用 kb_query 在选定库内检索；"
        "kb_find/kb_query 返回含 confidence（high/low/none）的 envelope；"
        "kb_query 可传 context=0..50 附带相邻块；kb_import 提交异步建库任务，用 kb_status 查询状态。"
    ),
)

_service: KnowledgeBaseService | None = None
_lock = threading.Lock()


def get_service() -> KnowledgeBaseService:
    global _service
    if _service is None:
        with _lock:
            if _service is None:
                _service = KnowledgeBaseService(load_config())
    return _service


def _raise_mcp(exc: KBError) -> None:
    raise RuntimeError(f"{exc.code}: {exc.message}") from exc


@mcp.tool()
def kb_import(
    source_type: str,
    source: str,
    name: str,
    summary: str,
    keep_source: bool = False,
    doc_version: str | None = None,
) -> dict:
    """提交异步建库任务。source_type 为 path（本地绝对路径）或 url；name 必填，summary 字段必填但可为空；doc_version 可选（最多 200 字符）。返回 {kb_id, status, duplicate}。"""
    try:
        return get_service().import_kb(
            source_type,
            source,
            name,
            summary,
            keep_source=keep_source,
            doc_version=doc_version,
        )
    except KBError as exc:
        _raise_mcp(exc)


@mcp.tool()
def kb_status(kb_id: str) -> dict:
    """查询知识库构建状态。返回 kb_id/status/error/created_at/updated_at/completed_at。"""
    try:
        return get_service().status(kb_id)
    except KBError as exc:
        _raise_mcp(exc)


@mcp.tool()
def kb_list() -> list[dict]:
    """列出所有未进回收站的知识库（含 building/pending_summary/ready/failed），字段 kb_id/name/summary/status/chunk_count/source_doc/doc_version/updated_at。"""
    try:
        return get_service().list_kbs()
    except KBError as exc:
        _raise_mcp(exc)


@mcp.tool()
def kb_find(query: str) -> dict:
    """第一步选库：对 ready 知识库的 name+summary 做 FTS，query 必填。返回 envelope {results:[{kb_id,name,summary,score}], confidence:high|low|none, reason}；即使 confidence=none 也可能保留低分 results。"""
    try:
        return get_service().find(query)
    except KBError as exc:
        _raise_mcp(exc)


@mcp.tool()
def kb_query(kb_id: str, query: str, topk: int = 5, context: int = 0) -> dict:
    """第二步检索：在指定 ready 知识库内做混合检索（向量+FTS+RRF）。返回 envelope {results, confidence, reason, kb_meta}；每条 result 含 text/chunk_index/score/kb_id/name/vector_similarity，context>0 时附 context_before/context_after。results 不做阈值过滤；confidence=none 时也可能有低分结果。"""
    try:
        return get_service().query(kb_id, query, topk, context=context)
    except KBError as exc:
        _raise_mcp(exc)


@mcp.tool()
def kb_get(kb_id: str) -> dict:
    """读取知识库基本信息。"""
    try:
        return get_service().get_kb(kb_id)
    except KBError as exc:
        _raise_mcp(exc)


def _run_check() -> int:
    """Self-check for dependencies/config/data; prints one line per check."""
    ok = True

    def line(mark: str, label: str, detail: str = "") -> None:
        print(f"{mark} {label}" + (f": {detail}" if detail else ""))

    try:
        config = load_config()
        line("✓", "config", f"data_dir={config.data_dir}")
    except Exception as exc:  # noqa: BLE001
        line("✗", "config", str(exc))
        return 1

    service = None
    try:
        service = KnowledgeBaseService(config)
        if config.data_dir.is_dir() and os.access(config.data_dir, os.W_OK):
            line("✓", "data_dir", f"{config.data_dir} (writable)")
        else:
            ok = False
            line("✗", "data_dir", f"{config.data_dir} 不存在或不可写")

        try:
            health = service.embedding.health()
            dim = health.get("dim")
            line("✓", "embedding", f"{config.embedding_url} status={health.get('status')} dim={dim}")
        except Exception as exc:  # noqa: BLE001
            ok = False
            line("✗", "embedding", str(exc))

        try:
            import lancedb

            if config.catalog_dir.exists():
                db = lancedb.connect(str(config.catalog_dir))
                if db.table_exists(["catalog"]):
                    count = db.open_table("catalog").count_rows()
                    line("✓", "lancedb", f"catalog 表可打开（{count} 条）")
                else:
                    line("✓", "lancedb", "连接正常（尚未创建 catalog 表）")
            else:
                line("✓", "lancedb", "依赖可用（尚无 catalog 目录）")
        except Exception as exc:  # noqa: BLE001
            ok = False
            line("✗", "lancedb", str(exc))

        try:
            rows = service.db.list_kbs()
            line("✓", "libraries", f"{len(rows)} 个知识库")
            for row in rows:
                print(f"  - {row['kb_id']} [{row['status']}] {row['name']}")
                if row["status"] == "ready":
                    index_dir = config.data_dir / row["kb_id"] / "index.lance"
                    try:
                        import lancedb

                        db = lancedb.connect(str(index_dir))
                        count = db.open_table("chunks").count_rows()
                        line("✓", f"library {row['kb_id']}", f"index 可打开（{count} chunks）")
                    except Exception as exc:  # noqa: BLE001
                        ok = False
                        line("✗", f"library {row['kb_id']}", str(exc))
        except Exception as exc:  # noqa: BLE001
            ok = False
            line("✗", "libraries", str(exc))
        return 0 if ok else 1
    finally:
        if service is not None:
            service.close()


def main() -> None:
    parser = argparse.ArgumentParser(prog="kb-mcp", description="KB MCP stdio server")
    parser.add_argument(
        "--check",
        action="store_true",
        help="检查配置、embedding、数据目录与 LanceDB 是否就绪后退出",
    )
    args = parser.parse_args()
    if args.check:
        raise SystemExit(_run_check())
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

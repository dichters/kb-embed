"""MCP stdio server exposing the generic KB interfaces."""

from __future__ import annotations

import threading

from mcp.server import MCPServer

from .config import load_config
from .errors import KBError
from .service import KnowledgeBaseService

mcp = MCPServer(
    "local-kb",
    instructions=(
        "本地通用知识库。使用 kb_find 按摘要/名称选择知识库，再用 kb_query 在选定库内检索；"
        "kb_import 提交异步建库任务，用 kb_status 查询状态。"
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
) -> dict:
    """提交异步建库任务。source_type 为 path（本地绝对路径）或 url；name 必填，summary 字段必填但可为空。返回 {kb_id, status, duplicate}。"""
    try:
        return get_service().import_kb(
            source_type, source, name, summary, keep_source=keep_source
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
    """列出所有未进回收站的知识库（含 building/pending_summary/ready/failed），字段 kb_id/name/summary/status。"""
    try:
        return get_service().list_kbs()
    except KBError as exc:
        _raise_mcp(exc)


@mcp.tool()
def kb_find(query: str) -> list[dict]:
    """第一步选库：对 ready 知识库的 name+summary 做 FTS，query 必填。返回 [{kb_id,name,summary,score}]。"""
    try:
        return get_service().find(query)
    except KBError as exc:
        _raise_mcp(exc)


@mcp.tool()
def kb_query(kb_id: str, query: str, topk: int = 5) -> list[dict]:
    """第二步检索：在指定 ready 知识库内做混合检索（向量+FTS+RRF）。返回 [{text,chunk_index,score,kb_id,name}]。"""
    try:
        return get_service().query(kb_id, query, topk)
    except KBError as exc:
        _raise_mcp(exc)


@mcp.tool()
def kb_get(kb_id: str) -> dict:
    """读取知识库基本信息。"""
    try:
        return get_service().get_kb(kb_id)
    except KBError as exc:
        _raise_mcp(exc)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

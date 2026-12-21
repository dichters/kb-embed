#!/usr/bin/env python3
"""用一组真实/无关查询评估 confidence 阈值。

用法:
    .venv/bin/python scripts/eval_confidence.py --config ~/.config/kb/config.yaml --input queries.json
    .venv/bin/python scripts/eval_confidence.py --input queries.json --json

输入 JSON:
{
  "queries": [
    {"text": "BIOS FlashBack 怎么恢复", "relevant_kb": "20261221_141032_1ce226da"},
    {"text": "无关查询测试", "relevant_kb": null, "query_kb": null}
  ]
}

规则:
- relevant_kb 非空: 在该库上测 query（期望 high/low）
- relevant_kb 为 null 且 query_kb 非空: 只测该库的 query（期望 none）
- relevant_kb 与 query_kb 都为 null: 对所有 ready 库测 query（均期望 none）
- find 测试始终执行
- 脚本仅用于校准，不修改任何阈值；输出各 top1 分数分布与建议
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from kb import vectorstore
from kb.config import load_config
from kb.service import KnowledgeBaseService


def _load_queries(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("queries"), list):
        raise ValueError("输入 JSON 必须是 {\"queries\": [...]}")
    queries: list[dict] = []
    for i, item in enumerate(data["queries"], 1):
        if not isinstance(item, dict) or not isinstance(item.get("text"), str) or not item["text"].strip():
            raise ValueError(f"第 {i} 条查询缺少非空 text")
        queries.append(item)
    return queries


def _ready_ids(service: KnowledgeBaseService) -> list[str]:
    return [row["kb_id"] for row in service.db.list_ready()]


def _fts_top1_score(
    service: KnowledgeBaseService, kb_id: str, text: str, chunk_index: int | None
) -> float | None:
    if chunk_index is None:
        return None
    try:
        index_dir = service.config.data_dir / kb_id / "index.lance"
        return vectorstore.fts_raw_score(index_dir, text, chunk_index)
    except Exception:  # noqa: BLE001
        return None


def evaluate(
    service: KnowledgeBaseService, queries: list[dict], *, topk: int = 5
) -> dict:
    ready_ids = _ready_ids(service)
    results: list[dict] = []

    for item in queries:
        text = item["text"].strip()
        relevant_kb = item.get("relevant_kb") or None
        query_kb = item.get("query_kb") or None
        record: dict = {
            "text": text,
            "relevant_kb": relevant_kb,
            "query_kb": query_kb,
            "find": None,
            "query": [],
        }

        find_env = service.find(text)
        find_top = find_env["results"][0] if find_env["results"] else None
        record["find"] = {
            "confidence": find_env["confidence"],
            "reason": find_env["reason"],
            "top1": (
                {
                    "kb_id": find_top["kb_id"],
                    "name": find_top["name"],
                    "score": find_top["score"],
                }
                if find_top
                else None
            ),
        }

        if relevant_kb:
            targets = [relevant_kb]
        elif query_kb:
            targets = [query_kb]
        else:
            targets = ready_ids

        for target in targets:
            try:
                env = service.query(target, text, topk=topk)
            except Exception as exc:  # noqa: BLE001
                record["query"].append(
                    {
                        "kb_id": target,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
                continue
            top = env["results"][0] if env["results"] else None
            record["query"].append(
                {
                    "kb_id": target,
                    "confidence": env["confidence"],
                    "reason": env["reason"],
                    "top1": (
                        {
                            "chunk_index": top["chunk_index"],
                            "score": top["score"],
                            "vector_similarity": top["vector_similarity"],
                            "fts_raw_score": _fts_top1_score(
                                service, target, text, top["chunk_index"]
                            ),
                        }
                        if top
                        else None
                    ),
                }
            )
        results.append(record)

    return {
        "results": results,
        "summary": _summarize(results),
        "thresholds": {
            "query": {
                "vector_high_threshold": service.config.confidence.query.vector_high_threshold,
                "vector_low_threshold": service.config.confidence.query.vector_low_threshold,
            },
            "find": {
                "high_threshold": service.config.confidence.find.high_threshold,
                "low_threshold": service.config.confidence.find.low_threshold,
            },
        },
        "ready_kb_ids": ready_ids,
    }


def _summarize(records: list[dict]) -> dict:
    summary = {
        "find": {
            "total": len(records),
            "high": 0,
            "low": 0,
            "none": 0,
            "relevant_judged_none": 0,
            "irrelevant_judged_high_or_low": 0,
        },
        "query": {
            "checks": 0,
            "high": 0,
            "low": 0,
            "none": 0,
            "relevant_judged_none": 0,
            "irrelevant_judged_high_or_low": 0,
            "errors": 0,
        },
        "find_scores": {"relevant_top1": [], "irrelevant_top1": []},
        "query_scores": {"relevant_top1": [], "irrelevant_top1": []},
    }
    for record in records:
        relevant = record["relevant_kb"] is not None
        find = record["find"]
        confidence = find["confidence"]
        summary["find"][confidence] += 1
        if find["top1"]:
            key = "relevant_top1" if relevant else "irrelevant_top1"
            summary["find_scores"][key].append(find["top1"]["score"])
        if relevant and confidence == "none":
            summary["find"]["relevant_judged_none"] += 1
        if not relevant and confidence in ("high", "low"):
            summary["find"]["irrelevant_judged_high_or_low"] += 1

        for q in record["query"]:
            summary["query"]["checks"] += 1
            if "error" in q:
                summary["query"]["errors"] += 1
                continue
            confidence = q["confidence"]
            summary["query"][confidence] += 1
            if q.get("top1"):
                key = "relevant_top1" if relevant else "irrelevant_top1"
                summary["query_scores"][key].append(
                    q["top1"]["vector_similarity"]
                )
            if relevant and confidence == "none":
                summary["query"]["relevant_judged_none"] += 1
            if not relevant and confidence in ("high", "low"):
                summary["query"]["irrelevant_judged_high_or_low"] += 1
    return summary


def _fmt_scores(values: list[float]) -> str:
    if not values:
        return "-"
    return f"min={min(values):.4f} max={max(values):.4f} n={len(values)}"


def _suggestions(out: dict) -> list[str]:
    s = out["summary"]
    q = s["query"]
    f = s["find"]
    tips: list[str] = []
    if q["relevant_judged_none"]:
        tips.append(
            f"有 {q['relevant_judged_none']} 个相关 query 被判 none；"
            "考虑降低 confidence.query.vector_low_threshold（或高阈值配合调整）"
        )
    if q["irrelevant_judged_high_or_low"]:
        tips.append(
            f"有 {q['irrelevant_judged_high_or_low']} 个无关 query 被判 high/low；"
            "考虑提高 confidence.query.vector_high_threshold / vector_low_threshold"
        )
    if f["relevant_judged_none"]:
        tips.append(
            f"有 {f['relevant_judged_none']} 个相关 find 结果被判 none；"
            "考虑降低 confidence.find.low_threshold"
        )
    if f["irrelevant_judged_high_or_low"]:
        tips.append(
            f"有 {f['irrelevant_judged_high_or_low']} 个无关 find 结果被判 high/low；"
            "考虑提高 confidence.find.high_threshold / low_threshold"
        )
    if not tips:
        tips.append("当前阈值下没有发现相关判 none 或无关判 high/low 的情况。")
    return tips


def _print_human(out: dict) -> None:
    print(f"ready KB 数: {len(out['ready_kb_ids'])}")
    for i, record in enumerate(out["results"], 1):
        find = record["find"]
        top = find["top1"]
        print(f"\n[{i}] text={record['text']}")
        print(
            f"  find: confidence={find['confidence']} "
            + (
                f"top1={top['kb_id']} ({top['name']}) score={top['score']:.4f}"
                if top
                else "top1=-"
            )
        )
        for q in record["query"]:
            if "error" in q:
                print(f"  query[{q['kb_id']}]: ERROR {q['error']}")
                continue
            qtop = q.get("top1")
            if qtop:
                print(
                    f"  query[{q['kb_id']}]: confidence={q['confidence']} "
                    f"rrf={qtop['score']:.6f} "
                    f"vector_similarity={qtop['vector_similarity']:.4f} "
                    f"fts_raw_score={qtop['fts_raw_score']}"
                )
            else:
                print(f"  query[{q['kb_id']}]: confidence={q['confidence']} top1=-")
    s = out["summary"]
    print("\n=== 统计 ===")
    print("find:", {k: s["find"][k] for k in ("total", "high", "low", "none", "relevant_judged_none", "irrelevant_judged_high_or_low")})
    print("query:", {k: s["query"][k] for k in ("checks", "high", "low", "none", "relevant_judged_none", "irrelevant_judged_high_or_low", "errors")})
    print("find relevant top1 scores:", _fmt_scores(s["find_scores"]["relevant_top1"]))
    print("find irrelevant top1 scores:", _fmt_scores(s["find_scores"]["irrelevant_top1"]))
    print("query relevant top1 vector_similarity:", _fmt_scores(s["query_scores"]["relevant_top1"]))
    print("query irrelevant top1 vector_similarity:", _fmt_scores(s["query_scores"]["irrelevant_top1"]))
    print("\n=== 阈值与建议 ===")
    print("thresholds:", json.dumps(out["thresholds"], ensure_ascii=False))
    for tip in _suggestions(out):
        print("- " + tip)


def main() -> None:
    parser = argparse.ArgumentParser(description="评估 kb confidence 阈值")
    parser.add_argument("--config", help="配置文件路径（默认 $KB_CONFIG 或 ~/.config/kb/config.yaml）")
    parser.add_argument("--input", required=True, help="查询 JSON 文件")
    parser.add_argument("--topk", type=int, default=5, help="query 的 topk（默认 5）")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON")
    args = parser.parse_args()

    try:
        queries = _load_queries(Path(args.input))
        config = load_config(args.config)
        service = KnowledgeBaseService(config)
        try:
            out = evaluate(service, queries, topk=args.topk)
        finally:
            service.close()
    except Exception as exc:  # noqa: BLE001
        print(f"错误: {exc}", file=sys.stderr)
        raise SystemExit(2)

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        _print_human(out)


if __name__ == "__main__":
    main()

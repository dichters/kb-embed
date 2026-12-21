"""LanceDB chunk index and catalog FTS helpers."""

from __future__ import annotations

import math
from pathlib import Path

import lancedb
import pyarrow as pa
from lancedb.index import FTS
from lancedb.rerankers import RRFReranker

CHUNK_TABLE = "chunks"
CATALOG_TABLE = "catalog"
NGRAM_MIN = 2
NGRAM_MAX = 3

CATALOG_SCHEMA = pa.schema(
    [
        pa.field("kb_id", pa.string()),
        pa.field("name", pa.string()),
        pa.field("summary", pa.string()),
        pa.field("search_text", pa.string()),
    ]
)


def _fts_config():
    return FTS(
        base_tokenizer="ngram",
        ngram_min_length=NGRAM_MIN,
        ngram_max_length=NGRAM_MAX,
    )


def build_chunk_index(
    index_path: Path,
    *,
    texts: list[str],
    vectors: list[list[float]],
    embedding_dim: int = 512,
) -> None:
    """Create index.lance with table 'chunks' (FLAT vector search + ngram FTS)."""
    if len(texts) != len(vectors):
        raise ValueError("texts/vectors length mismatch")
    if not texts:
        raise ValueError("cannot build an empty index")

    index_path = Path(index_path)
    db = lancedb.connect(str(index_path))
    schema = pa.schema(
        [
            pa.field("chunk_index", pa.int32()),
            pa.field("vector", pa.list_(pa.float32(), embedding_dim)),
            pa.field("text", pa.string()),
        ]
    )
    data = pa.table(
        {
            "chunk_index": pa.array(range(len(texts)), type=pa.int32()),
            "vector": pa.array(
                vectors, type=pa.list_(pa.float32(), embedding_dim)
            ),
            "text": pa.array(texts, type=pa.string()),
        },
        schema=schema,
    )
    table = db.create_table(CHUNK_TABLE, data=data, mode="overwrite")
    table.create_index("text", config=_fts_config())


def query_chunks(
    index_path: Path,
    *,
    query_text: str,
    query_vector: list[float],
    topk: int = 5,
) -> list[dict]:
    """Hybrid query inside one library: vector + FTS + RRF."""
    db = lancedb.connect(str(index_path))
    table = db.open_table(CHUNK_TABLE)
    rows = (
        table.search(query_type="hybrid")
        .vector(query_vector)
        .text(query_text)
        .rerank(RRFReranker())
        .limit(topk)
        .to_list()
    )
    results: list[dict] = []
    q_norm = math.sqrt(sum(float(x) * float(x) for x in query_vector)) or 1.0
    for row in rows:
        stored_vector = row.get("vector")
        if stored_vector is not None:
            v_norm = math.sqrt(sum(float(x) * float(x) for x in stored_vector)) or 1.0
            dot = sum(
                float(a) * float(b) for a, b in zip(query_vector, stored_vector)
            )
            similarity = max(0.0, min(1.0, dot / (q_norm * v_norm)))
        else:
            similarity = 0.0
        results.append(
            {
                "text": row.get("text", ""),
                "chunk_index": int(row.get("chunk_index", 0)),
                "score": float(row.get("_relevance_score", 0.0)),
                "vector_similarity": float(similarity),
            }
        )
    return results


def fetch_chunk_texts(index_path: Path, chunk_indices: list[int]) -> dict[int, str]:
    """Fetch text for specific chunk indexes from one library."""
    unique = sorted({int(i) for i in chunk_indices})
    if not unique:
        return {}
    db = lancedb.connect(str(index_path))
    table = db.open_table(CHUNK_TABLE)
    where = "chunk_index IN (" + ",".join(str(i) for i in unique) + ")"
    rows = table.search().where(where).limit(len(unique)).to_list()
    return {int(r["chunk_index"]): str(r.get("text", "")) for r in rows}


def fts_raw_score(index_path: Path, query_text: str, chunk_index: int) -> float | None:
    """Return the raw FTS score of one chunk for a query (eval/diagnostics only)."""
    db = lancedb.connect(str(index_path))
    table = db.open_table(CHUNK_TABLE)
    count = table.count_rows()
    if count == 0:
        return None
    rows = (
        table.search(query_text, query_type="fts")
        .limit(max(count, 1))
        .to_list()
    )
    for row in rows:
        if int(row.get("chunk_index", -1)) == int(chunk_index):
            return float(row.get("_score", 0.0))
    return None


def rebuild_catalog(data_dir: Path, records: list[dict]) -> None:
    """Rebuild catalog.lance FTS index from all ready KB records."""
    catalog_dir = Path(data_dir) / "catalog.lance"
    if not records:
        db = lancedb.connect(str(catalog_dir))
        try:
            if db.table_exists([CATALOG_TABLE]):
                db.drop_table(CATALOG_TABLE)
        except Exception:
            pass
        return

    db = lancedb.connect(str(catalog_dir))
    try:
        if db.table_exists([CATALOG_TABLE]):
            db.drop_table(CATALOG_TABLE)
    except Exception:
        pass

    ids = [str(r["kb_id"]) for r in records]
    names = [str(r["name"] or "") for r in records]
    summaries = [str(r["summary"] or "") for r in records]
    search_texts = [f"{n}\n{s}" for n, s in zip(names, summaries)]
    data = pa.table(
        {
            "kb_id": pa.array(ids, type=pa.string()),
            "name": pa.array(names, type=pa.string()),
            "summary": pa.array(summaries, type=pa.string()),
            "search_text": pa.array(search_texts, type=pa.string()),
        },
        schema=CATALOG_SCHEMA,
    )
    table = db.create_table(CATALOG_TABLE, data=data, mode="overwrite")
    table.create_index("search_text", config=_fts_config())


def search_catalog(data_dir: Path, query: str) -> list[dict]:
    """FTS search over ready KB name+summary."""
    catalog_dir = Path(data_dir) / "catalog.lance"
    if not catalog_dir.exists():
        return []
    try:
        db = lancedb.connect(str(catalog_dir))
        if not db.table_exists([CATALOG_TABLE]):
            return []
        table = db.open_table(CATALOG_TABLE)
        count = table.count_rows()
        if count == 0:
            return []
        rows = (
            table.search(query, query_type="fts")
            .limit(max(count, 1))
            .to_list()
        )
    except Exception:
        return []

    results = [
        {
            "kb_id": str(r["kb_id"]),
            "name": str(r["name"]),
            "summary": str(r["summary"]),
            "score": float(r.get("_score", 0.0)),
        }
        for r in rows
    ]
    results.sort(key=lambda r: r["score"], reverse=True)
    return results

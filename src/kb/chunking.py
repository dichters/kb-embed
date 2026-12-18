"""Two-step Chinese text chunking (two-step-overlap-v2).

First round (sentence-level short chunks, no overlap):
  - split into paragraphs by blank lines (or single newlines if no blank line)
  - split sentences by Chinese/English sentence punctuation
  - glue short sentences rightwards while the total stays <= step1_max
  - hard-cut sentences longer than step1_max; no gluing across paragraphs

Second round (sliding window, with overlap):
  - accumulate short chunks until the total **first exceeds** step2_window
    (the triggering short chunk is kept in the chunk, so size may exceed window)
  - next chunk starts at end - step2_backoff short chunks (at least advance 1)
"""

from __future__ import annotations

import re

STEP1_MAX = 20
STEP2_WINDOW = 120
STEP2_BACKOFF = 2

__all__ = ["chunk_text", "build_short_chunks", "merge_chunks", "split_sentences"]


def split_sentences(text: str) -> list[str]:
    """Split by Chinese/English sentence-ending punctuation, keeping punctuation."""
    parts = re.split(r"(?<=[。！？；.!?;])", text)
    return [p.strip() for p in parts if p.strip()]


def build_short_chunks(text: str, max_size: int = STEP1_MAX) -> list[str]:
    """First round: paragraphs -> sentences -> short chunks (no overlap)."""
    if max_size < 1:
        raise ValueError("max_size must be >= 1")

    if re.search(r"\n\s*\n", text):
        paragraphs = re.split(r"\n\s*\n", text)
    else:
        paragraphs = re.split(r"\n", text)

    short_chunks: list[str] = []
    for para in paragraphs:
        para = para.strip()
        if not para:
            continue
        buf = ""
        for sentence in split_sentences(para):
            if len(sentence) > max_size:
                if buf:
                    short_chunks.append(buf)
                    buf = ""
                pieces = [sentence[i : i + max_size] for i in range(0, len(sentence), max_size)]
                short_chunks.extend(pieces[:-1])
                buf = pieces[-1]
            elif len(buf) + len(sentence) <= max_size:
                buf += sentence
            else:
                if buf:
                    short_chunks.append(buf)
                buf = sentence
        if buf:
            short_chunks.append(buf)
    return short_chunks


def merge_chunks(
    short_chunks: list[str],
    window: int = STEP2_WINDOW,
    backoff: int = STEP2_BACKOFF,
) -> list[dict]:
    """Second round: block-level sliding window (overlapping)."""
    if window < 1:
        raise ValueError("window must be >= 1")
    if backoff < 0:
        raise ValueError("backoff must be >= 0")

    final_chunks: list[dict] = []
    i = 0
    n = len(short_chunks)
    while i < n:
        buf = ""
        j = i
        while j < n:
            buf += short_chunks[j]
            j += 1
            if len(buf) > window:
                break
        final_chunks.append(
            {
                "text": buf,
                "size": len(buf),
                "start_index": i,
                "end_index": j,
            }
        )
        if j >= n:
            break
        i = max(j - backoff, i + 1)
    return final_chunks


def chunk_text(
    text: str,
    step1_max: int = STEP1_MAX,
    step2_window: int = STEP2_WINDOW,
    step2_backoff: int = STEP2_BACKOFF,
) -> list[dict]:
    """Run both steps and return final chunks."""
    short_chunks = build_short_chunks(text, step1_max)
    return merge_chunks(short_chunks, step2_window, step2_backoff)

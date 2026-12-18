from kb.chunking import (
    build_short_chunks,
    chunk_text,
    merge_chunks,
    split_sentences,
)


def test_first_round_glues_short_sentences_under_limit():
    text = "一二三四五六七八。甲乙丙丁戊己庚辛。子丑寅卯辰巳午未。"
    chunks = build_short_chunks(text, max_size=20)
    assert [len(c) for c in chunks] == [18, 9]
    assert chunks[0] == "一二三四五六七八。甲乙丙丁戊己庚辛。"


def test_first_round_does_not_glue_across_paragraphs():
    text = "一二三四五六七八。\n\n甲乙丙丁戊己庚辛。"
    chunks = build_short_chunks(text, max_size=20)
    assert [len(c) for c in chunks] == [9, 9]


def test_first_round_hard_cuts_long_sentence():
    text = "一" * 45 + "。"
    chunks = build_short_chunks(text, max_size=20)
    assert [len(c) for c in chunks] == [20, 20, 6]


def test_first_round_keeps_numeric_and_marker_lines():
    text = "123\n【标题】"
    chunks = build_short_chunks(text, max_size=20)
    assert chunks == ["123", "【标题】"]


def test_second_round_stops_after_first_exceed():
    short = ["a" * 50, "b" * 50, "c" * 50]
    chunks = merge_chunks(short, window=120, backoff=2)
    assert len(chunks) == 1
    assert chunks[0]["size"] == 150
    assert chunks[0]["start_index"] == 0
    assert chunks[0]["end_index"] == 3


def test_second_round_overlap_backoff():
    short = ["a" * 50, "b" * 50, "c" * 50, "d" * 50, "e" * 50]
    chunks = merge_chunks(short, window=120, backoff=2)
    assert [c["size"] for c in chunks] == [150, 150, 150]
    assert [c["start_index"] for c in chunks] == [0, 1, 2]
    assert [c["end_index"] for c in chunks] == [3, 4, 5]


def test_blank_line_detection_and_empty_input():
    assert chunk_text("") == []
    chunks = chunk_text("第一段第一句。第一段第二句。\n第一段第三句。\n\n第二段第一句。")
    assert chunks
    assert "第二段第一句" in chunks[-1]["text"]


def test_parameters_are_configurable():
    chunks = chunk_text("abcdefghij", step1_max=4, step2_window=6, step2_backoff=0)
    assert chunks
    assert all("text" in c and c["size"] == len(c["text"]) for c in chunks)


def test_split_sentences_keeps_punctuation():
    assert split_sentences("你好。世界！") == ["你好。", "世界！"]

from knowledgebase.chunking import chunk_text


def test_short_text_single_chunk():
    chunks = chunk_text("hello\nworld", "NB > Sec > Page")
    assert chunks == ["NB > Sec > Page\n\nhello\nworld"]


def test_long_text_splits_with_header_and_overlap():
    text = "\n".join(f"line {i} " + "x" * 50 for i in range(200))
    chunks = chunk_text(text, "H", max_chars=500, overlap=120)
    assert len(chunks) > 10
    assert all(c.startswith("H\n\n") for c in chunks)
    assert all(len(c) <= 500 + len("H\n\n") + 60 for c in chunks)
    # consecutive chunks share at least one line (overlap)
    first_lines = set(chunks[0].splitlines())
    assert first_lines & set(chunks[1].splitlines()) - {"H", ""}


def test_very_long_line_is_hard_split():
    chunks = chunk_text("y" * 5000, "H", max_chars=1000, overlap=100)
    assert len(chunks) >= 5
    assert all(len(c) <= 1000 + 3 for c in chunks)


def test_empty_text_still_returns_header():
    assert chunk_text("", "H") == ["H"]


def test_strip_thinking_across_pieces():
    from knowledgebase.embeddings import strip_thinking

    pieces = ["<thi", "nk>reasoning ", "here</th", "ink>\n\nHello", " <", "b>world"]
    assert "".join(strip_thinking(iter(pieces))) == "Hello <b>world"
    assert "".join(strip_thinking(iter(["\n\n  plain answer"]))) == "plain answer"

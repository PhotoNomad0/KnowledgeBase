from knowledgebase.markdown import page_to_markdown, safe_filename, save_page

PAGE = {
    "id": 7, "title": "Router setup", "notebook": "Computer", "section_group": "Networking", "section": "Asus",
    "created": "", "modified": "2026-01-02 10:00:00",
    "text": "Intro line\nSteps:\n  first\n    detail\n  second\n# not a heading\n| a | b |\n| 1 | 2 | 3 |\nAfter",
}


def test_page_to_markdown_structure():
    md = page_to_markdown(PAGE)
    assert md.startswith("# Router setup\n\n*Computer > Networking > Asus*  \nmodified: 2026-01-02 10:00:00\n")
    assert "Steps:\n\n- first\n  - detail\n- second\n\n\\# not a heading" in md
    assert "| a | b |  |\n| --- | --- | --- |\n| 1 | 2 | 3 |\n\nAfter" in md


def test_safe_filename_and_save(tmp_path):
    assert safe_filename('a/b: "c"?', 3) == "a b c [3].md"
    out = save_page(PAGE, tmp_path / "notes")
    assert out == tmp_path / "notes" / "Router setup [7].md"
    assert out.read_text().startswith("# Router setup")
    assert save_page(PAGE, tmp_path / "x.md") == tmp_path / "x.md"


def test_save_chat(tmp_path):
    from datetime import datetime
    from types import SimpleNamespace

    from knowledgebase.markdown import save_chat

    hit = SimpleNamespace(page_id=7, path="Computer > AI > Models")
    session = [("which  models?\n", "Qwen and gemma.\n", [hit]), ("thanks", "", [])]
    dest = save_chat(session, "qwen3", datetime(2026, 12, 17, 9, 5), tmp_path)
    assert dest.name == "Chat 2026-12-17 0905.md"
    md = dest.read_text()
    assert "# Chat with notes, 2026-12-17 09:05" in md
    assert "## which models?\n\nQwen and gemma.\n\n**Sources:**\n\n- [7] Computer > AI > Models" in md
    assert "## thanks\n\n*(no answer)*" in md
    assert save_chat(session, "m", datetime.now(), tmp_path / "sub" / "x.md").name == "x.md"

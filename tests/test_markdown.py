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

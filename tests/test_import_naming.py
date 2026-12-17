from pathlib import Path

import pytest

from knowledgebase.onenote.extract import SectionFile, notebook_name_for, strip_date
from knowledgebase.store import Store


@pytest.mark.parametrize(
    "name,expected",
    [
        ("Computer 20261112", "Computer"),
        ("Computer_2026-11-12", "Computer"),
        ("Computer (11-12-2026)", "Computer"),
        ("Computer - 2026.11.12", "Computer"),
        ("Computer 2026-11-12T09-30-00", "Computer"),
        ("Windows 10", "Windows 10"),
        ("Invoice 12345678", "Invoice 12345678"),  # not a valid date
        ("Notes 2026", "Notes 2026"),
        ("20261112", "20261112"),  # nothing left: keep the name
    ],
)
def test_strip_date(name, expected):
    assert strip_date(name) == expected


def test_notebook_name_for(tmp_path):
    d = tmp_path / "Computer 20261112"
    d.mkdir()
    assert notebook_name_for(d) == "Computer 20261112"
    assert notebook_name_for(d, strip_dates=True) == "Computer"
    pkg = tmp_path / "Work 2026-01-05.onepkg"
    pkg.write_bytes(b"")
    assert notebook_name_for(pkg, strip_dates=True) == "Work"


def test_source_key_ignores_file_location():
    a = SectionFile(Path("/x/Computer/Mac/Tips.one"), "Computer", "Mac", "Tips")
    b = SectionFile(Path("/y/Computer 20261112/Mac/Tips.one"), "Computer", "Mac", "Tips")
    assert a.source_key == b.source_key == "Computer/Mac/Tips"


def test_migrates_v1_keys_and_drops_duplicate_copies(tmp_path):
    db = tmp_path / "kb.sqlite"
    s = Store(db)
    s.db.execute("DELETE FROM meta WHERE key='key_version'")  # pretend v1
    for i, (folder, ts) in enumerate([("/old/Computer", "2026-01-01"), ("/new/Computer", "2026-02-01")]):
        src = f"{folder}/Mac/Tips.one"
        s.upsert_page(
            {"page_key": f"{src}#space-1", "source_key": src, "notebook": "Computer", "section_group": "Mac",
             "section": "Tips", "title": f"copy {i}", "text": "t", "created": "", "modified": "",
             "content_hash": "h"},
            ["chunk"],
        )
        s.db.execute("UPDATE pages SET imported_at = ? WHERE page_key = ?", (ts, f"{src}#space-1"))
    s.db.commit()
    s.close()

    s = Store(db)
    rows = s.db.execute("SELECT page_key, source_key, title FROM pages").fetchall()
    assert [tuple(r) for r in rows] == [("Computer/Mac/Tips#space-1", "Computer/Mac/Tips", "copy 1")]
    assert s.stats()["chunks"] == 1
    assert s.delete_notebook("Computer") == 1 and s.stats()["pages"] == 0


def test_date_in_name():
    from knowledgebase.onenote.extract import date_in_name

    assert date_in_name("Computer 20261112") == (2026, 11, 12)
    assert date_in_name("Computer (11-12-2026)") == (2026, 11, 12)
    assert date_in_name("Computer 25.12.26") == (2026, 12, 25)
    assert date_in_name("Windows 10") is None
    assert date_in_name("Computer") is None


def test_find_notebooks_picks_newest_export(tmp_path):
    from knowledgebase.onenote.extract import find_notebooks

    for d in ("Computer 20250101", "Computer 20261112", "Recipes 20260831", "Work-older 20240214", "empty"):
        (tmp_path / d).mkdir()
    for d in ("Computer 20250101", "Computer 20261112", "Recipes 20260831", "Work-older 20240214"):
        (tmp_path / d / "S.one").write_bytes(b"")
    (tmp_path / "notes.txt").write_text("x")

    to_import, skipped = find_notebooks(tmp_path)
    assert [(e.path.name, e.name) for e in to_import] == [
        ("Computer 20261112", "Computer"),
        ("Recipes 20260831", "Recipes"),
        ("Work-older 20240214", "Work-older"),
    ]
    assert [e.path.name for e in skipped] == ["Computer 20250101"]

    kept, skipped = find_notebooks(tmp_path, strip_dates=False)
    assert len(kept) == 4 and not skipped

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from knowledgebase import ingest
from knowledgebase.config import Settings
from knowledgebase.documents import parse_markdown, parse_pdf
from knowledgebase.markdown import page_to_markdown
from knowledgebase.onenote.extract import iter_one_files, notebook_name_for
from knowledgebase.store import Store


def make_pdf(path, *texts):
    w = PdfWriter()
    for text in texts:
        page = w.add_blank_page(300, 300)
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 20 200 Td ({text}) Tj ET".encode())
        page[NameObject("/Contents")] = w._add_object(stream)
    w.write(path)


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "embed_missing", lambda *a, **k: 0)  # no LM Studio in tests
    s = Store(tmp_path / "kb.sqlite")
    yield s
    s.close()


@pytest.mark.parametrize(
    "text,title",
    [
        ("# Router setup #\n\nbody", "Router setup"),
        ('---\ntags: [a]\ntitle: "From front matter"\n---\n# Heading', "From front matter"),
        ("---\ntags: [a]\n---\n# Heading", "Heading"),
        ("```sh\n# a comment\n```\n# Real", "Real"),
        ("## Only a subheading", "file"),
        ("\ufeff# With BOM", "With BOM"),
    ],
)
def test_markdown_title(tmp_path, text, title):
    f = tmp_path / "file.md"
    f.write_text(text, encoding="utf-8")
    assert parse_markdown(f)[0].title == title


def test_pdf_pages(tmp_path):
    f = tmp_path / "Manual.pdf"
    make_pdf(f, "reset button", "", "firmware update")
    assert [(p.space, p.title, p.text) for p in parse_pdf(f)] == [
        ("p1", "Manual, p. 1", "reset button"),
        ("p3", "Manual, p. 3", "firmware update"),
    ]
    make_pdf(f, "")
    with pytest.raises(ValueError, match="no text"):
        parse_pdf(f)


def test_finds_documents(tmp_path):
    root = tmp_path / "Notes"
    for rel in ("Tips.one", "Tips.md", "sub/B.PDF", "sub/c.txt", ".obsidian/x.md", "node_modules/p/README.md"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(b"")
    assert sorted(s.source_key for s in iter_one_files(root)) == ["Notes/Tips", "Notes/Tips.md", "Notes/sub/B.PDF"]
    # a single file maps onto the same page as when its folder is imported
    assert notebook_name_for(root / "Tips.md") == "Notes"
    assert [s.source_key for s in iter_one_files(root / "Tips.md")] == ["Notes/Tips.md"]


def test_import_update_and_remove(tmp_path, store):
    root = tmp_path / "Notes"
    root.mkdir()
    (root / "a.md").write_text("# Alpha\n\n- one\n")
    make_pdf(root / "Manual.pdf", "reset button", "firmware update")
    run = lambda p: ingest.import_path(p, store, Settings())  # noqa: E731

    rep = run(root)
    assert (rep.sections, rep.pages_added, rep.errors) == (2, 3, [])
    hit = store.search("firmware")[0]
    assert hit.path == "Notes > Manual.pdf > Manual, p. 2"
    assert page_to_markdown(store.get_page(store.search("alpha")[0].page_id)) == "# Alpha\n\n- one\n"

    assert run(root).pages_unchanged == 3
    (root / "a.md").write_text("# Alpha\n\n- two\n")
    rep = run(root / "a.md")  # single file: the rest of the notebook stays
    assert (rep.pages_updated, rep.pages_removed) == (1, 0)

    (root / "Manual.pdf").write_bytes(b"broken")  # unreadable now: keep what was imported
    rep = run(root)
    assert len(rep.errors) == 1 and rep.pages_removed == 0
    (root / "Manual.pdf").unlink()
    assert run(root).pages_removed == 2

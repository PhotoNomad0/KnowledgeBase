from knowledgebase.store import Store, fts_query


def _meta(key, title, text, notebook="NB"):
    return {
        "page_key": key, "source_key": "src", "notebook": notebook, "section_group": "",
        "section": "Sec", "title": title, "text": text, "created": "", "modified": "", "content_hash": key,
    }


def test_fts_query_drops_stopwords_and_quotes():
    assert fts_query("which router is best?") == '"router"'
    assert fts_query("the") == '"the"'  # all stopwords: keep them rather than return nothing
    assert fts_query('a "quoted" (thing)') == '"quoted" OR "thing"'


def test_upsert_search_and_replace(tmp_path):
    s = Store(tmp_path / "kb.sqlite")
    ids = s.upsert_page(_meta("p1", "Router setup", "Configure the wifi router firmware"), ["router firmware"])
    s.upsert_page(_meta("p2", "Mac tips", "Show hidden files in Finder"), ["finder hidden files"])
    s.add_embeddings(ids, [[1.0, 0.0, 0.0]])

    hits = s.search("router")
    assert [h.title for h in hits] == ["Router setup"]

    # vector-only match: query words absent, vector close to p1
    hits = s.search("zzz", vec=[0.9, 0.1, 0.0])
    assert hits and hits[0].title == "Router setup"

    # replacing a page removes its old chunks from both indexes
    s.upsert_page(_meta("p1", "Router setup", "new"), ["totally different words"])
    assert s.search("firmware") == []
    assert s.search("zzz", vec=[1.0, 0.0, 0.0]) == []
    assert s.stats()["pages"] == 2


def test_delete_and_notebook_filter(tmp_path):
    s = Store(tmp_path / "kb.sqlite")
    s.upsert_page(_meta("a", "Alpha", "x", notebook="Work"), ["shared keyword"])
    s.upsert_page(_meta("b", "Beta", "x", notebook="Home"), ["shared keyword"])
    assert {h.title for h in s.search("shared")} == {"Alpha", "Beta"}
    assert [h.title for h in s.search("shared", notebook="home")] == ["Beta"]
    pid = s.page_hashes("src")["a"][0]
    s.delete_pages([pid])
    assert [h.title for h in s.search("shared")] == ["Beta"]


def test_embedding_dimension_change_is_rejected(tmp_path):
    import pytest

    s = Store(tmp_path / "kb.sqlite")
    ids = s.upsert_page(_meta("a", "A", "x"), ["one", "two"])
    s.add_embeddings(ids[:1], [[0.1, 0.2]])
    with pytest.raises(RuntimeError, match="reset-embeddings"):
        s.add_embeddings(ids[1:], [[0.1, 0.2, 0.3]])
    s.reset_embeddings()
    s.add_embeddings(ids, [[0.1, 0.2, 0.3], [0.3, 0.2, 0.1]])
    assert s.stats()["embedded"] == 2


def test_search_per_page(tmp_path):
    from knowledgebase.store import Store

    s = Store(tmp_path / "kb.sqlite")
    meta = dict(page_key="k#1", source_key="k", notebook="N", section_group="", section="S", title="Melons",
                text="", created=None, modified=None, content_hash="h")
    s.upsert_page(meta, ["H\n\nwatermelon sugar baby", "H\n\nwatermelon orangeglo", "H\n\nwatermelon notes"])
    assert len(s.search("watermelon", limit=10)) == 1
    hits = s.search("watermelon", limit=10, per_page=2)
    assert len(hits) == 2 and {h.page_id for h in hits} == {hits[0].page_id}
    assert all(isinstance(h.ord, int) for h in hits)


def test_embedding_model_recorded_and_enforced(tmp_path):
    import pytest

    from knowledgebase.store import LEGACY_EMBEDDING_MODEL

    s = Store(tmp_path / "kb.sqlite")
    ids = s.upsert_page(_meta("p1", "T", "x"), ["a", "b"])
    assert s.embedding_model is None
    s.add_embeddings(ids[:1], [[1.0, 0.0]], "model-a")
    assert s.embedding_model == "model-a"
    with pytest.raises(RuntimeError, match="reset-embeddings"):
        s.add_embeddings(ids[1:], [[0.0, 1.0]], "model-b")  # same size, different model
    s.reset_embeddings()
    assert s.embedding_model is None
    s.add_embeddings(ids, [[1.0, 0.0], [0.0, 1.0]], "model-b")
    assert s.embedding_model == "model-b"

    # vectors from before the model name was recorded came from the old default
    s.db.execute("DELETE FROM meta WHERE key='embedding_model'")
    assert s.embedding_model == LEGACY_EMBEDDING_MODEL

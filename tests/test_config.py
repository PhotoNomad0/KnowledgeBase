import pytest

from knowledgebase.config import Settings, load_user_config, normalize_url, save_user_config


@pytest.mark.parametrize(
    "given, expected",
    [
        ("192.168.1.20", "http://192.168.1.20:1234/v1"),
        ("pc.local:5000", "http://pc.local:5000/v1"),
        ("http://pc:1234/v1/", "http://pc:1234/v1"),
        ("https://lm.example.com/v1", "https://lm.example.com/v1"),
        ("", ""),
    ],
)
def test_normalize_url(given, expected):
    assert normalize_url(given) == expected


def test_config_file_saves_and_beats_env(tmp_path, monkeypatch):
    monkeypatch.setenv("KB_CONFIG", str(tmp_path / "cfg" / "config.json"))
    monkeypatch.setenv("KB_THINKING", "true")
    assert Settings().thinking is True

    save_user_config(thinking=False, lmstudio_url="http://10.0.0.5:1234/v1")
    s = Settings()
    assert s.thinking is False  # saved choice wins over the env var
    assert s.lmstudio_url == s.embeddings_url == "http://10.0.0.5:1234/v1"
    assert s.with_changes(lmstudio_url="other").lmstudio_url == "http://other:1234/v1"

    save_user_config(thinking=None)
    assert load_user_config() == {"lmstudio_url": "http://10.0.0.5:1234/v1"}
    with pytest.raises(KeyError):
        save_user_config(db_path="/x")  # only the listed keys are saved


def test_embedding_prefixes():
    from knowledgebase.embeddings import embedding_prefixes

    assert embedding_prefixes("text-embedding-nomic-embed-text-v1.5") == ("search_query: ", "search_document: ")
    q, d = embedding_prefixes("text-embedding-qwen3-embedding-0.6b")
    assert q.startswith("Instruct:") and q.endswith("Query:") and d == ""
    assert embedding_prefixes("some-other-model") == ("", "")

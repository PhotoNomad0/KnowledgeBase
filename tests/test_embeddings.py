import io
import urllib.error
from types import SimpleNamespace

import pytest

from knowledgebase.config import Settings
from knowledgebase.embeddings import LMStudio

KEY = "text-embedding-test"


@pytest.fixture
def lm(monkeypatch):
    """An LMStudio whose servers are faked; ``calls`` records REST and embedding requests in order."""
    lm = LMStudio(Settings(lmstudio_url="chat-pc", embedding_url="embed-pc", embedding_model=KEY))
    lm.calls, lm.server = [], {KEY: False}

    def rest(method, path, url="", **kw):
        lm.calls.append((method, path, url))
        if method == "POST":
            lm.server[kw["json"]["model"]] = True
            return {}
        return {"models": [{"key": k, "type": "embedding", "loaded_instances": [{}] if on else []}
                           for k, on in lm.server.items()]}

    def create(model, input):  # noqa: A002
        lm.calls.append("embed")
        return SimpleNamespace(data=[SimpleNamespace(index=i, embedding=[1.0]) for i in range(len(input))])

    monkeypatch.setattr(lm, "_rest", rest)
    lm.embed_client = SimpleNamespace(embeddings=SimpleNamespace(create=create))
    return lm


URL = "http://embed-pc:1234/v1"
LIST, LOAD = ("GET", "models", URL), ("POST", "models/load", URL)


def test_loads_embedding_model_on_the_embedding_server(lm):
    assert lm.embed_query("q") == [1.0]
    assert lm.calls == [LIST, LOAD, "embed"]
    lm.calls.clear()
    lm.embed_query("q")  # loaded now
    assert lm.calls == [LIST, "embed"]
    lm.server[KEY] = False  # unloaded while we keep running
    lm.calls.clear()
    lm.embed_query("q")
    assert LOAD in lm.calls


def test_unlisted_model_is_left_to_the_server(lm):
    lm.server = {"other": False}
    lm.embed_query("q")
    assert lm.calls == [LIST, "embed"]


def test_load_failure_and_unreachable_server(lm, monkeypatch):
    rest = lm._rest

    def failing(method, path, url="", **kw):
        if method == "POST":
            raise urllib.error.HTTPError(url, 500, "Server Error", {}, io.BytesIO(b"out of memory"))
        return rest(method, path, url, **kw)

    monkeypatch.setattr(lm, "_rest", failing)
    with pytest.raises(RuntimeError, match="out of memory"):
        lm.embed_query("q")

    def down(*a, **k):
        raise ConnectionError("can't reach")

    monkeypatch.setattr(lm, "_rest", down)
    with pytest.raises(ConnectionError):
        lm.embed_query("q")
    assert "embed" not in lm.calls


def test_reloads_chat_model_before_each_request(lm):
    chat_url = "http://chat-pc:1234/v1"
    lm.cfg = lm.cfg.with_changes(chat_model="chat-llm")
    lm.server = {"chat-llm": True}

    def create(**args):
        lm.calls.append(("chat", args["model"]))
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="hi"))])

    lm.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    assert lm.chat([{"role": "user", "content": "q"}]) == "hi"
    assert lm.calls == [("GET", "models", ""), ("chat", "chat-llm")]
    lm.server["chat-llm"] = False  # unloaded mid-session
    lm.calls.clear()
    lm.chat([{"role": "user", "content": "q"}])
    assert lm.calls == [("GET", "models", ""), ("POST", "models/load", chat_url), ("chat", "chat-llm")]

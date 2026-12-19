"""Embeddings and chat through LM Studio's OpenAI-compatible server."""

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass

import json
import urllib.error
import urllib.request
from openai import BadRequestError, OpenAI, Timeout

from .config import Settings, settings as default_settings


@dataclass
class ModelInfo:
    key: str
    type: str  # "llm" or "embedding"
    loaded: bool
    size_bytes: int = 0
    params: str = ""
    context_length: int | None = None  # of the loaded instance, if loaded


QWEN3_QUERY = "Instruct: Given a question, retrieve personal notes that answer it\nQuery:"


def embedding_prefixes(model: str) -> tuple[str, str]:
    """(query prefix, document prefix) the model was trained with; retrieval is worse without them."""
    m = model.lower()
    if "nomic" in m:
        return "search_query: ", "search_document: "
    if "qwen3" in m and "embed" in m:  # instruction on queries only
        return QWEN3_QUERY, ""
    if "embeddinggemma" in m:
        return "task: search result | query: ", "title: none | text: "
    return "", ""


class LMStudio:
    """Talks to LM Studio. Chat and embeddings may live on different servers (other PCs)."""

    def __init__(self, cfg: Settings = default_settings):
        self.cfg = cfg
        # short connect timeout: the server may be another PC that is switched off
        timeout = Timeout(120, connect=5)
        self.client = OpenAI(base_url=cfg.lmstudio_url, api_key=cfg.lmstudio_api_key, timeout=timeout, max_retries=1)
        self.embed_client = (
            self.client
            if cfg.embeddings_url == cfg.lmstudio_url
            else OpenAI(base_url=cfg.embeddings_url, api_key=cfg.lmstudio_api_key, timeout=timeout, max_retries=1)
        )

    # --- model management (LM Studio REST API, /api/v1 next to the OpenAI-compatible /v1) ---

    def _rest(self, method: str, path: str, url: str = "", **kw) -> dict:
        root = (url or self.cfg.lmstudio_url).rstrip("/").removesuffix("/v1")
        body = json.dumps(kw["json"]).encode() if "json" in kw else None
        req = urllib.request.Request(
            f"{root}/api/v1/{path}",
            data=body,
            method=method,
            headers={"Authorization": f"Bearer {self.cfg.lmstudio_api_key}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=kw.get("timeout", 10)) as r:  # noqa: S310 - user-configured URL
                return json.loads(r.read())
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, TimeoutError) as e:
            reason = getattr(e, "reason", e)
            raise ConnectionError(f"can't reach LM Studio at {root} ({reason})") from None

    def list_models(self, embeddings: bool = False) -> list[ModelInfo]:
        """All models on the server (downloaded or loaded). Older servers only report loaded ones.

        ``embeddings`` asks the embedding server, which may be a different PC."""
        url, client = (self.cfg.embeddings_url, self.embed_client) if embeddings else ("", self.client)
        try:
            models = [
                ModelInfo(
                    key=m["key"],
                    type=m.get("type", "llm"),
                    loaded=bool(m.get("loaded_instances")),
                    size_bytes=m.get("size_bytes") or 0,
                    params=m.get("params_string") or "",
                    context_length=(m.get("loaded_instances") or [{}])[0].get("config", {}).get("context_length"),
                )
                for m in self._rest("GET", "models", url)["models"]
            ]
        except (urllib.error.HTTPError, KeyError, ValueError):  # older server without /api/v1: loaded models only
            models = [
                ModelInfo(m.id, "embedding" if "embed" in m.id.lower() else "llm", True)
                for m in client.models.list().data
            ]
        return sorted(models, key=lambda m: m.key.lower())  # stable numbering for `/model N`

    def context_length(self, key: str, default: int = 4096) -> int:
        """Context window of the loaded model (LM Studio truncates prompts that don't fit)."""
        try:
            for m in self.list_models():
                if m.key == key and m.context_length:
                    return m.context_length
        except Exception:  # noqa: BLE001 - unknown: assume a small window
            pass
        return default

    def load_model(self, key: str) -> None:
        """Load a model on the server (no-op if it is loaded already)."""
        if any(m.key == key and m.loaded for m in self.list_models()):
            return
        self._rest("POST", "models/load", json={"model": key}, timeout=600)

    def _ensure_loaded(self, key: str, embeddings: bool) -> None:
        """Load ``key`` on its server (chat or embedding) if it is downloaded but not loaded."""
        url = self.cfg.embeddings_url if embeddings else self.cfg.lmstudio_url
        try:
            models = self.list_models(embeddings=embeddings)
        except ConnectionError:
            raise
        except Exception:  # noqa: BLE001 - can't tell (not LM Studio?): let the request decide
            return
        if not any(m.key == key and not m.loaded for m in models):
            return  # loaded, or a name this server doesn't list
        try:
            self._rest("POST", "models/load", url, json={"model": key}, timeout=600)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            raise RuntimeError(f"LM Studio couldn't load {key}: {e} {detail}".rstrip()) from None

    def ensure_embedding_model(self) -> None:
        """Load the embedding model on its server if it is downloaded but not loaded."""
        self._ensure_loaded(self.cfg.embedding_model, embeddings=True)

    def ensure_chat_model(self) -> str:
        """The chat model, loaded on the chat server first if it was unloaded (idle TTL, by hand)."""
        model = self.chat_model()
        self._ensure_loaded(model, embeddings=False)
        return model

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        self.ensure_embedding_model()  # every time: long-running processes (MCP, chat) can outlive a loaded model
        out: list[list[float]] = []
        b = self.cfg.embed_batch
        for i in range(0, len(texts), b):
            resp = self.embed_client.embeddings.create(model=self.cfg.embedding_model, input=list(texts[i : i + b]))
            out.extend(d.embedding for d in sorted(resp.data, key=lambda d: d.index))
        return out

    def embed_query(self, text: str) -> list[float]:
        return self.embed([embedding_prefixes(self.cfg.embedding_model)[0] + text])[0]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        prefix = embedding_prefixes(self.cfg.embedding_model)[1]
        return self.embed([prefix + t for t in texts])

    def chat_model(self) -> str:
        if self.cfg.chat_model:
            return self.cfg.chat_model
        for m in self.client.models.list().data:
            if "embed" not in m.id.lower():
                return m.id
        raise RuntimeError(
            f"No chat model loaded in LM Studio at {self.cfg.lmstudio_url} (load one, or pick one with `kb models`)"
        )

    def _create(self, messages: list[dict], thinking: bool, **kw):
        """Chat completion; thinking=False asks reasoning models to skip their reasoning step."""
        # every time: a long chat can outlive the loaded model
        args = dict(model=self.ensure_chat_model(), messages=messages, temperature=0.2, **kw)
        if thinking:
            return self.client.chat.completions.create(**args)
        try:
            return self.client.chat.completions.create(**args, reasoning_effort="none")
        except BadRequestError:
            # server doesn't accept reasoning_effort: fall back to the Qwen-style soft switch
            msgs = [*messages[:-1], {**messages[-1], "content": messages[-1]["content"] + " /no_think"}]
            return self.client.chat.completions.create(**{**args, "messages": msgs})

    def chat(self, messages: list[dict], thinking: bool = True) -> str:
        resp = self._create(messages, thinking)
        return "".join(strip_thinking(iter([resp.choices[0].message.content or ""])))

    def chat_stream(
        self, messages: list[dict], thinking: bool = True, on_reasoning: Callable[[], None] | None = None
    ) -> Iterator[str]:
        """Yield the reply in pieces as it is generated; on_reasoning is called for each reasoning token."""
        stream = self._create(messages, thinking, stream=True)

        def pieces() -> Iterator[str]:
            for e in stream:
                if not e.choices:
                    continue
                delta = e.choices[0].delta
                extra = delta.model_extra or {}
                if on_reasoning and (extra.get("reasoning_content") or extra.get("reasoning")):
                    on_reasoning()
                if delta.content:
                    yield delta.content

        yield from strip_thinking(pieces())


def strip_thinking(pieces: Iterator[str]) -> Iterator[str]:
    """Drop <think>...</think> blocks (reasoning models) and leading whitespace from a token stream."""
    buf, thinking, started = "", False, False
    for piece in pieces:
        buf += piece
        out = ""
        while buf:
            if thinking:
                end = buf.find("</think>")
                if end < 0:
                    buf = buf[-len("</think>"):]  # keep a possible partial closing tag
                    break
                buf, thinking = buf[end + len("</think>"):], False
            else:
                start = buf.find("<think>")
                if start >= 0:
                    out, buf, thinking = out + buf[:start], buf[start + len("<think>"):], True
                    continue
                # hold back a possible partial "<think>" at the end
                cut = next((i for i in range(1, len("<think>")) if buf.endswith("<think>"[:i])), 0)
                out, buf = out + buf[: len(buf) - cut], buf[len(buf) - cut:]
                break
        if not started:
            out = out.lstrip()
            started = bool(out)
        if out:
            yield out
    if buf and not thinking:
        yield buf.lstrip() if not started else buf

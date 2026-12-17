"""Embeddings and chat through LM Studio's OpenAI-compatible server."""

from collections.abc import Callable, Iterator, Sequence

from openai import BadRequestError, OpenAI

from .config import Settings, settings as default_settings


class LMStudio:
    def __init__(self, cfg: Settings = default_settings):
        self.cfg = cfg
        self.client = OpenAI(base_url=cfg.lmstudio_url, api_key=cfg.lmstudio_api_key, timeout=120)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        out: list[list[float]] = []
        b = self.cfg.embed_batch
        for i in range(0, len(texts), b):
            resp = self.client.embeddings.create(model=self.cfg.embedding_model, input=list(texts[i : i + b]))
            out.extend(d.embedding for d in sorted(resp.data, key=lambda d: d.index))
        return out

    def embed_query(self, text: str) -> list[float]:
        # nomic-style models expect task prefixes; harmless for others
        prefix = "search_query: " if "nomic" in self.cfg.embedding_model else ""
        return self.embed([prefix + text])[0]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        prefix = "search_document: " if "nomic" in self.cfg.embedding_model else ""
        return self.embed([prefix + t for t in texts])

    def chat_model(self) -> str:
        if self.cfg.chat_model:
            return self.cfg.chat_model
        for m in self.client.models.list().data:
            if "embed" not in m.id.lower():
                return m.id
        raise RuntimeError("No chat model loaded in LM Studio (set KB_CHAT_MODEL or load one)")

    def _create(self, messages: list[dict], thinking: bool, **kw):
        """Chat completion; thinking=False asks reasoning models to skip their reasoning step."""
        args = dict(model=self.chat_model(), messages=messages, temperature=0.2, **kw)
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

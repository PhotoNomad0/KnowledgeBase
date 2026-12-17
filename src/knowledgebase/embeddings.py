"""Embeddings and chat through LM Studio's OpenAI-compatible server."""

from collections.abc import Sequence

from openai import OpenAI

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

    def chat(self, messages: list[dict]) -> str:
        resp = self.client.chat.completions.create(model=self.chat_model(), messages=messages, temperature=0.2)
        return resp.choices[0].message.content or ""

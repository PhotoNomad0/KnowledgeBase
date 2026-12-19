"""MCP server exposing the knowledge base to Claude (stdio transport)."""

import logging

from mcp.server.mcpserver import MCPServer

from .config import settings
from .embeddings import LMStudio
from .store import Store

log = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)

mcp = MCPServer(
    "onenote-kb",
    instructions=(
        "Search the user's personal notes (OneNote, Markdown and PDF files). Use search_notes first, then get_page for full "
        "text of promising pages. Cite pages by their path when answering."
    ),
)

_store: Store | None = None
_lm: LMStudio | None = None


def store() -> Store:
    global _store
    if _store is None:
        _store = Store(settings.db_path)
    return _store


def _query_vector(query: str) -> list[float] | None:
    """Embed the query with LM Studio; fall back to keyword-only search if it's unavailable."""
    global _lm
    if store().dim is None:
        return None
    if store().embedding_model != settings.embedding_model:
        log.warning("stored embeddings come from %s, not %s; keyword search only",
                    store().embedding_model, settings.embedding_model)
        return None
    try:
        _lm = _lm or LMStudio(settings)
        return _lm.embed_query(query)
    except Exception as e:  # noqa: BLE001
        log.warning("embedding unavailable, keyword search only: %s", e)
        return None


@mcp.tool()
def search_notes(query: str, limit: int = 8, notebook: str | None = None) -> str:
    """Search the user's notes (hybrid keyword + semantic). Returns matching pages with snippets and page ids.

    Args:
        query: natural-language question or keywords
        limit: max pages to return (1-25)
        notebook: optional notebook name to restrict the search
    """
    limit = max(1, min(limit, 25))
    hits = store().search(query, _query_vector(query), limit=limit, notebook=notebook)
    if not hits:
        return "No matching notes."
    out = []
    for h in hits:
        snippet = h.text.split("\n\n", 1)[-1][:700]
        out.append(f"## [page_id {h.page_id}] {h.path}\nmodified: {h.modified}\n\n{snippet}")
    return "\n\n---\n\n".join(out)


@mcp.tool()
def get_page(page_id: int) -> str:
    """Get the full text of a note page by its page_id (from search_notes or list_pages)."""
    p = store().get_page(page_id)
    if p is None:
        return f"No page with id {page_id}."
    path = " > ".join(x for x in (p["notebook"], p["section_group"], p["section"]) if x)
    return f"# {p['title']}\n{path}\ncreated: {p['created']}  modified: {p['modified']}\n\n{p['text']}"


@mcp.tool()
def list_notebooks() -> str:
    """List imported notebooks with section and page counts."""
    rows = store().list_notebooks()
    if not rows:
        return "The knowledge base is empty. Import notes with `kb import <path>`."
    return "\n".join(f"- {r['notebook']}: {r['sections']} sections, {r['pages']} pages" for r in rows)


@mcp.tool()
def list_pages(notebook: str, section: str | None = None) -> str:
    """List pages in a notebook, optionally only one section or section group."""
    rows = store().list_pages(notebook, section)
    if not rows:
        return "No pages found."
    lines = []
    for r in rows:
        where = "/".join(x for x in (r["section_group"], r["section"]) if x)
        lines.append(f"[{r['id']}] {where} :: {r['title']}")
    return "\n".join(lines)


def run() -> None:
    mcp.run()

"""`kb` command line."""

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from .config import settings
from .store import Store

app = typer.Typer(help="Searchable knowledge base built from OneNote files.", no_args_is_help=True)
console = Console()

ASK_PROMPT = """You answer questions using the user's personal OneNote notes.
Use only the notes below. If they don't contain the answer, say so.
Cite the pages you used by their [page_id N] tag.

{context}"""


def _store() -> Store:
    return Store(settings.db_path)


def _query_vec(store: Store, query: str) -> list[float] | None:
    if store.dim is None:
        return None
    from .embeddings import LMStudio

    try:
        return LMStudio(settings).embed_query(query)
    except Exception as e:  # noqa: BLE001
        console.print(f"[yellow]LM Studio unavailable ({e}); keyword search only[/]")
        return None


@app.command("import")
def import_cmd(
    paths: Annotated[list[Path], typer.Argument(help="Notebook folders, .one or .onepkg files")],
):
    """Import (or re-import) OneNote notebooks. Unchanged pages are skipped."""
    from .ingest import import_path

    store = _store()
    for path in paths:
        with console.status(f"Importing {path}") as status:
            rep = import_path(path, store, settings, progress=lambda m: status.update(f"{path.name}: {m}"))
        console.print(
            f"[bold]{path}[/]: {rep.sections} sections, {rep.pages_added} added, {rep.pages_updated} updated, "
            f"{rep.pages_unchanged} unchanged, {rep.pages_removed} removed, {rep.chunks_embedded} chunks embedded"
        )
        for err in rep.errors:
            console.print(f"[red]error[/] {err}")
        if rep.embed_error:
            console.print(
                f"[yellow]Embedding skipped: {rep.embed_error}[/]\n"
                "Keyword search works now. Load an embedding model in LM Studio and run `kb embed`."
            )


@app.command()
def embed():
    """Create embeddings for chunks that don't have one yet (needs LM Studio)."""
    from .ingest import embed_missing

    store = _store()
    with console.status("Embedding") as status:
        n = embed_missing(store, settings, progress=status.update)
    console.print(f"Embedded {n} chunks.")


@app.command("reset-embeddings")
def reset_embeddings():
    """Drop all embeddings (e.g. after changing KB_EMBEDDING_MODEL), then run `kb embed`."""
    _store().reset_embeddings()
    console.print("Embeddings cleared. Run `kb embed`.")


@app.command()
def search(
    query: str,
    limit: Annotated[int, typer.Option("--limit", "-n")] = 8,
    notebook: Annotated[str | None, typer.Option("--notebook")] = None,
):
    """Hybrid keyword + semantic search."""
    store = _store()
    hits = store.search(query, _query_vec(store, query), limit=limit, notebook=notebook)
    if not hits:
        console.print("No matches.")
        return
    for h in hits:
        snippet = " ".join(h.text.split("\n\n", 1)[-1].split())[:240]
        console.print(f"[bold cyan][{h.page_id}][/] [bold]{h.path}[/]\n    {snippet}\n")


@app.command()
def show(page_id: int):
    """Print a page's full text."""
    p = _store().get_page(page_id)
    if p is None:
        raise typer.Exit(f"No page {page_id}")
    console.print(f"[bold]{p['title']}[/]  ({p['notebook']} > {p['section_group']} > {p['section']})")
    console.print(p["text"], markup=False, highlight=False)


@app.command()
def ask(question: str, limit: Annotated[int, typer.Option("--limit", "-n")] = 6):
    """Answer a question from your notes with the LM Studio chat model."""
    from .embeddings import LMStudio

    store = _store()
    hits = store.search(question, _query_vec(store, question), limit=limit)
    if not hits:
        console.print("Nothing relevant found in the notes.")
        return
    context = "\n\n".join(f"[page_id {h.page_id}] {h.path}\n{h.text}" for h in hits)
    with console.status("Thinking"):
        answer = LMStudio(settings).chat(
            [
                {"role": "system", "content": ASK_PROMPT.format(context=context)},
                {"role": "user", "content": question},
            ]
        )
    console.print(answer, markup=False, highlight=False)
    console.print("\n[dim]Sources: " + "; ".join(f"[{h.page_id}] {h.path}" for h in hits) + "[/]")


@app.command()
def stats():
    """Show what's in the knowledge base."""
    store = _store()
    s = store.stats()
    t = Table("notebook", "sections", "pages")
    for r in store.list_notebooks():
        t.add_row(r["notebook"], str(r["sections"]), str(r["pages"]))
    console.print(t)
    console.print(
        f"{s['pages']} pages, {s['chunks']} chunks, {s['embedded']} embedded"
        + (f" (dim {s['dim']})" if s["dim"] else "")
        + f"\nDB: {settings.db_path}"
    )


@app.command("serve-mcp")
def serve_mcp():
    """Run the MCP server on stdio (for Claude Code / Claude Desktop)."""
    from .mcp_server import run

    run()


if __name__ == "__main__":
    app()

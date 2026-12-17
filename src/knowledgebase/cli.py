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


def _line_reader(prompt_markup: str, history_file: Path):
    """Return a function that reads one line with full editing (arrows, backspace, delete, history).

    Falls back to plain input when stdin isn't a terminal (e.g. piped input).
    """
    import sys

    if not sys.stdin.isatty():
        return lambda: console.input(prompt_markup)

    from prompt_toolkit import PromptSession
    from prompt_toolkit.formatted_text import ANSI
    from prompt_toolkit.history import FileHistory

    history_file.parent.mkdir(parents=True, exist_ok=True)
    session = PromptSession(history=FileHistory(str(history_file)))
    with console.capture() as cap:  # render the Rich markup to ANSI once
        console.print(prompt_markup, end="")
    prompt = ANSI(cap.get())
    return lambda: session.prompt(prompt)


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
    as_name: Annotated[
        str | None,
        typer.Option("--as", help="Import as this notebook name, e.g. a dated export as a newer copy of 'Computer'"),
    ] = None,
    strip_date: Annotated[
        bool | None,
        typer.Option(
            "--strip-date/--keep-date",
            help="Drop a trailing date from the folder name ('Computer 20261112' -> 'Computer'). "
            "Default: KB_STRIP_DATE",
        ),
    ] = None,
):
    """Import (or re-import) OneNote notebooks. Unchanged pages are skipped.

    Pages are matched by notebook name, so importing a newer export under the same name
    (via --as or --strip-date) updates that notebook: changed pages are re-indexed, deleted ones removed.
    """
    if as_name and len(paths) > 1:
        raise typer.BadParameter("--as works with one path at a time", param_hint="--as")
    strip = settings.strip_date if strip_date is None else strip_date
    store = _store()
    existing = {r["notebook"] for r in store.list_notebooks()}
    for path in paths:
        _import_one(store, path, existing, notebook=as_name, strip_dates=strip)


def _import_one(store: Store, path: Path, existing: set[str], notebook: str | None = None, strip_dates: bool = False):
    from .ingest import import_path

    with console.status(f"Importing {path}") as status:
        rep = import_path(
            path, store, settings, progress=lambda m: status.update(f"{path.name}: {m}"),
            notebook=notebook, strip_dates=strip_dates,
        )
    action = "updated" if rep.notebook in existing else "new"
    existing.add(rep.notebook)
    console.print(
        f"[bold]{path}[/] -> notebook [cyan]{rep.notebook}[/] ({action}): {rep.sections} sections, {rep.pages_added} added, {rep.pages_updated} updated, "
        f"{rep.pages_unchanged} unchanged, {rep.pages_removed} removed, {rep.chunks_embedded} chunks embedded"
    )
    for err in rep.errors:
        console.print(f"[red]error[/] {err}")
    if rep.embed_error:
        console.print(
            f"[yellow]Embedding skipped: {rep.embed_error}[/]\n"
            "Keyword search works now. Load an embedding model in LM Studio and run `kb embed`."
        )
    return rep


@app.command("import-all")
def import_all(
    parent: Annotated[Path, typer.Argument(help="Folder holding notebook export folders / .onepkg files")],
    strip_date: Annotated[
        bool,
        typer.Option("--strip-date/--keep-date", help="Drop trailing dates from folder names (default: strip)"),
    ] = True,
    dry_run: Annotated[bool, typer.Option("--dry-run", "-n", help="Only show what would be imported")] = False,
):
    """Import every notebook in a folder, e.g. ~/OneNote/{Computer 20261112, Recipes 20260831, ...}.

    With dates stripped, each export updates the notebook of the same name. If a folder holds several
    exports of one notebook, only the newest (by the date in its name) is imported.
    """
    from .onenote.extract import find_notebooks

    parent = parent.expanduser()
    if not parent.is_dir():
        raise typer.BadParameter(f"not a folder: {parent}", param_hint="PARENT")
    to_import, skipped = find_notebooks(parent, strip_date)
    if not to_import:
        console.print(f"[yellow]No notebook folders or .onepkg files in {parent}[/]")
        raise typer.Exit(1)
    store = _store()
    existing = {r["notebook"] for r in store.list_notebooks()}
    for e in skipped:
        console.print(f"[yellow]skip[/] {e.path.name} (older export of [cyan]{e.name}[/])")
    if dry_run:
        for e in to_import:
            action = "update" if e.name in existing else "new"
            console.print(f"{e.path.name} -> notebook [cyan]{e.name}[/] ({action})")
        return
    totals = dict(added=0, updated=0, removed=0, errors=0)
    for i, e in enumerate(to_import, 1):
        console.rule(f"[{i}/{len(to_import)}] {e.name}")
        try:
            rep = _import_one(store, e.path, existing, notebook=e.name)
        except Exception as exc:  # noqa: BLE001 - keep going with the other notebooks
            console.print(f"[red]failed[/] {e.path}: {exc}")
            totals["errors"] += 1
            continue
        totals["added"] += rep.pages_added
        totals["updated"] += rep.pages_updated
        totals["removed"] += rep.pages_removed
        totals["errors"] += len(rep.errors)
    console.rule()
    console.print(
        f"{len(to_import)} notebooks: {totals['added']} pages added, {totals['updated']} updated, "
        f"{totals['removed']} removed, {totals['errors']} errors"
    )


@app.command()
def remove(
    notebook: Annotated[str, typer.Argument(help="Notebook name as shown by `kb stats`")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask for confirmation")] = False,
):
    """Remove a notebook (its pages, chunks and embeddings) from the knowledge base."""
    store = _store()
    names = {r["notebook"]: r["pages"] for r in store.list_notebooks()}
    if notebook not in names:
        known = ", ".join(sorted(names)) or "none"
        raise typer.BadParameter(f"no notebook named {notebook!r} (have: {known})", param_hint="NOTEBOOK")
    if not yes and not typer.confirm(f"Remove notebook {notebook!r} ({names[notebook]} pages)?"):
        raise typer.Abort()
    n = store.delete_notebook(notebook)
    console.print(f"Removed {n} pages from {notebook!r}. The OneNote files themselves are untouched.")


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
def save(
    page_ids: Annotated[list[int], typer.Argument(help="Page id(s), from `kb search` or `kb chat` /sources")],
    output: Annotated[
        Path, typer.Option("--output", "-o", help="A folder, or a .md file path when saving one page")
    ] = Path("."),
):
    """Save page(s) as Markdown files."""
    from .markdown import save_page

    if len(page_ids) > 1 and output.suffix.lower() == ".md":
        raise typer.BadParameter("give a folder, not a .md file, when saving several pages", param_hint="--output")
    store = _store()
    for pid in page_ids:
        p = store.get_page(pid)
        if p is None:
            console.print(f"[red]No page {pid}[/]")
            continue
        console.print(f"Saved [cyan][{pid}][/] {p['title']} -> {save_page(p, output)}")


@app.command()
def ask(
    question: str,
    limit: Annotated[int, typer.Option("--limit", "-n")] = 6,
    think: Annotated[
        bool | None, typer.Option("--think/--no-think", help="Let reasoning models think first (default: KB_THINKING)")
    ] = None,
):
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
            ],
            thinking=settings.thinking if think is None else think,
        )
    console.print(answer, markup=False, highlight=False)
    console.print("\n[dim]Sources: " + "; ".join(f"[{h.page_id}] {h.path}" for h in hits) + "[/]")


CHAT_SYSTEM = """You are a helpful assistant answering questions from the user's personal OneNote notes.
Each user message comes with notes retrieved for it. Use them, and the earlier conversation, to answer.
If the notes don't contain the answer, say so instead of guessing.
Cite the pages you used by their [page_id N] tag."""

CHAT_COMMANDS = [
    ("/help", "list these commands"),
    ("/sources", "pages used for the last answer"),
    ("/show N", "print page N"),
    ("/save N [path]", "save page N as Markdown (folder or file.md; default: current folder)"),
    ("/savechat [path]", "save this whole session as Markdown (also /export)"),
    ("/think [on|off]", "turn the model's thinking on or off (no argument toggles)"),
    ("/clear", "forget the conversation so far (the saved session keeps it)"),
    ("/quit", "leave the chat (also /exit, /q, Ctrl-D)"),
]


def _print_chat_help() -> None:
    from rich.markup import escape

    t = Table(show_header=False, box=None, padding=(0, 2, 0, 1))
    for cmd, desc in CHAT_COMMANDS:
        t.add_row(f"[cyan]{escape(cmd)}[/]", escape(desc))
    console.print(t)


@app.command()
def chat(
    limit: Annotated[int, typer.Option("--limit", "-n", help="Pages retrieved per question")] = 6,
    notebook: Annotated[str | None, typer.Option("--notebook")] = None,
    history: Annotated[int, typer.Option(help="Previous exchanges kept in context")] = 4,
    think: Annotated[
        bool | None, typer.Option("--think/--no-think", help="Let reasoning models think first (default: KB_THINKING)")
    ] = None,
):
    """Interactive chat with your notes, using the LM Studio chat model."""
    from .embeddings import LMStudio

    store = _store()
    lm = LMStudio(settings)
    try:
        model = lm.chat_model()
    except Exception as e:  # noqa: BLE001
        raise typer.Exit(f"LM Studio chat unavailable: {e}") from None
    thinking = settings.thinking if think is None else think
    console.print(
        f"[bold]Chatting with your notes[/] using [cyan]{model}[/] (thinking {'on' if thinking else 'off'}). "
        "Type /help for commands.\n"
    )

    read_line = _line_reader("[bold green]you>[/] ", settings.db_path.parent / "chat_history")
    turns: list[tuple[str, str]] = []  # (user message with retrieved notes, answer)
    session: list[tuple[str, str, list]] = []  # (question, answer, hits) for /savechat; survives /clear
    from datetime import datetime

    started = datetime.now()
    last_hits = []
    prev_question = ""
    while True:
        try:
            question = read_line().strip()
        except (EOFError, KeyboardInterrupt):
            console.print()
            break
        if not question:
            continue
        if question.lower() in ("/quit", "/exit", "/q", "quit", "exit"):
            break
        if question == "/clear":
            turns, last_hits, prev_question = [], [], ""
            console.print("[dim]Conversation cleared.[/]")
            continue
        if question == "/sources":
            for h in last_hits:
                console.print(f"  [cyan][{h.page_id}][/] {h.path}")
            if not last_hits:
                console.print("[dim]No sources yet.[/]")
            continue
        if question.startswith("/show"):
            arg = question.removeprefix("/show").strip()
            p = store.get_page(int(arg)) if arg.isdigit() else None
            if p is None:
                console.print("[dim]Usage: /show <page_id>[/]")
            else:
                console.print(f"[bold]{p['title']}[/]")
                console.print(p["text"], markup=False, highlight=False)
            continue
        if question.split()[0] in ("/savechat", "/export"):
            from .markdown import save_chat

            if not session:
                console.print("[dim]Nothing to save yet.[/]")
            else:
                arg = question.split(maxsplit=1)[1:]
                dest = save_chat(session, model, started, Path(arg[0]) if arg else Path("."))
                n = len(session)
                console.print(f"[dim]Saved {n} exchange{'s' * (n != 1)} to {dest}[/]")
            continue
        if question.split()[0] == "/save":
            from .markdown import save_page

            parts = question.split(maxsplit=2)
            p = store.get_page(int(parts[1])) if len(parts) > 1 and parts[1].isdigit() else None
            if p is None:
                console.print("[dim]Usage: /save <page_id> [folder or file.md][/]")
            else:
                dest = save_page(p, Path(parts[2]) if len(parts) > 2 else Path("."))
                console.print(f"[dim]Saved to {dest}[/]")
            continue
        if question.startswith("/think"):
            arg = question.removeprefix("/think").strip().lower()
            thinking = {"on": True, "off": False}.get(arg, not thinking)
            console.print(f"[dim]Thinking {'on' if thinking else 'off'}.[/]")
            continue
        if question in ("/help", "/?", "/h"):
            _print_chat_help()
            continue
        if question.startswith("/"):
            console.print(f"[dim]Unknown command {question.split()[0]}. Commands:[/]")
            _print_chat_help()
            continue

        # Include the previous question so follow-ups ("what about the other one?") still retrieve well
        query = f"{prev_question} {question}" if prev_question else question
        hits = store.search(query, _query_vec(store, query), limit=limit, notebook=notebook)
        last_hits, prev_question = hits, question
        notes = "\n\n".join(f"[page_id {h.page_id}] {h.path}\n{h.text}" for h in hits) or "(no matching notes)"
        user_msg = f"Notes:\n{notes}\n\nQuestion: {question}"

        messages = [{"role": "system", "content": CHAT_SYSTEM}]
        for u, a in turns[-history:] if history > 0 else []:
            messages += [{"role": "user", "content": u}, {"role": "assistant", "content": a}]
        messages.append({"role": "user", "content": user_msg})

        answer: list[str] = []
        status = console.status("thinking…" if thinking else "…")
        status.start()
        try:
            for piece in lm.chat_stream(messages, thinking=thinking):
                if not answer:
                    status.stop()
                    console.print("[bold blue]kb>[/] ", end="")
                answer.append(piece)
                console.print(piece, end="", markup=False, highlight=False, soft_wrap=True)
        except KeyboardInterrupt:
            console.print("\n[dim](stopped)[/]", end="")
        except Exception as e:  # noqa: BLE001
            status.stop()
            console.print(f"\n[red]LM Studio error: {e}[/]")
            continue
        finally:
            status.stop()
        console.print("\n")
        turns.append((user_msg, "".join(answer)))
        session.append((question, "".join(answer), hits))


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

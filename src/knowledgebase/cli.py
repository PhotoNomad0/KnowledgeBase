"""`kb` command line."""

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from .config import settings
from .store import Store

app = typer.Typer(help="Searchable knowledge base built from OneNote, Markdown and PDF files.", no_args_is_help=True)
console = Console()

DEFAULT_CHUNKS = 6  # chat/ask: reading the notes is most of the wait; 12 took twice as long for the same answers
CHUNKS_PER_PAGE = 4  # chat/ask: at most this many matching chunks from one page
ChunksOpt = Annotated[
    int, typer.Option("--limit", "-n", help="Matching chunks (~2000 chars each) retrieved per question")
]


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


def _confirm(question: str) -> bool:
    """Ask yes/no. In a terminal this takes a single y/n keypress via prompt_toolkit, which sets the
    terminal mode itself, so it works even if a previous program left Return not sending a newline
    (plain input() then waits forever). Piped input falls back to typer.confirm."""
    import sys

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return typer.confirm(question)
    from prompt_toolkit.shortcuts import confirm

    try:
        return confirm(question, suffix=" [y/n] ")
    except (EOFError, KeyboardInterrupt):
        return False


def _store() -> Store:
    return Store(settings.db_path)


_warned_model_mismatch: list[bool] = []


def _query_vec(store: Store, query: str, cfg=None) -> list[float] | None:
    cfg = cfg or settings
    if store.dim is None:
        return None
    if store.embedding_model != cfg.embedding_model:
        if _warned_model_mismatch:
            return None
        _warned_model_mismatch.append(True)  # once per run, not every chat turn
        console.print(
            f"[yellow]Stored embeddings come from {store.embedding_model}, but embedding_model is "
            f"{cfg.embedding_model}; keyword search only. Run `kb reset-embeddings` then `kb embed`.[/]"
        )
        return None
    from .embeddings import LMStudio

    try:
        return LMStudio(cfg).embed_query(query)
    except Exception as e:  # noqa: BLE001
        console.print(f"[yellow]LM Studio unavailable ({e}); keyword search only[/]")
        return None


UrlOpt = Annotated[
    str | None,
    typer.Option("--url", help="LM Studio server for this run, e.g. 192.168.1.20 or http://pc.local:1234/v1"),
]
ModelOpt = Annotated[str | None, typer.Option("--model", "-m", help="Chat model for this run (see `kb models`)")]
ThinkOpt = Annotated[
    bool | None, typer.Option("--think/--no-think", help="Let reasoning models think first (default: saved setting)")
]


def _run_cfg(url: str | None = None, model: str | None = None):
    """Settings for this run, with --url / --model applied (not saved)."""
    changes = {}
    if url:
        changes["lmstudio_url"] = url
    if model:
        changes["chat_model"] = model
    return settings.with_changes(**changes) if changes else settings


def _prepare_model(lm) -> str:
    """The chat model to use, loading it on the server first if it isn't loaded.

    Pins the choice in ``lm.cfg`` so it doesn't change if other models get loaded later.
    """
    model = lm.chat_model()
    try:
        models = lm.list_models()
    except ConnectionError:
        raise
    except Exception:  # noqa: BLE001 - listing is best effort
        models = []
    loaded = {m.key for m in models if m.loaded} if models else {model}
    if models and model not in {m.key for m in models}:
        raise RuntimeError(
            f"{model} isn't on this server. Choose one of its models with `kb models` and "
            "`kb config set model NAME` (or `kb chat -m NAME`), or point `url` at the server that has it."
        )
    if model not in loaded:
        with console.status(f"Loading {model} on {lm.cfg.lmstudio_url}…"):
            lm.load_model(model)
    lm.cfg = lm.cfg.with_changes(chat_model=model)
    return model


def _print_models(models, current: str = "") -> None:
    t = Table("#", "model", "type", "size", "loaded", box=None, padding=(0, 2, 0, 1))
    for i, m in enumerate(models, 1):
        size = f"{m.size_bytes / 1e9:.1f} GB" if m.size_bytes else m.params
        mark = "[bold green]●[/]" if m.loaded else ""
        name = f"[bold cyan]{m.key}[/] [dim](current)[/]" if m.key == current else m.key
        t.add_row(str(i), name, m.type, size, mark)
    console.print(t)


@app.command("import")
def import_cmd(
    paths: Annotated[list[Path], typer.Argument(help="Folders, or .one, .onepkg, .md or .pdf files")],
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
    """Import (or re-import) OneNote notebooks, Markdown and PDF files. Unchanged pages are skipped.

    A folder becomes one notebook, with everything inside it. A single file goes into the notebook
    named after its folder, or the one given with --as.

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
            "Keyword search works now. Check that LM Studio is running and has the embedding model, then run `kb embed`."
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
    if not yes and not _confirm(f"Remove notebook {notebook!r} ({names[notebook]} pages)?"):
        raise typer.Abort()
    n = store.delete_notebook(notebook)
    console.print(f"Removed {n} pages from {notebook!r}. The original files are untouched.")


@app.command()
def embed():
    """Create embeddings for chunks that don't have one yet (needs LM Studio)."""
    from .ingest import embed_missing

    store = _store()
    try:
        with console.status("Embedding") as status:
            n = embed_missing(store, settings, progress=status.update)
    except (RuntimeError, ConnectionError) as e:  # model mismatch, failed model load, or no server
        console.print(f"[red]{e}[/]")
        raise typer.Exit(1) from None
    console.print(f"Embedded {n} chunks.")


@app.command("reset-embeddings")
def reset_embeddings():
    """Drop all embeddings (e.g. after changing embedding_model), then run `kb embed`."""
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


def _location(p) -> str:
    """Where a page lives: notebook > section group > section (empty parts left out)."""
    return " > ".join(x for x in (p["notebook"], p["section_group"], p["section"]) if x)


@app.command()
def show(page_id: int):
    """Print a page's full text."""
    p = _store().get_page(page_id)
    if p is None:
        raise typer.Exit(f"No page {page_id}")
    console.print(f"[bold]{p['title']}[/]  ({_location(p)})", highlight=False)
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
    limit: ChunksOpt = DEFAULT_CHUNKS,
    think: ThinkOpt = None,
    url: UrlOpt = None,
    model: ModelOpt = None,
):
    """Answer a question from your notes with the LM Studio chat model."""
    from .embeddings import LMStudio

    cfg = _run_cfg(url, model)
    store = _store()
    from .chat import build_messages, notes_from_hits

    chunks = store.search(question, _query_vec(store, question, cfg), limit=limit, per_page=CHUNKS_PER_PAGE)
    if not chunks:
        console.print("Nothing relevant found in the notes.")
        return
    hits, notes = notes_from_hits(chunks)
    lm = LMStudio(cfg)
    try:
        model_name = _prepare_model(lm)
    except Exception as e:  # noqa: BLE001
        raise typer.Exit(f"LM Studio chat unavailable: {e}") from None
    messages, n_kept = build_messages(question, notes, [], lm.context_length(model_name))
    hits = hits[:n_kept]
    with console.status("Thinking"):
        answer = lm.chat(messages, thinking=cfg.thinking if think is None else think)
    console.print(answer, markup=False, highlight=False)
    console.print("\n[dim]Sources: " + "; ".join(f"[{h.page_id}] {h.path}" for h in hits) + "[/]")


CHAT_COMMANDS = [
    ("/help", "list these commands"),
    ("/sources", "pages used for the last answer"),
    ("/show N", "print page N"),
    ("/save N [path]", "save page N as Markdown (folder or file.md; default: current folder)"),
    ("/savechat [path]", "save this whole session as Markdown (also /export)"),
    ("/think [on|off]", "turn the model's thinking on or off (no argument toggles; saved)"),
    ("/model [N|name]", "list the server's chat models, or switch to one (loads it if needed; saved)"),
    ("/url [server]", "show the LM Studio server, or switch to another PC, e.g. /url 192.168.1.20 (saved)"),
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
    limit: ChunksOpt = DEFAULT_CHUNKS,
    notebook: Annotated[str | None, typer.Option("--notebook")] = None,
    history: Annotated[int, typer.Option(help="Previous exchanges kept in context")] = 4,
    think: ThinkOpt = None,
    url: UrlOpt = None,
    model: ModelOpt = None,
):
    """Interactive chat with your notes, using the LM Studio chat model.

    /think, /model and /url choices are saved to the config file (`kb config`); --think, --model and
    --url apply to this run only.
    """
    from .config import save_user_config
    from .embeddings import LMStudio

    store = _store()
    cfg = _run_cfg(url, model)
    lm = LMStudio(cfg)
    try:
        model = _prepare_model(lm)
    except Exception as e:  # noqa: BLE001
        raise typer.Exit(f"LM Studio chat unavailable at {cfg.lmstudio_url}: {e}") from None
    thinking = cfg.thinking if think is None else think
    server = "" if "localhost" in cfg.lmstudio_url or "127.0.0.1" in cfg.lmstudio_url else f" on {cfg.lmstudio_url}"
    console.print(
        f"[bold]Chatting with your notes[/] using [cyan]{model}[/]{server} (thinking {'on' if thinking else 'off'}). "
        "Type /help for commands.\n"
    )

    from .chat import build_messages, notes_from_hits, retrieval_query

    context_tokens = lm.context_length(model)
    read_line = _line_reader("[bold green]you>[/] ", settings.db_path.parent / "chat_history")
    turns: list[tuple[str, str]] = []  # (question, answer) sent back as history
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
                console.print(f"[bold]{p['title']}[/]  [dim]({_location(p)})[/]", highlight=False)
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
                console.print(f"[dim]Saved {p['title']} ({_location(p)}) to {dest}[/]", highlight=False)
            continue
        if question.startswith("/think"):
            arg = question.removeprefix("/think").strip().lower()
            thinking = {"on": True, "off": False}.get(arg, not thinking)
            save_user_config(thinking=thinking)
            console.print(f"[dim]Thinking {'on' if thinking else 'off'} (saved).[/]")
            continue
        if question.split()[0] == "/model":
            arg = question.removeprefix("/model").strip()
            try:
                llms = [m for m in lm.list_models() if m.type == "llm"]
            except Exception as e:  # noqa: BLE001
                console.print(f"[red]Can't list models on {cfg.lmstudio_url}: {e}[/]")
                continue
            if not arg:
                _print_models(llms, model)
                console.print("[dim]/model N or /model NAME to switch.[/]")
                continue
            pick = llms[int(arg) - 1].key if arg.isdigit() and 0 < int(arg) <= len(llms) else arg
            if pick not in {m.key for m in llms}:
                console.print(f"[red]No chat model {arg!r} on {cfg.lmstudio_url}.[/] Type /model to list them.")
                continue
            try:
                cfg = cfg.with_changes(chat_model=pick)
                lm = LMStudio(cfg)
                model = _prepare_model(lm)
            except Exception as e:  # noqa: BLE001
                console.print(f"[red]Couldn't load {pick}: {e}[/]")
                continue
            save_user_config(chat_model=model)
            context_tokens = lm.context_length(model)
            console.print(f"[dim]Now using {model} (saved).[/]")
            continue
        if question.split()[0] == "/url":
            arg = question.removeprefix("/url").strip()
            if not arg:
                console.print(f"[dim]LM Studio server: {cfg.lmstudio_url}; embeddings: {cfg.embeddings_url}[/]")
                continue
            new = cfg.with_changes(lmstudio_url=arg)
            new_lm = LMStudio(new)
            try:
                keys = {m.key for m in new_lm.list_models() if m.type == "llm"}
            except Exception as e:  # noqa: BLE001
                console.print(f"[red]{e}[/]")
                continue
            if new.chat_model and new.chat_model not in keys:
                new = new.with_changes(chat_model="")  # that model isn't on the other server
                new_lm = LMStudio(new)
            try:
                model = _prepare_model(new_lm)
            except Exception as e:  # noqa: BLE001
                console.print(f"[yellow]Connected to {new.lmstudio_url}, but: {e}[/] Use /model to pick one.")
                cfg, lm = new, new_lm
                save_user_config(lmstudio_url=new.lmstudio_url, chat_model=None)
                continue
            cfg, lm = new, new_lm
            context_tokens = lm.context_length(model)
            save_user_config(lmstudio_url=cfg.lmstudio_url, chat_model=cfg.chat_model or None)
            console.print(f"[dim]Now using {cfg.lmstudio_url} with {model} (saved).[/]")
            continue
        if question in ("/help", "/?", "/h"):
            _print_chat_help()
            continue
        if question.startswith("/"):
            console.print(f"[dim]Unknown command {question.split()[0]}. Commands:[/]")
            _print_chat_help()
            continue

        # Follow-ups ("what about the other one?") also search with the previous question
        query = retrieval_query(question, prev_question)
        chunks = store.search(
            query, _query_vec(store, query, cfg), limit=limit, notebook=notebook, per_page=CHUNKS_PER_PAGE
        )
        prev_question = question
        hits, notes = notes_from_hits(chunks)
        messages, n_kept = build_messages(question, notes, turns, context_tokens, max_history=history)
        hits = hits[:n_kept]
        last_hits = hits
        if n_kept < len(notes):
            console.print(
                f"[dim](using {n_kept} of {len(notes)} pages to fit the model's {context_tokens}-token context; "
                "load it with a larger context in LM Studio for more)[/]"
            )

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
        turns.append((question, "".join(answer)))
        session.append((question, "".join(answer), hits))


@app.command()
def models(
    url: UrlOpt = None,
    all_types: Annotated[bool, typer.Option("--all", help="Include embedding models")] = False,
):
    """List the models on the LM Studio server (● = loaded). Pick one with `kb config set model NAME`."""
    from .embeddings import LMStudio

    cfg = _run_cfg(url)
    lm = LMStudio(cfg)
    try:
        ms = lm.list_models()
    except Exception as e:  # noqa: BLE001
        raise typer.Exit(str(e)) from None
    if not all_types:
        ms = [m for m in ms if m.type == "llm"]
    console.print(f"[dim]{cfg.lmstudio_url}[/]")
    _print_models(ms, cfg.chat_model)
    if not cfg.chat_model:
        console.print("[dim]No model chosen: chat uses the first loaded one.[/]")


config_app = typer.Typer(help="Show or change saved settings (per machine).", invoke_without_command=True)
app.add_typer(config_app, name="config")


@config_app.callback()
def config_show(ctx: typer.Context):
    """Show the effective settings and where the config file is."""
    if ctx.invoked_subcommand:
        return
    from .config import CONFIG_KEYS, config_path, load_user_config

    saved = load_user_config()
    t = Table("key", "value", "from", box=None, padding=(0, 2, 0, 1))
    for alias, field in CONFIG_KEYS.items():
        value = getattr(settings, field)
        shown = "(same as url)" if field == "embedding_url" and not value else str(value) or "(first loaded)"
        if field == "lmstudio_api_key" and value != "lm-studio":
            shown = value[:4] + "…"
        t.add_row(alias, shown, "config file" if field in saved else "")
    console.print(t)
    console.print(f"[dim]Config file: {config_path()}[/]\n[dim]DB: {settings.db_path}[/]")


def _config_field(key: str) -> str:
    from .config import CONFIG_KEYS

    field = CONFIG_KEYS.get(key) or (key if key in CONFIG_KEYS.values() else None)
    if not field:
        raise typer.BadParameter(f"unknown key {key!r}; one of: {', '.join(CONFIG_KEYS)}", param_hint="KEY")
    return field


@config_app.command("set")
def config_set(
    key: Annotated[str, typer.Argument(help="url, embedding_url, model, embedding_model, thinking, api_key")],
    value: str,
):
    """Save a setting, e.g. `kb config set url 192.168.1.20` or `kb config set model qwen/qwen3-14b`."""
    from .config import normalize_url, save_user_config

    field = _config_field(key)
    val: object = value
    if field == "thinking":
        if value.lower() not in ("on", "off", "true", "false", "yes", "no", "1", "0"):
            raise typer.BadParameter("use on or off", param_hint="VALUE")
        val = value.lower() in ("on", "true", "yes", "1")
    elif field in ("lmstudio_url", "embedding_url"):
        val = normalize_url(value)
    path = save_user_config(**{field: val})
    console.print(f"{key} = {val}  [dim](saved to {path})[/]")


@config_app.command("unset")
def config_unset(key: str):
    """Remove a saved setting, going back to KB_* / .env / the default."""
    from .config import save_user_config

    save_user_config(**{_config_field(key): None})
    console.print(f"{key} reset")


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
        + (f" ({s['embedding_model']}, dim {s['dim']})" if s["dim"] else "")
        + f"\nDB: {settings.db_path}"
    )


@app.command("serve-mcp")
def serve_mcp():
    """Run the MCP server on stdio (for Claude Code / Claude Desktop)."""
    from .mcp_server import run

    run()


if __name__ == "__main__":
    app()

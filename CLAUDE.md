# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Python 3.13 / uv project that imports OneNote notebooks (`.one` files, folders, `.onepkg`), Markdown and PDF files into a local SQLite knowledge base. The KB supports hybrid keyword + semantic search and is exposed to Claude as an MCP server. Embeddings (and the local `kb ask` / `kb chat`) come from LM Studio's OpenAI-compatible server. The original plan is in `plans/onenote-knowledge-base.md`.

## Commands

```sh
uv sync                                   # install (the project is a package; the `kb` script comes from cli.py)
uv run pytest                             # all tests
uv run pytest tests/test_store.py::test_upsert_search_and_replace   # single test
KB_SAMPLE_NOTEBOOK=/path/to/notebook uv run pytest tests/test_parse.py   # parse a real notebook
uv run kb import <folder|.one|.onepkg|.md|.pdf>    # incremental: unchanged pages skipped, removed ones deleted
uv run kb import "Computer 20261112" --strip-date   # or --as Computer: update an existing notebook from a newer export
uv run kb import-all <folder> [--dry-run]          # every export folder in it, dates stripped, newest export per name
uv run kb remove <notebook> [-y]          # delete a notebook from the KB
uv run kb embed                           # backfill embeddings (needs LM Studio; loads the embedding model)
uv run kb search "query" / kb show <page_id> / kb stats / kb ask "question"
uv run kb save <page_id>... -o <dir|file.md>   # export pages as Markdown (markdown.py)
uv run kb chat [--url HOST] [-m MODEL]    # interactive RAG chat via LM Studio
uv run kb models / kb config [set|unset KEY VALUE]   # server's models; saved per-machine settings
uv run python benchmarks/chat_models.py [--url HOST] [--list]   # time chat models, write a workbook to grade (benchmarks/README.md)
uv run kb serve-mcp                       # MCP server on stdio
```

- **LM Studio:** `LMStudio.embed` loads the embedding model if it's downloaded but not loaded (`ensure_embedding_model`, checked on every call, on the `embedding_url` server). Likewise every chat request runs `ensure_chat_model` on the chat server, so a long `kb chat` survives LM Studio unloading the model (idle TTL or by hand). To load it by hand: `~/.cache/lm-studio/bin/lms load text-embedding-qwen3-embedding-0.6b` (the default since it replaced nomic v1.5).
- **Shell warning:** the shell has `VIRTUAL_ENV=venv` set, so uv prints a mismatch warning on every command. uv still uses `.venv`, and the stray `venv/` dir is unused.
- **Settings:** `config.py`, in priority order: CLI options (`Settings.with_changes`, never saved) > per-machine JSON config file (`config_path()`, `~/.config/knowledgebase/config.json` or `$KB_CONFIG`; written by `kb config set` and the chat's `/think` `/model` `/url`; only `CONFIG_KEYS` fields) > `KB_*` env vars > `.env` > defaults. The file beats env on purpose so chat choices stick. `tests/conftest.py` points `KB_CONFIG` at a missing file so tests ignore the developer's saved settings. URLs go through `normalize_url` (`host` → `http://host:1234/v1`). `KB_DB_PATH` is expanded for `~`, and relative paths resolve against the project root. The DB defaults to `data/kb.sqlite`, which is gitignored and can be rebuilt by re-importing.

## Architecture

Pipeline (`ingest.import_path`): `onenote.extract.iter_one_files` → `documents.parse_file` (by extension: `onenote.parse.parse_one_file`, `parse_markdown`, `parse_pdf`) → content-hash diff against `store.page_hashes` → `chunking.chunk_text` → `Store.upsert_page` → `embed_missing` (LM Studio).

### Markdown and PDF files (`documents.py`)

`iter_one_files` also yields `.md`/`.markdown`/`.pdf` files (`DOCUMENT_SUFFIXES` in `extract.py`). Their section name keeps the extension, so `Tips.one` and `Tips.md` get different source keys (equal keys would delete each other's pages as stale). Markdown is one page (`space = "md"`) stored as written, and `page_to_markdown` returns it verbatim. A PDF is one page per PDF page (`space = "p<n>"`), with layout whitespace collapsed because indentation means outline depth in page text. A PDF with no text raises, so it is reported and earlier pages are kept. `find_notebooks` (import-all) still requires `.one`/`.onepkg`.

### OneNote parsing (the fragile part)

- **pyOneNote is patched at runtime.** `_pyonenote_fixes.apply()` (called on import of `parse.py`) monkeypatches upstream bugs. Its `ObjectSpaceObjectStreamOfIDs.read()` never advanced, so every object reference resolved wrong. Its `PropertySet` lacked `ArrayOfPropertyValues` and nested property-set support. Its `FileNodeListFragment` read nodes until the fragment ran out, parsing stale bytes after a list's end as garbage nodes; the patch stops at the node count from the file's transaction log (`_list_sizes`). The git dependency is pinned to an exact rev in `pyproject.toml` because the patch replaces internals. Re-check the patch before bumping it.
- **One object space = one page.** `_collect_spaces` walks the raw file-node tree itself, tracking object space (`ObjectSpaceManifestListReferenceFND`) and revisions (`RevisionManifestStart*`, role declarations, `RootObjectReference*`).
- **Pages are rendered from the newest revision.** `_Space.current()` picks the latest role-1 revision in the default context. `resolve()` merges objects up the `ridDependent` chain, so pages render from their newest revision, not stale copies.
- **Rendering walks children from the root.** `_PageRenderer` goes root `jcidPageManifestNode` → `jcidPageNode` → title/outlines → outline elements → rich text and tables.
- **Misleading upstream names.** pyOneNote's property names for child lists are wrong: `ElementChildNodesOfVersionHistory` means ElementChildNodes and `ContentChildNodesOfPageManifest` means ContentChildNodes (see the constants in `parse.py`).
- **Text decoding.** `TextExtendedAscii` arrives as hex, or as ASCII bytes wrongly decoded as UTF-16LE (`_decode_ascii` handles both). `_clean` strips `﷟HYPERLINK` field codes.
- **Ids and attachments.** `SectionFile.source_key` is `notebook/section_group/section`, built from the notebook *name*, not the file location. A page's stable id is `page_key = f"{source_key}#{space}"`. So a re-exported or renamed copy imported under the same name (`kb import --as NAME`, or `--strip-date` via `extract.strip_date`) updates that notebook in place. Whole-notebook imports (folder or .onepkg) also delete pages of sections that no longer exist (`Store.notebook_sources`). `kb import-all` uses `extract.find_notebooks`: subfolders containing `.one` files plus `.onepkg` files, named via `strip_date`, keeping only the newest export per name (`date_in_name`, then mtime). Old DBs that used absolute-path keys are rewritten once by `Store._migrate` (`meta.key_version` = 2). Text/PDF attachments become extra pages (`space = "file-<guid>"`).

### Storage (`store.py`)

- **Tables.** `pages`, `chunks`, FTS5 table `chunks_fts` (rowid = chunk id), and the sqlite-vec table `vec_chunks` (rowid = chunk id, cosine).
- **Lazy vector table.** `vec_chunks` is created on the first embedding, sized from the vector, and its dimension and model name (`Store.embedding_model`) are recorded in `meta`. Vectors from different models aren't comparable, even at the same dimension: `add_embeddings`/`embed_missing` raise on a model or size mismatch, and `_query_vec` (CLI) / `_query_vector` (MCP) fall back to keyword search. The fix is `kb reset-embeddings`. DBs embedded before the name was recorded report `LEGACY_EMBEDDING_MODEL` (nomic v1.5).
- **Manual index cleanup.** FTS and vec rows are deleted manually whenever chunks are replaced or pages removed. They are not foreign keys, so keep `_delete_chunk_index` in sync with any new delete path.
- **Hybrid search.** `search()` fuses keyword (bm25, stopword-filtered OR query) and vector rankings with reciprocal rank fusion and returns the best chunk per page. It degrades to keyword-only when there are no embeddings or LM Studio is down; the CLI and MCP both do this.

### MCP server (`mcp_server.py`)

- Uses mcp 2.x: `MCPServer` from `mcp.server.mcpserver`. `FastMCP` no longer exists in 2.x.
- Tools: `search_notes`, `get_page`, `list_notebooks`, `list_pages`.
- Stdout is the protocol channel, so don't print there. Logging goes to stderr.

Yes/no questions use `cli._confirm` (a single prompt_toolkit keypress), not `typer.confirm`: plain `input()` hangs forever if a previous program left the terminal with Return not mapped to newline (ICRNL off). `kb chat` reads input through prompt_toolkit (`_line_reader`, history in `data/chat_history`). It falls back to plain `console.input` when stdin isn't a TTY, so piping commands into it still works for testing. Prompt building lives in `chat.py`. Retrieval runs every turn; `retrieval_query` adds the previous question only when `is_follow_up` (referring words like it/those/other, or openers like "and…", "what about…"), so topic changes aren't polluted. Chat and `kb ask` retrieve the top chunks (`Store.search(..., per_page=CHUNKS_PER_PAGE)`; `kb search` and MCP keep 1 per page), and `notes_from_hits` merges each page's chunks in page order (breadcrumb header stripped, `[…]` for gaps) into one note per page. `build_messages` sends history as plain question/answer pairs (no old notes) and fits everything into the loaded model's context (`LMStudio.context_length`, from `/api/v1/models` loaded_instances; 4096 if unknown), dropping lowest-ranked notes then oldest history. Overflowing the context made LM Studio truncate the prompt and the model answered an earlier question. Chat slash commands are listed once in `cli.CHAT_COMMANDS` (shown by `/help` and on unknown commands; escape `[...]` because Rich reads it as markup), so add new commands there too. `/savechat` writes the whole session (kept across `/clear`) via `markdown.save_chat`; check it before `/save` since both start with `/save`. `embeddings.strip_thinking` removes `<think>` blocks from the stream. Thinking off (`--no-think`, `/think off`, `KB_THINKING=false`) sends `reasoning_effort="none"`, which LM Studio honors (tested with qwen3: 10s down to 0.3s). If the server rejects it, `LMStudio._create` retries with `/no_think` appended. With thinking on, LM Studio streams reasoning in a separate `reasoning_content` delta, not in `content`.

Page text format (produced by `parse.py`, consumed by `markdown.py`): two spaces of indent per outline level, and table rows as `| a | b |` lines. `markdown.page_to_markdown` turns depth-0 lines into paragraphs, deeper lines into nested bullets, and runs of table rows into tables (first row becomes the header).

`embeddings.LMStudio` can use another PC's LM Studio: `lmstudio_url` for chat, optional `embedding_url` for embeddings (separate client). Model listing and loading use LM Studio's REST API (`/api/v1/models`, `/api/v1/models/load`, via urllib since `httpx` isn't installed). It falls back to the OpenAI `/v1/models` (loaded only) when the server returns an HTTP error, but raises `ConnectionError` fast when the host is unreachable (5s connect timeout, 1 retry). `list_models` sorts by key so `/model N` numbering is stable. `cli._prepare_model` loads the chosen model if needed and pins it in `lm.cfg`.

Embeddings (`embeddings.LMStudio`) add per-model query/document prefixes from `embedding_prefixes`: nomic `search_query:`/`search_document:`, a Qwen3-Embedding query instruction (documents bare) and EmbeddingGemma's task prefixes; other models get none. Changing a model's prefixes also requires re-embedding.

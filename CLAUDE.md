# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Python 3.13 / uv project that imports OneNote notebooks (`.one` files, folders, `.onepkg`) into a local SQLite knowledge base. The KB supports hybrid keyword + semantic search and is exposed to Claude as an MCP server. Embeddings (and the optional `kb ask` chat) come from LM Studio's OpenAI-compatible server. The original plan is in `plans/onenote-knowledge-base.md`.

## Commands

```sh
uv sync                                   # install (the project is a package; the `kb` script comes from cli.py)
uv run pytest                             # all tests
uv run pytest tests/test_store.py::test_upsert_search_and_replace   # single test
KB_SAMPLE_NOTEBOOK=~/OneNote/Computer uv run pytest tests/test_parse.py   # parse a real notebook
uv run kb import <folder|.one|.onepkg>    # incremental: unchanged pages skipped, removed ones deleted
uv run kb import "Computer 20261112" --strip-date   # or --as Computer: update an existing notebook from a newer export
uv run kb import-all ~/OneNote [--dry-run]   # every export folder in it, dates stripped, newest export per name
uv run kb remove <notebook> [-y]          # delete a notebook from the KB
uv run kb embed                           # backfill embeddings (needs LM Studio + embedding model loaded)
uv run kb search "query" / kb show <page_id> / kb stats / kb ask "question"
uv run kb save <page_id>... -o <dir|file.md>   # export pages as Markdown (markdown.py)
uv run kb chat                            # interactive RAG chat via LM Studio (needs a chat model loaded)
uv run kb serve-mcp                       # MCP server on stdio
```

- **LM Studio:** load the embedding model with `~/.cache/lm-studio/bin/lms load text-embedding-nomic-embed-text-v1.5`.
- **Shell warning:** the shell has `VIRTUAL_ENV=venv` set, so uv prints a mismatch warning on every command. uv still uses `.venv`, and the stray `venv/` dir is unused.
- **Settings:** come from `KB_*` env vars or `.env` (`config.py`). `KB_DB_PATH` is expanded for `~`, and relative paths resolve against the project root. The DB defaults to `data/kb.sqlite`, which is gitignored and can be rebuilt by re-importing.

## Architecture

Pipeline (`ingest.import_path`): `onenote.extract.iter_one_files` → `onenote.parse.parse_one_file` → content-hash diff against `store.page_hashes` → `chunking.chunk_text` → `Store.upsert_page` → `embed_missing` (LM Studio).

### OneNote parsing (the fragile part)

- **pyOneNote is patched at runtime.** `_pyonenote_fixes.apply()` (called on import of `parse.py`) monkeypatches upstream bugs. Its `ObjectSpaceObjectStreamOfIDs.read()` never advanced, so every object reference resolved wrong. Its `PropertySet` lacked `ArrayOfPropertyValues` and nested property-set support. Its `FileNodeListFragment` read nodes until the fragment ran out, parsing stale bytes after a list's end as garbage nodes; the patch stops at the node count from the file's transaction log (`_list_sizes`). The git dependency is pinned to an exact rev in `pyproject.toml` because the patch replaces internals. Re-check the patch before bumping it.
- **One object space = one page.** `_collect_spaces` walks the raw file-node tree itself, tracking object space (`ObjectSpaceManifestListReferenceFND`) and revisions (`RevisionManifestStart*`, role declarations, `RootObjectReference*`).
- **Pages are rendered from the newest revision.** `_Space.current()` picks the latest role-1 revision in the default context. `resolve()` merges objects up the `ridDependent` chain, so pages render from their newest revision, not stale copies.
- **Rendering walks children from the root.** `_PageRenderer` goes root `jcidPageManifestNode` → `jcidPageNode` → title/outlines → outline elements → rich text and tables.
- **Misleading upstream names.** pyOneNote's property names for child lists are wrong: `ElementChildNodesOfVersionHistory` means ElementChildNodes and `ContentChildNodesOfPageManifest` means ContentChildNodes (see the constants in `parse.py`).
- **Text decoding.** `TextExtendedAscii` arrives as hex, or as ASCII bytes wrongly decoded as UTF-16LE (`_decode_ascii` handles both). `_clean` strips `﷟HYPERLINK` field codes.
- **Ids and attachments.** `SectionFile.source_key` is `notebook/section_group/section`, built from the notebook *name*, not the file location. A page's stable id is `page_key = f"{source_key}#{space}"`. So a re-exported or renamed copy imported under the same name (`kb import --as NAME`, or `--strip-date` via `extract.strip_date`) updates that notebook in place. Whole-notebook imports (folder or .onepkg) also delete pages of sections that no longer exist (`Store.notebook_sources`). Old DBs that used absolute-path keys are rewritten once by `Store._migrate` (`meta.key_version` = 2). Text/PDF attachments become extra pages (`space = "file-<guid>"`).

### Storage (`store.py`)

- **Tables.** `pages`, `chunks`, FTS5 table `chunks_fts` (rowid = chunk id), and the sqlite-vec table `vec_chunks` (rowid = chunk id, cosine).
- **Lazy vector table.** `vec_chunks` is created on the first embedding, sized from the vector, and its dimension is recorded in `meta`. A dimension change raises an error; the fix is `kb reset-embeddings`.
- **Manual index cleanup.** FTS and vec rows are deleted manually whenever chunks are replaced or pages removed. They are not foreign keys, so keep `_delete_chunk_index` in sync with any new delete path.
- **Hybrid search.** `search()` fuses keyword (bm25, stopword-filtered OR query) and vector rankings with reciprocal rank fusion and returns the best chunk per page. It degrades to keyword-only when there are no embeddings or LM Studio is down; the CLI and MCP both do this.

### MCP server (`mcp_server.py`)

- Uses mcp 2.x: `MCPServer` from `mcp.server.mcpserver`. `FastMCP` no longer exists in 2.x.
- Tools: `search_notes`, `get_page`, `list_notebooks`, `list_pages`.
- Stdout is the protocol channel, so don't print there. Logging goes to stderr.

`kb chat` reads input through prompt_toolkit (`_line_reader`, history in `data/chat_history`). It falls back to plain `console.input` when stdin isn't a TTY, so piping commands into it still works for testing. It re-runs retrieval every turn, using the previous question plus the current one so follow-ups retrieve well. `/savechat` writes the whole session (kept across `/clear`) via `markdown.save_chat`; check it before `/save` since both start with `/save`. It sends the last `--history` exchanges, with their retrieved notes, back to the model. `embeddings.strip_thinking` removes `<think>` blocks from the stream. Thinking off (`--no-think`, `/think off`, `KB_THINKING=false`) sends `reasoning_effort="none"`, which LM Studio honors (tested with qwen3: 10s down to 0.3s). If the server rejects it, `LMStudio._create` retries with `/no_think` appended. With thinking on, LM Studio streams reasoning in a separate `reasoning_content` delta, not in `content`.

Page text format (produced by `parse.py`, consumed by `markdown.py`): two spaces of indent per outline level, and table rows as `| a | b |` lines. `markdown.page_to_markdown` turns depth-0 lines into paragraphs, deeper lines into nested bullets, and runs of table rows into tables (first row becomes the header).

Embeddings (`embeddings.LMStudio`) add the nomic `search_query:` / `search_document:` prefixes when the model name contains "nomic".

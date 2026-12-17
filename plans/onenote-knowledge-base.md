# OneNote → searchable knowledge base with AI chat

## Context
The user wants to import local OneNote files (`.one` / `.onepkg`) into a searchable knowledge base in Python, then search and chat over it with AI. Decisions:
- **Source:** local `.one` / `.onepkg` files
- **AI:** LM Studio (local, OpenAI-compatible server at `http://localhost:1234/v1`)
- **Interface:** MCP server so Claude (Desktop / Code) can search the KB during chat

Interpretation: LM Studio creates the **embeddings** for semantic search, so indexing stays local. Claude is the chat front end through MCP. A small `kb ask` CLI command also answers questions with an LM Studio chat model, for fully local use.

Starting point: an empty uv project (`pyproject.toml`, `main.py`, Python 3.13).

## Architecture
```
.onepkg ──(cab extract)──► .one files ──(pyOneNote parse)──► pages (title, section, text, embedded files)
   ──► chunker ──► LM Studio /v1/embeddings ──► SQLite (pages, chunks, FTS5, sqlite-vec)
                                                     ▲
                       MCP server (search / get_page / list) ◄── Claude
                       kb CLI (import / search / ask)
```

Storage is a single SQLite file (`data/kb.sqlite`):
- **FTS5** for keyword search
- **sqlite-vec** for vector search
- **Hybrid ranking** combines the two with reciprocal rank fusion

There is no server to run besides LM Studio.

## Package layout (`src/knowledgebase/`)
| File | Responsibility |
|---|---|
| `config.py` | Settings from env / `.env`: DB path, LM Studio base URL, embedding model name, chat model name, chunk size |
| `onenote/extract.py` | Unpack `.onepkg` (a CAB archive) into a temp dir. Use the `cabarchive` lib, with `cabextract` (brew) as a fallback. Walk folders for `.one` files and skip `OneNote_RecycleBin`. |
| `onenote/parse.py` | Wrap **pyOneNote**: open each `.one` and walk its objects. Gather page titles and RichText text (`RichEditTextUnicode` / `TextExtendedAscii`) grouped by page. Collect embedded files, and pull text from embedded `.txt`/`.pdf` attachments where possible. Return `Page(notebook, section, title, created, modified, text, source_path)` dataclasses. |
| `chunking.py` | Split on paragraphs into ~800-token chunks with overlap. Prefix each chunk with `Notebook > Section > Page`. |
| `embeddings.py` | Use the `openai` client pointed at LM Studio. Batch the embedding calls and check the vector dimension on first use. |
| `store.py` | Schema, upsert, and deletion of stale chunks on re-import. Pages are keyed by a content hash, so re-imports are incremental. Holds the `search_keyword`, `search_vector` and `search_hybrid` functions. |
| `ingest.py` | Runs the pipeline: extract → parse → hash-diff → chunk → embed → store. Shows a progress bar (rich). |
| `mcp_server.py` | Built on FastMCP (`mcp` SDK), stdio transport. Tools: `search_notes(query, limit, notebook?)` returns snippets, page ids and paths; `get_page(page_id)` returns the full page text; `list_notebooks()`; `list_pages(notebook, section?)`. |
| `cli.py` | Typer app `kb`. Commands: `import <path...>`, `search <query>`, `ask <question>` (RAG over LM Studio chat), `stats`, `serve-mcp`. |

Changes to the existing project:
- `pyproject.toml`: add dependencies and a `[project.scripts] kb = "knowledgebase.cli:app"` entry.
- Delete `main.py`, or turn it into a thin shim.
- `README.md`: document setup, LM Studio model choice, and the MCP config snippet.

## Dependencies
`pyOneNote` (from its GitHub repo via uv git source if it's not on PyPI), `cabarchive`, `openai`, `sqlite-vec`, `mcp`, `typer`, `rich`, `pydantic-settings`, `pypdf` (attachment text). Dev dependency: `pytest`.

LM Studio needs:
- an embedding model loaded, e.g. `text-embedding-nomic-embed-text-v1.5`
- a chat model loaded only for `kb ask`

## Risks / notes
- **The .one format is undocumented.** pyOneNote pulls out text and embedded files reliably but not layout. Tables and ink come through as plain text or not at all. Implementation **step 1** is a spike: run pyOneNote on one of the user's real files and confirm that text and page grouping come out usable before building the rest. If page grouping is poor, fall back to one "page" per section file.
- Files from OneNote for Mac or the cloud may not be stored locally as `.one`. They need exporting from Windows OneNote as `.onepkg`, or downloading the notebook. The README will cover this.
- Data never leaves the machine except the snippets Claude retrieves through MCP.

## Implementation order
1. Spike the pyOneNote parse on a sample file, then write `parse.py` and `extract.py`.
2. `store.py` schema, then `chunking.py`, then `embeddings.py`.
3. `ingest.py` and the `kb import` / `kb search` commands.
4. `mcp_server.py` and `kb serve-mcp`.
5. `kb ask` (LM Studio RAG).
6. README and tests.

## Verification
- `uv run pytest`: unit tests for chunking, store upsert and hybrid search (fake embedder), and the parser against a small sample `.one` fixture.
- `uv run kb import ~/path/to/Notebook.onepkg`, then `kb stats` shows page and chunk counts.
- `uv run kb search "some phrase I know is in my notes"` returns the right page.
- `uv run kb ask "..."` with LM Studio running gives an answer that cites pages.
- MCP: `claude mcp add kb -- uv --directory /path/to/KnowledgeBase run kb serve-mcp`. In Claude Code, ask a question about the notes and confirm that `search_notes` / `get_page` are called and the answer is grounded. Also check it with `npx @modelcontextprotocol/inspector`.

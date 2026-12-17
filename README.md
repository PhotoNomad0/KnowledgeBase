# KnowledgeBase

Import OneNote notebooks (`.one` / `.onepkg`) into a local, searchable knowledge base and chat with it through Claude (MCP), or locally through LM Studio.

- **Parsing:** [pyOneNote](https://github.com/DissectMalware/pyOneNote) with fixes in `src/knowledgebase/onenote/_pyonenote_fixes.py`. Each page is rebuilt from its newest revision: title, nested outlines and tables. Text from `.txt`/`.pdf` attachments is indexed as separate pages.
- **Storage:** a single SQLite file (`data/kb.sqlite`). It holds an FTS5 keyword index and a [sqlite-vec](https://github.com/asg017/sqlite-vec) vector index, combined by reciprocal rank fusion.
- **Embeddings:** LM Studio (OpenAI-compatible server, default `http://localhost:1234/v1`). Nothing leaves your machine during import.
- **Chat:** an MCP server for Claude Code / Claude Desktop, plus `kb ask` for fully local answers.

## Setup

```sh
uv sync
brew install cabextract        # only needed for .onepkg files
```

In LM Studio, start the server and load an embedding model. The default is `text-embedding-nomic-embed-text-v1.5`:

```sh
lms load text-embedding-nomic-embed-text-v1.5
```

## Usage

```sh
uv run kb import ~/OneNote/Computer      # a notebook folder, a .one file, or a .onepkg
uv run kb stats
uv run kb search "router firmware update"
uv run kb show 398                             # full page text by id
uv run kb save 398 412 -o ~/Desktop/notes     # save pages as Markdown (folder, or a .md path for one page)
uv run kb ask "Which local model was best for transcripts?"   # one-off answer; needs a chat model loaded in LM Studio
uv run kb chat                                 # interactive chat with your notes (LM Studio chat model)
```

`kb chat` has a full line editor: ←/→, Backspace, Delete, Home/End, and ↑/↓ to recall earlier questions (saved in `data/chat_history`). It retrieves notes for every question, keeps the last few exchanges so follow-up questions work, and streams the answer. Inside the chat, `/help` lists the commands, `/sources` lists the pages used for the last answer, `/show N` prints a page, `/save N [path]` saves it as Markdown, `/savechat [folder or file.md]` saves the whole session (questions, answers and their sources; default `./Chat YYYY-MM-DD HHMM.md`), `/think on|off` toggles thinking, `/clear` starts over, and `/quit` exits. Options: `--notebook NAME`, `-n` (pages per question), `--history` (exchanges kept), `--no-think`. Pick the model with `KB_CHAT_MODEL`, e.g. `KB_CHAT_MODEL=qwen/qwen3-14b uv run kb chat`.

**Thinking:** reasoning models (Qwen3, gemma-4 thinking, etc.) think before answering, which is often much slower. `--no-think` (on `kb chat` and `kb ask`) or `KB_THINKING=false` skips the thinking step. It sends `reasoning_effort="none"`, and falls back to Qwen's `/no_think` switch if the server rejects that.

- **Re-importing:** run the same command again. Unchanged pages are skipped, edited pages are re-indexed, and deleted pages/sections are removed.
- **Newer exports of the same notebook:** pages are matched by *notebook name* + section path + OneNote's internal page id, not by file location. To update `Computer` from a dated export such as `Computer 20261112`, use either:
  - `kb import "Computer 20261112" --strip-date`: drops a trailing date from the folder name (`20261112`, `2026-11-12`, `(11-12-2026)`, …). Set `KB_STRIP_DATE=true` to make this the default.
  - `kb import "Some Export" --as Computer`: picks the notebook name explicitly.

  Without either, the export is imported as a separate notebook named `Computer 20261112`.
- **A whole folder of exports:** `kb import-all ~/OneNote` imports every notebook folder (and `.onepkg`) inside it, with dates stripped: `Computer 20261112` updates `Computer`, `Recipes 20260831` becomes `Recipes`, and so on. If the folder holds several exports of one notebook, only the newest (by the date in its name) is imported. `--dry-run` shows the plan; `--keep-date` keeps the folder names as they are.
- **Removing a notebook:** `kb remove "Computer 20261112"` deletes its pages, chunks and embeddings (it asks first; `-y` skips the question). Your OneNote files are never touched.
- **No embedding model:** if LM Studio isn't running or has no embedding model loaded, import still works with keyword search only. Run `kb embed` later to add the embeddings.
- **Changing embedding model:** set `KB_EMBEDDING_MODEL`, then run `kb reset-embeddings && kb embed`.

### Where to get the files

- **OneNote for Windows (desktop):** notebooks saved to a local folder are already `.one` files. *File → Export → Notebook → OneNote Package* gives a `.onepkg`.
- **OneNote for Mac / web (OneDrive):** notebooks are stored in the cloud, not as local `.one` files. Download or export the notebook from OneNote for Windows or OneDrive first.

## Use with Claude (MCP)

The server provides these tools: `search_notes`, `get_page`, `list_notebooks`, `list_pages`.

**Claude Code:**

```sh
claude mcp add onenote-kb -- uv --directory /path/to/KnowledgeBase run kb serve-mcp
```

**Claude Desktop** (`~/Library/Application Support/Claude/claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "onenote-kb": {
      "command": "/full/path/to/uv",
      "args": ["--directory", "/path/to/KnowledgeBase", "run", "kb", "serve-mcp"]
    }
  }
}
```

Then ask things like *"Search my notes: how did I set up the backup drive?"*. Claude only sees the snippets and pages it retrieves. When LM Studio isn't available, the server falls back to keyword search.

## Configuration

Set these as environment variables or in a `.env` file:

| Variable | Default |
|---|---|
| `KB_DB_PATH` | `data/kb.sqlite` (`~` is expanded; relative paths are relative to the project) |
| `KB_LMSTUDIO_URL` | `http://localhost:1234/v1` |
| `KB_EMBEDDING_MODEL` | `text-embedding-nomic-embed-text-v1.5` |
| `KB_CHAT_MODEL` | first loaded non-embedding model |
| `KB_STRIP_DATE` | `false` (set `true` to always strip trailing dates from notebook folder names) |
| `KB_THINKING` | `true` (set `false` to skip reasoning by default) |
| `KB_CHUNK_CHARS` / `KB_CHUNK_OVERLAP` | `2000` / `200` |

## Tests

```sh
uv run pytest
KB_SAMPLE_NOTEBOOK=~/OneNote/Computer uv run pytest   # also parse a real notebook
```

## Limitations

- Images, ink and handwriting aren't indexed (no OCR). Only text and text/PDF attachments are.
- Text order within a page follows OneNote's outline structure. Freely positioned outlines may appear in a different order than on screen.

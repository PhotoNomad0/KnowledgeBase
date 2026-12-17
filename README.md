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
uv run kb ask "Which local model was best for transcripts?"   # needs a chat model loaded in LM Studio
```

- **Re-importing:** run the same command again. Unchanged pages are skipped, edited pages are re-indexed, and deleted pages/sections are removed.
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
| `KB_DB_PATH` | `data/kb.sqlite` |
| `KB_LMSTUDIO_URL` | `http://localhost:1234/v1` |
| `KB_EMBEDDING_MODEL` | `text-embedding-nomic-embed-text-v1.5` |
| `KB_CHAT_MODEL` | first loaded non-embedding model |
| `KB_CHUNK_CHARS` / `KB_CHUNK_OVERLAP` | `2000` / `200` |

## Tests

```sh
uv run pytest
KB_SAMPLE_NOTEBOOK=~/OneNote/Computer uv run pytest   # also parse a real notebook
```

## Limitations

- Images, ink and handwriting aren't indexed (no OCR). Only text and text/PDF attachments are.
- Text order within a page follows OneNote's outline structure. Freely positioned outlines may appear in a different order than on screen.

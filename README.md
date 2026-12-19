# KnowledgeBase

Import OneNote notebooks (`.one` / `.onepkg`), Markdown and PDF files into a local, searchable knowledge base and chat with it through Claude (MCP), or locally through LM Studio.

- **Parsing:** [pyOneNote](https://github.com/DissectMalware/pyOneNote) with fixes in `src/knowledgebase/onenote/_pyonenote_fixes.py`. Each page is rebuilt from its newest revision: title, nested outlines and tables. Text from `.txt`/`.pdf` attachments is indexed as separate pages.
- **Storage:** a single SQLite file (`data/kb.sqlite`). It holds an FTS5 keyword index and a [sqlite-vec](https://github.com/asg017/sqlite-vec) vector index, combined by reciprocal rank fusion.
- **Embeddings:** LM Studio (OpenAI-compatible server, default `http://localhost:1234/v1`). Nothing leaves your machine during import.
- **Chat:** an MCP server for Claude Code / Claude Desktop, plus `kb chat` / `kb ask` for fully local answers.

## Setup

```sh
uv sync
brew install cabextract        # only needed for .onepkg files
```

In LM Studio, start the server and download an embedding model; it is loaded automatically when needed. The default is Qwen3-Embedding-0.6B (`text-embedding-qwen3-embedding-0.6b`; download it from LM Studio's Discover tab by searching "qwen3-embedding").

## Usage

```sh
uv run kb import ~/OneNote/Computer           # a notebook folder, a .one file, or a .onepkg
uv run kb import ~/Documents/Manuals          # a folder of .md / .pdf files (subfolders included)
uv run kb import router.pdf --as Manuals       # one file, into the notebook "Manuals"
uv run kb import-all ~/OneNote                 # every notebook export in a folder, dates stripped from names
uv run kb remove "Old Notebook"                # delete a notebook from the KB
uv run kb stats
uv run kb search "router firmware update"
uv run kb show 398                             # full page text by id
uv run kb save 398 412 -o ~/Desktop/notes     # save pages as Markdown (folder, or a .md path for one page)
uv run kb ask "Which local model was best for transcripts?"   # one-off answer; needs a chat model loaded in LM Studio
uv run kb chat                                 # interactive chat with your notes (LM Studio chat model)
uv run kb models                               # chat models on the LM Studio server (● = loaded)
uv run kb config                               # show saved settings; kb config set/unset KEY VALUE
```

### Command reference

Run each with `uv run kb …`. `kb COMMAND --help` lists every option.

| Command | What it does | Main options |
|---|---|---|
| `import PATH…` | Import or re-import notebook folders, `.one`, `.onepkg`, `.md` or `.pdf` files. Unchanged pages are skipped and removed ones are deleted. | `--as NAME`, `--strip-date` / `--keep-date` |
| `import-all FOLDER` | Import every notebook export in a folder, with dates stripped from names and only the newest export of each notebook. | `--dry-run` (`-n`), `--keep-date` |
| `remove NOTEBOOK` | Delete a notebook's pages, chunks and embeddings from the KB. | `-y` (don't ask) |
| `embed` | Add embeddings for chunks that don't have one yet. Needs LM Studio, and loads the embedding model. | |
| `reset-embeddings` | Drop all embeddings, e.g. after changing `embedding_model`. Then run `kb embed`. | |
| `stats` | Show what's in the KB, and which embedding model made its vectors. | |
| `search "QUERY"` | Hybrid keyword + semantic search, with the best match per page. | `-n` (results, default 8), `--notebook` |
| `show PAGE_ID` | Print a page's full text. | |
| `save PAGE_ID…` | Save pages as Markdown. | `-o` (folder, or a `.md` path for one page) |
| `ask "QUESTION"` | Answer one question from your notes with the LM Studio chat model. | `-n`, `--no-think`, `-m MODEL`, `--url` |
| `chat` | Interactive chat with your notes; type `/help` inside for its commands. | `-n`, `--notebook`, `--history`, `--no-think`, `-m MODEL`, `--url` |
| `models` | List the models on the LM Studio server (● = loaded). | `--all` (include embedding models), `--url` |
| `config` | Show saved settings. | |
| `config set KEY VALUE` / `config unset KEY` | Save or remove a per-machine setting: `url`, `embedding_url`, `model`, `embedding_model`, `thinking`, `api_key`. | |
| `serve-mcp` | Run the MCP server on stdio for Claude Code / Claude Desktop. | |

`kb chat` has a full line editor: ←/→, Backspace, Delete, Home/End, and ↑/↓ to recall earlier questions (saved in `data/chat_history`). It retrieves notes for every question, keeps the last few exchanges so follow-up questions work, and streams the answer. Inside the chat, `/help` lists the commands, `/sources` lists the pages used for the last answer, `/show N` prints a page, `/save N [path]` saves it as Markdown, `/savechat [folder or file.md]` saves the whole session (questions, answers and their sources; default `./Chat YYYY-MM-DD HHMM.md`), `/think on|off` toggles thinking, `/model` lists the server's models and `/model N` switches (loading it if needed), `/url` changes the LM Studio server, `/clear` starts over, and `/quit` exits. Options: `--notebook NAME`, `-n` (matching chunks per question, default 12; up to 4 from one page, sent together in page order), `--history` (exchanges kept), `--no-think`, `--model NAME`, `--url SERVER`. `/think`, `/model` and `/url` are saved, so the next chat starts the same way; the command-line options apply to one run only.

**Thinking:** reasoning models (Qwen3, gemma-4 thinking, etc.) think before answering, which is often much slower. `--no-think` (on `kb chat` and `kb ask`) or `KB_THINKING=false` skips the thinking step. It sends `reasoning_effort="none"`, and falls back to Qwen's `/no_think` switch if the server rejects that.

- **Re-importing:** run the same command again. Unchanged pages are skipped, edited pages are re-indexed, and deleted pages/sections are removed.
- **Markdown and PDF files:** importing a folder picks up every `.md`, `.markdown` and `.pdf` in it, next to any `.one` files (hidden folders and `node_modules` are skipped). The folder becomes the notebook and each file a section.
  - A Markdown file is one page, titled by its front matter `title`, first `# heading` or file name.
  - A PDF is one page per PDF page (`Manual, p. 12`). Scanned PDFs without a text layer, and PDFs that need a password, are reported as errors.
  - A single file goes into the notebook named after its folder, or the one given with `--as`. Don't add loose files to a notebook you also import as a whole folder or `.onepkg`: the next whole import removes everything that isn't in it. Give them their own notebook instead.
  - `kb import-all` only looks for OneNote exports, but Markdown and PDF files inside those folders are imported too.
- **Newer exports of the same notebook:** pages are matched by *notebook name* + section path + OneNote's internal page id, not by file location. To update `Computer` from a dated export such as `Computer 20261112`, use either:
  - `kb import "Computer 20261112" --strip-date`: drops a trailing date from the folder name (`20261112`, `2026-11-12`, `(11-12-2026)`, …). Set `KB_STRIP_DATE=true` to make this the default.
  - `kb import "Some Export" --as Computer`: picks the notebook name explicitly.

  Without either, the export is imported as a separate notebook named `Computer 20261112`.
- **A whole folder of exports:** `kb import-all ~/OneNote` imports every notebook folder (and `.onepkg`) inside it, with dates stripped: `Computer 20261112` updates `Computer`, `Recipes 20260831` becomes `Recipes`, and so on. If the folder holds several exports of one notebook, only the newest (by the date in its name) is imported. `--dry-run` shows the plan; `--keep-date` keeps the folder names as they are.
- **Removing a notebook:** `kb remove "Computer 20261112"` deletes its pages, chunks and embeddings (it asks first; `-y` skips the question). Your OneNote files are never touched.
- **No embedding model:** if LM Studio isn't running or the embedding model isn't downloaded, import still works with keyword search only. Run `kb embed` later to add the embeddings.
- **Changing embedding model:** vectors from different models can't be compared, so the KB records which model made them. Set the new one with `kb config set embedding_model NAME`, then run `kb reset-embeddings && kb embed`. Until then, search falls back to keywords and `kb embed` refuses to mix models. Any LM Studio embedding model works; nomic, Qwen3-Embedding and EmbeddingGemma also get the query/document prefixes they were trained with. A KB embedded before this change is assumed to hold `text-embedding-nomic-embed-text-v1.5` vectors (the old default): keep that model with `kb config set embedding_model text-embedding-nomic-embed-text-v1.5`, or re-embed.

### Saved settings and LM Studio on another PC

Choices made in the chat, or with `kb config set`, are saved per machine in `~/.config/knowledgebase/config.json` (`%APPDATA%\knowledgebase\config.json` on Windows; `KB_CONFIG` overrides the path). They take priority over `KB_*` variables and `.env`.

```sh
uv run kb config set url 192.168.1.20          # chat and embeddings via LM Studio on another PC (port 1234 assumed)
uv run kb config set model qwen/qwen3-14b      # chat model; see `kb models`
uv run kb config set thinking off
uv run kb config set embedding_url localhost   # optional: keep embeddings on this machine
uv run kb config unset url                     # back to the default (localhost)
uv run kb chat --url 192.168.1.20 -m qwen/qwen3-8b   # one-off, not saved
```

On the other PC, turn on *Serve on Local Network* in LM Studio's Developer tab (and allow port 1234 through its firewall). Choosing a model that isn't loaded loads it on that server. Search needs the same embedding model (`kb stats` shows which) wherever `embedding_url` points: vectors from a different model don't match the stored ones. Without it, search falls back to keywords.

### Where to get the files

- **OneNote for Windows (desktop):** notebooks saved to a local folder are already `.one` files. *File → Export → Notebook → OneNote Package* gives a `.onepkg`.
- **OneNote for Mac / web (OneDrive):** notebooks are stored in the cloud, not as local `.one` files. Download or export the notebook from OneNote for Windows or OneDrive first.

## Use with Claude (MCP)

The server provides these tools: `search_notes`, `get_page`, `list_notebooks`, `list_pages`.

**Claude Code:**

```sh
claude mcp add onenote-kb -- uv --directory /path/to/KnowledgeBase run kb serve-mcp
```

**Claude Desktop** (`~/Library/Application Support/Claude/claude_desktop_config.json`; Claude Desktop needs the full path to `uv`, from `which uv`):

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

Set these as environment variables or in a `.env` file. Values saved with `kb config` / in the chat (key names in brackets) take priority:

| Variable | Default |
|---|---|
| `KB_DB_PATH` | `data/kb.sqlite` (`~` is expanded; relative paths are relative to the project) |
| `KB_LMSTUDIO_URL` | `http://localhost:1234/v1` (`url` in `kb config`; `192.168.1.20` or `pc.local:1234` also work) |
| `KB_EMBEDDING_URL` | same as the LM Studio URL (`embedding_url`) |
| `KB_EMBEDDING_MODEL` | `text-embedding-qwen3-embedding-0.6b` |
| `KB_CHAT_MODEL` | first loaded non-embedding model (`model`) |
| `KB_STRIP_DATE` | `false` (set `true` to always strip trailing dates from notebook folder names) |
| `KB_THINKING` | `true` (`thinking`; set `false` to skip reasoning by default) |
| `KB_CONFIG` | `~/.config/knowledgebase/config.json` (the saved-settings file) |
| `KB_CHUNK_CHARS` / `KB_CHUNK_OVERLAP` | `2000` / `200` |

## Tests

```sh
uv run pytest
KB_SAMPLE_NOTEBOOK=~/OneNote/Computer uv run pytest   # also parse a real notebook
```

To compare LM Studio chat models on this or another PC, see [benchmarks/README.md](benchmarks/README.md).

## Limitations

- Images, ink and handwriting aren't indexed (no OCR). Only text, text/PDF attachments, and Markdown and PDF files are.
- Text order within a page follows OneNote's outline structure. Freely positioned outlines may appear in a different order than on screen.

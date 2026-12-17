"""SQLite storage: pages, chunks, FTS5 keyword index and sqlite-vec vector index."""

import re
import sqlite3
import struct
from dataclasses import dataclass
from pathlib import Path

import sqlite_vec

# DBs embedded before the model name was recorded all used the old default
LEGACY_EMBEDDING_MODEL = "text-embedding-nomic-embed-text-v1.5"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS pages (
    id INTEGER PRIMARY KEY,
    page_key TEXT UNIQUE NOT NULL,
    source_key TEXT NOT NULL,
    notebook TEXT NOT NULL,
    section_group TEXT NOT NULL,
    section TEXT NOT NULL,
    title TEXT NOT NULL,
    text TEXT NOT NULL,
    created TEXT,
    modified TEXT,
    content_hash TEXT NOT NULL,
    imported_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS pages_source ON pages(source_key);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
    ord INTEGER NOT NULL,
    text TEXT NOT NULL,
    embedded INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS chunks_page ON chunks(page_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(title, text, tokenize='porter unicode61');
"""

RRF_K = 60


@dataclass
class Hit:
    chunk_id: int
    page_id: int
    score: float
    title: str
    notebook: str
    section_group: str
    section: str
    modified: str
    text: str
    ord: int = 0  # position of the chunk within its page

    @property
    def path(self) -> str:
        return " > ".join(p for p in (self.notebook, self.section_group, self.section, self.title) if p)


def _f32(vec: list[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *vec)


STOPWORDS = set(
    "a an and are as at be best by can do does for from how i in is it my of on or should the to was what "
    "when where which who why will with you your me we our did has have about any".split()
)


def fts_query(q: str) -> str:
    words = re.findall(r"\w+", q.lower())
    kept = [w for w in words if w not in STOPWORDS] or words
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(kept))


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.enable_load_extension(True)
        sqlite_vec.load(self.db)
        self.db.enable_load_extension(False)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """v1 keyed sections by absolute file path; v2 by notebook + section path (no re-embedding needed)."""
        row = self.db.execute("SELECT value FROM meta WHERE key='key_version'").fetchone()
        if row and int(row[0]) >= 2:
            return
        rows = self.db.execute(
            "SELECT id, page_key, notebook, section_group, section FROM pages ORDER BY imported_at DESC, id DESC"
        ).fetchall()
        used: set[str] = set()
        duplicates: list[int] = []  # same notebook imported from two folders: keep the newest import
        with self.db:
            self.db.execute("UPDATE pages SET page_key = 'migrating:' || id")
            for r in rows:
                source = "/".join(p for p in (r["notebook"], r["section_group"], r["section"]) if p)
                key = f"{source}#{r['page_key'].rsplit('#', 1)[-1]}"
                if key in used:
                    duplicates.append(r["id"])
                    continue
                used.add(key)
                self.db.execute("UPDATE pages SET source_key = ?, page_key = ? WHERE id = ?", (source, key, r["id"]))
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('key_version', '2')")
        self.delete_pages(duplicates)

    def close(self) -> None:
        self.db.close()

    # ----- vectors -----
    @property
    def dim(self) -> int | None:
        row = self.db.execute("SELECT value FROM meta WHERE key='dim'").fetchone()
        return int(row[0]) if row else None

    @property
    def embedding_model(self) -> str | None:
        """The model the stored vectors came from (None when there are none)."""
        if self.dim is None:
            return None
        row = self.db.execute("SELECT value FROM meta WHERE key='embedding_model'").fetchone()
        return row[0] if row else LEGACY_EMBEDDING_MODEL

    def check_embedding_model(self, model: str) -> None:
        """Refuse to mix vectors from different models: they aren't comparable."""
        stored = self.embedding_model
        if stored is not None and stored != model:
            raise RuntimeError(
                f"Stored embeddings come from {stored}, not {model}. "
                "Run `kb reset-embeddings` then `kb embed` to re-embed with the new model."
            )

    def _ensure_vec(self, dim: int, model: str | None) -> None:
        cur = self.dim
        if cur is None:
            self.db.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS vec_chunks USING vec0(embedding float[{dim}] distance_metric=cosine)"
            )
            self.db.execute("INSERT INTO meta VALUES ('dim', ?)", (str(dim),))
            if model:
                self.db.execute("INSERT OR REPLACE INTO meta VALUES ('embedding_model', ?)", (model,))
        elif cur != dim:
            raise RuntimeError(
                f"Embedding size changed ({cur} -> {dim}). Run `kb reset-embeddings` after switching models."
            )

    def reset_embeddings(self) -> None:
        with self.db:
            self.db.execute("DROP TABLE IF EXISTS vec_chunks")
            self.db.execute("DELETE FROM meta WHERE key IN ('dim', 'embedding_model')")
            self.db.execute("UPDATE chunks SET embedded = 0")

    def add_embeddings(self, chunk_ids: list[int], vectors: list[list[float]], model: str | None = None) -> None:
        if not chunk_ids:
            return
        if model:
            self.check_embedding_model(model)
        self._ensure_vec(len(vectors[0]), model)
        with self.db:
            for cid, vec in zip(chunk_ids, vectors, strict=True):
                self.db.execute("DELETE FROM vec_chunks WHERE rowid = ?", (cid,))
                self.db.execute("INSERT INTO vec_chunks(rowid, embedding) VALUES (?, ?)", (cid, _f32(vec)))
                self.db.execute("UPDATE chunks SET embedded = 1 WHERE id = ?", (cid,))

    def chunks_missing_embeddings(self) -> list[tuple[int, str]]:
        return [(r[0], r[1]) for r in self.db.execute("SELECT id, text FROM chunks WHERE embedded = 0 ORDER BY id")]

    # ----- pages -----
    def page_hashes(self, source_key: str) -> dict[str, tuple[int, str]]:
        rows = self.db.execute("SELECT page_key, id, content_hash FROM pages WHERE source_key = ?", (source_key,))
        return {r[0]: (r[1], r[2]) for r in rows}

    def notebook_sources(self, notebook: str) -> list[tuple[int, str]]:
        return [(r[0], r[1]) for r in self.db.execute("SELECT id, source_key FROM pages WHERE notebook = ?", (notebook,))]

    def delete_notebook(self, notebook: str) -> int:
        ids = [pid for pid, _ in self.notebook_sources(notebook)]
        self.delete_pages(ids)
        return len(ids)

    def delete_pages(self, page_ids: list[int]) -> None:
        with self.db:
            for pid in page_ids:
                ids = [r[0] for r in self.db.execute("SELECT id FROM chunks WHERE page_id = ?", (pid,))]
                self._delete_chunk_index(ids)
                self.db.execute("DELETE FROM pages WHERE id = ?", (pid,))

    def _delete_chunk_index(self, chunk_ids: list[int]) -> None:
        has_vec = self.dim is not None
        for cid in chunk_ids:
            self.db.execute("DELETE FROM chunks_fts WHERE rowid = ?", (cid,))
            if has_vec:
                self.db.execute("DELETE FROM vec_chunks WHERE rowid = ?", (cid,))

    def upsert_page(self, meta: dict, chunks: list[str]) -> list[int]:
        """Insert or replace a page and its chunks; returns the new chunk ids (not yet embedded)."""
        with self.db:
            row = self.db.execute("SELECT id FROM pages WHERE page_key = ?", (meta["page_key"],)).fetchone()
            if row:
                pid = row[0]
                old = [r[0] for r in self.db.execute("SELECT id FROM chunks WHERE page_id = ?", (pid,))]
                self._delete_chunk_index(old)
                self.db.execute("DELETE FROM chunks WHERE page_id = ?", (pid,))
                cols = ", ".join(f"{k} = :{k}" for k in meta if k != "page_key")
                self.db.execute(f"UPDATE pages SET {cols}, imported_at = CURRENT_TIMESTAMP WHERE id = :id",
                                {**meta, "id": pid})
            else:
                cols = ", ".join(meta)
                vals = ", ".join(f":{k}" for k in meta)
                pid = self.db.execute(f"INSERT INTO pages ({cols}) VALUES ({vals})", meta).lastrowid
            ids = []
            for i, text in enumerate(chunks):
                cid = self.db.execute(
                    "INSERT INTO chunks (page_id, ord, text) VALUES (?, ?, ?)", (pid, i, text)
                ).lastrowid
                self.db.execute(
                    "INSERT INTO chunks_fts (rowid, title, text) VALUES (?, ?, ?)", (cid, meta["title"], text)
                )
                ids.append(cid)
        return ids

    # ----- search -----
    def search_keyword(self, query: str, k: int = 20) -> list[tuple[int, float]]:
        q = fts_query(query)
        if not q:
            return []
        rows = self.db.execute(
            "SELECT rowid, bm25(chunks_fts, 5.0, 1.0) AS s FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY s LIMIT ?",
            (q, k),
        )
        return [(r[0], -r[1]) for r in rows]

    def search_vector(self, vec: list[float], k: int = 20) -> list[tuple[int, float]]:
        if self.dim is None:
            return []
        rows = self.db.execute(
            "SELECT rowid, distance FROM vec_chunks WHERE embedding MATCH ? AND k = ? ORDER BY distance",
            (_f32(vec), k),
        )
        return [(r[0], 1 - r[1]) for r in rows]

    def search(
        self,
        query: str,
        vec: list[float] | None = None,
        limit: int = 8,
        notebook: str | None = None,
        per_page: int = 1,
    ) -> list[Hit]:
        """Hybrid search (reciprocal rank fusion). Returns up to ``limit`` chunks, best first, with at
        most ``per_page`` chunks from any one page (1 = best chunk per page)."""
        pool = max(limit * 5, 30)
        scores: dict[int, float] = {}
        for ranked in (self.search_keyword(query, pool), self.search_vector(vec, pool) if vec else []):
            for rank, (cid, _) in enumerate(ranked):
                scores[cid] = scores.get(cid, 0.0) + 1.0 / (RRF_K + rank + 1)
        if not scores:
            return []
        ids = sorted(scores, key=scores.get, reverse=True)
        marks = ",".join("?" * len(ids))
        rows = {
            r["cid"]: r
            for r in self.db.execute(
                f"""SELECT c.id AS cid, c.text, c.ord, p.id AS pid, p.title, p.notebook, p.section_group, p.section,
                           p.modified FROM chunks c JOIN pages p ON p.id = c.page_id WHERE c.id IN ({marks})""",
                ids,
            )
        }
        hits: list[Hit] = []
        per: dict[int, int] = {}
        for cid in ids:
            r = rows.get(cid)
            if r is None or per.get(r["pid"], 0) >= per_page:
                continue
            if notebook and r["notebook"].lower() != notebook.lower():
                continue
            per[r["pid"]] = per.get(r["pid"], 0) + 1
            hits.append(Hit(cid, r["pid"], scores[cid], r["title"], r["notebook"], r["section_group"],
                            r["section"], r["modified"] or "", r["text"], r["ord"]))
            if len(hits) >= limit:
                break
        return hits

    # ----- browsing -----
    def get_page(self, page_id: int) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone()

    def list_notebooks(self) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT notebook, COUNT(DISTINCT section_group || '/' || section) AS sections, COUNT(*) AS pages "
            "FROM pages GROUP BY notebook ORDER BY notebook"
        ).fetchall()

    def list_pages(self, notebook: str, section: str | None = None) -> list[sqlite3.Row]:
        sql = "SELECT id, section_group, section, title, modified FROM pages WHERE notebook = ? COLLATE NOCASE"
        args: list = [notebook]
        if section:
            sql += " AND (section = ? COLLATE NOCASE OR section_group = ? COLLATE NOCASE)"
            args += [section, section]
        return self.db.execute(sql + " ORDER BY section_group, section, id", args).fetchall()

    def stats(self) -> dict:
        one = lambda sql: self.db.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "notebooks": one("SELECT COUNT(DISTINCT notebook) FROM pages"),
            "sections": one("SELECT COUNT(DISTINCT source_key) FROM pages"),
            "pages": one("SELECT COUNT(*) FROM pages"),
            "chunks": one("SELECT COUNT(*) FROM chunks"),
            "embedded": one("SELECT COUNT(*) FROM chunks WHERE embedded = 1"),
            "dim": self.dim,
            "embedding_model": self.embedding_model,
        }

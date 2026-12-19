"""Import pipeline: find sections -> parse pages -> diff -> chunk -> store -> embed."""

import hashlib
import logging
from dataclasses import dataclass, field
from pathlib import Path

from .chunking import chunk_text
from .config import Settings
from .documents import parse_file
from .embeddings import LMStudio
from .onenote import iter_one_files
from .onenote.extract import is_whole_notebook, notebook_name_for
from .store import Store

log = logging.getLogger(__name__)


@dataclass
class ImportReport:
    sections: int = 0
    pages_added: int = 0
    pages_updated: int = 0
    pages_unchanged: int = 0
    pages_removed: int = 0
    chunks_embedded: int = 0
    notebook: str = ""
    errors: list[str] = field(default_factory=list)
    embed_error: str = ""


def _hash(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def import_path(
    path: Path,
    store: Store,
    cfg: Settings,
    progress=None,
    notebook: str | None = None,
    strip_dates: bool = False,
) -> ImportReport:
    """Import a notebook folder, .onepkg, .one, Markdown or PDF file.

    Pages are matched by notebook name + section path + page id (OneNote's, or the PDF page number), so importing a newer
    copy of a notebook under the same name (``notebook``, or the folder name with ``strip_dates``)
    updates it in place.
    """
    name = notebook or notebook_name_for(path, strip_dates)
    rep = ImportReport(notebook=name)
    seen_sources: set[str] = set()
    for sf in iter_one_files(path, name):
        rep.sections += 1
        seen_sources.add(sf.source_key)
        if progress:
            progress(f"{sf.section_group + '/' if sf.section_group else ''}{sf.section}")
        try:
            pages = parse_file(sf.path)
        except Exception as e:  # noqa: BLE001 - keep importing other sections
            rep.errors.append(f"{sf.source_key}: {type(e).__name__}: {e}")
            continue

        existing = store.page_hashes(sf.source_key)
        current: set[str] = set()
        for page in pages:
            page_key = f"{sf.source_key}#{page.space}"
            current.add(page_key)
            h = _hash(page.title, page.text, sf.notebook, sf.section_group, sf.section)
            if page_key in existing and existing[page_key][1] == h:
                rep.pages_unchanged += 1
                continue
            if page_key in existing:
                rep.pages_updated += 1
            else:
                rep.pages_added += 1
            crumb = " > ".join(p for p in (sf.notebook, sf.section_group, sf.section, page.title) if p)
            chunks = chunk_text(page.text, crumb, cfg.chunk_chars, cfg.chunk_overlap)
            store.upsert_page(
                {
                    "page_key": page_key,
                    "source_key": sf.source_key,
                    "notebook": sf.notebook,
                    "section_group": sf.section_group,
                    "section": sf.section,
                    "title": page.title,
                    "text": page.text,
                    "created": page.created,
                    "modified": page.modified,
                    "content_hash": h,
                },
                chunks,
            )
        stale = [pid for key, (pid, _) in existing.items() if key not in current]
        store.delete_pages(stale)
        rep.pages_removed += len(stale)

    # Sections that disappeared: only when a whole notebook was imported (not a single file)
    # (sections that failed to parse are in seen_sources, so their pages are kept)
    if is_whole_notebook(path):
        gone = [pid for pid, key in store.notebook_sources(name) if key not in seen_sources]
        store.delete_pages(gone)
        rep.pages_removed += len(gone)

    try:
        rep.chunks_embedded = embed_missing(store, cfg, progress)
    except Exception as e:  # noqa: BLE001 - keyword search still works without embeddings
        rep.embed_error = f"{type(e).__name__}: {e}"
    return rep


def embed_missing(store: Store, cfg: Settings, progress=None) -> int:
    todo = store.chunks_missing_embeddings()
    if not todo:
        return 0
    store.check_embedding_model(cfg.embedding_model)
    lm = LMStudio(cfg)
    done = 0
    step = cfg.embed_batch * 4
    for i in range(0, len(todo), step):
        batch = todo[i : i + step]
        vecs = lm.embed_documents([t for _, t in batch])
        store.add_embeddings([cid for cid, _ in batch], vecs, cfg.embedding_model)
        done += len(batch)
        if progress:
            progress(f"embedded {done}/{len(todo)} chunks")
    return done

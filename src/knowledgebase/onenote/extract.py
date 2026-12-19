"""Find section files (.one, Markdown, PDF) in a notebook folder, a single file, or a .onepkg archive."""

import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

SKIP_DIRS = {"OneNote_RecycleBin"}
MARKDOWN_SUFFIXES = {".md", ".markdown"}
PDF_SUFFIXES = {".pdf"}
DOCUMENT_SUFFIXES = MARKDOWN_SUFFIXES | PDF_SUFFIXES

# A trailing date in a folder/package name: "Computer 20261112", "Computer_2026-11-12",
# "Computer (11-12-2026)", "Computer - 2026.11.12", "Computer 11.12.26"
_TRAILING_DATE = re.compile(
    r"""[\s_\-–—.]*            # separator before the date
        [(\[]?
        (?: (?P<y>(?:19|20)\d{2})[-_.]?(?P<m>\d{2})[-_.]?(?P<d>\d{2})   # yyyymmdd / yyyy-mm-dd
          | (?P<a>\d{1,2})[-_.](?P<b>\d{1,2})[-_.](?P<yy>\d{4}|\d{2})  # mm-dd-yyyy / dd.mm.yy
        )
        (?:[\sT_\-]?\d{2}[:.\-]?\d{2}(?:[:.\-]?\d{2})?)?   # optional time
        [)\]]?\s*$""",
    re.VERBOSE,
)


def strip_date(name: str) -> str:
    """Remove a trailing date (and time) from a notebook name; returns the name unchanged if none."""
    m = _TRAILING_DATE.search(name)
    if not m:
        return name
    if m["y"]:
        ok = 1 <= int(m["m"]) <= 12 and 1 <= int(m["d"]) <= 31
    else:  # month and day in either order
        a, b = int(m["a"]), int(m["b"])
        ok = 1 <= min(a, b) <= 12 and max(a, b) <= 31
    stripped = name[: m.start()].strip() if ok else ""
    return stripped or name


def date_in_name(name: str) -> tuple[int, int, int] | None:
    """The trailing date of a name as (year, month, day), or None. m-d-y is assumed for non-ISO dates
    (d-m-y when the first number can't be a month)."""
    m = _TRAILING_DATE.search(name)
    if not m or strip_date(name) == name:
        return None
    if m["y"]:
        return int(m["y"]), int(m["m"]), int(m["d"])
    a, b, yy = int(m["a"]), int(m["b"]), int(m["yy"])
    year = yy if yy >= 100 else 2000 + yy
    return (year, b, a) if a > 12 else (year, a, b)


def notebook_name_for(path: Path, strip_dates: bool = False) -> str:
    path = path.expanduser().resolve()
    if path.is_dir():
        name = path.name
    elif path.suffix.lower() == ".one" or path.suffix.lower() in DOCUMENT_SUFFIXES:
        name = path.parent.name  # one section of the notebook its folder is
    else:
        name = path.stem if path.is_file() else path.name
    return strip_date(name) if strip_dates else name


@dataclass(frozen=True)
class SectionFile:
    path: Path  # actual file to parse (may be inside a temp dir)
    notebook: str
    section_group: str  # "Group/Sub" or "" for top level
    section: str  # file name; documents keep their extension, so Tips.one and Tips.md don't collide

    @property
    def source_key(self) -> str:
        """Stable id for the section: notebook name + path inside the notebook (not the file location),
        so a re-exported or renamed copy of the notebook maps onto the same pages."""
        return "/".join(p for p in (self.notebook, self.section_group, self.section) if p)


def _is_skipped_document(rel: Path) -> bool:
    """Documents in hidden or dependency folders (.git, .obsidian, .venv, node_modules) aren't notes."""
    return any(part.startswith(".") or part == "node_modules" for part in rel.parts)


def _walk_notebook(root: Path, notebook: str) -> Iterator[SectionFile]:
    for p in sorted(root.rglob("*")):
        suffix = p.suffix.lower()
        is_doc = suffix in DOCUMENT_SUFFIXES
        if not (is_doc or suffix == ".one") or not p.is_file():
            continue
        rel = p.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts) or (is_doc and _is_skipped_document(rel)):
            continue
        yield SectionFile(p, notebook, "/".join(rel.parts[:-1]), p.name if is_doc else p.stem)


def _extract_onepkg(pkg: Path, dest: Path) -> None:
    exe = shutil.which("cabextract")
    if not exe:
        raise RuntimeError(".onepkg import needs cabextract: brew install cabextract")
    subprocess.run([exe, "-q", "-d", str(dest), str(pkg)], check=True)


def is_whole_notebook(path: Path) -> bool:
    """A folder or .onepkg holds a whole notebook; a single .one, Markdown or PDF file is just one section."""
    path = path.expanduser()
    return path.is_dir() or path.suffix.lower() == ".onepkg"


@dataclass(frozen=True)
class NotebookExport:
    path: Path
    name: str  # notebook name it will be imported as


def find_notebooks(parent: Path, strip_dates: bool = True) -> tuple[list[NotebookExport], list[NotebookExport]]:
    """Find notebook exports directly inside ``parent``: subfolders containing .one files and .onepkg files.

    Returns (to_import, skipped). When several exports map to the same notebook name
    (e.g. "Computer 20250101" and "Computer 20261112"), only the newest is imported: newest by the
    date in its name, then by modification time. The others are returned as skipped.
    """
    parent = parent.expanduser().resolve()
    found: list[NotebookExport] = []
    for p in sorted(parent.iterdir()):
        if p.name.startswith(".") or p.name in SKIP_DIRS:
            continue
        if (p.is_dir() and any(p.rglob("*.one"))) or (p.is_file() and p.suffix.lower() == ".onepkg"):
            found.append(NotebookExport(p, notebook_name_for(p, strip_dates)))

    def newest(e: NotebookExport):
        return (date_in_name(e.path.stem if e.path.is_file() else e.path.name) or (0, 0, 0), e.path.stat().st_mtime)

    by_name: dict[str, list[NotebookExport]] = {}
    for e in found:
        by_name.setdefault(e.name, []).append(e)
    to_import, skipped = [], []
    for group in by_name.values():
        group.sort(key=newest, reverse=True)
        to_import.append(group[0])
        skipped.extend(group[1:])
    to_import.sort(key=lambda e: e.name.lower())
    return to_import, skipped


def iter_one_files(path: Path, notebook: str | None = None) -> Iterator[SectionFile]:
    """Yield every section file under ``path``. Temp dirs live until the generator finishes.

    ``notebook`` overrides the name taken from the folder / file.
    """
    path = path.expanduser().resolve()
    name = notebook or notebook_name_for(path)
    if path.is_dir():
        yield from _walk_notebook(path, name)
    elif path.suffix.lower() == ".one":
        yield SectionFile(path, name, "", path.stem)
    elif path.suffix.lower() in DOCUMENT_SUFFIXES:
        yield SectionFile(path, name, "", path.name)
    elif path.suffix.lower() == ".onepkg":
        with tempfile.TemporaryDirectory(prefix="kb-onepkg-") as tmp:
            _extract_onepkg(path, Path(tmp))
            yield from _walk_notebook(Path(tmp), name)
    else:
        raise ValueError(f"Unsupported file: {path} (expected a folder, .one, .onepkg, .md or .pdf)")

"""Find .one section files in a notebook folder, a single .one file, or a .onepkg archive."""

import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

SKIP_DIRS = {"OneNote_RecycleBin"}

# A trailing date in a folder/package name: "Computer 20261112", "Computer_2026-11-12",
# "Computer (11-12-2026)", "Computer - 2026.11.12", "Computer 11.12.26"
_TRAILING_DATE = re.compile(
    r"""[\s_\-–—.]*            # separator before the date
        [(\[]?
        (?: (?P<y>(?:19|20)\d{2})[-_.]?(?P<m>\d{2})[-_.]?(?P<d>\d{2})   # yyyymmdd / yyyy-mm-dd
          | (?P<a>\d{1,2})[-_.](?P<b>\d{1,2})[-_.](?:\d{4}|\d{2})     # mm-dd-yyyy / dd.mm.yy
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


def notebook_name_for(path: Path, strip_dates: bool = False) -> str:
    path = path.expanduser().resolve()
    name = path.parent.name if path.suffix.lower() == ".one" else (path.stem if path.is_file() else path.name)
    return strip_date(name) if strip_dates else name


@dataclass(frozen=True)
class SectionFile:
    path: Path  # actual file to parse (may be inside a temp dir)
    notebook: str
    section_group: str  # "Group/Sub" or "" for top level
    section: str

    @property
    def source_key(self) -> str:
        """Stable id for the section: notebook name + path inside the notebook (not the file location),
        so a re-exported or renamed copy of the notebook maps onto the same pages."""
        return "/".join(p for p in (self.notebook, self.section_group, self.section) if p)


def _walk_notebook(root: Path, notebook: str) -> Iterator[SectionFile]:
    for one in sorted(root.rglob("*.one")):
        rel = one.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        yield SectionFile(path=one, notebook=notebook, section_group="/".join(rel.parts[:-1]), section=one.stem)


def _extract_onepkg(pkg: Path, dest: Path) -> None:
    exe = shutil.which("cabextract")
    if not exe:
        raise RuntimeError(".onepkg import needs cabextract: brew install cabextract")
    subprocess.run([exe, "-q", "-d", str(dest), str(pkg)], check=True)


def is_whole_notebook(path: Path) -> bool:
    """A folder or .onepkg holds a whole notebook; a single .one file is just one section."""
    path = path.expanduser()
    return path.is_dir() or path.suffix.lower() == ".onepkg"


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
    elif path.suffix.lower() == ".onepkg":
        with tempfile.TemporaryDirectory(prefix="kb-onepkg-") as tmp:
            _extract_onepkg(path, Path(tmp))
            yield from _walk_notebook(Path(tmp), name)
    else:
        raise ValueError(f"Unsupported file: {path} (expected a folder, .one or .onepkg)")

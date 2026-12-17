"""Find .one section files in a notebook folder, a single .one file, or a .onepkg archive."""

import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

SKIP_DIRS = {"OneNote_RecycleBin"}


@dataclass(frozen=True)
class SectionFile:
    path: Path  # actual file to parse (may be inside a temp dir)
    notebook: str
    section_group: str  # "Group/Sub" or "" for top level
    section: str
    source_key: str  # stable id for this section across imports


def _walk_notebook(root: Path, notebook: str, key_prefix: str) -> Iterator[SectionFile]:
    for one in sorted(root.rglob("*.one")):
        rel = one.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        group = "/".join(rel.parts[:-1])
        yield SectionFile(
            path=one,
            notebook=notebook,
            section_group=group,
            section=one.stem,
            source_key=f"{key_prefix}/{rel.as_posix()}",
        )


def _extract_onepkg(pkg: Path, dest: Path) -> None:
    exe = shutil.which("cabextract")
    if not exe:
        raise RuntimeError(".onepkg import needs cabextract: brew install cabextract")
    subprocess.run([exe, "-q", "-d", str(dest), str(pkg)], check=True)


def iter_one_files(path: Path) -> Iterator[SectionFile]:
    """Yield every section file under ``path``. Temp dirs live until the generator finishes."""
    path = path.expanduser().resolve()
    if path.is_dir():
        yield from _walk_notebook(path, path.name, path.as_posix())
    elif path.suffix.lower() == ".one":
        yield SectionFile(path, path.parent.name, "", path.stem, path.as_posix())
    elif path.suffix.lower() == ".onepkg":
        with tempfile.TemporaryDirectory(prefix="kb-onepkg-") as tmp:
            _extract_onepkg(path, Path(tmp))
            yield from _walk_notebook(Path(tmp), path.stem, path.as_posix())
    else:
        raise ValueError(f"Unsupported file: {path} (expected a folder, .one or .onepkg)")

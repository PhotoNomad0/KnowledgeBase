"""Turn Markdown and PDF files into pages, alongside the OneNote parser.

A Markdown file is one page, kept as written. A PDF becomes one page per PDF page, so search
results point at a page number and long manuals aren't returned as one huge text.
"""

import re
from datetime import datetime
from pathlib import Path

from .onenote.extract import MARKDOWN_SUFFIXES, PDF_SUFFIXES
from .onenote.parse import Page, parse_one_file

_FRONT_MATTER = re.compile(r"\A---[ \t]*\n(.*?)\n(?:---|\.\.\.)[ \t]*(?:\n|\Z)", re.DOTALL)
_FRONT_TITLE = re.compile(r"^title:[ \t]*(\S.*)$", re.MULTILINE)
_FENCE = re.compile(r"^ {0,3}(```|~~~)")
_H1 = re.compile(r"^#[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")


def _clean(text: str) -> str:
    """Drop NULs and lone surrogates (broken PDF fonts produce them; SQLite can't store them)."""
    return text.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


def _modified(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")


def _markdown_title(text: str) -> str:
    """The front matter's title, else the first level-1 heading outside a code block, else ""."""
    body = text
    if m := _FRONT_MATTER.match(text):
        if t := _FRONT_TITLE.search(m[1]):
            title = t[1].strip().strip("\"'").strip()
            if title:
                return title
        body = text[m.end() :]
    fence = ""
    for line in body.splitlines():
        if f := _FENCE.match(line):
            if not fence:
                fence = f[1]
            elif fence == f[1]:
                fence = ""
        elif not fence and (h := _H1.match(line)):
            return h[1]
    return ""


def parse_markdown(path: Path) -> list[Page]:
    text = _clean(path.read_text(encoding="utf-8-sig", errors="replace")).strip()
    if not text:
        return []
    return [Page(space="md", title=_markdown_title(text) or path.stem, text=text, modified=_modified(path))]


def parse_pdf(path: Path) -> list[Page]:
    from pypdf import PdfReader

    modified = _modified(path)
    pages = []
    with open(path, "rb") as f:
        reader = PdfReader(f)
        count = len(reader.pages)
        for n, pdf_page in enumerate(reader.pages, 1):
            # indentation means outline depth in page text, so PDF layout spaces must go
            lines = (" ".join(ln.split()) for ln in _clean(pdf_page.extract_text() or "").splitlines())
            text = "\n".join(lines).strip()
            if text:
                title = f"{path.stem}, p. {n}" if count > 1 else path.stem
                pages.append(Page(space=f"p{n}", title=title, text=text, modified=modified))
    if not pages:
        raise ValueError("no text in this PDF (scanned pages need OCR first)")
    return pages


def parse_file(path: Path) -> list[Page]:
    """Parse any supported section file by its extension."""
    suffix = path.suffix.lower()
    if suffix in MARKDOWN_SUFFIXES:
        return parse_markdown(path)
    if suffix in PDF_SUFFIXES:
        return parse_pdf(path)
    return parse_one_file(path)

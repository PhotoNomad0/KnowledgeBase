"""Render a stored page as Markdown.

Page text uses the parser's plain format: two spaces of indent per outline level,
and table rows as "| a | b |" lines. Top-level lines become paragraphs, nested
lines become (nested) bullets, and runs of table rows become Markdown tables.
"""

import re
from pathlib import Path

from .onenote.extract import MARKDOWN_SUFFIXES


def _table(rows: list[str]) -> list[str]:
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
    width = max(len(r) for r in cells)
    cells = [r + [""] * (width - len(r)) for r in cells]
    out = ["| " + " | ".join(cells[0]) + " |", "|" + " --- |" * width]
    out += ["| " + " | ".join(r) + " |" for r in cells[1:]]
    return out


def _escape(line: str) -> str:
    # keep note text from turning into headings, rules or numbered lists by accident
    return re.sub(r"^([#>]|[-*+](?=\s)|\d+\.(?=\s)|---)", r"\\\1", line)


def page_to_markdown(page) -> str:
    """page: a row from the pages table (title, notebook, section_group, section, created, modified, text)."""
    if page["section"].lower().endswith(tuple(MARKDOWN_SUFFIXES)):
        return page["text"].strip() + "\n"  # imported from a Markdown file: already Markdown
    crumb = " > ".join(x for x in (page["notebook"], page["section_group"], page["section"]) if x)
    meta = [f"*{crumb}*"]
    dates = [f"{k}: {page[k]}" for k in ("created", "modified") if page[k]]
    if dates:
        meta.append(" · ".join(dates))
    out = [f"# {page['title']}", "", "  \n".join(meta), ""]

    lines = page["text"].splitlines()
    i = 0
    prev_bullet = False
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            out.append("")
            prev_bullet = False
            i += 1
            continue
        if line.lstrip().startswith("|"):
            rows = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                rows.append(lines[i])
                i += 1
            out += ["", *_table(rows), ""]
            prev_bullet = False
            continue
        depth = (len(line) - len(line.lstrip(" "))) // 2
        text = _escape(line.strip())
        if depth == 0:
            if prev_bullet or (out and out[-1] != ""):
                out.append("")
            out.append(text)
            prev_bullet = False
        else:
            if not prev_bullet and out and out[-1] != "":
                out.append("")
            out.append("  " * (depth - 1) + "- " + text)
            prev_bullet = True
        i += 1

    md = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", md).strip() + "\n"


def safe_filename(title: str, page_id: int) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", title).strip()
    name = re.sub(r"\s+", " ", name)[:80].rstrip(" .") or "page"
    return f"{name} [{page_id}].md"


def save_page(page, dest: Path) -> Path:
    """Write the page to ``dest``: a .md file path, or a directory to put it in."""
    dest = dest.expanduser()
    if dest.suffix.lower() != ".md":
        dest.mkdir(parents=True, exist_ok=True)
        dest = dest / safe_filename(page["title"], page["id"])
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(page_to_markdown(page), encoding="utf-8")
    return dest


def chat_to_markdown(exchanges, model: str, started) -> str:
    """A chat session as Markdown. ``exchanges``: (question, answer, hits) tuples, where hits
    have ``page_id`` and ``path``; ``started`` is a datetime."""
    out = [f"# Chat with notes, {started:%Y-%m-%d %H:%M}", "", f"*Model: {model}*", ""]
    for question, answer, hits in exchanges:
        out += ["## " + " ".join(question.split()), "", answer.strip() or "*(no answer)*", ""]
        if hits:
            out += ["**Sources:**", ""] + [f"- [{h.page_id}] {h.path}" for h in hits] + [""]
    return "\n".join(out)


def save_chat(exchanges, model: str, started, dest: Path) -> Path:
    """Write the session to ``dest``: a .md file path, or a directory to put it in."""
    dest = dest.expanduser()
    if dest.suffix.lower() != ".md":
        dest.mkdir(parents=True, exist_ok=True)
        dest = dest / f"Chat {started:%Y-%m-%d %H%M}.md"
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(chat_to_markdown(exchanges, model, started), encoding="utf-8")
    return dest

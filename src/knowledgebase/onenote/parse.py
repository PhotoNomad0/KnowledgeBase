"""Turn a OneNote .one section file into pages of plain text, using pyOneNote.

pyOneNote reads the file's node tree and property sets (with fixes from
_pyonenote_fixes). This module walks that tree, keeping track of which object space
each object belongs to (one space per page), then rebuilds each page by following
ElementChildNodes / ContentChildNodes from its PageNode: title, outlines, nested
outline elements, tables and rich text.
"""

import contextlib
import io
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from pyOneNote.OneDocument import OneDocment

from . import _pyonenote_fixes

_pyonenote_fixes.apply()
logging.getLogger("pypdf").setLevel(logging.ERROR)
log = logging.getLogger(__name__)

_HYPERLINK = re.compile(r'\ufddfHYPERLINK "([^"]*)"')
_VALID_HEADERS = (
    b"\xe4\x52\x5c\x7b\x8c\xd8\xa7\x4d\xae\xb1\x53\x78\xd0\x29\x96\xd3",
    b"\xa1\x2f\xff\x43\xd9\xef\x76\x4c\x9e\xe2\x10\xea\x57\x22\x76\x5f",
)
TEXT_ATTACHMENTS = {".txt", ".md", ".csv", ".json", ".xml", ".log", ".py", ".sh", ".html", ".htm"}

# pyOneNote's names for the two child-list property ids (0x24001C20 and 0x24001C1F)
ELEMENT_CHILDREN = "ElementChildNodesOfVersionHistory"
CONTENT_CHILDREN = "ContentChildNodesOfPageManifest"


@dataclass
class Page:
    space: str  # object-space id, stable per page
    title: str
    text: str
    modified: str = ""
    created: str = ""
    attachments: list[str] = field(default_factory=list)


@dataclass
class _Obj:
    type: str
    props: dict


def _decode_ascii(value: str) -> str:
    """TextExtendedAscii is hex, or ASCII bytes that pyOneNote decoded as UTF-16LE."""
    try:
        raw = bytes.fromhex(value)
    except ValueError:
        raw = value.encode("utf-16-le", "surrogatepass")
    return raw.decode("cp1252", "replace")


def _clean(text: str) -> str:
    def link(m: re.Match) -> str:
        url = m.group(1)
        return "" if url.startswith("onenote:") else f"<{url}> "

    text = _HYPERLINK.sub(link, text)
    text = text.replace("\x00", "").replace("\x0b", "\n").replace("\r", "\n")
    text = re.sub(r"[﷐-﷯]", "", text)  # remaining field markers
    return text.strip()


def _node_text(val: dict) -> str:
    if "RichEditTextUnicode" in val:
        return _clean(str(val["RichEditTextUnicode"]))
    if "TextExtendedAscii" in val:
        return _clean(_decode_ascii(str(val["TextExtendedAscii"])))
    return ""


def is_one_file(path: Path) -> bool:
    with open(path, "rb") as f:
        return f.read(16) in _VALID_HEADERS


def _attachment_text(name: str, ext: str, content: bytes) -> str:
    ext = ext.lower()
    try:
        if ext in TEXT_ATTACHMENTS:
            return content.decode("utf-8", "replace")
        if ext == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(content))
            return "\n".join((p.extract_text() or "") for p in reader.pages)
    except Exception as e:  # noqa: BLE001 - attachments are best effort
        log.debug("attachment %s unreadable: %s", name, e)
    return ""


_NIL_GUID = "00000000-0000-0000-0000-000000000000"


def _xguid(x) -> str:
    """Format an ExtendedGUID like pyOneNote's CompactID.__str__ does."""
    return f"<ExtendedGUID> ({x.guid}, {x.n})"


@dataclass
class _Revision:
    rid: str
    dependent: str
    role: int
    context: str
    objects: dict[str, _Obj] = field(default_factory=dict)
    roots: dict[int, str] = field(default_factory=dict)


@dataclass
class _Space:
    revisions: dict[str, _Revision] = field(default_factory=dict)
    order: list[str] = field(default_factory=list)  # rid, latest declaration last

    def current(self, role: int = 1) -> _Revision | None:
        for rid in reversed(self.order):
            rev = self.revisions[rid]
            if rev.role == role and rev.context.startswith(f"<ExtendedGUID> ({_NIL_GUID}"):
                return rev
        return None

    def resolve(self, rev: _Revision) -> dict[str, _Obj]:
        """Objects visible in a revision: its own plus those inherited from dependencies."""
        chain = []
        seen = set()
        while rev and rev.rid not in seen:
            seen.add(rev.rid)
            chain.append(rev)
            rev = self.revisions.get(rev.dependent)
        objs: dict[str, _Obj] = {}
        for r in reversed(chain):
            objs.update(r.objects)
        return objs


def _collect_spaces(doc: OneDocment) -> dict[str, _Space]:
    """Walk the file node tree, grouping objects by object space and revision."""
    spaces: dict[str, _Space] = {}
    nil = f"<ExtendedGUID> ({_NIL_GUID}, 0)"
    state: dict[str, _Revision | None] = {"rev": None}

    def walk(node_list, space: str) -> None:
        for fragment in node_list.fragments:
            for node in fragment.fileNodes:
                kind = node.file_node_header.file_node_type
                d = getattr(node, "data", None)
                child_space = space
                sp = spaces.setdefault(space, _Space())
                if kind == "ObjectSpaceManifestListReferenceFND":
                    child_space = f"{d.gosid.guid}-{d.gosid.n}"
                elif kind in ("RevisionManifestStart4FND", "RevisionManifestStart6FND", "RevisionManifestStart7FND"):
                    base = d.base if kind == "RevisionManifestStart7FND" else d
                    ctx = _xguid(d.gctxid) if kind == "RevisionManifestStart7FND" else nil
                    rev = _Revision(_xguid(base.rid), _xguid(base.ridDependent), base.RevisionRole, ctx)
                    sp.revisions[rev.rid] = rev
                    sp.order.append(rev.rid)
                    state["rev"] = rev
                elif kind == "RevisionManifestEndFND":
                    state["rev"] = None
                elif kind in ("RevisionRoleDeclarationFND", "RevisionRoleAndContextDeclarationFND"):
                    base = d.base if kind == "RevisionRoleAndContextDeclarationFND" else d
                    rid = _xguid(base.rid)
                    if rid in sp.revisions:
                        sp.revisions[rid].role = base.RevisionRole
                        if kind == "RevisionRoleAndContextDeclarationFND":
                            sp.revisions[rid].context = _xguid(d.gctxid)
                        sp.order.remove(rid)
                        sp.order.append(rid)
                elif kind in ("RootObjectReference2FNDX", "RootObjectReference3FND") and state["rev"]:
                    oid = str(d.oidRoot) if kind == "RootObjectReference2FNDX" else _xguid(d.oidRoot)
                    state["rev"].roots[d.RootRole] = oid
                elif kind == "ObjectDeclaration2RefCountFND" and hasattr(node, "propertySet") and state["rev"]:
                    try:
                        props = node.propertySet.body.get_properties()
                        oid = str(d.body.oid)
                    except Exception as e:  # noqa: BLE001 - skip objects pyOneNote can't format
                        log.debug("skipping object: %s", e)
                    else:
                        state["rev"].objects[oid] = _Obj(str(d.body.jcid), props)
                for child in node.children:
                    walk(child, child_space)

    walk(doc.root_file_node_list, "root")
    return spaces


class _PageRenderer:
    def __init__(self, objs: dict[str, _Obj]):
        self.objs = objs
        self.seen: set[str] = set()

    def children(self, obj: _Obj) -> list[_Obj]:
        out = []
        for key in (CONTENT_CHILDREN, ELEMENT_CHILDREN):
            for oid in obj.props.get(key) or []:
                if oid in self.objs and oid not in self.seen:
                    self.seen.add(oid)
                    out.append(self.objs[oid])
        return out

    def lines(self, obj: _Obj, depth: int = 0) -> list[str]:
        t = obj.type
        if t == "jcidRichTextOENode":
            text = _node_text(obj.props)
            return [("  " * depth + ln) for ln in text.splitlines() if ln.strip()] if text else []
        if t == "jcidTableNode":
            rows = []
            for row in self.children(obj):
                cells = [" ".join(self.lines(c)).strip() for c in self.children(row)]
                if any(cells):
                    rows.append("  " * depth + "| " + " | ".join(cells) + " |")
            return rows
        out: list[str] = []
        for child in self.children(obj):
            # an outline element's own content sits at its level; nested elements go one deeper
            deeper = t == "jcidOutlineElementNode" and child.type == "jcidOutlineElementNode"
            out.extend(self.lines(child, depth + 1 if deeper else depth))
        return out


def _render_space(space_id: str, space: _Space) -> Page | None:
    rev = space.current()
    if rev is None:
        return None
    objs = space.resolve(rev)
    root = objs.get(rev.roots.get(1, ""))
    page = None
    if root is not None and root.type == "jcidPageManifestNode":
        page = next((objs[o] for o in root.props.get(CONTENT_CHILDREN) or []
                     if o in objs and objs[o].type == "jcidPageNode"), None)
    elif root is not None and root.type == "jcidPageNode":
        page = root
    if page is None:
        return None
    r = _PageRenderer(objs)
    title_lines: list[str] = []
    body: list[str] = []
    for child in r.children(page):
        if child.type == "jcidTitleNode":
            title_lines += [ln.strip() for ln in r.lines(child)]
        else:
            if body:
                body.append("")  # blank line between outlines
            body += r.lines(child)
    cached = next(
        (_clean(str(o.props["CachedTitleString"])) for o in objs.values()
         if o.type == "jcidPageMetaData" and o.props.get("CachedTitleString")),
        "",
    )
    # Title outline usually holds title, then date and time lines
    title = (title_lines[0] if title_lines else "") or cached
    created = " ".join(title_lines[1:3])
    if not title and not body:
        return None
    return Page(
        space=space_id,
        title=title or (body[0].strip()[:120] if body else "Untitled"),
        text="\n".join(body).strip(),
        modified=str(page.props.get("LastModifiedTime", "")),
        created=created,
    )


def parse_one_file(path: Path) -> list[Page]:
    if not is_one_file(path):
        raise ValueError(f"Not a OneNote section file: {path}")

    with open(path, "rb") as f, contextlib.redirect_stdout(io.StringIO()):
        doc = OneDocment(f)
        spaces = _collect_spaces(doc)
        files = doc.get_files()

    pages = [p for sid, sp in spaces.items() if (p := _render_space(sid, sp))]
    pages = _drop_duplicate_versions(pages)

    for guid, info in files.items():
        ext = info.get("extension") or ""
        content = info.get("content") or b""
        if not content:
            continue
        name = f"attachment-{guid[:8]}{ext}"
        text = _attachment_text(name, ext, content)
        if text.strip():
            pages.append(Page(space=f"file-{guid}", title=f"Attachment {name}", text=text.strip()))

    return pages


def _drop_duplicate_versions(pages: list[Page]) -> list[Page]:
    """Drop pages whose lines all appear in a bigger page with the same title (old versions)."""
    line_sets = [set(p.text.splitlines()) for p in pages]
    order = sorted(range(len(pages)), key=lambda i: -len(line_sets[i]))
    kept: list[int] = []
    for i in order:
        if any(pages[i].title == pages[k].title and line_sets[i] <= line_sets[k] for k in kept):
            continue
        kept.append(i)
    return [pages[i] for i in sorted(kept)]

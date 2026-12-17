"""Split page text into overlapping chunks along line boundaries."""


def chunk_text(text: str, header: str, max_chars: int = 2000, overlap: int = 200) -> list[str]:
    """Return chunks of at most ~max_chars, each prefixed with ``header`` (the page breadcrumb)."""
    lines = [ln for ln in text.splitlines()]
    chunks: list[str] = []
    cur: list[str] = []
    size = 0

    def flush() -> None:
        body = "\n".join(cur).strip()
        if body:
            chunks.append(f"{header}\n\n{body}")

    for line in lines:
        # hard-split pathological long lines
        while len(line) > max_chars:
            if cur:
                flush()
                cur, size = [], 0
            chunks.append(f"{header}\n\n{line[:max_chars]}")
            line = line[max_chars - overlap :]
        if size + len(line) + 1 > max_chars and cur:
            flush()
            # carry trailing lines forward as overlap
            carry: list[str] = []
            csize = 0
            for prev in reversed(cur):
                if csize + len(prev) + 1 > overlap:
                    break
                carry.insert(0, prev)
                csize += len(prev) + 1
            cur, size = carry, csize
        cur.append(line)
        size += len(line) + 1
    flush()
    return chunks or [header]

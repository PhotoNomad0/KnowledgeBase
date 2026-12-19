"""Building the prompt for `kb chat`: what to retrieve, and what fits in the model's context."""

import re

CHAT_SYSTEM = """You are a helpful assistant answering questions from the user's personal notes (OneNote, Markdown and PDF files).
The last user message holds notes retrieved for the current question, then the question itself.
Answer only the current question. Earlier messages are background for follow-up questions: don't repeat earlier answers.
If the notes don't contain the answer, say so instead of guessing.
Cite the pages you used by their [page_id N] tag."""

CHARS_PER_TOKEN = 3  # conservative: real text is ~4 chars/token, notes with URLs and tables less
ANSWER_RESERVE = 1500  # tokens kept free for the reply (and the thinking of reasoning models)

# Words that suggest the question leans on the previous one ("what about the other one?")
_FOLLOW_UP = re.compile(
    r"\b(it|its|it's|that|those|these|this|they|them|their|he|she|him|her|one|ones|other|others|"
    r"same|also|else|again|instead|too|either|both)\b",
    re.IGNORECASE,
)
_FOLLOW_UP_START = re.compile(r"^\s*(and|or|but|so|then|what about|how about|why|why not)\b", re.IGNORECASE)


def is_follow_up(question: str) -> bool:
    """True if the question probably refers back to the previous one: it uses a referring word
    ('is it compatible?') or starts like a continuation ('and the price?', 'what about Linux?').
    A self-contained question on a new topic ('cheese') returns False, so its search isn't
    polluted by the previous topic."""
    return bool(_FOLLOW_UP.search(question) or _FOLLOW_UP_START.match(question))


def retrieval_query(question: str, prev_question: str) -> str:
    return f"{prev_question} {question}" if prev_question and is_follow_up(question) else question


def notes_from_hits(hits) -> tuple[list, list[str]]:
    """Group chunk hits by page (pages ordered by their best chunk) into one note per page.

    A page's chunks are joined in page order, without the repeated breadcrumb header, with
    "[…]" where chunks in between were skipped. Returns (one hit per page, notes)."""
    pages: dict[int, list] = {}
    for h in hits:
        pages.setdefault(h.page_id, []).append(h)
    firsts, notes = [], []
    for group in pages.values():
        first = group[0]
        parts, prev = [], None
        for h in sorted(group, key=lambda h: h.ord):
            body = h.text.split("\n\n", 1)[1] if "\n\n" in h.text else h.text
            if prev is not None and h.ord > prev + 1:
                parts.append("[…]")
            parts.append(body)
            prev = h.ord
        firsts.append(first)
        notes.append(f"[page_id {first.page_id}] {first.path}\n" + "\n".join(parts))
    return firsts, notes


def build_messages(
    question: str,
    notes: list[str],
    history: list[tuple[str, str]],
    context_tokens: int,
    max_history: int = 4,
) -> tuple[list[dict], int]:
    """Messages for one chat turn, fitted to the model's context window.

    ``notes`` are formatted retrieved pages (see ``notes_from_hits``), best first; ``history`` holds earlier (question, answer)
    pairs. Old turns are sent without their notes (re-sending them overflows small contexts, after
    which LM Studio truncates the prompt and the model answers an earlier question). Notes are
    dropped from the end and then history from the oldest until everything fits.

    Returns (messages, number of notes kept).
    """
    budget = max(context_tokens - ANSWER_RESERVE, 1000) * CHARS_PER_TOKEN

    def user_msg(kept: list[str]) -> str:
        body = "\n\n".join(kept) or "(no matching notes)"
        return f"Notes for this question:\n{body}\n\nCurrent question: {question}"

    used = len(CHAT_SYSTEM)
    kept = list(notes)
    while kept and used + len(user_msg(kept)) > budget:
        kept.pop()
    if not kept and notes:  # even the best page alone is too big: cut it
        room = max(budget - used - len(user_msg([])) - 20, 500)
        kept = [notes[0][:room] + " […]"]
    current = user_msg(kept)
    used += len(current)

    past: list[dict] = []
    for q, a in reversed(history[-max_history:] if max_history > 0 else []):
        size = len(q) + len(a)
        if used + size > budget:
            break
        past = [{"role": "user", "content": q}, {"role": "assistant", "content": a}] + past
        used += size
    return [{"role": "system", "content": CHAT_SYSTEM}, *past, {"role": "user", "content": current}], len(kept)

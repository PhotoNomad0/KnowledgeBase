"""Time LM Studio's chat models on real questions about your notes, and save a workbook to grade.

    uv run python benchmarks/chat_models.py --list
    uv run python benchmarks/chat_models.py
    uv run python benchmarks/chat_models.py --url 192.168.1.20 --models qwen/qwen3-8b,google/gemma-4-e4b

Uses the same retrieval, prompt and request code as `kb chat`. See benchmarks/README.md.
"""

import argparse
import json
import platform
import re
import time
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from knowledgebase.chat import build_messages, notes_from_hits, retrieval_query
from knowledgebase.cli import CHUNKS_PER_PAGE, DEFAULT_CHUNKS
from knowledgebase.config import PROJECT_ROOT, settings
from knowledgebase.embeddings import LMStudio
from knowledgebase.store import Store

SLOW = 90  # seconds: a model is stopped when its first two answers both take longer
MAX_SECONDS, MAX_PIECES = 240, 2000  # one answer is cut off here (some models never stop)


def retrieve(questions, store, lm, limit):
    """Notes for each question. Done once, so every model gets the same ones."""
    for q in questions:
        query = retrieval_query(q["question"], q.get("previous", {}).get("question", ""))
        hits = store.search(query, lm.embed_query(query), limit=limit, per_page=CHUNKS_PER_PAGE)
        q["notes"] = notes_from_hits(hits)[1]


def unload(lm, key):
    for m in lm._rest("GET", "models")["models"]:
        if m["key"] == key:
            for inst in m.get("loaded_instances") or []:
                lm._rest("POST", "models/unload", json={"instance_id": inst["id"]}, timeout=60)


def ask(lm, q, context, thinking):
    prev = q.get("previous")
    history = [(prev["question"], prev["answer"])] if prev else []
    messages, kept = build_messages(q["question"], q["notes"], history, context)
    start, first, answer, problem, pieces = time.perf_counter(), None, "", "", 0
    try:
        for piece in lm.chat_stream(messages, thinking=thinking):
            first = first or time.perf_counter() - start
            answer += piece
            pieces += 1
            if pieces > MAX_PIECES or time.perf_counter() - start > MAX_SECONDS:
                problem = "cut off: too long"
                break
    except Exception as e:  # noqa: BLE001 - record it and go on with the next question
        problem = f"{type(e).__name__}: {e}"[:300]
    return dict(id=q["id"], first=first, total=time.perf_counter() - start, kept=kept, problem=problem, answer=answer)


def run_model(info, questions, cfg, thinking):
    """Load one model, ask everything, and unload it again (unless it was loaded before)."""
    lm = LMStudio(cfg.with_changes(chat_model=info.key))
    out = dict(model=info.key, size=info.size_bytes / 1e9, load=None, context=None, note="", rows=[])
    try:
        start = time.perf_counter()
        lm.load_model(info.key)
        out["load"] = None if info.loaded else time.perf_counter() - start
        out["context"] = lm.context_length(info.key)
        list(lm.chat_stream([{"role": "user", "content": "Say hi"}], thinking=False))  # warm up
        for q in questions:
            row = ask(lm, q, out["context"], thinking)
            out["rows"].append(row)
            print(f"  {row['id']:10} {row['total']:6.1f}s  {row['problem']}", flush=True)
            if len(out["rows"]) == 2 and len(questions) > 2 and min(r["total"] for r in out["rows"]) > SLOW:
                out["note"] = f"Stopped after 2 questions: both took over {SLOW}s"
                break
    except Exception as e:  # noqa: BLE001 - e.g. not enough memory: go on with the next model
        out["note"] = f"{type(e).__name__}: {e}"[:300]
    finally:
        if not info.loaded:
            try:
                unload(lm, info.key)
            except Exception as e:  # noqa: BLE001
                print(f"  couldn't unload {info.key}: {e}")
    if out["note"]:
        print("  " + out["note"])
    return out


def save_workbook(path, results, questions, about):
    """Summary (formulas), Scores (to fill in), Timings and Answers. Formulas compute when it is opened."""
    wb = Workbook()
    wb.remove(wb.active)

    def sheet(name, title, sub, headers):
        ws = wb.create_sheet(name)
        ws["A1"], ws["A2"] = title, sub
        ws["A1"].font = Font(name="Arial", size=14, bold=True)
        ws["A2"].font = Font(name="Arial", size=10, color="555555")
        for i, (text, width) in enumerate(headers, 1):
            c = ws.cell(4, i, text)
            c.font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="1F3A5F")
            c.alignment = Alignment(wrap_text=True, vertical="center")
            ws.column_dimensions[get_column_letter(i)].width = width
        ws.freeze_panes = "B5"
        return ws

    def put(ws, row, col, value, fmt="General", formula=False):
        if isinstance(value, str) and not formula:
            value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value)[:32000]
        c = ws.cell(row, col, value)
        if isinstance(value, str) and not formula:
            c.data_type = "s"  # an answer starting with "=" is text
        c.font, c.number_format = Font(name="Arial", size=10), fmt
        c.alignment = Alignment(vertical="top", wrap_text=isinstance(value, str) and len(value) > 60)

    s = sheet("Summary", "LM Studio chat models", about, [
        ("Model", 32), ("Quality score", 11), ("Full answer, average (s)", 13), ("First word, average (s)", 13),
        ("Slowest answer (s)", 12), ("Questions run", 11), ("Problems", 10), ("Size (GB)", 9), ("Load time (s)", 10),
        ("Context (tokens)", 11), ("Notes", 60)])
    g = sheet("Scores", "Answer quality: fill this in from the Answers sheet",
              "1 = correct, 0.5 = partly right or incomplete, 0 = wrong, invented or failed, blank = not run",
              [("Model", 32)] + [(q["id"], 20) for q in questions])
    t = sheet("Timings", "Every question", "Seconds, one run each", [
        ("Model", 32), ("Question", 14), ("First word (s)", 13), ("Full answer (s)", 13), ("Notes sent", 11),
        ("Problem", 60)])
    a = sheet("Answers", "Full answers", "Compare with the right answers on the Scores sheet", [
        ("Model", 32), ("Question", 14), ("Answer", 120)])

    put(g, 5, 1, "Question")
    put(g, 6, 1, "Right answer")
    for i, q in enumerate(questions, 2):
        put(g, 5, i, q["question"])
        put(g, 6, i, q.get("expected", ""))
        for r in (5, 6):
            g.cell(r, i).alignment = Alignment(wrap_text=True, vertical="top")
    last = get_column_letter(len(questions) + 1)
    n = max(4 + sum(len(r["rows"]) for r in results), 5)
    cells = f"B7:{last}{max(6 + len(results), 7)}"
    for value, color in ((1, "D5EBCB"), (0.5, "FFF0C2"), (0, "F6CFCB")):
        g.conditional_formatting.add(cells, FormulaRule(
            formula=[f"AND(ISNUMBER(B7),B7={value})"], fill=PatternFill("solid", bgColor=color)))

    line = 5
    for i, r in enumerate(results, 5):
        put(g, i + 2, 1, r["model"])
        put(s, i, 1, r["model"])
        scores = f"Scores!B{i + 2}:{last}{i + 2}"
        times = f"Timings!$A$5:$A${n},A{i}"
        for col, (f, fmt) in enumerate([
            (f'=IF(COUNT({scores})=0,"",AVERAGE({scores}))', "0%"),
            (f'=IFERROR(AVERAGEIFS(Timings!$D$5:$D${n},{times}),"")', "0.0"),
            (f'=IFERROR(AVERAGEIFS(Timings!$C$5:$C${n},{times}),"")', "0.0"),
            (f"=SUMPRODUCT(MAX((Timings!$A$5:$A${n}=A{i})*Timings!$D$5:$D${n}))", "0.0"),
            (f"=COUNTIF({times})", "0"),
            (f'=COUNTIFS({times},Timings!$F$5:$F${n},"?*")', "0"),
        ], 2):
            put(s, i, col, f, fmt, formula=True)
        for col, (v, fmt) in enumerate([(r["size"], "0.0"), (r["load"], "0.0"), (r["context"], "#,##0"), (r["note"], "@")], 8):
            put(s, i, col, v, fmt)
        for row in r["rows"]:
            for col, (v, fmt) in enumerate([(r["model"], "@"), (row["id"], "@"), (row["first"], "0.0"),
                                            (row["total"], "0.0"), (row["kept"], "0"), (row["problem"] or None, "@")], 1):
                put(t, line, col, v, fmt)
            for col, v in enumerate([r["model"], row["id"], row["answer"].strip() or "(no answer)"], 1):
                put(a, line, col, v)
            a.row_dimensions[line].height = min(400, 14 * sum(1 + len(x) // 125 for x in row["answer"].splitlines() or [""]))
            line += 1
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--list", action="store_true", help="show the server's chat models and stop")
    p.add_argument("--url", help="LM Studio server to test, e.g. 192.168.1.20 (embeddings stay where they are configured)")
    p.add_argument("--models", help="comma-separated model names (default: every chat model, smallest first)")
    p.add_argument("--skip", default="", help="comma-separated text; models whose name contains any of it are left out")
    p.add_argument("--max-gb", type=float, help="leave out models bigger than this")
    p.add_argument("--limit", "-n", type=int, default=DEFAULT_CHUNKS, help="note chunks per question (default %(default)s)")
    p.add_argument("--think", action="store_true", help="let reasoning models think (default: off)")
    p.add_argument("--only", help="comma-separated question ids, for a quick try")
    p.add_argument("--questions", type=Path, default=Path(__file__).with_name("questions.json"))
    p.add_argument("--output", "-o", type=Path, help="workbook to write (default: a new file in spreadsheets/)")
    args = p.parse_args()

    # keep embeddings on their own server, so --url only changes which chat models are tested
    cfg = settings.with_changes(lmstudio_url=args.url, embedding_url=settings.embeddings_url) if args.url else settings
    try:
        models = [m for m in LMStudio(cfg).list_models() if m.type == "llm"]
    except ConnectionError as e:
        p.exit(1, f"{e}\n")
    if args.models:
        wanted = [x.strip() for x in args.models.split(",")]
        if missing := set(wanted) - {m.key for m in models}:
            p.error(f"not on this server: {', '.join(sorted(missing))} (see --list)")
        models = [m for m in models if m.key in wanted]
    skip = [x.strip().lower() for x in args.skip.split(",") if x.strip()]
    models = [m for m in models if not any(x in m.key.lower() for x in skip)
              and (args.max_gb is None or m.size_bytes <= args.max_gb * 1e9)]
    models.sort(key=lambda m: m.size_bytes)
    if args.list or not models:
        for m in models:
            print(f"{m.size_bytes / 1e9:6.1f} GB  {m.key}{'  (loaded)' if m.loaded else ''}")
        p.exit(0 if models else 1, "" if models else "No chat models to test.\n")

    questions = json.loads(args.questions.read_text(encoding="utf-8"))
    if args.only:
        ids = [x.strip() for x in args.only.split(",")]
        if missing := set(ids) - {q["id"] for q in questions}:
            p.error(f"no such question: {', '.join(sorted(missing))}")
        questions = [q for q in questions if q["id"] in ids]

    store = Store(cfg.db_path)
    if not store.stats()["pages"]:
        p.error(f"the knowledge base is empty: {cfg.db_path} (copy kb.sqlite from the other PC, or import your notes)")
    if store.embedding_model != cfg.embedding_model:  # keyword-only search would find other notes
        p.error(f"the notes were embedded with {store.embedding_model}, but embedding_model is {cfg.embedding_model}")
    try:
        retrieve(questions, store, LMStudio(cfg), args.limit)
    except Exception as e:  # noqa: BLE001
        p.exit(1, f"Can't search the notes; is the embedding model {cfg.embedding_model} downloaded? {e}\n")

    started = datetime.now()
    host = re.sub(r"\W+", "-", args.url or platform.node().split(".")[0]).strip("-") or "pc"
    out = args.output or PROJECT_ROOT / "spreadsheets" / f"chat-models-{host}-{started:%Y-%m-%d-%H%M}.xlsx"
    about = (f"{args.url or platform.node()}, {started:%Y-%m-%d %H:%M}, {args.limit} note chunks, "
             f"thinking {'on' if args.think else 'off'}, {len(questions)} questions")
    results = []
    for i, m in enumerate(models, 1):
        print(f"[{i}/{len(models)}] {m.key}", flush=True)
        results.append(run_model(m, questions, cfg, args.think))
        save_workbook(out, results, questions, about)  # after every model, so Ctrl-C loses little
    print(f"\n{'model':40} {'first':>7} {'full':>7}  (average seconds)")
    for r in results:
        if rows := r["rows"]:
            firsts = [x["first"] for x in rows if x["first"] is not None]
            first = f"{sum(firsts) / len(firsts):7.1f}" if firsts else "      -"
            print(f"{r['model']:40} {first} {sum(x['total'] for x in rows) / len(rows):7.1f}")
    print(f"\nSaved {out}\nNow grade the answers on its Scores sheet.")


if __name__ == "__main__":
    main()

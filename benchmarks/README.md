# Testing chat models on another PC

`chat_models.py` asks every LM Studio chat model the same questions about your notes, times the answers, and writes a workbook to `spreadsheets/`. It uses the same search, prompt and request code as `kb chat`.

## Option 1: test the other PC from this one

Nothing to install there except LM Studio. On the other PC, turn on *Serve on Local Network* in LM Studio's Developer tab and allow port 1234 through its firewall. Then, here:

```sh
uv run python benchmarks/chat_models.py --url 192.168.1.20 --list
uv run python benchmarks/chat_models.py --url 192.168.1.20
```

Only the chat models run on the other PC; searching the notes stays here.

## Option 2: run everything on the other PC

1. Install [uv](https://docs.astral.sh/uv/) and LM Studio, get this project, and run `uv sync` in it.
2. Copy `kb.sqlite` from this PC (`kb stats` shows where it is) to `data/kb.sqlite` there. It isn't in git. Close `kb chat` before copying. To keep it elsewhere, set `KB_DB_PATH` in `.env`.
3. In LM Studio, start the server, and download the embedding model (`text-embedding-qwen3-embedding-0.6b`) and the chat models to test.
4. Run:

```sh
uv run python benchmarks/chat_models.py --list
uv run python benchmarks/chat_models.py
```

## Options

| Option | What it does |
|---|---|
| `--models a,b` | Test only these models |
| `--skip coder` | Leave out models with this text in their name |
| `--max-gb 10` | Leave out models too big for the PC's memory |
| `-n 12` | Note chunks per question (default: same as `kb chat`) |
| `--think` | Let reasoning models think (default: off) |
| `--only asparagus,cameras` | A quick try with some of the questions |
| `--questions FILE` | Use other questions (same format as `questions.json`) |

**To compare with `spreadsheets/chat-model-tests-2026-12-19.xlsx`, use `-n 12 --skip coder`** and the same `kb.sqlite`: that run sent 12 note chunks. With the default of 6, times are about half.

## For fair timings

- Don't use the PC or LM Studio for other things during the run.
- Unload other models in LM Studio first. Each tested model is loaded, then unloaded again; one that was already loaded stays loaded.
- Context length comes from LM Studio's defaults and decides how many notes fit. It is listed in the workbook: check that it's similar before comparing two PCs.
- A model is stopped when its first two answers both take over 90 seconds, and any answer is cut off after 4 minutes.
- Each question runs once, so treat close results as ties.

## Grading

Speed is measured; quality has to be judged. Open the workbook, compare the **Answers** sheet with the right answers on the **Scores** sheet, and fill in 1, 0.5 or 0. The **Summary** sheet then shows each model's score. You can also ask Claude Code: "grade the answers in this workbook". In the 2026-12-19 run:

- **1:** right and complete, with nothing invented.
- **0.5:** partly right: something missing, a wrong detail, or unrelated extras.
- **0:** wrong, mostly invented, or no answer.

When the notes change, update `expected` in `questions.json`.

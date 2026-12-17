from knowledgebase.chat import CHAT_SYSTEM, build_messages, is_follow_up, retrieval_query


def test_follow_up_detection():
    assert not is_follow_up("what cameras do i have")
    assert not is_follow_up("cheese")
    assert not is_follow_up("what asparagus varieties do we have")
    assert is_follow_up("which one is the newest?")
    assert is_follow_up("and the price?")
    assert is_follow_up("What about Linux")
    assert retrieval_query("cheese", "what potato varieties") == "cheese"
    assert retrieval_query("is it organic?", "what potato varieties") == "what potato varieties is it organic?"


def test_history_is_sent_without_old_notes():
    msgs, kept = build_messages("q3", ["[page_id 1] A\ntext"], [("q1", "a1"), ("q2", "a2")], 8000)
    assert kept == 1
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "user", "assistant", "user"]
    assert msgs[1]["content"] == "q1" and msgs[3]["content"] == "q2"
    assert msgs[-1]["content"].endswith("Current question: q3")
    assert msgs[0]["content"] == CHAT_SYSTEM


def test_fits_small_context():
    notes = [f"[page_id {i}] " + "x" * 3000 for i in range(6)]  # ~6k tokens of notes
    history = [(f"q{i}", "a" * 2000) for i in range(4)]
    msgs, kept = build_messages("new question", notes, history, 4096)
    total = sum(len(m["content"]) for m in msgs)
    assert total <= (4096 - 1500) * 3
    assert 0 < kept < 6
    assert msgs[-1]["content"].endswith("Current question: new question")  # the question always survives

    msgs, kept = build_messages("q", ["y" * 100_000], [], 4096)  # one huge page is cut, not dropped
    assert kept == 1 and len(msgs[-1]["content"]) < (4096 - 1500) * 3


def test_notes_from_hits_groups_chunks_by_page():
    from knowledgebase.chat import notes_from_hits
    from knowledgebase.store import Hit

    def hit(cid, pid, ord_, body):
        return Hit(cid, pid, 1.0, f"T{pid}", "NB", "", "S", "", f"NB > S > T{pid}\n\n{body}", ord_)

    # best-first: page 2's chunk 3, page 1's chunk 0, page 2's chunk 0 and 4
    hits = [hit(10, 2, 3, "c3"), hit(20, 1, 0, "p1"), hit(11, 2, 0, "c0"), hit(12, 2, 4, "c4")]
    firsts, notes = notes_from_hits(hits)
    assert [h.page_id for h in firsts] == [2, 1]
    assert notes[0] == "[page_id 2] NB > S > T2\nc0\n[…]\nc3\nc4"
    assert notes[1] == "[page_id 1] NB > S > T1\np1"

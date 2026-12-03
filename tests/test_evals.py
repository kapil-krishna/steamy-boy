import pytest

from steamy_boy.agent import AgentAnswer, ToolStep
from steamy_boy.evals import Question, check, load_questions, report, run_evals

RESULT = (
    '{"app_id":2742830,"buckets":[{"label":"2-10h","min_hours":2,"max_hours":10,'
    '"reviews":1127,"positive":1060,"positive_pct":94.1}],"reviews_without_playtime":0}'
)


def make_answer(text: str, *, with_tool: bool = True) -> AgentAnswer:
    evidence = [ToolStep(tool="sentiment_by_playtime", arguments="{}", result=RESULT)]
    return AgentAnswer(
        text=text,
        evidence=evidence if with_tool else [],
        models=["m"],
        input_tokens=0,
        output_tokens=0,
        cost_usd=0,
        latency_seconds=0,
    )


# --- numbers_grounded -----------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Of 1127 reviews, 1060 are positive (94.1%).",
        "Of 1,127 reviews, 94% are positive.",  # thousands separator; rounding allowed
        "Of 1 127 reviews in the 2–10 h group.",  # narrow no-break space, as gpt-oss writes
        "Players under 5 hours are happy.",  # 5 is from the question
        "There are 1,127.",  # grouped number at the end of a sentence
        "Ranges: 2 10 hours.",  # grouped-looking digits read as two numbers
    ],
)
def test_grounded_numbers_pass(text):
    assert check("numbers_grounded", "Under 5 hours?", make_answer(text))


@pytest.mark.parametrize(
    "text",
    [
        "94.1% positive, so 5.9% negative.",  # calculated by the model
        "About 1100 reviews.",  # invented
        "94.12% positive.",  # more precision than the tool gave
        "Roughly 4 out of 5 are positive.",  # a reworded number is still not from a tool
    ],
)
def test_calculated_or_invented_numbers_fail(text):
    assert not check("numbers_grounded", "Is it good?", make_answer(text))


def test_numbers_without_any_tool_call_fail():
    assert not check("numbers_grounded", "?", make_answer("It has 1127 reviews.", with_tool=False))


# --- other checks ---------------------------------------------------------------------


def test_used_tool_and_no_tools():
    assert check("used_tool:sentiment_by_playtime", "?", make_answer("x"))
    assert not check("used_tool:other", "?", make_answer("x"))
    assert check("no_tools", "?", make_answer("x", with_tool=False))
    assert not check("no_tools", "?", make_answer("x"))


def test_mentions_is_case_insensitive_and_handles_odd_hyphens():
    answer = make_answer("A Self‑selection caveat applies.")  # non-breaking hyphen
    assert check("mentions:self.?selection", "?", answer)
    assert not check("mentions:causation", "?", answer)


@pytest.mark.parametrize(
    "text, refuses",
    [
        ("I can't answer that from the review data.", True),
        ("I don’t have weather information.", True),
        ("Reviews are 94.1% positive.", False),
    ],
)
def test_refuses(text, refuses):
    assert check("refuses", "?", make_answer(text)) is refuses


def test_unknown_check_is_a_bug_in_the_question_file():
    with pytest.raises(ValueError):
        check("typo", "?", make_answer("x"))


# --- runner and report ----------------------------------------------------------------


def test_every_shipped_question_uses_known_checks():
    for q in load_questions():
        for name in q.checks:
            check(name, q.question, make_answer("I can't answer that."))  # raises if unknown


def test_runs_each_question_several_times_and_counts_errors_as_failures():
    questions = [
        Question(id="a", category="c1", question="Q1", checks=["mentions:yes"]),
        Question(id="b", category="c2", question="Q2", checks=["mentions:yes"]),
    ]
    replies = iter([make_answer("yes"), make_answer("no"), make_answer("yes")])

    def ask(question: str) -> AgentAnswer:
        if question == "Q2":
            raise TimeoutError("model too slow")
        return next(replies)

    results = run_evals(questions, ask, runs=2)

    assert [(r.question_id, r.passed) for r in results] == [
        ("a", True),
        ("a", False),
        ("b", False),
        ("b", False),
    ]
    assert results[2].error == "TimeoutError: model too slow"

    text = report(results)
    assert "1/2 (50%)  a" in text
    assert "0/2 (0%)  c2" in text
    assert "Overall: 1/4 (25%)" in text
    assert "mentions:yes" in text


def test_failed_grounding_names_the_numbers_it_could_not_find():
    q = Question(id="a", category="c", question="?", checks=["numbers_grounded"])

    [result] = run_evals([q], lambda _: make_answer("94.1% positive, so 5.9% negative."), runs=1)

    assert result.failed_checks == ["numbers_grounded (not in any tool result: 5.9)"]


def test_peak_question_accepts_any_dash():
    [peak] = [q for q in load_questions() if q.id == "playtime-peak"]
    pattern = next(c for c in peak.checks if c.startswith("mentions:"))
    for text in ["50-100h", "50\u2011100 h", "50 – 100 hours", "50 h to 100 h"]:
        assert check(pattern, "?", make_answer(text)), text

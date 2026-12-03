"""Tests for context_format_benchmark.py: fairness checks and scoring (no model calls)."""
from __future__ import annotations

import pytest

import context_format_benchmark as cfb
from demo_graph_store import DemoGraphStore


@pytest.fixture(scope="module")
def facts():
    return cfb.load_facts(DemoGraphStore("mimic"))


def test_every_format_carries_exactly_the_same_facts(facts):
    for it in cfb.select_items(facts, 2):
        ref = cfb.fact_set([facts["patients"][p] for p in it["patients"]], facts["protocols"])
        for fmt in cfb.FORMATS:
            assert cfb.PARSERS[fmt](cfb.context_for(it, facts, fmt)) == ref, (fmt, it["id"])


def test_no_format_contains_precomputed_answers(facts):
    it = cfb.select_items(facts, 1)[0]
    for fmt in cfb.FORMATS:
        text = cfb.context_for(it, facts, fmt).lower()
        assert "violation" not in text and "compliant" not in text and "held" not in text


def test_items_are_stable_and_have_exact_answers(facts):
    a, b = cfb.select_items(facts, 3), cfb.select_items(facts, 8)
    assert [i["id"] for i in a] == [i["id"] for i in b if int(i["id"].rsplit("-", 1)[1]) <= 3]
    assert {i["qtype"] for i in b} == set(cfb.QTYPES) and len(b) == 8 * len(cfb.QTYPES)
    assert all(i["gold"] for i in b)
    for i in b:
        assert len(i["patients"]) == cfb.SAMPLE_SIZE and all(p in i["patients"] for p in __import__("re").findall(r"P\d+", i["question"]))


def test_answer_matching_is_format_neutral(facts):
    n = lambda raw, kind: cfb.normalize_answer(raw, kind, facts)
    assert n(["procedure=CBC draw", "Dr. Wright (doctor)", "cbc DRAW"], "item") == {"CBC draw", "Dr. Wright"}
    assert n(["[P28] patient", "p79"], "patient") == {"P28", "P79"}
    assert n(["Aspirin"], "drug") == {"?Aspirin"}


def test_scoring_and_statistics():
    assert cfb.score({"a", "b"}, {"a", "c"})["f1"] == pytest.approx(0.5)
    assert cfb.score(set(), set())["exact"] == 1.0
    assert cfb.score({"x"}, set())["precision"] == 0.0
    assert cfb._sign_test([1, 1, 1, 1, 1, 1]) == pytest.approx(2 / 64)
    assert cfb._sign_test([0, 0]) == 1.0
    lo, hi = cfb._bootstrap_ci([0.1] * 10)
    assert lo == pytest.approx(0.1) and hi == pytest.approx(0.1)


def test_larger_runs_keep_earlier_questions_and_contexts_grow(facts):
    first, more = cfb.select_items(facts, 8), cfb.select_items(facts, 16)
    assert [i for i in more if cfb._item_no(i) <= 8] == first
    assert len({i["id"] for i in more}) == 16 * len(cfb.QTYPES)
    big = cfb.select_items(facts, 1, 40)
    assert all(len(i["patients"]) == 40 and i["n_patients"] == 40 and "@40-" in i["id"] for i in big)
    assert not {i["id"] for i in big} & {i["id"] for i in first}
    it = big[0]
    ref = cfb.fact_set([facts["patients"][p] for p in it["patients"]], facts["protocols"])
    for fmt in cfb.FORMATS:
        assert cfb.PARSERS[fmt](cfb.context_for(it, facts, fmt)) == ref, fmt

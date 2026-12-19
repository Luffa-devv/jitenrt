"""The ported rule table against Yomitan's own 1314-row test corpus; rerun after
regenerating it with tools/port_yomitan_transforms.py."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jitenrt.deinflect import _conditions_match, deinflect, entry_conditions


CORPUS = Path(__file__).parent / "data" / "yomitan_japanese_transforms.json"


def load_corpus() -> list[dict]:
    return json.loads(CORPUS.read_text(encoding="utf-8"))


def derivations(source: str, term: str, rule: str | None):
    """Candidates reaching *term* whose conditions the class permits; a row
    without a rule permits any."""

    required = entry_conditions(rule)
    return [
        candidate
        for candidate in deinflect(source)
        if candidate.term == term
        and (not required or _conditions_match(candidate.conditions, required))
    ]


def chain_matches(candidate, expected: list[str]) -> bool:
    # Reasons accumulate surface -> dictionary form; upstream records the
    # derivation in the opposite direction.
    return list(candidate.reasons) == expected or list(
        reversed(candidate.reasons)
    ) == expected


def positive_rows():
    return [
        (group["category"], row)
        for group in load_corpus()
        if group["valid"]
        for row in group["tests"]
    ]


def negative_rows():
    return [
        (group["category"], row)
        for group in load_corpus()
        if not group["valid"]
        for row in group["tests"]
    ]


def test_the_corpus_is_fully_extracted():
    """Guards against a silent under-extraction making the suite vacuous."""

    corpus = load_corpus()
    assert len(corpus) == 30
    assert sum(len(group["tests"]) for group in corpus) == 1314
    assert len(negative_rows()) == 50


@pytest.mark.parametrize("category,row", positive_rows())
def test_every_inflection_reaches_its_dictionary_form(category, row):
    assert derivations(row["source"], row["term"], row["rule"]), (
        f"{category}: {row['source']} should deinflect to {row['term']} "
        f"via {row['reasons']}"
    )


@pytest.mark.parametrize("category,row", negative_rows())
def test_invalid_derivations_are_not_produced(category, row):
    """These rows forbid one specific chain, not the word itself."""

    found = derivations(row["source"], row["term"], row["rule"])
    assert not any(chain_matches(candidate, row["reasons"]) for candidate in found), (
        f"{category}: {row['source']} must not reach {row['term']} "
        f"via {row['reasons']}"
    )


def test_reason_chains_match_upstream_for_the_vast_majority():
    """Chain labels may drift slightly (deduplication merges equivalent routes);
    the word may not."""

    rows = positive_rows()
    exact = sum(
        1
        for _category, row in rows
        if any(
            chain_matches(candidate, row["reasons"])
            for candidate in derivations(row["source"], row["term"], row["rule"])
        )
    )
    assert exact / len(rows) >= 0.98


def test_the_source_text_is_always_the_first_candidate():
    """lookup() relies on the condition-free identity candidate coming first."""

    for word in ("書く", "行く", "歩く", "牢獄", "様々"):
        first = deinflect(word)[0]
        assert first.term == word
        assert first.reasons == ()
        assert first.conditions == frozenset()

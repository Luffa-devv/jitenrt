"""Recover dictionary forms from inflected Japanese, searching the rule table
ported from Yomitan (transforms/japanese.py) one condition-checked step at a time."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from .transforms import CONDITIONS, DICTIONARY_FORMS, REASONS, RULES


@dataclass(frozen=True)
class Candidate:
    term: str
    reasons: tuple[str, ...] = ()
    conditions: frozenset[str] = field(default_factory=frozenset)


def _index_by_final_character() -> dict[str, tuple[int, ...]]:
    """Group suffix rules by their last character."""

    grouped: dict[str, list[int]] = {}
    for index, (kind, inflected, _out, _cin, _cout) in enumerate(RULES):
        if kind == "suffix" and inflected:
            grouped.setdefault(inflected[-1], []).append(index)
    return {character: tuple(indices) for character, indices in grouped.items()}


def _index_whole_words() -> dict[str, tuple[int, ...]]:
    """Key whole-word rules by the word they match."""

    grouped: dict[str, list[int]] = {}
    for index, (kind, inflected, _out, _cin, _cout) in enumerate(RULES):
        if kind == "wholeWord":
            grouped.setdefault(inflected, []).append(index)
    return {word: tuple(indices) for word, indices in grouped.items()}


_SUFFIX_RULES = _index_by_final_character()
_WHOLE_WORD_RULES = _index_whole_words()


def _conditions_match(current: frozenset[str], required: frozenset[str]) -> bool:
    """Yomitan's rule gate: raw text may open any chain; after that a rule
    must consume a condition the candidate has."""

    if not current:
        return True
    return bool(current & required)


def deinflect(
    term: str, maximum_steps: int = 12, maximum_candidates: int = 2048
) -> tuple[Candidate, ...]:
    """Return possible dictionary forms, starting with *term* itself. The bounds
    only guard against pathological input."""

    start = Candidate(term, (), frozenset())
    queue: deque[tuple[Candidate, int]] = deque([(start, 0)])
    # One surface can be reached in different grammatical states.
    seen: set[tuple[str, frozenset[str]]] = {(term, frozenset())}
    output: list[Candidate] = []

    while queue and len(output) < maximum_candidates:
        candidate, steps = queue.popleft()
        output.append(candidate)
        if steps >= maximum_steps:
            continue
        current = candidate.term
        if not current:
            continue
        applicable = _SUFFIX_RULES.get(current[-1], ())
        whole_word = _WHOLE_WORD_RULES.get(current)
        if whole_word:
            applicable = applicable + whole_word
        for index in applicable:
            kind, inflected, deinflected, conditions_in, conditions_out = RULES[index]
            if not _conditions_match(candidate.conditions, conditions_in):
                continue
            if kind == "suffix":
                if len(current) < len(inflected) or not current.endswith(inflected):
                    continue
                replaced = current[: len(current) - len(inflected)] + deinflected
            else:
                if current != inflected:
                    continue
                replaced = deinflected
            if not replaced:
                continue
            key = (replaced, conditions_out)
            if key in seen:
                continue
            seen.add(key)
            queue.append(
                (
                    Candidate(
                        replaced,
                        candidate.reasons + (REASONS[index],),
                        conditions_out,
                    ),
                    steps + 1,
                )
            )
    return tuple(output)


def entry_conditions(rules: str | None) -> frozenset[str]:
    """Expand an entry's classes (term-bank index 3, such as "v5" or "v5 vs")
    into leaf condition flags; unknown classes expand to nothing."""

    if not rules:
        return frozenset()
    flags: frozenset[str] = frozenset()
    for name in rules.split():
        flags |= _condition_flags(name)
    return flags


def _condition_flags(name: str) -> frozenset[str]:
    """Resolve one class name; finer JMdict codes (v5k, v1-s, adj-ix) fall back
    to the longest Yomitan condition they extend."""

    exact = CONDITIONS.get(name)
    if exact is not None:
        return exact
    prefixes = [key for key in CONDITIONS if name.startswith(key)]
    if not prefixes:
        return frozenset()
    return CONDITIONS[max(prefixes, key=len)]


__all__ = ["Candidate", "DICTIONARY_FORMS", "deinflect", "entry_conditions"]

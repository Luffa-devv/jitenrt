#!/usr/bin/env python3
"""Measure OCR accuracy against a ground-truth corpus of screenshots. The truth
file format is described in docs/internals.md, "Tools".

Usage:
    .venv/bin/python tools/ocr_benchmark.py --images corpus/ --truth truth.txt

    # pin a backend, and save a baseline to compare future runs against
    .venv/bin/python tools/ocr_benchmark.py --images corpus/ --truth truth.txt \\
        --backend manga --save baseline.json

    # after changing the pipeline, check nothing regressed
    .venv/bin/python tools/ocr_benchmark.py --images corpus/ --truth truth.txt \\
        --baseline baseline.json
"""

from __future__ import annotations

import argparse
import json
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def parse_truth(path: Path) -> dict[str, tuple[list[str], list[str]]]:
    """Read the block format into {filename: (expected, ignorable)}."""

    corpus: dict[str, tuple[list[str], list[str]]] = {}
    current: str | None = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            current = line.lstrip("#").strip()
            if not current:
                raise ValueError("A '#' line must name an image file")
            corpus.setdefault(current, ([], []))
            continue
        if current is None:
            raise ValueError(f"Text before the first '#' image heading: {line!r}")
        expected, ignorable = corpus[current]
        if line.startswith("-"):
            ignorable.append(line[1:].strip())
        else:
            expected.append(line)
    return corpus


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", "".join(text.split()))


def edit_counts(expected: str, actual: str) -> tuple[int, int, int, list[tuple[str, str]]]:
    """Levenshtein distance as substitutions, deletions, insertions, plus the
    substituted pairs, which expose systematic confusions."""

    rows, columns = len(expected) + 1, len(actual) + 1
    distance = [[0] * columns for _ in range(rows)]
    for row in range(rows):
        distance[row][0] = row
    for column in range(columns):
        distance[0][column] = column
    for row in range(1, rows):
        for column in range(1, columns):
            cost = 0 if expected[row - 1] == actual[column - 1] else 1
            distance[row][column] = min(
                distance[row - 1][column] + 1,
                distance[row][column - 1] + 1,
                distance[row - 1][column - 1] + cost,
            )

    substitutions = deletions = insertions = 0
    confusions: list[tuple[str, str]] = []
    row, column = len(expected), len(actual)
    while row > 0 or column > 0:
        if row > 0 and column > 0:
            cost = 0 if expected[row - 1] == actual[column - 1] else 1
            if distance[row][column] == distance[row - 1][column - 1] + cost:
                if cost:
                    substitutions += 1
                    confusions.append((expected[row - 1], actual[column - 1]))
                row, column = row - 1, column - 1
                continue
        if row > 0 and distance[row][column] == distance[row - 1][column] + 1:
            deletions += 1
            row -= 1
            continue
        insertions += 1
        column -= 1
    return substitutions, deletions, insertions, confusions


def evaluate(
    engine,
    image_path: Path,
    expected_lines: list[str],
    ignorable_lines: list[str] | None = None,
) -> dict:
    from PIL import Image

    with Image.open(image_path) as handle:
        image = handle.convert("RGB")
        regions = engine.recognize(image)
    ordered = sorted(regions, key=lambda region: (region.bounds[1], region.bounds[0]))
    actual_lines = [region.text for region in ordered]

    # Drop ignorable rows whole rather than as substrings, so removing "ログ"
    # can never carve those characters out of a prose line that contains them.
    remaining = [normalize(line) for line in (ignorable_lines or []) if normalize(line)]
    if remaining:
        kept: list[str] = []
        for line in actual_lines:
            key = normalize(line)
            if key and key in remaining:
                remaining.remove(key)
                continue
            kept.append(line)
        actual_lines = kept

    expected = normalize("".join(expected_lines))
    actual = normalize("".join(actual_lines))
    substitutions, deletions, insertions, confusions = edit_counts(expected, actual)
    distance = substitutions + deletions + insertions
    verbatim = sum(
        1 for line in expected_lines if normalize(line) and normalize(line) in actual
    )
    return {
        "image": image_path.name,
        "characters": len(expected),
        "distance": distance,
        "cer": distance / max(1, len(expected)),
        "substitutions": substitutions,
        "deletions": deletions,
        "insertions": insertions,
        "confusions": confusions,
        "lines": len(expected_lines),
        "lines_verbatim": verbatim,
        "exact": expected == actual,
        "actual_lines": actual_lines,
    }


def report(results: list[dict], baseline: dict | None, worst: int) -> None:
    characters = sum(r["characters"] for r in results)
    distance = sum(r["distance"] for r in results)
    lines = sum(r["lines"] for r in results)
    verbatim = sum(r["lines_verbatim"] for r in results)
    exact = sum(1 for r in results if r["exact"])
    cer = distance / max(1, characters)

    print(f"images            {len(results)}")
    print(f"characters        {characters:,}")
    print(f"CER               {cer * 100:6.2f}%   ({distance:,} edits)")
    print(f"exact match       {exact / max(1, len(results)) * 100:6.2f}%   ({exact}/{len(results)} images)")
    print(f"line recall       {verbatim / max(1, lines) * 100:6.2f}%   ({verbatim:,}/{lines:,} lines verbatim)")
    print(f"  substitutions   {sum(r['substitutions'] for r in results):,}")
    print(f"  deletions       {sum(r['deletions'] for r in results):,}   (dropped text)")
    print(f"  insertions      {sum(r['insertions'] for r in results):,}   (fabricated text)")

    pairs: dict[tuple[str, str], int] = {}
    for result in results:
        for pair in result["confusions"]:
            pairs[pair] = pairs.get(pair, 0) + 1
    if pairs:
        print("\ntop confusions (expected -> read)")
        for (want, got), count in sorted(pairs.items(), key=lambda kv: -kv[1])[:20]:
            print(f"  {want} -> {got}   x{count}")

    ranked = sorted(results, key=lambda r: -r["cer"])[:worst]
    if ranked:
        print(f"\nworst {len(ranked)} images")
        for result in ranked:
            if not result["distance"]:
                continue
            print(f"  {result['cer'] * 100:6.2f}%  {result['image']}  "
                  f"(-{result['deletions']} +{result['insertions']} ~{result['substitutions']})")

    if baseline:
        previous = {row["image"]: row for row in baseline.get("results", [])}
        regressed, improved = [], []
        for result in results:
            before = previous.get(result["image"])
            if before is None:
                continue
            if result["distance"] > before["distance"]:
                regressed.append((result["image"], before["distance"], result["distance"]))
            elif result["distance"] < before["distance"]:
                improved.append((result["image"], before["distance"], result["distance"]))
        print(f"\nagainst baseline (CER {baseline.get('cer', 0) * 100:.2f}% -> {cer * 100:.2f}%)")
        print(f"  improved   {len(improved)} images")
        print(f"  REGRESSED  {len(regressed)} images")
        for image, before, after in regressed[:worst]:
            print(f"    {image}  {before} -> {after} edits")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--images", type=Path, required=True, help="directory of screenshots")
    parser.add_argument("--truth", type=Path, required=True, help="ground-truth file")
    parser.add_argument("--backend", choices=("auto", "manga", "paddle", "tesseract"))
    parser.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="override a config value for this run only, e.g. "
        "--set ocr.manga_max_aspect=0 (repeatable, never written to disk)",
    )
    parser.add_argument("--limit", type=int, help="only evaluate the first N images")
    parser.add_argument("--worst", type=int, default=10, help="how many failures to list")
    parser.add_argument("--save", type=Path, help="write results as a JSON baseline")
    parser.add_argument("--baseline", type=Path, help="compare against a saved baseline")
    parser.add_argument("--verbose", action="store_true", help="print every recognized line")
    arguments = parser.parse_args()

    from jitenrt.config import Config
    from jitenrt.ocr import OcrEngine, OcrUnavailable

    corpus = parse_truth(arguments.truth)
    config = Config()
    if arguments.backend:
        config.set("ocr.backend", arguments.backend, save=False)
    for override in arguments.set:
        key, separator, raw = override.partition("=")
        if not separator:
            print(f"--set expects KEY=VALUE, got {override!r}", file=sys.stderr)
            return 2
        try:
            value = json.loads(raw)
        except ValueError:
            value = raw
        config.set(key.strip(), value, save=False)
        print(f"override          {key.strip()} = {value!r}")
    engine = OcrEngine(config)
    try:
        backend = engine.load()
    except OcrUnavailable as exc:
        print(f"No OCR backend available: {exc}", file=sys.stderr)
        return 1
    print(f"backend           {backend.name}\n")

    results: list[dict] = []
    missing: list[str] = []
    for name, (lines, ignorable) in list(corpus.items())[: arguments.limit]:
        path = arguments.images / name
        if not path.is_file():
            missing.append(name)
            continue
        result = evaluate(engine, path, lines, ignorable)
        results.append(result)
        if arguments.verbose:
            print(f"--- {name}  CER {result['cer'] * 100:.2f}%")
            for line in result["actual_lines"]:
                print(f"    {line}")

    if missing:
        print(f"warning: {len(missing)} images named in the corpus were not found, "
              f"starting with {missing[0]}", file=sys.stderr)
    if not results:
        print("No images were evaluated.", file=sys.stderr)
        return 1

    baseline = None
    if arguments.baseline and arguments.baseline.is_file():
        baseline = json.loads(arguments.baseline.read_text(encoding="utf-8"))
    report(results, baseline, arguments.worst)

    if arguments.save:
        characters = sum(r["characters"] for r in results)
        distance = sum(r["distance"] for r in results)
        payload = {
            "backend": backend.name,
            "cer": distance / max(1, characters),
            "results": [
                {key: value for key, value in row.items()
                 if key not in ("confusions", "actual_lines")}
                for row in results
            ],
        }
        arguments.save.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\nbaseline written to {arguments.save}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

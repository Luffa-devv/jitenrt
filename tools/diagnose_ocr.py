#!/usr/bin/env python3
"""Tell whether an OCR misread comes from JitenRT's detection and merging or from
PaddleOCR's recognition. Run without --box first, then with the failing box.

Usage:
    PYTHONPATH=src python tools/diagnose_ocr.py SCREENSHOT.png
    PYTHONPATH=src python tools/diagnose_ocr.py SCREENSHOT.png \\
        --box 120,340,260,380 --expected "引っ掛かる"
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import numpy as np
from PIL import Image

import jitenrt.ocr as ocr_module
from jitenrt.config import Config
from jitenrt.ocr import OcrEngine, OcrUnavailable, PaddleOcrBackend

Box = tuple[int, int, int, int]


def parse_box(value: str) -> Box:
    try:
        left, top, right, bottom = (int(part) for part in value.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--box needs LEFT,TOP,RIGHT,BOTTOM") from exc
    if right <= left or bottom <= top:
        raise argparse.ArgumentTypeError("--box must have right>left and bottom>top")
    return left, top, right, bottom


def bounds_of(polygon: np.ndarray) -> Box:
    return (
        int(polygon[:, 0].min()),
        int(polygon[:, 1].min()),
        int(polygon[:, 0].max()),
        int(polygon[:, 1].max()),
    )


def overlaps(a: Box, b: Box) -> bool:
    a_left, a_top, a_right, a_bottom = a
    b_left, b_top, b_right, b_bottom = b
    return a_left < b_right and a_right > b_left and a_top < b_bottom and a_bottom > b_top


def report(label: str, text: str, score: float, expected: str | None) -> None:
    marker = ""
    if expected is not None:
        marker = "  [MATCH]" if text == expected else "  [MISMATCH]"
    print(f"{label}: {text!r} (confidence {score:.2f}){marker}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("image", type=Path)
    parser.add_argument(
        "--box", type=parse_box, help="LEFT,TOP,RIGHT,BOTTOM around the failing text, in image pixels"
    )
    parser.add_argument("--expected", help="ground-truth text to compare recognized output against")
    args = parser.parse_args()

    with Image.open(args.image) as source:
        image = source.convert("RGB")

    engine = OcrEngine(Config())
    try:
        backend = engine.load()
    except OcrUnavailable as exc:
        print(f"OCR backend unavailable: {exc}", file=sys.stderr)
        return 1
    if not isinstance(backend, PaddleOcrBackend):
        print(f"This tool diagnoses the PaddleOCR backend only, not {backend.name}", file=sys.stderr)
        return 1

    rgb = np.asarray(image)
    bgr = backend.cv2.cvtColor(rgb, backend.cv2.COLOR_RGB2BGR)
    raw_boxes = backend._detect_boxes(bgr)

    # Wrap _select_recognition_result to see every view tried for a box.
    captured: list[list[tuple[str, float]]] = []
    original_select = ocr_module._select_recognition_result

    def capturing_select(candidates):
        captured.append(list(candidates))
        return original_select(candidates)

    ocr_module._select_recognition_result = capturing_select
    try:
        regions = backend.recognize(image)
    finally:
        ocr_module._select_recognition_result = original_select

    target = args.box
    print("== Full pipeline output (what the app actually shows) ==")
    for region in regions:
        region_bounds = tuple(round(value) for value in region.bounds)
        if target and not overlaps(region_bounds, target):
            continue
        report(f"  {region_bounds}", region.text, region.confidence, args.expected)

    print("\n== Raw detector boxes and every recognition view tried for each ==")
    for index, box in enumerate(raw_boxes):
        box_bounds = bounds_of(box)
        if target and not overlaps(box_bounds, target):
            continue
        print(f"  box {index} bounds={box_bounds}")
        candidates = captured[index] if index < len(captured) else []
        if not candidates:
            print("    (no recognizer candidates were produced for this box)")
            continue
        for view_index, (text, score) in enumerate(candidates):
            report(f"    view {view_index}", text, score, None)
        winner_text, winner_score = original_select(candidates)
        report("    -> selected", winner_text, winner_score, args.expected)

    if target:
        print("\n== Manual crop, independent of the detector entirely ==")
        left, top, right, bottom = target
        margin = 8
        manual = image.crop(
            (
                max(0, left - margin),
                max(0, top - margin),
                min(image.width, right + margin),
                min(image.height, bottom + margin),
            )
        )
        manual_bgr = backend.cv2.cvtColor(np.asarray(manual), backend.cv2.COLOR_RGB2BGR)
        results, _ = backend._recognizer([manual_bgr])
        text, score = str(results[0][0]).strip(), float(results[0][1])
        report("  manual crop", text, score, args.expected)
    else:
        print("\n(pass --box LEFT,TOP,RIGHT,BOTTOM to also test an independent, detector-free crop)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

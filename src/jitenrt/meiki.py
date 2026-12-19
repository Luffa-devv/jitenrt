"""MeikiOCR backend (ocr.backend = "meiki"): rtr46's game-text detector and
character recogniser, through ONNX Runtime. See docs/internals.md, "OCR"."""

from __future__ import annotations

import math
import threading
import unicodedata
from pathlib import Path
from typing import Callable

import numpy as np
from PIL import Image

from .config import Config, data_home, resource_root
from .mangaocr import split_columns
from .models import Point, TextRegion
from .ocr import (
    OcrUnavailable,
    _centred_in,
    _is_japanese_character,
    _is_kanji_character,
    _japanese_text_quality,
    normalize_punctuation_runs,
)

MODEL_DIRECTORY_NAME = "meiki"
DETECTOR_FILE = "meiki.text.detect.v0.1.960x544.onnx"
RECOGNIZER_FILE = "meiki.text.rec.v0.960x32.onnx"
REQUIRED_FILES = (DETECTOR_FILE, RECOGNIZER_FILE)

DETECT_WIDTH, DETECT_HEIGHT = 960, 544
LINE_WIDTH, LINE_HEIGHT = 960, 32
# Lowest score a character keeps, and how much of its width a stronger rival may overlap.
CHARACTER_FLOOR = 0.1
CHARACTER_OVERLAP = 0.3
# Faint phantom marks appear past the ends of cut pieces.
PUNCTUATION_FLOOR = 0.2
# Longest line (width / height) read in one piece; the recogniser keeps only 48 characters.
MAX_PIECE_ASPECT = 24.0
# A box this much inside a larger one is a piece of that line.
CONTAINED_SHARE = 0.7


def user_model_directory() -> Path:
    """Where models placed in JitenRT's own data folder are found."""

    return data_home() / "models" / MODEL_DIRECTORY_NAME


def bundled_model_directory() -> Path:
    """Where a packaged build ships the models; read-only inside an AppImage."""

    return resource_root() / "models" / MODEL_DIRECTORY_NAME


def model_directory() -> Path:
    """The data folder's models if complete, else the bundled ones."""

    for directory in (user_model_directory(), bundled_model_directory()):
        if not missing_model_files(directory):
            return directory
    return user_model_directory()


def missing_model_files(directory: Path | None = None) -> tuple[str, ...]:
    root = directory or model_directory()
    return tuple(name for name in REQUIRED_FILES if not (root / name).is_file())


def without_contained(
    boxes: list[tuple[int, int, int, int]], share: float = CONTAINED_SHARE
) -> list[tuple[int, int, int, int]]:
    """Drop every box lying `share` or more inside a larger one, so a piece
    of a line is not read beside the line."""

    def area(box):
        return max(0, box[2] - box[0]) * max(0, box[3] - box[1])

    kept: list[tuple[int, int, int, int]] = []
    for box in sorted(boxes, key=area, reverse=True):
        size = area(box)
        if size and any(
            max(0, min(box[2], other[2]) - max(box[0], other[0]))
            * max(0, min(box[3], other[3]) - max(box[1], other[1]))
            >= share * size
            for other in kept
        ):
            continue
        kept.append(box)
    return kept


def characters_from(
    codes: np.ndarray, boxes: np.ndarray, scores: np.ndarray, width: int
) -> tuple[str, float, list[tuple[tuple[str, float], ...]]]:
    """One line from the recogniser's raw output: text, mean score, and per
    character the candidates it beat, most likely first."""

    candidates = []
    for code, box, score in zip(codes, boxes, scores):
        character = chr(int(code))
        floor = PUNCTUATION_FLOOR if unicodedata.category(character)[0] in "PS" else CHARACTER_FLOOR
        if score < floor:
            continue
        left, right = min(float(box[0]), width), min(float(box[2]), width)
        candidates.append((float(score), character, left, right))
    candidates.sort(key=lambda item: item[0], reverse=True)
    accepted: list[list] = []
    for score, character, left, right in candidates:
        span = right - left + 1e-6
        rival = next(
            (
                kept
                for kept in accepted
                if max(0.0, min(right, kept[3]) - max(left, kept[2])) / span > CHARACTER_OVERLAP
            ),
            None,
        )
        if rival is None:
            accepted.append([score, character, left, right, []])
        elif character != rival[1]:
            rival[4].append((character, score))
    accepted.sort(key=lambda item: item[2])
    text = "".join(item[1] for item in accepted)
    mean = sum(item[0] for item in accepted) / len(accepted) if accepted else 0.0
    return text, mean, [tuple(item[4]) for item in accepted]


def _kanji_alternatives(
    raw: str, rivals: list[tuple[tuple[str, float], ...]], text: str
) -> tuple[tuple[tuple[str, float], ...], ...] | None:
    """Kanji runner-ups per character of `text`, matched by kanji order, since
    punctuation normalisation may change the line's length but never a kanji."""

    per_kanji = [
        tuple(item for item in options if _is_kanji_character(item[0]))
        for character, options in zip(raw, rivals)
        if _is_kanji_character(character)
    ]
    if not any(per_kanji):
        return None
    queue = iter(per_kanji)
    return tuple(next(queue, ()) if _is_kanji_character(character) else () for character in text)


class MeikiBackend:
    """Meiki line detection and character recognition over the whole frame."""

    name = "MeikiOCR detection + recognition (offline)"
    reads_lines_alone = False

    def __init__(self, config: Config):
        directory = model_directory()
        absent = missing_model_files(directory)
        if absent:
            raise OcrUnavailable(
                f"MeikiOCR models are not in {directory} (missing {', '.join(absent)})"
            )
        try:
            import cv2
            import onnxruntime
        except Exception as exc:  # pragma: no cover - dependency diagnostic
            raise OcrUnavailable(f"MeikiOCR needs ONNX Runtime and OpenCV: {exc}") from exc
        self.cv2 = cv2
        providers = ["CPUExecutionProvider"]
        self._detector = onnxruntime.InferenceSession(str(directory / DETECTOR_FILE), providers=providers)
        self._recognizer = onnxruntime.InferenceSession(str(directory / RECOGNIZER_FILE), providers=providers)
        self._detector_inputs = [item.name for item in self._detector.get_inputs()]
        self._detect_threshold = float(config.get("ocr.meiki_detect_threshold", 0.3))
        self._line_confidence = float(config.get("ocr.meiki_confidence", 0.4))
        self._japanese_only = bool(config.get("ocr.japanese_only", True))
        self._minimum_japanese_ratio = float(config.get("ocr.minimum_japanese_ratio", 0.5))
        self._single_character_confidence = float(config.get("ocr.single_kanji_confidence", 0.80))
        self._lock = threading.Lock()

    # --- models ----------------------------------------------------------
    def _detect(self, bgr: np.ndarray) -> list[tuple[int, int, int, int]]:
        height, width = bgr.shape[:2]
        resized = self.cv2.resize(bgr, (DETECT_WIDTH, DETECT_HEIGHT), interpolation=self.cv2.INTER_LINEAR)
        tensor = np.transpose(resized.astype(np.float32) / 255.0, (2, 0, 1))[None]
        _, boxes, scores = self._detector.run(
            None,
            {
                self._detector_inputs[0]: tensor,
                self._detector_inputs[1]: np.array([[DETECT_WIDTH, DETECT_HEIGHT]], dtype=np.int64),
            },
        )
        found = []
        for box, score in zip(boxes[0], scores[0]):
            if score <= self._detect_threshold:
                continue
            left = max(0, int(box[0] * width / DETECT_WIDTH))
            top = max(0, int(box[1] * height / DETECT_HEIGHT))
            right = min(width, int(np.ceil(box[2] * width / DETECT_WIDTH)))
            bottom = min(height, int(np.ceil(box[3] * height / DETECT_HEIGHT)))
            if right > left and bottom > top:
                found.append((left, top, right, bottom))
        return without_contained(found)

    def _read_line(self, crop: np.ndarray) -> tuple[str, float, list]:
        """A line's text, mean score and runner-ups, read in pieces cut at glyph
        gaps when it is longer than MAX_PIECE_ASPECT."""

        height, width = crop.shape[:2]
        if not height or width / height <= MAX_PIECE_ASPECT:
            return self._read_piece(crop)
        pieces = math.ceil(width / height / MAX_PIECE_ASPECT)
        cuts = split_columns(crop, pieces, self.cv2)
        text, total, rivals = "", 0.0, []
        for start, stop in zip(cuts, cuts[1:]):
            piece_text, score, piece_rivals = self._read_piece(crop[:, start:stop])
            text += piece_text
            total += score * len(piece_text)
            rivals += piece_rivals
        return text, (total / len(text) if text else 0.0), rivals

    def _read_piece(self, crop: np.ndarray) -> tuple[str, float, list]:
        height, width = crop.shape[:2]
        if not height or not width:
            return "", 0.0, []
        new_height, new_width = LINE_HEIGHT, int(round(width * LINE_HEIGHT / height))
        if new_width > LINE_WIDTH:
            new_height, new_width = max(1, int(round(LINE_HEIGHT * LINE_WIDTH / new_width))), LINE_WIDTH
        resized = self.cv2.resize(crop, (new_width, new_height), interpolation=self.cv2.INTER_LINEAR)
        padded = np.pad(
            resized, ((0, LINE_HEIGHT - new_height), (0, LINE_WIDTH - new_width), (0, 0)), constant_values=0
        )
        tensor = np.transpose(padded.astype(np.float32) / 255.0, (2, 0, 1))[None]
        codes, boxes, scores = self._recognizer.run(
            None,
            {"images": tensor, "orig_target_sizes": np.array([[LINE_WIDTH, LINE_HEIGHT]], dtype=np.int64)},
        )
        return characters_from(codes[0], boxes[0], scores[0], new_width)

    def warm_up(self) -> None:
        """Run each model once, so the first peek does not pay for it."""

        blank = np.full((DETECT_HEIGHT, DETECT_WIDTH, 3), 255, dtype=np.uint8)
        with self._lock:
            self._detect(blank)
            self._read_piece(blank[:LINE_HEIGHT, :256])

    # --- pages -----------------------------------------------------------
    def _keep(self, text: str, score: float) -> bool:
        if not text or score < self._line_confidence:
            return False
        if not self._japanese_only:
            return True
        count, ratio = _japanese_text_quality(text)
        if count < 1 or ratio < self._minimum_japanese_ratio:
            return False
        visible = [character for character in text if _is_japanese_character(character)]
        return len(visible) > 1 or score >= self._single_character_confidence

    def recognize(self, image: Image.Image) -> tuple[TextRegion, ...]:
        rgb = np.asarray(image.convert("RGB"))
        bgr = self.cv2.cvtColor(rgb, self.cv2.COLOR_RGB2BGR)
        regions: list[TextRegion] = []
        with self._lock:
            boxes = self._detect(bgr)
            for left, top, right, bottom in sorted(boxes, key=lambda box: (box[1], box[0])):
                if bottom - top > (right - left) * 1.35:
                    # The recogniser reads horizontal lines only.
                    continue
                margin = max(2, (bottom - top) // 10)
                crop = bgr[max(0, top - margin) : bottom + margin, max(0, left - margin) : right + margin]
                raw, score, rivals = self._read_line(crop)
                text = normalize_punctuation_runs(raw)
                if not self._keep(text, score):
                    continue
                regions.append(
                    TextRegion(
                        polygon=(Point(left, top), Point(right, top), Point(right, bottom), Point(left, bottom)),
                        text=text,
                        confidence=score,
                        character_alternatives=_kanji_alternatives(raw, rivals, text),
                    )
                )
        return tuple(regions)

    def recognize_progressively(
        self,
        image: Image.Image,
        priority: Callable[[], tuple[float, float] | None] | None = None,
        on_progress: Callable[[tuple[TextRegion, ...]], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
        region: tuple[int, int, int, int] | None = None,
    ) -> tuple[TextRegion, ...] | None:
        """The whole page in one pass: fast enough that the line under the
        pointer need not go first."""

        stop = cancelled or (lambda: False)
        if stop():
            return None
        regions = self.recognize(image)
        if stop():
            return None
        if region is not None:
            regions = tuple(
                item for item in regions
                if _centred_in(np.asarray([[p.x, p.y] for p in item.polygon]), region)
            )
        if on_progress is not None:
            on_progress(regions)
        return regions

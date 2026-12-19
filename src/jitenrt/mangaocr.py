"""MangaOCR line recognition through ONNX Runtime, on PaddleOCR's detection.
The model is prepared once by tools/prepare_mangaocr.py. See docs/internals.md, "OCR"."""

from __future__ import annotations

import json
import math
import re
import threading
from dataclasses import replace
from pathlib import Path
from typing import Callable, Sequence

import numpy as np
from PIL import Image

from .config import data_home, resource_root
from .ink import extend_to_ink
from .models import TextRegion
from .ocr import (
    normalize_punctuation_runs,
    OcrUnavailable,
    PaddleOcrBackend,
    _array_digest,
    _box_dimensions,
    _cache_get,
    _cache_put,
    _expand_box,
    _is_kanji_character,
)


MODEL_DIRECTORY_NAME = "manga-ocr-onnx-int8"
ENCODER_FILE = "encoder_model.onnx"
DECODER_FILE = "decoder_model.onnx"
VOCAB_FILE = "vocab.txt"
PREPROCESSOR_FILE = "preprocessor_config.json"
GENERATION_FILE = "generation_config.json"
REQUIRED_FILES = (
    ENCODER_FILE,
    DECODER_FILE,
    VOCAB_FILE,
    PREPROCESSOR_FILE,
    GENERATION_FILE,
)


class MangaOcrUnavailable(RuntimeError):
    pass


def _absent_from(root: Path) -> tuple[str, ...]:
    return tuple(name for name in REQUIRED_FILES if not (root / name).is_file())


def user_model_directory() -> Path:
    """Where a model placed in JitenRT's own data folder is found."""

    return data_home() / "models" / MODEL_DIRECTORY_NAME


def bundled_model_directory() -> Path:
    """Where a packaged build ships the model; read-only inside an AppImage."""

    return resource_root() / "models" / MODEL_DIRECTORY_NAME


def model_directory() -> Path:
    """A complete model in the data folder, else the bundled one."""

    user = user_model_directory()
    if not _absent_from(user):
        return user
    bundled = bundled_model_directory()
    if not _absent_from(bundled):
        return bundled
    # Neither is complete: report against the data folder.
    return user


def missing_model_files(directory: Path | None = None) -> tuple[str, ...]:
    """Return the required files that are absent from a model directory."""

    return _absent_from(directory or model_directory())


def model_is_prepared(directory: Path | None = None) -> bool:
    return not missing_model_files(directory)


def _halfwidth_to_fullwidth(text: str) -> str:
    """Mirror ``jaconv.h2z(text, ascii=True, digit=True)`` for ASCII input; the
    model's vocabulary has no halfwidth Katakana to widen."""

    characters = []
    for character in text:
        codepoint = ord(character)
        if 0x21 <= codepoint <= 0x7E:
            characters.append(chr(codepoint - 0x21 + 0xFF01))
        elif character == " ":
            characters.append("　")
        else:
            characters.append(character)
    return "".join(characters)


def post_process(text: str) -> str:
    """Reproduce ``manga_ocr.ocr.post_process`` without importing manga_ocr."""

    text = "".join(text.split())
    text = text.replace("…", "...")
    text = re.sub("[・.]{2,}", lambda match: (match.end() - match.start()) * ".", text)
    return _halfwidth_to_fullwidth(text)


def _between_marks(ink: np.ndarray, column: int, mark_width: float) -> bool:
    """Whether an empty column separates two runs of ink no wider than a dot."""

    if ink[column] > 0:
        return False
    gap_start = gap_end = column
    while gap_start > 0 and ink[gap_start - 1] == 0:
        gap_start -= 1
    while gap_end < len(ink) - 1 and ink[gap_end + 1] == 0:
        gap_end += 1
    if gap_start == 0 or gap_end == len(ink) - 1:
        return False
    before = gap_start
    while before > 0 and ink[before - 1] > 0:
        before -= 1
    after = gap_end + 1
    while after < len(ink) and ink[after] > 0:
        after += 1
    return gap_start - before <= mark_width and after - gap_end - 1 <= mark_width


def _inside_glyph(ink: np.ndarray, column: int, narrow: float, mark_width: float) -> bool:
    """Whether an empty column lies between one glyph's own strokes (the left
    stroke of は, the dot of か). See docs/internals.md, "MangaOCR recognition"."""

    if ink[column] > 0:
        return False
    gap_start = gap_end = column
    while gap_start > 0 and ink[gap_start - 1] == 0:
        gap_start -= 1
    while gap_end < len(ink) - 1 and ink[gap_end + 1] == 0:
        gap_end += 1
    width = gap_end - gap_start + 1

    def beyond(edge: int, step: int) -> tuple[float, int]:
        # The gap width from `edge` (inf at the crop's end) and the ink after it.
        gap, position = 0, edge
        while 0 <= position < len(ink) and ink[position] == 0:
            gap += 1
            position += step
        segment = 0
        while 0 <= position < len(ink) and ink[position] > 0:
            segment += 1
            position += step
        return (float(gap) if gap else float("inf")), segment

    def stroke(segment: int, edge: int, step: int) -> bool:
        if segment >= narrow:
            return False
        gap, next_segment = beyond(edge, step)
        if segment <= mark_width and 0 < next_segment <= mark_width:
            return False
        return gap > width

    if gap_start > 0:
        start = gap_start
        while start > 0 and ink[start - 1] > 0:
            start -= 1
        if stroke(gap_start - start, start - 1, -1):
            return True
    if gap_end < len(ink) - 1:
        end = gap_end + 1
        while end < len(ink) and ink[end] > 0:
            end += 1
        if stroke(end - gap_end - 1, end, 1):
            return True
    return False


def ink_columns(crop: np.ndarray, cv2) -> np.ndarray:
    """Count text pixels per column, polarity from the border, thresholded
    against the crop's own contrast so thin strokes are kept."""

    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    border = np.concatenate((gray[0], gray[-1]))
    background = float(np.median(border))
    distance = np.abs(gray.astype(np.int16) - background)
    strongest = float(distance.max())
    if strongest < 24.0:
        # No contrast: no ink, so the caller cuts at the nominal boundary.
        return np.zeros(gray.shape[1], dtype=int)
    return (distance > strongest * 0.45).sum(axis=0)


def split_columns(crop: np.ndarray, pieces: int, cv2) -> list[int]:
    """Cut positions for *pieces*, moved into the emptiest column near each
    nominal boundary, so the pieces read independently and simply concatenate."""

    ink = ink_columns(crop, cv2)
    width = len(ink)
    step = width / pieces
    # Wider than an ellipsis dot, narrower than any non-punctuation glyph.
    mark_width = crop.shape[0] * 0.25
    # Ink narrower than about a third of the text height is a stroke, not a glyph.
    rows = np.flatnonzero(ink_columns(np.ascontiguousarray(crop.transpose(1, 0, 2)), cv2))
    text_height = int(rows[-1] - rows[0] + 1) if len(rows) else crop.shape[0]
    narrow = text_height * 0.35
    cuts = [0]
    for index in range(1, pieces):
        nominal = int(index * step)
        window = int(step * 0.25)
        low, high = max(1, nominal - window), min(width - 1, nominal + window)
        if high <= low:
            cuts.append(nominal)
            continue
        # The first tied column, skipping gaps between dots and inside glyphs;
        # cutting early reads better than cutting nearest the boundary.
        lowest = ink[low:high].min()
        tied = [
            column
            for column in range(low, high)
            if ink[column] == lowest
        ]
        cuts.append(
            next(
                (
                    column
                    for column in tied
                    if not _between_marks(ink, column, mark_width)
                    and not _inside_glyph(ink, column, narrow, mark_width)
                ),
                tied[0],
            )
        )
    cuts.append(width)
    return cuts


class MangaOcrRecognizer:
    """Greedy ONNX decoding of a single cropped text line."""

    # Stop greedy decoding once one token repeats this often: a degenerate crop loops.
    REPEAT_LIMIT = 8

    # Lowest probability a runner-up needs to be offered.
    ALTERNATIVE_FLOOR = 0.01
    # Runner-ups kept per character; more than the popup shows, so no rescan is needed.
    ALTERNATIVE_DEPTH = 20

    def __init__(
        self,
        directory: Path | None = None,
        maximum_length: int = 96,
        maximum_aspect: float = 4.0,
    ):
        try:
            import onnxruntime
        except Exception as exc:  # pragma: no cover - dependency diagnostic
            raise MangaOcrUnavailable(
                f"onnxruntime is required for MangaOCR: {exc}"
            ) from exc

        self.directory = directory or model_directory()
        absent = missing_model_files(self.directory)
        if absent:
            raise MangaOcrUnavailable(
                f"The MangaOCR model is not in {self.directory} "
                f"(missing {', '.join(absent)}); this build reads with PaddleOCR only."
            )

        options = onnxruntime.SessionOptions()
        options.graph_optimization_level = (
            onnxruntime.GraphOptimizationLevel.ORT_ENABLE_ALL
        )
        providers = ["CPUExecutionProvider"]
        self._encoder = onnxruntime.InferenceSession(
            str(self.directory / ENCODER_FILE), options, providers=providers
        )
        self._decoder = onnxruntime.InferenceSession(
            str(self.directory / DECODER_FILE), options, providers=providers
        )

        vocabulary = (
            (self.directory / VOCAB_FILE).read_text(encoding="utf-8").split("\n")
        )
        while vocabulary and not vocabulary[-1]:
            vocabulary.pop()
        self._vocabulary = tuple(vocabulary)

        preprocessor = json.loads(
            (self.directory / PREPROCESSOR_FILE).read_text(encoding="utf-8")
        )
        size = preprocessor.get("size", 224)
        if isinstance(size, dict):
            size = size.get("height") or size.get("shortest_edge") or 224
        self._size = int(size)
        self._mean = np.asarray(
            preprocessor.get("image_mean", [0.5, 0.5, 0.5]), dtype=np.float32
        ).reshape(3, 1, 1)
        self._std = np.asarray(
            preprocessor.get("image_std", [0.5, 0.5, 0.5]), dtype=np.float32
        ).reshape(3, 1, 1)

        generation = json.loads(
            (self.directory / GENERATION_FILE).read_text(encoding="utf-8")
        )
        self._start_token = int(generation.get("decoder_start_token_id", 2))
        self._end_token = int(generation.get("eos_token_id", 3))
        self._pad_token = int(generation.get("pad_token_id", 0))
        self._maximum_length = int(
            min(maximum_length, generation.get("max_length", maximum_length))
        )
        self._maximum_aspect = float(maximum_aspect)

    def letterbox(self, image: Image.Image) -> Image.Image:
        """Pad a crop beyond `maximum_aspect` with its own border colour, so the
        square resize squashes its glyphs less."""

        width, height = image.size
        if self._maximum_aspect <= 0 or width <= 0 or height <= 0:
            return image
        if max(width, height) / min(width, height) <= self._maximum_aspect:
            return image
        pixels = np.asarray(image.convert("RGB"))
        if width >= height:
            border = np.concatenate((pixels[0], pixels[-1]))
            target = (width, int(round(width / self._maximum_aspect)))
        else:
            border = np.concatenate((pixels[:, 0], pixels[:, -1]))
            target = (int(round(height / self._maximum_aspect)), height)
        background = tuple(int(value) for value in np.median(border, axis=0))
        padded = Image.new("RGB", target, background)
        padded.paste(image, ((target[0] - width) // 2, (target[1] - height) // 2))
        return padded

    @property
    def name(self) -> str:
        return "MangaOCR Japanese (offline, ONNX int8)"

    def preprocess(self, image: Image.Image) -> np.ndarray:
        # Greyscale, as upstream manga_ocr does.
        converted = self.letterbox(image.convert("L").convert("RGB"))
        resized = converted.resize((self._size, self._size), Image.BILINEAR)
        converted.close()
        pixels = np.asarray(resized, dtype=np.float32) / 255.0
        resized.close()
        pixels = np.transpose(pixels, (2, 0, 1))
        pixels = (pixels - self._mean) / self._std
        return pixels[None].astype(np.float32)

    def decode_tokens(self, tokens: list[int]) -> str:
        characters = [
            self._vocabulary[token]
            for token in tokens
            if 0 <= token < len(self._vocabulary)
        ]
        # Character-level tokens: no WordPiece markers to strip.
        return "".join(
            character
            for character in characters
            if not (character.startswith("[") and character.endswith("]"))
        )

    def __call__(self, image: Image.Image) -> tuple[str, float]:
        """Return recognized text and a mean per-token probability."""

        text, confidence, _alternatives = self.read(image)
        return text, confidence

    def _runner_ups(
        self, distribution: np.ndarray, best: int
    ) -> tuple[tuple[str, float], ...]:
        """The kanji the model ranked behind `best`, most likely first."""

        depth = min(len(distribution) - 1, self.ALTERNATIVE_DEPTH + 1)
        if depth <= 0:
            return ()
        candidates = np.argpartition(-distribution, depth)[: depth + 1]
        ordered = candidates[np.argsort(-distribution[candidates])]
        runner_ups = []
        for token in ordered:
            token = int(token)
            probability = float(distribution[token])
            if probability < self.ALTERNATIVE_FLOOR:
                break
            if token == best or not 0 <= token < len(self._vocabulary):
                continue
            character = self._vocabulary[token]
            if len(character) == 1 and _is_kanji_character(character):
                runner_ups.append((character, probability))
        return tuple(runner_ups[: self.ALTERNATIVE_DEPTH])

    def read(
        self, image: Image.Image
    ) -> tuple[str, float, tuple[tuple[tuple[str, float], ...], ...]]:
        """Recognised text, its mean per-token probability, and runner-ups: one
        entry per kanji, since post-processing moves other characters but no kanji."""

        pixel_values = self.preprocess(image)
        hidden = self._encoder.run(None, {"pixel_values": pixel_values})[0]
        tokens: list[int] = [self._start_token]
        probabilities: list[float] = []
        alternatives: list[tuple[tuple[str, float], ...]] = []
        for _step in range(self._maximum_length):
            logits = self._decoder.run(
                None,
                {
                    "input_ids": np.asarray([tokens], dtype=np.int64),
                    "encoder_hidden_states": hidden,
                },
            )[0]
            final = logits[0, -1]
            best = int(np.argmax(final))
            shifted = final - np.max(final)
            exponentiated = np.exp(shifted)
            distribution = exponentiated / max(1e-9, float(exponentiated.sum()))
            probabilities.append(float(distribution[best]))
            if best in (self._end_token, self._pad_token):
                break
            tokens.append(best)
            if 0 <= best < len(self._vocabulary):
                emitted = self._vocabulary[best]
                if len(emitted) == 1 and _is_kanji_character(emitted):
                    alternatives.append(self._runner_ups(distribution, best))
            # Without a key/value cache a repetition loop costs quadratic time.
            if (
                len(tokens) > self.REPEAT_LIMIT
                and len(set(tokens[-self.REPEAT_LIMIT :])) == 1
            ):
                break
        text = post_process(self.decode_tokens(tokens[1:]))
        confidence = float(np.mean(probabilities)) if probabilities else 0.0
        return text, confidence, tuple(alternatives)


class MangaOcrBackend(PaddleOcrBackend):
    """PaddleOCR detection paired with MangaOCR recognition; only recognition
    differs from PaddleOcrBackend."""

    name = "PaddleOCR detection + MangaOCR recognition (offline)"
    reads_lines_alone = True

    def __init__(self, config):
        # First, so a missing model fails before PaddleOCR loads.
        try:
            self._manga = MangaOcrRecognizer(
                maximum_length=max(8, int(config.get("ocr.manga_max_characters", 96))),
                maximum_aspect=float(config.get("ocr.manga_max_aspect", 4.0)),
            )
        except MangaOcrUnavailable as exc:
            raise OcrUnavailable(str(exc)) from exc
        super().__init__(config)
        # Runner-ups noted during one recognize() call, keyed by line text.
        self._pending = threading.local()
        self._manga_padding = max(0, int(config.get("ocr.manga_source_padding", 4)))
        self._reach_strokes = bool(config.get("ocr.manga_reach_strokes", True))
        self._manga_split_aspect = float(config.get("ocr.manga_split_aspect", 8.0))

    def _ink_columns(self, crop: np.ndarray) -> np.ndarray:
        return ink_columns(crop, self.cv2)

    def _split_columns(self, crop: np.ndarray, pieces: int) -> list[int]:
        return split_columns(crop, pieces, self.cv2)

    def _recognise_crop(
        self, crop: np.ndarray
    ) -> tuple[str, float, tuple[tuple[tuple[str, float], ...], ...]]:
        key = _array_digest(crop)
        cached = _cache_get(self._recognition_cache, key)
        if cached is None:
            converted = self.cv2.cvtColor(crop, self.cv2.COLOR_BGR2RGB)
            tile = Image.fromarray(converted)
            try:
                cached = self._manga.read(tile)
            finally:
                tile.close()
            _cache_put(
                self._recognition_cache, key, cached, self._recognition_cache_limit
            )
        return cached

    @staticmethod
    def _free_edges(box: np.ndarray, boxes: list[np.ndarray]) -> tuple[bool, bool]:
        """Which sides of `box` no other box on its row reaches into; only those
        may be extended, or the neighbour's first glyph is clipped."""

        left, right = float(box[:, 0].min()), float(box[:, 0].max())
        top, bottom = float(box[:, 1].min()), float(box[:, 1].max())
        height = bottom - top
        free_left = free_right = True
        for other in boxes:
            if other is box:
                continue
            other_left, other_right = float(other[:, 0].min()), float(other[:, 0].max())
            other_top, other_bottom = float(other[:, 1].min()), float(other[:, 1].max())
            overlap = min(bottom, other_bottom) - max(top, other_top)
            if height <= 0 or overlap < height * 0.5:
                continue
            if other_left < left:
                free_left = False
            if other_right > right:
                free_right = False
        return free_left, free_right

    def _reach_dropped_strokes(
        self,
        image: np.ndarray,
        box: np.ndarray,
        free: tuple[bool, bool] = (True, True),
    ) -> np.ndarray:
        """Widen an axis-aligned box over ink the detector left outside it, such
        as a leading 一, which barely shows in a text heat map."""

        if not self._reach_strokes:
            return box
        xs, ys = box[:, 0], box[:, 1]
        if float(xs.max() - xs.min()) <= 0 or float(ys.max() - ys.min()) <= 0:
            return box
        # Two distinct x values and two distinct y values means upright.
        if len(np.unique(np.round(xs))) > 2 or len(np.unique(np.round(ys))) > 2:
            return box
        source = Image.fromarray(image[:, :, ::-1] if image.shape[2] == 3 else image)
        bounds = (float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()))
        try:
            left, _, right, _ = extend_to_ink(source, bounds)
        except Exception:
            return box
        # Ignore sub-2 px differences, which are only rounding.
        free_left, free_right = free
        grew_left = (bounds[0] - left) if free_left else 0.0
        grew_right = (right - bounds[2]) if free_right else 0.0
        if grew_left < 2 and grew_right < 2:
            return box
        widened = box.copy()
        if grew_left >= 2:
            widened[:, 0] = np.where(np.round(xs) <= np.round(xs.min()), left, widened[:, 0])
        if grew_right >= 2:
            widened[:, 0] = np.where(np.round(xs) >= np.round(xs.max()), right, widened[:, 0])
        return widened

    def _recognize_boxes(
        self,
        image: np.ndarray,
        boxes: list[np.ndarray],
        indices: Sequence[int] | None = None,
    ) -> list[tuple[str, float, bool]]:
        """Read `boxes`, or only those at `indices`; all boxes stay as context, so
        a line read alone comes out as in a full pass."""

        selected: list[tuple[str, float, bool]] = []
        for box in boxes if indices is None else [boxes[index] for index in indices]:
            width, height = _box_dimensions(box)
            vertical = height > width * 1.35
            expanded = _expand_box(
                box, image.shape[1], image.shape[0], self._manga_padding
            )
            expanded = self._reach_dropped_strokes(
                image, expanded, self._free_edges(box, boxes)
            )
            crop = self._crop(image, expanded)
            if crop.size == 0:
                selected.append(("", 0.0, vertical))
                continue
            # MangaOCR reads vertical text as it is: no rotation, no padding.
            crop_height, crop_width = crop.shape[:2]
            aspect = crop_width / crop_height if crop_height else 0.0
            if self._manga_split_aspect > 0 and aspect > self._manga_split_aspect:
                # Squashed into the model's square, a long line is invented, not read.
                pieces = math.ceil(aspect / self._manga_split_aspect)
                bounds = self._split_columns(crop, pieces)
                parts = [
                    self._recognise_crop(crop[:, bounds[index] : bounds[index + 1]])
                    for index in range(len(bounds) - 1)
                ]
                parts = [part for part in parts if part[0]]
                text = "".join(part[0] for part in parts)
                # The weakest piece bounds the whole line's confidence.
                score = min((part[1] for part in parts), default=0.0)
                alternatives = tuple(
                    runner_ups for part in parts for runner_ups in part[2]
                )
            else:
                text, score, alternatives = self._recognise_crop(crop)
            # Not ocr.py's PaddleOCR-specific repairs: they would corrupt MangaOCR's output.
            text = normalize_punctuation_runs(text)
            pending = getattr(self._pending, "alternatives", None)
            if pending is not None and text:
                pending[text] = alternatives
            selected.append((text, score, vertical))
        return selected

    def recognize(self, image: Image.Image) -> tuple[TextRegion, ...]:
        """Recognise as PaddleOcrBackend does, then attach runner-ups matched back
        by line text; a merged line matches none and gets none."""

        self._pending.alternatives = {}
        try:
            regions = super().recognize(image)
            pending = self._pending.alternatives
        finally:
            self._pending.alternatives = None
        return tuple(
            _with_alternatives(region, pending.get(region.text)) for region in regions
        )

    def recognize_progressively(
        self,
        image: Image.Image,
        priority: Callable[[], tuple[float, float] | None] | None = None,
        on_progress: Callable[[tuple[TextRegion, ...]], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
        region: tuple[int, int, int, int] | None = None,
    ) -> tuple[TextRegion, ...] | None:
        """recognize_progressively() with runner-ups attached, as recognize() does."""

        pending: dict = {}

        def attach(regions: tuple[TextRegion, ...]) -> tuple[TextRegion, ...]:
            return tuple(
                _with_alternatives(region, pending.get(region.text)) for region in regions
            )

        def progress(regions: tuple[TextRegion, ...]) -> None:
            if on_progress is not None:
                on_progress(attach(regions))

        self._pending.alternatives = pending
        try:
            regions = super().recognize_progressively(image, priority, progress, cancelled, region)
        finally:
            self._pending.alternatives = None
        return None if regions is None else attach(regions)

    def _recognize_progressively(
        self,
        image: np.ndarray,
        boxes: list[np.ndarray],
        priority: Callable[[], tuple[float, float] | None] | None,
        on_progress: Callable[[tuple[TextRegion, ...]], None] | None,
        cancelled: Callable[[], bool],
        early: Sequence = (),
    ) -> list[tuple[str, float, bool]] | None:
        """Read one line at a time, nearest the pointer first. An `early` reading
        is reused where this page has the same box and free edges."""

        results: list[tuple[str, float, bool] | None] = [None] * len(boxes)
        pending = getattr(self._pending, "alternatives", None)
        dropped, kept = [], []
        for early_box, free, result, alternatives in early:
            match = next(
                (
                    index
                    for index, box in enumerate(boxes)
                    if results[index] is None
                    and np.array_equal(box, early_box)
                    and self._free_edges(box, boxes) == free
                ),
                None,
            )
            if match is None:
                dropped.append((result[0], alternatives))
            else:
                results[match] = result
                kept.append((result[0], alternatives))
        if pending is not None:
            for text, alternatives in dropped:
                if text in pending and pending[text] is alternatives:
                    del pending[text]
            for text, alternatives in kept:
                if text and alternatives is not None:
                    pending.setdefault(text, alternatives)
        remaining = [index for index, result in enumerate(results) if result is None]
        while remaining:
            if cancelled():
                return None
            point = priority() if priority is not None else None
            index = remaining[0] if point is None else min(
                remaining, key=lambda candidate: (_distance_to_box(boxes[candidate], point), candidate)
            )
            remaining.remove(index)
            results[index] = self._recognize_boxes(image, boxes, [index])[0]
            if on_progress is not None and remaining:
                done = [position for position, result in enumerate(results) if result is not None]
                on_progress(
                    self._regions(
                        [boxes[position] for position in done],
                        [results[position] for position in done],
                    )
                )
        return results  # type: ignore[return-value]

    def _read_early(
        self,
        image: np.ndarray,
        boxes: list[np.ndarray],
        indices: list[int],
        priority: Callable[[], tuple[float, float] | None],
        on_progress: Callable[[tuple[TextRegion, ...]], None] | None,
        cancelled: Callable[[], bool],
    ) -> list | None:
        """Read the pointer row's settled lines, nearest first, before the rest is
        detected; stop at the first unsettled nearest line. None if cancelled."""

        pending = getattr(self._pending, "alternatives", None)
        read: list = []
        settled = set(indices)
        remaining = list(range(len(boxes)))
        while settled:
            if cancelled():
                return None
            point = priority()
            if point is None:
                break
            index = min(
                remaining, key=lambda candidate: (_distance_to_box(boxes[candidate], point), candidate)
            )
            if index not in settled:
                break
            remaining.remove(index)
            settled.discard(index)
            box = boxes[index]
            result = self._recognize_boxes(image, boxes, [index])[0]
            alternatives = pending.get(result[0]) if pending is not None else None
            read.append((box, self._free_edges(box, boxes), result, alternatives))
            if on_progress is not None:
                on_progress(self._regions([item[0] for item in read], [item[2] for item in read]))
        return read

    def warm_up(self) -> None:
        super().warm_up()
        blank = Image.new("RGB", (256, 64), "white")
        try:
            self._manga.read(blank)
        finally:
            blank.close()


# How much a step across lines counts against a step along one.
_ACROSS_LINE_WEIGHT = 4.0


def _distance_to_box(box: np.ndarray, point: tuple[float, float]) -> float:
    """How far `point` is from the box, distance across the line weighted, so
    the rest of a split hovered line goes before the line above. 0 inside."""

    corners = np.asarray(box, dtype=np.float32).reshape(-1, 2)
    left, top = corners.min(axis=0)
    right, bottom = corners.max(axis=0)
    x, y = point
    dx = max(float(left) - x, 0.0, x - float(right))
    dy = max(float(top) - y, 0.0, y - float(bottom))
    width, height = _box_dimensions(box)
    if height > width * 1.35:
        return math.hypot(dx * _ACROSS_LINE_WEIGHT, dy)
    return math.hypot(dx, dy * _ACROSS_LINE_WEIGHT)


def _with_alternatives(
    region: TextRegion,
    kanji_alternatives: tuple[tuple[tuple[str, float], ...], ...] | None,
) -> TextRegion:
    """Spread per-kanji runner-ups across the region's characters; untouched if
    the kanji count no longer matches."""

    if not kanji_alternatives or not any(kanji_alternatives):
        return region
    positions = [
        index for index, character in enumerate(region.text) if _is_kanji_character(character)
    ]
    if len(positions) != len(kanji_alternatives):
        return region
    spread: list[tuple[tuple[str, float], ...]] = [()] * len(region.text)
    for position, runner_ups in zip(positions, kanji_alternatives):
        spread[position] = runner_ups
    return replace(region, character_alternatives=tuple(spread))

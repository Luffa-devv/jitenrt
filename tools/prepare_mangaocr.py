#!/usr/bin/env python3
"""Export kha-white/manga-ocr-base to int8 ONNX for a JitenRT build to bundle.
Needs network access and the packages in tools/requirements-mangaocr.txt:

    python3 tools/prepare_mangaocr.py ~/models/manga-ocr-onnx-int8
    JITENRT_MANGAOCR_MODEL=~/models/manga-ocr-onnx-int8 ./buildAppImage.sh
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from jitenrt.mangaocr import (  # noqa: E402
    DECODER_FILE,
    ENCODER_FILE,
    GENERATION_FILE,
    PREPROCESSOR_FILE,
    VOCAB_FILE,
    missing_model_files,
)

REPOSITORY = "kha-white/manga-ocr-base"


def prepare_model(target: Path, repository: str = REPOSITORY, quantize: bool = True, log=print) -> Path:
    try:
        from huggingface_hub import snapshot_download
        from optimum.onnxruntime import ORTModelForVision2Seq
    except Exception as exc:
        raise SystemExit(
            "Preparing the MangaOCR model needs the packages in "
            f"tools/requirements-mangaocr.txt: {exc}"
        ) from exc

    target.mkdir(parents=True, exist_ok=True)
    staging = target.parent / f"{target.name}.export"
    if staging.exists():
        shutil.rmtree(staging)

    log(f"Exporting {repository} to ONNX…")
    # use_cache=False is mandatory: the BERT decoder has no past-key-value
    # support and the default export configuration rejects it.
    model = ORTModelForVision2Seq.from_pretrained(repository, export=True, use_cache=False)
    model.save_pretrained(staging)

    if quantize:
        try:
            from optimum.onnxruntime import ORTQuantizer
            from optimum.onnxruntime.configuration import AutoQuantizationConfig
        except Exception as exc:
            raise SystemExit(f"int8 quantization needs optimum's quantization extras: {exc}") from exc
        log("Quantizing encoder and decoder to int8…")
        configuration = AutoQuantizationConfig.avx2(is_static=False, per_channel=True)
        for name in (ENCODER_FILE, DECODER_FILE):
            ORTQuantizer.from_pretrained(staging, file_name=name).quantize(
                save_dir=staging, quantization_config=configuration
            )
        for produced in staging.glob("*_quantized.onnx"):
            produced.replace(staging / produced.name.replace("_quantized", ""))

    for name in (ENCODER_FILE, DECODER_FILE, GENERATION_FILE):
        shutil.copy(staging / name, target / name)

    log("Staging tokenizer and preprocessor assets…")
    snapshot = Path(snapshot_download(repository))
    for name in (VOCAB_FILE, PREPROCESSOR_FILE):
        shutil.copy(snapshot / name, target / name)

    shutil.rmtree(staging, ignore_errors=True)
    absent = missing_model_files(target)
    if absent:
        raise SystemExit(f"Preparation finished but {', '.join(absent)} is missing from {target}")
    log(f"MangaOCR model ready in {target}")
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("directory", type=Path, help="where to write the prepared model")
    parser.add_argument(
        "--no-quantize",
        action="store_true",
        help="keep the larger fp32 export instead of int8 quantizing it",
    )
    arguments = parser.parse_args()
    prepare_model(arguments.directory.expanduser(), quantize=not arguments.no_quantize)
    return 0


if __name__ == "__main__":
    sys.exit(main())

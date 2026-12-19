#!/bin/bash
#
# Builds build/JitenRT-<version>-x86_64.AppImage with rootless podman.
# JITENRT_MANGAOCR_MODEL: the prepared MangaOCR model; JITENRT_MEIKI_MODELS: the MeikiOCR models.

set -euo pipefail
: "${JITENRT_MANGAOCR_MODEL:?set JITENRT_MANGAOCR_MODEL to a prepared MangaOCR model directory (tools/prepare_mangaocr.py)}"
meiki=()
if [[ -n "${JITENRT_MEIKI_MODELS:-}" ]]; then
  meiki=(-v "$JITENRT_MEIKI_MODELS":/meiki:ro -e JITENRT_MEIKI_MODELS=/meiki)
elif [[ "${JITENRT_ALLOW_NO_MEIKI:-0}" == "1" ]]; then
  meiki=(-e JITENRT_ALLOW_NO_MEIKI=1)
else
  echo "JITENRT_MEIKI_MODELS: set it to the directory holding the two MeikiOCR models, or set JITENRT_ALLOW_NO_MEIKI=1 to build without them" >&2
  exit 1
fi

echo ---------------- Building Image ----------------
podman build --no-cache -t jitenrt-build -f packaging/Containerfile packaging/

echo ---------------- Creating AppImage  ----------------
podman run --rm -it --security-opt label=disable -v "$PWD":/src -v "$JITENRT_MANGAOCR_MODEL":/model:ro -e JITENRT_MANGAOCR_MODEL=/model "${meiki[@]}" -e APPIMAGE_EXTRACT_AND_RUN=1 -w /src jitenrt-build ./packaging/build_appimage.sh


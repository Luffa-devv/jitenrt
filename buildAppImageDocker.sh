#!/bin/bash
#
# buildAppImage.sh with Docker instead of podman; needs access to the Docker daemon.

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
docker build --no-cache -t jitenrt-build -f packaging/Containerfile packaging/

echo ---------------- Creating AppImage  ----------------
docker run --rm -it --security-opt label=disable -v "$PWD":/src -v "$JITENRT_MANGAOCR_MODEL":/model:ro -e JITENRT_MANGAOCR_MODEL=/model "${meiki[@]}" -e APPIMAGE_EXTRACT_AND_RUN=1 -w /src jitenrt-build ./packaging/build_appimage.sh

# Rootful Docker leaves the output owned by root.
for produced in build/JitenRT-*.AppImage; do
  [[ -e "$produced" ]] || continue
  if [[ ! -O "$produced" ]]; then
    echo
    echo "note: $produced is owned by $(stat -c '%U' "$produced"), not you."
    echo "      sudo chown -R $(id -u):$(id -g) build"
  fi
done

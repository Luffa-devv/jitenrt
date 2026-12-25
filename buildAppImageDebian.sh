#!/bin/bash
#
# Builds build/JitenRT-<version>-x86_64.AppImage without a container, on Debian,
# Ubuntu and the distributions based on them.
# JITENRT_MANGAOCR_MODEL: the prepared MangaOCR model; JITENRT_MEIKI_MODELS: the MeikiOCR models.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if ! command -v apt-get >/dev/null || ! command -v dpkg-query >/dev/null; then
  echo "error: this script needs apt and dpkg; buildAppImage.sh builds in a container instead" >&2
  exit 1
fi

# Older releases lack packages the build downloads.
if [[ -x /usr/bin/python3 ]] && ! /usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
  echo "error: this release is too old; the build needs Debian 13, Ubuntu 24.04 or newer," >&2
  echo "       or a distribution based on one. buildAppImage.sh builds in a container instead." >&2
  exit 1
fi

# The same packages as packaging/Containerfile.
PACKAGES=(
  python3 python3-pip file libglib2.0-bin curl ca-certificates python3-cairo
  gsettings-desktop-schemas fontconfig-config tesseract-ocr adwaita-icon-theme
  libgtk-4-1 gstreamer1.0-plugins-base gstreamer1.0-pipewire pipewire-bin
  x11-xserver-utils python3-gi python3-gi-cairo
)

missing=()
for package in "${PACKAGES[@]}"; do
  status="$(dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null || true)"
  [[ "$status" == "installed" ]] || missing+=("$package")
done
if (( ${#missing[@]} )); then
  echo "error: these packages are not installed. Install them with:" >&2
  echo "       sudo apt-get install --no-install-recommends ${missing[*]}" >&2
  exit 1
fi

# Fresh for every build, and on disk: /tmp may be kept in memory.
WORK="$(mktemp -d "${TMPDIR:-/var/tmp}/jitenrt-build.XXXXXX")"
trap 'rm -rf -- "$WORK"' EXIT

# The system interpreter, even inside an activated virtual environment.
TMPDIR="$WORK" PYTHON=/usr/bin/python3 "$ROOT/packaging/build_appimage.sh"

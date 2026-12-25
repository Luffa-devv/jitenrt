#!/usr/bin/env bash
#
# Builds the AppImage from the host it runs on, which becomes its baseline.
# Usually run in packaging/Containerfile's image through ../buildAppImage.sh
# (podman) or ../buildAppImageDocker.sh, or on Debian through
# ../buildAppImageDebian.sh; see docs/internals.md, "Packaging".
# JITENRT_MANGAOCR_MODEL must name a model prepared by tools/prepare_mangaocr.py.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUILD="$ROOT/build"
# Outside synced workspaces, which may mangle the AppDir's relative symlinks.
APPDIR="${JITENRT_APPDIR:-${TMPDIR:-/tmp}/jitenrt-appimage-AppDir}"
APT_STATE="${TMPDIR:-/tmp}/jitenrt-appimage-apt"
APT_LISTS="$APT_STATE/lists"
APT_ARCHIVES="$APT_STATE/archives"
PYTHON="${PYTHON:-python3}"
# Defined early: the unresolved-library check excludes it.
PYTHON_TARGET="$APPDIR/usr/lib/jitenrt/python"
VERSION="$(PYTHONPATH="$ROOT/src" "$PYTHON" -c 'import jitenrt; print(jitenrt.__version__)')"
OUTPUT="$BUILD/JitenRT-${VERSION}-x86_64.AppImage"

# No default: a build must never pick up whatever model a data folder holds.
MANGAOCR_MODEL="${JITENRT_MANGAOCR_MODEL:-}"
MANGAOCR_REQUIRED=(
  encoder_model.onnx decoder_model.onnx vocab.txt
  preprocessor_config.json generation_config.json
)

# Check what is copied late in the build now, before the long package download.
preflight_missing=()
for required in \
  /usr/lib/python3/dist-packages/cairo \
  /usr/share/glib-2.0/schemas \
  /etc/fonts \
  /usr/bin/tesseract; do
  [[ -e "$required" ]] || preflight_missing+=("$required")
done
if (( ${#preflight_missing[@]} )); then
  echo "error: this build host cannot supply files the AppImage bundles:" >&2
  printf '         %s\n' "${preflight_missing[@]}" >&2
  echo "       On Debian or Ubuntu, install:" >&2
  echo "         python3-cairo gsettings-desktop-schemas fontconfig-config tesseract-ocr" >&2
  echo "       packaging/Containerfile carries the full build-host package list." >&2
  exit 1
fi

mangaocr_complete=1
for required in "${MANGAOCR_REQUIRED[@]}"; do
  if [[ -z "$MANGAOCR_MODEL" ]] || [[ ! -f "$MANGAOCR_MODEL/$required" ]]; then
    mangaocr_complete=0
    break
  fi
done
mangaocr_missing() {
  echo "error: no MangaOCR model at '${MANGAOCR_MODEL}'" >&2
  echo "       Set JITENRT_MANGAOCR_MODEL to a prepared model directory" >&2
  echo "       (tools/prepare_mangaocr.py writes one)," >&2
  echo "       or set JITENRT_ALLOW_NO_MANGAOCR=1 to build without it." >&2
  exit 1
}
if [[ "$mangaocr_complete" -eq 0 ]] && [[ "${JITENRT_ALLOW_NO_MANGAOCR:-0}" != "1" ]]; then
  mangaocr_missing
fi

# The MeikiOCR models, the default engine's; JITENRT_ALLOW_NO_MEIKI=1 builds without them.
MEIKI_MODELS="${JITENRT_MEIKI_MODELS:-}"
MEIKI_REQUIRED=(meiki.text.detect.v0.1.960x544.onnx meiki.text.rec.v0.960x32.onnx)
if [[ -z "$MEIKI_MODELS" ]] && [[ "${JITENRT_ALLOW_NO_MEIKI:-0}" != "1" ]]; then
  echo "error: no MeikiOCR models: set JITENRT_MEIKI_MODELS to the directory" >&2
  echo "       holding ${MEIKI_REQUIRED[*]}," >&2
  echo "       or set JITENRT_ALLOW_NO_MEIKI=1 to build without them." >&2
  exit 1
fi
if [[ -n "$MEIKI_MODELS" ]]; then
  for required in "${MEIKI_REQUIRED[@]}"; do
    if [[ ! -f "$MEIKI_MODELS/$required" ]]; then
      echo "error: JITENRT_MEIKI_MODELS='$MEIKI_MODELS' lacks $required" >&2
      exit 1
    fi
  done
fi

# appimagetool refuses an AppDir without the icon the .desktop entry names.
ICON="$ROOT/data/icons/hicolor/scalable/apps/io.github.JitenRT.svg"
if [[ ! -f "$ICON" ]]; then
  echo "error: no application icon at ${ICON#"$ROOT"/}" >&2
  echo "       Add an SVG there; data/io.github.JitenRT.desktop names it." >&2
  exit 1
fi

mkdir -p "$BUILD" "$APT_LISTS/partial" "$APT_ARCHIVES/partial"
APT_OPTIONS=(
  -o APT::Sandbox::User=root
  -o "Dir::State::lists=$APT_LISTS"
  -o "Dir::State::status=/var/lib/dpkg/status"
  -o "Dir::Cache::archives=$APT_ARCHIVES"
  -o APT::Get::List-Cleanup=0
  -o APT::Install-Recommends=false
  -o APT::Install-Suggests=false
)

if [[ ! -f "$APT_LISTS/lock" ]] || [[ -z "$(find "$APT_LISTS" -maxdepth 1 -type f -name '*Packages*' -print -quit)" ]]; then
  apt-get "${APT_OPTIONS[@]}" update
fi

# "a|b": the first name the build distribution provides, for renamed packages.
PACKAGES=(
  python3-gi python3-cairo python3-gi-cairo libgirepository-1.0-1
  libgtk-4-1 libgtk-4-common gir1.2-gtk-4.0
  gir1.2-freedesktop gir1.2-gdkpixbuf-2.0 gir1.2-girepository-2.0
  gir1.2-glib-2.0 gir1.2-graphene-1.0 gir1.2-harfbuzz-0.0 gir1.2-pango-1.0
  libgraphene-1.0-0 libharfbuzz-gobject0
  libcairo-script-interpreter2 libdw1t64 liblzo2-2
  gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0
  libgstreamer1.0-0 libgstreamer-plugins-base1.0-0
  gstreamer1.0-pipewire gstreamer1.0-plugins-base
  liborc-0.4-0t64 libcdparanoia0 libvisual-0.4-0
  "libwebrtc-audio-processing1|libwebrtc-audio-processing-1-3"
  libpipewire-0.3-0t64 libpipewire-0.3-modules libspa-0.2-modules pipewire-bin
  x11-xserver-utils
  tesseract-ocr-jpn tesseract-ocr-jpn-vert
  fonts-noto-cjk
)

pushd "$APT_ARCHIVES" >/dev/null
for entry in "${PACKAGES[@]}"; do
  IFS='|' read -r -a alternatives <<< "$entry"
  found=0
  for candidate in "${alternatives[@]}"; do
    for archive in ./*.deb; do
      if [[ -f "$archive" ]] && [[ "$(dpkg-deb --field "$archive" Package 2>/dev/null)" == "$candidate" ]]; then
        found=1
        break 2
      fi
    done
  done
  if [[ "$found" -eq 1 ]]; then
    continue
  fi
  for candidate in "${alternatives[@]}"; do
    if apt-get "${APT_OPTIONS[@]}" download "$candidate" 2>/dev/null; then
      found=1
      break
    fi
  done
  if [[ "$found" -eq 0 ]]; then
    echo "error: none of these packages are available here: ${alternatives[*]}" >&2
    echo "       Add this distribution's name to the entry in PACKAGES." >&2
    exit 1
  fi
done
popd >/dev/null

rm -rf "$APPDIR"
mkdir -p "$APPDIR"
for archive in "$APT_ARCHIVES"/*.deb; do
  dpkg-deb --extract "$archive" "$APPDIR"
done

# Python and desktop resources are copied from the build host.
mkdir -p \
  "$APPDIR/usr/bin" \
  "$APPDIR/usr/lib" \
  "$APPDIR/usr/lib/python3/dist-packages" \
  "$APPDIR/usr/share/glib-2.0" \
  "$APPDIR/usr/share/icons" \
  "$APPDIR/usr/share/mime" \
  "$APPDIR/etc"
# The same interpreter the pip --target installs below resolve against.
PYTHON_TAG="$("$PYTHON" -c 'import sys; print(f"python3.{sys.version_info.minor}")')"
if [[ ! -x "/usr/bin/$PYTHON_TAG" ]] || [[ ! -d "/usr/lib/$PYTHON_TAG" ]]; then
  echo "error: /usr/bin/$PYTHON_TAG or /usr/lib/$PYTHON_TAG is missing." >&2
  echo "       The AppImage bundles the build host's system interpreter;" >&2
  echo "       a venv or pyenv Python cannot be used here." >&2
  exit 1
fi
cp -a "/usr/bin/$PYTHON_TAG" "$APPDIR/usr/bin/"
ln -sfn "$PYTHON_TAG" "$APPDIR/usr/bin/python3"
cp -a "/usr/lib/$PYTHON_TAG" "$APPDIR/usr/lib/"
cp -a /usr/lib/python3/dist-packages/cairo "$APPDIR/usr/lib/python3/dist-packages/"
cp -a /usr/share/glib-2.0/schemas "$APPDIR/usr/share/glib-2.0/"
cp -a /usr/share/icons/Adwaita "$APPDIR/usr/share/icons/" 2>/dev/null || true
cp -a /usr/share/icons/hicolor "$APPDIR/usr/share/icons/" 2>/dev/null || true
cp -a /usr/share/mime/* "$APPDIR/usr/share/mime/" 2>/dev/null || true
cp -a /etc/fonts "$APPDIR/etc/"
# Links into /usr/share would read the user's own files, which may be too new
# for the bundled fontconfig.
for link in "$APPDIR"/etc/fonts/conf.d/*; do
  target="$(readlink "$link" || true)"
  [[ "$target" == /* ]] || continue
  rm "$link"
  if [[ -f "$APPDIR$target" ]]; then
    cp "$APPDIR$target" "$link"
  elif [[ -f "$target" ]]; then
    cp "$target" "$link"
  fi
done
cp -a /usr/bin/tesseract "$APPDIR/usr/bin/"

# The shared-library closure of every bundled ELF; downloaded packages' copies win.
copy_library_closure() {
  local changed=1
  while [[ "$changed" -eq 1 ]]; do
    changed=0
    while IFS= read -r binary; do
      while IFS= read -r library; do
        case "$(basename "$library")" in
          libc.so.*|libm.so.*|libpthread.so.*|libdl.so.*|librt.so.*|ld-linux-x86-64.so.*) continue ;;
        esac
        local destination="$APPDIR/usr/lib/x86_64-linux-gnu/$(basename "$library")"
        if [[ ! -e "$destination" ]]; then
          mkdir -p "$(dirname "$destination")"
          cp -aL "$library" "$destination"
          changed=1
        fi
      done < <(
        LD_LIBRARY_PATH="$APPDIR/usr/lib/x86_64-linux-gnu:$APPDIR/lib/x86_64-linux-gnu" \
          ldd "$binary" 2>/dev/null | awk '/=> \// {print $3} /^\// {print $1}'
      )
    done < <(find "$APPDIR/usr/bin" "$APPDIR/usr/lib" -type f -print0 | xargs -0 file 2>/dev/null | awk -F: '/ELF/ {print $1}')
  done
}
copy_library_closure

# Anything ldd can't resolve here would fall back to the user's own at runtime.
# The pip tree is skipped: wheels reach their vendored .libs through RUNPATH.
# ldd fails on a static object, which must not end the build.
unresolved_libraries() {
  while IFS= read -r binary; do
    LD_LIBRARY_PATH="$APPDIR/usr/lib/x86_64-linux-gnu:$APPDIR/lib/x86_64-linux-gnu" \
      ldd "$binary" 2>/dev/null | awk '/=> not found/ {print $1}' || true
  done < <(
    find "$APPDIR/usr/bin" "$APPDIR/usr/lib" -type f \
      -not -path "$PYTHON_TARGET/*" -print0 |
      xargs -0 file 2>/dev/null | awk -F: '/ELF/ {print $1}'
  ) | sort -u
}

missing_libraries="$(unresolved_libraries)"
if [[ -n "$missing_libraries" ]]; then
  echo "error: the build host cannot supply these bundled libraries:" >&2
  printf '         %s\n' $missing_libraries >&2
  echo "       They would resolve against the user's own system at runtime and" >&2
  echo "       crash GTK on a symbol mismatch. Install the packages providing" >&2
  echo "       them; packaging/Containerfile carries the set this build needs." >&2
  exit 1
fi

# Use the user's own glibc, which must be at least as new as the build host's.
rm -f \
  "$APPDIR"/lib/x86_64-linux-gnu/libc.so.* \
  "$APPDIR"/lib/x86_64-linux-gnu/libm.so.* \
  "$APPDIR"/lib/x86_64-linux-gnu/libpthread.so.* \
  "$APPDIR"/lib/x86_64-linux-gnu/libdl.so.* \
  "$APPDIR"/lib/x86_64-linux-gnu/librt.so.* \
  "$APPDIR"/lib64/ld-linux-x86-64.so.* \
  "$APPDIR"/usr/lib/x86_64-linux-gnu/libc.so.* \
  "$APPDIR"/usr/lib/x86_64-linux-gnu/libm.so.* \
  "$APPDIR"/usr/lib/x86_64-linux-gnu/libpthread.so.* \
  "$APPDIR"/usr/lib/x86_64-linux-gnu/libdl.so.* \
  "$APPDIR"/usr/lib/x86_64-linux-gnu/librt.so.* || true

mkdir -p "$PYTHON_TARGET" "$APPDIR/usr/share/jitenrt"
"$PYTHON" -m pip install \
  --disable-pip-version-check \
  --no-cache-dir \
  --no-compile \
  --target "$PYTHON_TARGET" \
  -r "$ROOT/packaging/requirements-appimage.txt"
"$PYTHON" -m pip install \
  --disable-pip-version-check \
  --no-cache-dir \
  --no-compile \
  --no-deps \
  --target "$PYTHON_TARGET" \
  pponnxcr==2.1
"$PYTHON" -m pip install \
  --disable-pip-version-check \
  --no-cache-dir \
  --no-compile \
  --no-deps \
  --target "$PYTHON_TARGET" \
  "$ROOT"

cp "$ROOT/data/style.css" "$APPDIR/usr/share/jitenrt/style.css"

# The AppImage can't prepare a MangaOCR model, so it must carry one.
MANGAOCR_TARGET="$APPDIR/usr/share/jitenrt/models/manga-ocr-onnx-int8"
if [[ "$mangaocr_complete" -eq 1 ]]; then
  mkdir -p "$MANGAOCR_TARGET"
  for required in "${MANGAOCR_REQUIRED[@]}"; do
    cp -a "$MANGAOCR_MODEL/$required" "$MANGAOCR_TARGET/"
  done
  echo "Bundled the MangaOCR model from $MANGAOCR_MODEL"
elif [[ "${JITENRT_ALLOW_NO_MANGAOCR:-0}" == "1" ]]; then
  echo "warning: no MangaOCR model at '$MANGAOCR_MODEL'; this build will only use PaddleOCR" >&2
else
  mangaocr_missing
fi
if [[ -n "$MEIKI_MODELS" ]]; then
  mkdir -p "$APPDIR/usr/share/jitenrt/models/meiki"
  for required in "${MEIKI_REQUIRED[@]}"; do
    cp -a "$MEIKI_MODELS/$required" "$APPDIR/usr/share/jitenrt/models/meiki/"
  done
  echo "Bundled the MeikiOCR models from $MEIKI_MODELS"
else
  echo "warning: built without MeikiOCR (JITENRT_ALLOW_NO_MEIKI=1); 'ocr-backend meiki' will fall back to the default" >&2
fi
# appimagetool's required .desktop entry and icon; nothing is installed into the desktop.
cp "$ROOT/packaging/AppRun" "$APPDIR/AppRun"
cp "$ROOT/data/io.github.JitenRT.desktop" "$APPDIR/"
cp "$ICON" "$APPDIR/io.github.JitenRT.svg"
ln -sfn io.github.JitenRT.svg "$APPDIR/.DirIcon"
chmod +x "$APPDIR/AppRun" "$APPDIR/usr/bin/python3" "$APPDIR/usr/bin/python3."* 2>/dev/null || true

if command -v glib-compile-schemas >/dev/null && [[ -d "$APPDIR/usr/share/glib-2.0/schemas" ]]; then
  glib-compile-schemas "$APPDIR/usr/share/glib-2.0/schemas"
fi

rm -rf \
  "$APPDIR/usr/share/doc" \
  "$APPDIR/usr/share/man" \
  "$APPDIR/usr/share/info" \
  "$APPDIR/usr/share/lintian" \
  "$APPDIR/usr/share/locale" \
  "$APPDIR/usr/lib/$PYTHON_TAG/test" \
  "$APPDIR/usr/lib/$PYTHON_TAG"/config-* \
  "$PYTHON_TARGET"/pip* \
  "$PYTHON_TARGET"/setuptools* \
  "$PYTHON_TARGET"/wheel* || true
find "$APPDIR" -type d -name __pycache__ -prune -exec rm -rf {} +

# After the pruning above removed usr/share/doc. AGPL-3.0 s4 and GPL-3.0 s4/s6
# require the licence texts to travel with the object code.
LICENSE_TARGET="$APPDIR/usr/share/doc/jitenrt"
mkdir -p "$LICENSE_TARGET"
cp "$ROOT/LICENSE" "$LICENSE_TARGET/LICENSE"
cp "$ROOT/THIRD-PARTY-NOTICES.md" "$LICENSE_TARGET/"
cp "$ROOT/licenses/GPL-3.0.txt" "$LICENSE_TARGET/"
cp "$ROOT/licenses/LGPL-3.0.txt" "$LICENSE_TARGET/"
cp "$ROOT/src/jitenrt/transforms/NOTICE" "$LICENSE_TARGET/NOTICE.yomitan"
for required in LICENSE THIRD-PARTY-NOTICES.md GPL-3.0.txt LGPL-3.0.txt NOTICE.yomitan; do
  if [[ ! -s "$LICENSE_TARGET/$required" ]]; then
    echo "error: $required did not reach the AppDir; refusing to convey without it" >&2
    exit 1
  fi
done

TOOLS="$BUILD/tools"
APPIMAGETOOL="$TOOLS/appimagetool-x86_64.AppImage"
mkdir -p "$TOOLS"
if [[ ! -s "$APPIMAGETOOL" ]]; then
  curl -fL --retry 3 \
    https://github.com/AppImage/AppImageKit/releases/download/continuous/appimagetool-x86_64.AppImage \
    -o "$APPIMAGETOOL"
  chmod +x "$APPIMAGETOOL"
fi

rm -f "$OUTPUT"
ARCH=x86_64 APPIMAGE_EXTRACT_AND_RUN=1 "$APPIMAGETOOL" "$APPDIR" "$OUTPUT"
chmod +x "$OUTPUT"

echo "$OUTPUT"

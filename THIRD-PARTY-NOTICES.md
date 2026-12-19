# Third-party notices

JitenRT is licensed under AGPL-3.0-or-later; see `LICENSE`. This file records
the third-party works it incorporates or redistributes, and where their licence
texts live.

## Incorporated into the source tree

### Yomitan — Japanese inflection rules

- Files: `src/jitenrt/transforms/japanese.py`,
  `tests/data/yomitan_japanese_transforms.json`
- Upstream: <https://github.com/yomidevs/yomitan>
  (`ext/js/language/ja/japanese-transforms.js` and
  `test/language/japanese-transforms.test.js`)
- Copyright: (C) 2023-2026 Yomitan Authors; (C) 2020-2022 Yomichan Authors
- Licence: **GPL-3.0-or-later** — full text in `licenses/GPL-3.0.txt`
- Modification: mechanically translated from JavaScript to Python data by
  `tools/port_yomitan_transforms.py`. No rule was added, removed, or reordered.
  See `src/jitenrt/transforms/NOTICE` for the regeneration procedure.

GPL-3.0 section 13 permits combining a GPL-3.0 work with an AGPL-3.0 work. The
combination is conveyed under AGPL-3.0-or-later; the files above retain their
own GPL-3.0-or-later grant.

### GNOME icon theme — application icon

- File: `data/icons/hicolor/scalable/apps/io.github.JitenRT.svg`, also shipped
  in the AppImage
- Upstream: the "accessories-dictionary" icon of the GNOME icon theme
  (adwaita-icon-theme, `src/fullcolor`), as published at
  <https://commons.wikimedia.org/wiki/File:Accessories-dictionary.svg>
- Copyright: the GNOME Project
- Licence: **LGPL-3.0-or-later** — full text in `licenses/LGPL-3.0.txt`
  (also offered under CC BY-SA 3.0 US)
- Modification: none; the file is renamed only. The SVG is its own source.

## Redistributed in the AppImage

The AppImage is a combined work conveying object code, so these travel with it:

| Component | Licence |
| --- | --- |
| `pponnxcr` (PaddleOCR ONNX runtime) | AGPL-3.0 |
| PaddleOCR detection and recognition models | Apache-2.0 |
| MangaOCR model (`kha-white/manga-ocr-base`) | Apache-2.0 |
| MeikiOCR models (`rtr46/meiki.text.detect.v0`, `rtr46/meiki.txt.recognition.v0`) | LGPL-3.0 — `licenses/LGPL-3.0.txt` |
| ONNX Runtime, NumPy, Pillow, OpenCV, shapely, pyclipper | Apache-2.0 / BSD / MIT / HPND |
| fugashi, with MeCab (furigana for Anki cards) | MIT; MeCab BSD-3-Clause — texts in its `licenses` folder |
| `unidic-lite` (UniDic 2.1.2 dictionary) | MIT; UniDic BSD-3-Clause — texts in its `licenses` folder |
| GTK 4, GLib, Pango, Cairo, GdkPixbuf, graphene | LGPL-2.1-or-later |
| GStreamer and base plugins | LGPL-2.1-or-later |
| PipeWire, SPA plugins | MIT |
| Tesseract OCR and Japanese language data | Apache-2.0 |
| Noto Sans CJK fonts | SIL Open Font License 1.1 |
| CPython | Python Software Foundation License 2.0 |

The MeikiOCR models are shipped unmodified, and JitenRT loads them as data:
complete copies placed in `~/.local/share/jitenrt/models/meiki` replace the
bundled ones, which is how a user exercises the right LGPL-3.0 section 4
gives them to use a modified version.

Imported Yomitan dictionaries are user-supplied and retain their own licences;
they are never redistributed with JitenRT.

## Corresponding source

`packaging/build_source_archive.sh` produces the Corresponding Source for
JitenRT itself, including the ported Yomitan rules.

The LGPL and GPL components above are unmodified Debian binary packages. Their
Corresponding Source is available from the Debian archive at the exact versions
recorded in `packaging/build_appimage.sh`; anyone conveying this AppImage
further is responsible for satisfying LGPL-2.1 section 6 and GPL-3.0 section 6
for those components, most simply by also conveying the matching Debian source
packages.

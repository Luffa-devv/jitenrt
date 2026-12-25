# JitenRT internals

Design notes for people working on JitenRT: what the settings do, and why
the code makes the choices it does. The README covers using it.

## Configuration

The configuration lives in `~/.config/jitenrt/config.json`. Saving any setting
writes every key, so a file also records the defaults of the version that
wrote it. `config_version` tells those apart from real choices: when a default
changes, an older file's copy of the old default is replaced on load, while a
value saved after upgrading is kept.

| Version | Migration |
| --- | --- |
| 1 | `ocr.backend` `"paddle"`, the default before MangaOCR, becomes `"auto"`. |
| 2 | `ocr.manga_split_aspect` `12`, which left long lines too squashed to read, becomes `8`. |
| 3 | `ocr.backend` `"auto"`, the default before MeikiOCR, becomes `"meiki"`. |

- `language`: `"ja"` or `"zh"` (simplified Chinese). Set with `jitenrt
  language`; see "Languages".

### `capture`

- `cursor`: `"hidden"` keeps the pointer out of captured frames, so it is
  never painted over a glyph; `"embedded"` draws it in.
- `restore_token`: the portal's token for the monitor picked in the desktop's
  dialog; empty asks again. `change-monitor` empties it, stopping a running
  service first: the service holds its settings in memory and would save the
  old token again.

### `ocr`

- `backend`: the engine for Japanese. `"meiki"`, the default, uses the
  MeikiOCR game-text models, falling back to `"auto"` without them; `"auto"`
  reads with MangaOCR and falls back to PaddleOCR when its model is missing;
  `"paddle"` and `"manga"` pin one. Set with `jitenrt ocr-backend`. Chinese
  ignores it.
- `meiki_detect_threshold` (0.3): the detection score a MeikiOCR line box
  needs. Stylised name plates score around 0.3, below MeikiOCR's reference
  0.4; going lower brings in more noise than text.
- `meiki_confidence` (0.4): the mean character score a MeikiOCR line needs.
  Real Japanese lines score 0.6–0.95, screen furniture mostly under 0.4.
- `manga_max_characters` (96): caps greedy decoding per line. The decoder has
  no key/value cache, so its cost grows with the square of the output length.
- `manga_max_aspect` (4.0): MangaOCR resizes every crop to a square, so a long
  line loses the detail that separates similar kanji. Crops wider than this
  ratio are first padded with their own border colour. 0 disables it.
- `manga_split_aspect` (8.0): lines wider than this ratio are read in pieces,
  cut at gaps between glyphs. Past it each character keeps too few pixels and
  the model invents fluent text instead of misreading. 12 left very long
  dialogue lines with about 12 px glyphs; 6 adds kanji misreads. 0 disables it.
- The rest tune PaddleOCR detection and the filters that drop low-confidence
  lines and lines not in the selected language. The `japanese_*` filter
  settings apply to Chinese too, counting hanzi instead of kana and kanji.

### `debug`

- `level`: 0 is off. Higher levels record more; recognition and the overlay
  behave the same at every level. At 0, Fontconfig's warnings are hidden (see
  [Fontconfig warnings](#fontconfig-warnings)).
- `log_path`: empty means a file under the cache directory.

### `overlay`

- `popup_hide_delay_ms` (220): how long the popup stays after the pointer
  leaves the text, giving time to move onto it.
- `alternative_readings` (5): the most alternative readings the popup offers
  under a lookup. They come from the recogniser's runner-up kanji, kept only
  where the swap spells a dictionary word. 0 turns them off. Read per scan.

### `live`

Read each time live mode starts.

- `trigger_key`: an X keysym name. It is heard without a grab, so the game
  still receives it.
- `watch_gamescope`: also watch the private X servers gamescope starts.
- `solo_window_ms` (150): the key only counts when pressed alone; another key
  or mouse button held, or pressed within this window, cancels the peek
  (Shift+W to sprint). 0 opens on the press.
- `release_grace_ms` (120): how long a release reported by the game's X server
  waits for the overlay to take focus before it is believed (gamescope fakes
  one when focus moves).
- `region`: set by `live-region`, as `{"box": [left, top, right, bottom],
  "frame": [width, height]}` in captured-frame pixels. Peeks then read only
  lines centred in it; it is ignored on a frame of another size.

### `anki`

Set by `anki-setup` and `anki-change-deck`; read at every peek.

- `source`: set by `anki-source`, a name for the Source field instead of the
  game's own. Empty reads the game's.
- `url`: AnkiConnect's address. Anything not on this machine is refused.

## Live mode

### Hearing the trigger key

GNOME on Wayland cannot bind a bare modifier: custom keybindings and the
GlobalShortcuts portal both take a modifier+key accelerator and grab it, so a
bound Shift would be taken from the game and from typing. XWayland, however,
delivers XInput2 raw key events to any client that selects them on the root
window, without consuming them. Proton games are X11 clients, so one watcher
per X display hears the key while the game has focus. Native Wayland windows
are invisible to it.

`displays.py` finds the displays to watch: the desktop's Xwayland, and every
other Xwayland of this user, such as the private one gamescope starts for its
game. They are found from `/proc/<pid>/cmdline`, which anyone may read. Two
other routes don't work:

- `/proc/<pid>/environ` is refused across namespaces, so it fails from a
  rootless container such as a distrobox.
- Probing each `/tmp/.X11-unix` socket hangs: GNOME reserves `:1` at login and
  nothing answers it.

Gamescope's Xwayland is reparented to systemd, so it can't be recognised by
its parent; whether a gamescope process runs only decides the label.

### The key watcher

`keywatch.py` runs as its own process per display, because Xlib ends the
whole process when its server goes away, which gamescope's does whenever the
game quits. It has to see every keycode to tell Shift from W, but passes on
the least the service needs:

| Line | Meaning |
| --- | --- |
| `ready` | started |
| `press others=<0\|1>` | trigger down; `others=1` if another key or tracked button was already held |
| `release` | trigger up |
| `other` | another key or tracked button went down while the trigger was held |
| `gone` | the X server closed the connection |
| `error <message>` | could not start |

Which other key was pressed is never reported, other input only while the
trigger is held, and no line carries a timestamp, so typing without the
trigger produces no output at all. If the trigger is released while a Wayland
window has focus, the display never sees it; the watcher checks the keymap
before reporting other input, so keystrokes aren't reported afterwards.

Scroll wheel buttons (4–7) never count as a combination. Side buttons 8 and 9
have no core mask bit, so one held before the trigger goes unnoticed.

### Opening and closing a peek

`trigger.py` is pure logic fed by the watchers and the overlay:

- The key alone is a trigger; part of a combination is not. Games bind
  Shift+W to sprint, so a press with another key or button already held is
  ignored, and another key or button within `solo_window_ms` cancels it. The
  frame is captured at the press, so the peek shows that moment, but nothing
  opens until the window passes.
- A release before the window ends was a tap or a combination.
- Once the overlay has keyboard focus, only GTK's release counts. Gamescope's
  nested Xwayland releases every held key when it loses focus, so opening the
  overlay produces a release the user never made; trusting it made the overlay
  flicker open and shut while the key was held.
- A watcher's release is believed only if the overlay still has no focus
  `release_grace_ms` later, because the synthetic release can arrive before
  GTK reports the overlay active.

### Screen capture

On Wayland the portal hands over a PipeWire stream, read by GStreamer's
`pipewiresrc`. Both sides must agree on a number of frame buffers. KWin offers
2 to 4, while the bundled `pipewiresrc` (1.4) asks for at least 8. PipeWire
1.4 servers let that pass, but 1.6 refuses it: `error alloc buffers: Invalid
argument`, and the stream never starts.

Lowering the minimum is not enough. With KWin's default of 3 buffers, those the
pipeline still holds leave few free, and KWin skips an update, without
repeating it, when none is. On a screen that then stays still, a peek would
read the picture before the last change. So `pipewire_buffer_options` also sets
`always-copy`, which returns each buffer at once. The copy costs about 10% of
one CPU core while a 1440p screen changes at 60 fps, so GNOME, which offers
enough buffers, keeps the plugin's own settings.

## OCR

Three backends read the screen; `ocr.backend` chooses one.

### PaddleOCR detection and tiles (`ocr.py`)

Detection runs PaddleOCR's DBNet at native resolution over overlapping tiles
(`tile_size` 960, `tile_overlap` 96), never over a resized frame.

- **Tile seams.** A line crossing a seam is detected in two pieces, which are
  joined when they touch the seam. A piece may stop short of the seam where
  the tile edge cut a glyph, so pieces already overlapping in the shared strip
  need only one edge touch. DBNet's score for a line also depends on where the
  tile frames it: a line can survive in one tile and fall under `box_threshold`
  in the next. A line ending within a line height of an inner tile edge that
  no other tile continues is re-detected in a tile-wide band across the seam,
  one line height above and below and starting at most a quarter tile before
  it. The band's boxes are used only if they carry the line past the seam;
  otherwise the line really ended there.
- **Live region.** With `live.region` set, only the full frame's tiles that the
  region reaches beyond their neighbours' overlap are run, and only boxes
  centred in it are kept. Cropping the frame, or starting tiles at the region's
  edge, would move where tiles cut lines, which changes readings; skipping
  tiles leaves every tile that runs exactly as in a full pass.
- **Overlapping boxes.** Boxes that overlap both read the shared strip.
  Merging drops leading characters of the second only within the pixel
  overlap, counting small kana and punctuation as half a cell, so repetition
  inside one box (やめてやめて) is kept.
- **Punctuation.** Recognisers spell a `…` out as dots, which inflates the
  character count against the glyphs on the line; runs of dots are collapsed
  back to `…`. `・` is punctuation inside the Katakana block and doesn't count
  as Japanese text.
- PaddleOCR reads a page as one padded batch whose make-up can change a line's
  result, so it is never read line by line.

### MangaOCR recognition (`mangaocr.py`)

MangaOCR reads manga and visual-novel typography far better than PaddleOCR's
recogniser, but only recognises lines; detection stays PaddleOCR's. The model
runs through ONNX Runtime alone; `tools/prepare_mangaocr.py` prepares it once
on the build machine with torch and transformers, and the AppImage bundles
the result. A complete model in `~/.local/share/jitenrt/models/` takes
precedence over the bundled one.

- **Squashed lines.** Every crop is resized to a square, so a long line loses
  the detail that separates similar kanji. Crops wider than `manga_max_aspect`
  are padded with their own border colour first; past `manga_split_aspect`
  the model invents fluent text rather than misreading, so the line is read in
  pieces and concatenated. The weakest piece's score is the line's.
- **Cutting long lines.** Cuts go into the emptiest column near each nominal
  boundary, choosing the first of tied columns: cutting slightly early reads
  better than cutting nearest the boundary. Ink is thresholded against the
  crop's own contrast, as a fixed grey drops thin strokes and splits a glyph
  like 日 in two. Two kinds of gap are skipped: gaps between dots, since six
  dots don't show where one `…` ends; and gaps inside a glyph, where a narrow
  stroke (the left stroke of は, the dot of か) sits closer across the gap
  than across its other side.
- **Free edges.** A box is widened only on a side no other box on its row
  reaches into; widening into a neighbour clips its first glyph, which reads
  as a phantom character.
- **Dropped strokes.** A one-stroke character such as a leading 一 barely
  shows in a text heat map and falls outside the box. The box is widened over
  free-standing stroke-like ink, unless that ink is a drawn rule (see
  "Hover geometry").
- **Decoding** is greedy with no key/value cache, so cost grows with the
  square of the output length; it stops at `manga_max_characters`, or when one
  token repeats 8 times.
- **Runner-ups.** Greedy decoding scores every token at every step, so the
  kanji ranked behind each emitted kanji are kept (probability ≥ 1%, up to 20)
  at no extra cost. They are aligned by kanji order, since post-processing
  moves other characters but never a kanji, and matched back to regions by
  line text; a merged line matches none and gets none.
- PaddleOCR's contextual repairs for its own misreads are not applied to
  MangaOCR's output.

### MeikiOCR (`meiki.py`)

Two ONNX models by rtr46 (LGPL-3.0) trained on game text:

- the detector stretches the whole frame to 960×544 and returns up to 64 line
  boxes, one pass instead of tiles;
- the recogniser is itself a detector of characters: a line scaled to 32 px
  high and padded to 960 px wide returns up to 48 (code point, box, score)
  triples, so glyphs keep full height instead of being squashed.

The recogniser keeps only 48 characters and its input is 30:1, so a longer
line is shrunk below 32 px and loses characters outright, which also shifts
every later hover. Lines wider than 24:1 are read in pieces cut at glyph
gaps, as for MangaOCR. Reading cut pieces, the recogniser adds faint marks
past a piece's end (around 0.14), so punctuation and symbols need a score of
0.2 rather than the reference 0.1; at 0.3 real dashes start to go.

At the detection score that finds stylised name plates, the detector also
returns pieces of a line beside the line itself, so a box lying 70% or more
inside a larger one is dropped. MeikiOCR is fast enough to read the whole page
in one pass. It reads horizontal text only; it is weakest on stylised name
plates and some punctuation (『』 as 「」).

### Progressive recognition

A peek is held open by a key, so the line under the pointer matters more than
the page. A backend that reads lines alone (MangaOCR) reads the line nearest
the pointer first, asking for the pointer again before each line, and reports
partial pages as lines finish. Distance across lines counts four times
distance along one, because detection splits a line at tile overlaps and the
rest of the hovered line must go before the line above.

Over the full frame, the tile row under the pointer is detected first. The
pointer is unknown until the overlay opens, so the bottom row goes first as a
guess (it usually holds the dialogue). That row's lines a full line height
clear of the neighbouring rows can't be changed by them, so they are read
before the rest of the frame is detected; reading stops at the first
nearest-line that isn't settled. Early readings are reused only where the full
page gives the same box and free edges, and the final page always comes from
the same detection and region pipeline as a plain `recognize()`.

## Hover geometry

`ink.py` measures where the glyphs in a box actually are. It feeds the
highlight and hit test only, never recognition.

- **Ink bounds.** A detection box isn't tight: its height ranges from about
  0.9× to 1.4× the glyph pitch, so a highlight drawn from it can sit well above
  the text. The ink rows are measured, with polarity read from the border.
  The measurement is trusted when the ink height is 0.4–3× the line's glyph
  pitch, since Japanese glyphs are square; judging it against the box instead
  would reject exactly the badly padded boxes this fixes.
- **Character edges.** Japanese is nearly monospaced, but closing punctuation
  is narrower than an em and ellipsis dots wider, so even division drifts
  along a line until the hover reports the previous character. Boundaries are
  found by dynamic programming over the whole line, scoring both the ink under
  each cut and each cell's distance from the nominal width; ink alone would
  cut い through its interior gap. Cuts stay within three characters of even
  spacing.
- **Dot runs.** The boundary between the two characters of `……` is invisible
  in the ink: the gap between them equals the gaps between dots. A run of
  three or more dot-sized marks is pinned instead, its characters sharing the
  run evenly, extended half a dot spacing past its outer dots. The marks must
  match the dot characters in the text exactly, so a `。` beside an ellipsis
  can't be absorbed into it.
- **Rules versus 一.** Widening a box over a dropped 一 could also take in a
  panel border or a cable in the scenery. A written 一 ends in a terminal
  several times its shaft's thickness; a drawn rule is uniform. Only ink at
  least 8× longer than thick is judged.
- **Redundant pieces.** A short region lying on a longer one that already
  contains all its text is dropped, so the highlight doesn't jump between
  them. Pieces with text of their own are kept.
- **Clipped lines.** A region touching the capture's edge and markedly
  shorter than the median line is a half-captured line, which recognises as
  confident nonsense; it is dropped.

## Anki cards

`anki.py` talks to the AnkiConnect add-on (2055492159), which answers JSON on
`127.0.0.1:8765` while Anki is open. JitenRT contacts it only when a popup's +
is clicked or an `anki-*` command or `doctor` asks, and an address that isn't
loopback is refused before any connection is made.

### The note type

Cards use JitenRT's own note type, so no field mapping is needed:

| Field | Contents |
| --- | --- |
| Word, Reading | the dictionary headword and its reading |
| Meaning | the entry's English glosses, one line per sense, numbered when there are several - no part of speech or dictionary name |
| Different From | the user's own note of look-alike words (誓う on 暫く's card); JitenRT leaves it empty, and the back shows it only once filled |
| Sentence | the sentence, the word in `<b>`, furigana over the rest |
| Source | the game and the date |

Duplicates are refused by Word and Reading together, so 生物 read せいぶつ and
なまもの both fit; Anki's own duplicate check only looks at the first field.

`ensure_note_type` keeps an older note type current. AnkiConnect silently
drops fields the note type lacks, so missing fields are added in place before
any card. Template and styling are replaced when fields had to be added, or
when the styling is exactly one an earlier version installed (`OLDER_CARD_CSS`);
anything else is the user's and is kept. A front that is exactly an earlier
one (`OLDER_FRONTS`) is replaced even under the user's styling, or the readings
would show as bracketed text.

Retired fields (Glossary, Picture) are removed only by `anki-update-cards`,
since removing a field deletes its contents from every card.

The word is marked with `<b>`, so it can be found and restyled, but shown in
colour only: bold glyphs at card size were hard to read.

### Furigana

`furigana.py` reads the sentence with MeCab (through fugashi) and the UniDic
dictionary, which reads each word as it is used: 今日 in 今日は is きょう. A
word-by-word dictionary lookup can't tell that, and wrong furigana teaches the
wrong word. Words UniDic doesn't know, usually names, get no reading.

A reading belongs to a whole word (受け取っ is うけとっ), but is set over each
run of kanji alone (受[う]け 取[と]っ), so kana between them isn't written twice.
When the word's kana don't line up with its reading, the whole reading goes
over the whole word.

The field stores Anki's furigana form, `その 報酬[ほうしゅう]を`, shown by the
template's built-in `{{furigana:Sentence}}` filter; no add-on is needed. The
space only marks where the kanji begin. Square brackets in the text itself
are written as `&#91;`/`&#93;`, so the filter never mistakes them for a
reading. The studied word never gets a reading.

### The Source field

GNOME on Wayland tells no application which window is focused, and the
capture is of the whole monitor. The X server the trigger was heard on does
know: X11 lets any client read the active window. `gamename.py` reads its
`_NET_WM_NAME`, `WM_CLASS` and `STEAM_GAME`; a Steam game (`STEAM_GAME`, or a
`steam_app_<id>` class) is named from Steam's `appmanifest_<id>.acf`, anything
else by its title. Under gamescope, the root window's `GAMESCOPE_FOCUSED_APP`
gives the app id.

Only one window is read, only when a card is made, and nothing is logged. The
read runs in a child process with a 2 s timeout: Xlib ends the process whose
server goes away, and a server that stops answering would hang the caller.

## Languages

`language.py` holds the setting. Japanese is the default and the original
path; Chinese branches off it at a few points and leaves the Japanese path as
it was:

- **OCR.** `OcrEngine.load` builds `PaddleOcrBackend` with pponnxcr's `zhs`
  models (Chinese detection and the 6,622-character simplified recogniser)
  instead of `ja`. MangaOCR and MeikiOCR are trained on Japanese only. The
  Japanese recogniser knows 4,397 characters and none of the simplified forms
  (们, 这, 说), so it cannot stand in. The Chinese line filter counts hanzi, and
  the Japanese word repairs are skipped.
- **Dictionaries.** Each language has its own database, so a Chinese entry
  can never show for Japanese text, or the reverse. Chinese lookup takes the
  longest dictionary word at the pointer without the Japanese inflection
  rules, matches expressions only (text is never written in pinyin), and shows
  tone numbers as tone marks (`pinyin.py`). Import refuses a ZIP for the other
  language: `sourceLanguage` in its index decides, or else whether at least 80%
  of the first bank's first 400 readings are kana or Latin letters.
- **Anki.** Off for Chinese: the service gives the overlay no Anki settings,
  and `cli.main` refuses the `anki-*` commands.

`cli.ocr_options` lists each language's engines. `ocr.backend` stays the
Japanese choice while Chinese is selected, so switching back restores it.

## Dictionaries

`dictionaries.py` imports Yomitan ZIPs into SQLite under
`~/.local/share/jitenrt/`: `dictionaries.sqlite3` for Japanese and
`dictionaries-zh.sqlite3` for Chinese.

### Import format

`_IMPORT_FORMAT_VERSION` is mixed into each archive's digest, so raising it
makes re-importing an unchanged ZIP rebuild it. `doctor` asks for a re-import
of any dictionary below the current version.

| Version | Added |
| --- | --- |
| 5 | the conjugation class from term-bank index 3 |
| 6 | sense structure, so forms, examples and attribution aren't guessed from flattened text |
| 7 | the example keyword, so the popup can mark the word a sentence illustrates |

Structured content is split by its explicit `data.content` labels, not by the
shape of the text, so a section the popup doesn't know is dropped rather than
mistaken for a definition. Glosses are stored once, in `definitions_json`; the
per-entry structure in `sections_json` only records how many glosses each
sense has, with one-letter keys, since it is stored for every row of a large
dictionary.

Jitendex's forms table has a column per spelling and a row per reading. A
form is annotated (rare, irregular...) only when it is set apart in every
pairing, so a common spelling isn't mislabelled because one reading of it is
rare.

### Lookup

- Text is NFKC-normalised per character, keeping any character whose normal
  form is longer: whole-string NFKC spells `…` as `...`, which shifted every
  position after an ellipsis and made the lookup start on the wrong character.
- Deinflection walks the Yomitan rule table one condition-checked step at a
  time. An entry found through a transformation must declare a class that
  transformation can produce; an entry found for the undeinflected text needs
  none. Checking the undeinflected text too would reject every noun, since
  most entries declare no class; accepting classless entries after a
  transformation would let any inflection land on an unrelated noun.
- A pointer-only entry (沁みつく → 染み付く) takes its target's meaning, or is
  dropped when the target is already shown. One hop only.
- Name dictionaries hold many strings that are ordinary text elsewhere (魚の
  is a place). When the longest match finds only names, the longest shorter
  match with ordinary entries is shown underneath.
- General dictionaries come first; names first only when there is no general
  entry. The user's priority order breaks ties.

### Alternative readings

Recognisers misread one kanji for a similar one. `alternative_readings` swaps
one character within 8 of the hovered one for a runner-up the recogniser
ranked behind it and looks the line up again from the same place. A swap is
kept only if it finds a word of two or more characters that reaches the
swapped character and differs from what was already found: 辻遠, no word,
offers 迂遠. Only kanji carry runner-ups, since a swapped kana nearly always
spells some word. Most probable first, one entry per word.

## Packaging

### Building

`packaging/build_appimage.sh` builds from the host it runs on, copying the
host's Python and libraries, so the host is the AppImage's baseline. It is
normally run inside `packaging/Containerfile`'s image (Python 3.13, GTK 4.18,
glibc 2.41):

```
podman build -t jitenrt-build -f packaging/Containerfile packaging/
podman run --rm -it --security-opt label=disable -v "$PWD":/src \
  -v "$JITENRT_MANGAOCR_MODEL":/model:ro -e JITENRT_MANGAOCR_MODEL=/model \
  -e APPIMAGE_EXTRACT_AND_RUN=1 -w /src jitenrt-build ./packaging/build_appimage.sh
```

`buildAppImage.sh` (podman) and `buildAppImageDocker.sh` wrap both steps. The
Containerfile is plain Dockerfile syntax. Rootful Docker leaves `build/` owned
by root, where rootless podman leaves it owned by you.

`buildAppImageDebian.sh` runs the same build on the host, without a container,
on Debian 13, Ubuntu 24.04 or newer, or a distribution based on them. Older
releases lack some of the packages the build downloads; Python 3.12, which only
the supported ones reach, stands in for that check. The script checks that the
Containerfile's packages are installed, and works in a fresh folder under
`/var/tmp`: `/tmp` may be kept in memory, as Debian 13 does, and package lists
left from an earlier build would name versions the mirrors have dropped. The
host's icon themes, fontconfig and schemas are bundled as they are, so a
container still gives the cleaner AppImage. Python 3.14 has its own pins in the
two requirements files, for packages whose older releases have no wheel for it.

- `JITENRT_MANGAOCR_MODEL` must name a model prepared by
  `tools/prepare_mangaocr.py`; there is no default, so a build never picks up
  whatever a data folder holds. Without it the build stops, since the AppImage
  can't prepare one. `JITENRT_ALLOW_NO_MANGAOCR=1` builds without it.
- `JITENRT_MEIKI_MODELS` names a directory holding both MeikiOCR models, the
  default engine's. Without it the build stops; `JITENRT_ALLOW_NO_MEIKI=1`
  builds without them.
- Files copied off the build host are checked before the long package
  download, so a missing one fails fast.
- The AppDir is staged outside the workspace, because synced workspaces may
  mangle its relative symlinks.
- A package entry `a|b` takes the first name the build distribution provides,
  for packages renamed between releases.

### The library closure

The build copies the shared-library closure of every bundled ELF, resolved
with `ldd` against the build host. That is why the Containerfile *installs*
the GTK, GStreamer and PipeWire runtimes rather than only downloading them:
a library the host lacks resolves to nothing and is silently skipped, and the
AppImage then falls back to the user's own copy at runtime. One build shipped
that way without `libharfbuzz-subset.so.0` and died with `undefined symbol:
hb_free` when GTK loaded. So any library `ldd` reports `not found` stops the
build. The pip tree is exempt: manylinux wheels reach their vendored `.libs`
through `RUNPATH`, which `ldd` here can't see.

The bundled glibc and low-level runtime are removed, so the AppImage uses the
user's own, which must be at least as new as the build host's.

### Licences

The build removes `usr/share/doc` wholesale, then stages the licence texts:
an AppImage conveys object code, so AGPL-3.0 section 4 and GPL-3.0 sections 4
and 6 require them to travel with it. The build refuses to finish without them.

### Starting the service

`start` runs `$APPIMAGE --service` rather than this process's interpreter,
because this process's AppImage mount goes when it exits. The new runtime
must not inherit anything AppRun pointed into that mount: the AppImage runtime
is a FUSE server linked against libz, and with an inherited `LD_LIBRARY_PATH`
it loaded the bundled libz from the old mount. Once that mount was gone, the
first libz page the kernel had evicted could not be read back, and the runtime,
its mount and the service all died of SIGBUS, silently, hours into a session.
`cli._service_environment` drops `APPRUN_VARIABLES` and the mount's entries
from `APPRUN_PATH_LISTS`; `tests/test_packaging.py` checks that every variable
AppRun exports is listed there.

### Wayland compositor check

GTK binds the compositor's `zwp_linux_dmabuf_v1` (version 4+) as soon as it
connects and asks for its default feedback. A compositor with no DRM device
behind it, such as KWin in a virtual machine without GPU acceleration, skips the
`main_device` event but still sends `tranche_done`. GTK's handler then
dereferences the pending formats that only `main_device` creates, and the
process dies of SIGSEGV on its first main-loop iteration. GTK has no setting
that avoids this (`GDK_DISABLE=dmabuf` does not stop the binding), and current
GTK has the same code.

PyGObject initialises GTK when `gi.repository.Gtk` is first imported, so the
connection, and the crash, happen at that import. Importing `Gdk` alone does
not connect. So before anything imports Gtk in a Wayland session,
`display_check.check_display` runs `PROBE` in a child process with
`GDK_BACKEND=wayland`: it imports Gtk, syncs, and drains the main loop. If the
child dies of a signal, this process sets `GDK_BACKEND=x11` and its windows use
XWayland; screen capture still goes through the portal. The child marks itself
non-dumpable first, so its crash leaves no core dump and no crash notice.

`cli.main` runs the check first for the service and for `GTK_COMMANDS`
(`start`, `stop`, `live-region` and `change-monitor` import Gtk through
`application.py`);
`diagnostics` and the dictionary picker also run it before their own imports.
Without `DISPLAY` there is nothing to fall back to: those commands stop with the
reason instead of importing Gtk. A `GDK_BACKEND` set beforehand is respected
and skips the check, except that `JITENRT_GDK_FALLBACK` marks one this check
chose, so the service started by `start` still reports why. A child that hangs
or exits normally keeps Wayland. The result is kept for the process, and
`doctor` reports it as "GTK display". `tests/test_display_check.py` checks the
order: Gtk must first be imported with the fallback already set.

### Fontconfig warnings

The bundled Fontconfig reads the AppImage's own configuration, but also scans
the host's `/usr/share/fontconfig/conf.avail`, a path compiled into it. Files
there written for a newer Fontconfig make it print warnings that change nothing
JitenRT draws, and Fontconfig has no setting to silence them.

All of them are printed while the configuration loads, which happens once per
process. So at debug level 0, `font_warnings.load_fonts_quietly` loads it before
Gtk is imported, with stderr pointed at a temporary file, then passes on every
line except `Fontconfig warning:` ones. Errors still show. Only that call is
covered, rather than filtering stderr for the whole run, so a crash's last
output is never lost. If the fonts change while JitenRT runs, GTK may load the
configuration again and print the warnings then.

## Tests

Every test runs with a fresh, empty config, cache and state folder, so the
user's own settings never change a result. The data folder is left alone, so
models and dictionaries installed there are still found.

Most tests need nothing outside the repository. The ones that read real
screenshots look for them in `$JITENRT_TEST_FRAMES`, or else `tests/frames/`,
which git and the source archive both ignore; a test whose frame is missing
skips. Each frame is a full 2560×1440 capture. The text the tests expect on it
lives beside the frames in `expected.json`, keyed by frame name and then by
what the line is (`"line"`, `"long_line"`, ...), so no game's text is in the
repository; a test whose expected text is missing skips too.

| Frame | Shows |
| --- | --- |
| `game_dialogue.png` | a game's dialogue box with one ~25:1 line |
| `game_page.png` | a game screen with dialogue and a name plate |
| `game_hud.png` | dialogue with a continue arrow and HUD text around it |
| `game_long_line_1.png`, `game_long_line_2.png` | dialogue lines over 60 characters long |
| `vn_strokes_1.png` … `vn_strokes_3.png` | visual-novel text where glyphs like は and か have separate strokes |
| `vn_region.png` | visual-novel dialogue used to compare a live region with the full frame |
| `vn_seam.png` | a dialogue line crossing a detection-tile seam |

## Tools

### `tools/ocr_benchmark.py`

Measures OCR accuracy against a corpus: a directory of images and one truth
file naming each image and its text in reading order.

```
# dialogue001.png
雨の音を聞きながら、
夜道を走って、遠くの海まで行ってしまいたくなる。

# dialogue003.png
-ログ
窓の外では風が鳴り続けている。
```

`#` starts an image and blank lines are ignored. Both sides are
NFKC-normalised and concatenated per image, so a detector that splits or
merges a line isn't punished for geometry it got right. A line starting with
`-` is optional: dropped from the recognised text when present, never counted
as missing. Use it for interface text and furigana, which have no stable place
in reading order and would otherwise cascade into phantom substitutions. Crop
screenshots to the text area first; that is closer to real use than a whole
monitor. Insertions are the number to watch, since an inserted character
shifts every later hover.

### `tools/diagnose_ocr.py`

Tells whether a misread comes from JitenRT's detection and merging or from
PaddleOCR's recognition. Run it once without `--box` to see every detector box
and every recognition view tried for it, then with `--box` set to the failing
box for an independent, detector-free crop.

### `tools/popup_preview.py`

Renders the real popup widget tree, CSS and markup to a PNG under Xvfb, with
no height cap, so indentation can be checked against Pango's real metrics.

### `tools/prepare_mangaocr.py`

Exports `kha-white/manga-ocr-base` to ONNX, int8-quantises its encoder and
decoder, and stages the tokenizer and preprocessor files. It runs once on the
build machine; the AppImage carries only the result.
`tools/requirements-mangaocr.txt` pins what it needs: `optimum-onnx` caps the
`transformers` version, so with nothing pinned pip pairs the newest
`transformers` with an `optimum` from before the split.

## Sentence assembly

Recognition returns one region per line and knows nothing of sentences, so
`sentence.py` builds a card's sentence outward from the hovered line: first
the block of lines that continue one another, then the part of that block
between two sentence ends (`。！？!?．｡` and any closing brackets after them).
For Chinese the small-form stops `﹒﹗﹖` also end a sentence, and the
vertical-text quotes `﹂﹄〞` close one. Nothing uses that yet, since Chinese
has no cards.

The block must not take in a name plate, a tag, furigana or another text box,
and the gap between lines cannot tell those apart: a name plate can sit as
close above its dialogue as one wrapped line sits above the next. A lower line
continues the one above when:

- their detection boxes are within 1.5× of each other's height. Boxes rather
  than ink, because a line of kana alone has less ink height than one with
  kanji; furigana measure about half their base line;
- it starts between 0.3 line heights overlapping and 1.3 line heights below;
- the two overlap horizontally;
- the upper line does not end a sentence, which also keeps faded earlier
  lines out;
- their left edges are within 1.5 line heights (an indent), or the upper line
  is at least as wide - in centred text only a full line wraps.

Pieces on one row join when they are the same size and at most one line height
apart, for a line the detector read in two pieces.

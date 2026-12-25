# JitenRT

JitenRT is my personal project made with the intent of recognizing
Japanese and Simplified Chinese text in programs such as games
and visual novels on Linux systems with locally hosted OCR models.
Think of it as Yomitan outside the browser.

Made to be simple to use and to run without the need for much
configuration.

It comes as one self-contained AppImage and installs nothing into your
desktop.

## Contents

- [Requirements](#requirements)
- [Getting started](#getting-started)
- [The trigger key](#the-trigger-key)
- [Games under gamescope](#games-under-gamescope)
- [Reading only part of the screen](#reading-only-part-of-the-screen)
- [Dictionaries](#dictionaries)
- [How to use](#how-to-use)
- [The popup](#the-popup)
  - [Locking the popup](#locking-the-popup)
  - [Hover backdrop](#hover-backdrop)
  - [Possible misreadings](#possible-misreadings)
- [Anki cards](#anki-cards)
- [Choosing the OCR](#choosing-the-ocr)
- [Reading Chinese](#reading-chinese)
- [When something goes wrong](#when-something-goes-wrong)
  - [Choosing the monitor again](#choosing-the-monitor-again)
- [Files and uninstalling](#files-and-uninstalling)
- [Known limitations](#known-limitations)
- [Building](#building)
  - [Building in a container](#building-in-a-container)
  - [Building on Debian-based systems](#building-on-debian-based-systems)
  - [About the build](#about-the-build)
- [Development](#development)
- [Licensing](#licensing)

## Requirements

- x86_64 Linux with a desktop environment
- glibc 2.41 or newer
- Screen capture: the XDG ScreenCast portal with PipeWire, or an X11 session
- Games running on an X server: XWayland, X11 or gamescope (Proton and Wine
  games qualify)
- FUSE 2 (`libfuse.so.2` and `fusermount`) and zlib (`libz.so.1`)
- A notification server (optional)

## Getting started

Make the AppImage executable and set it up:

```bash
chmod +x JitenRT-1.4.2-x86_64.AppImage
./JitenRT-1.4.2-x86_64.AppImage install
```

`install` asks which language to read (Japanese, or simplified Chinese - see
[Reading Chinese](#reading-chinese)) and the trigger key, then opens your
desktop's file chooser for Yomitan dictionary ZIPs - pick several at once -
and imports them. It runs
`doctor` at the end and tells you whether anything is missing. If JitenRT is
already set up it says so and changes nothing.

Then start it:

```bash
./JitenRT-1.4.2-x86_64.AppImage start
```

```
Starting JitenRT with Left Shift as the trigger key…
JitenRT is running. Hold Left Shift over a game to read it.
```

`start` returns once JitenRT is ready - the screen connected, the game's X
displays found and the recognition models loaded - and JitenRT keeps running
in the background. The first time, your desktop asks which monitor JitenRT may
capture; choose the one your games run on. That choice is remembered. If the
dialog also offers to share a virtual screen, as KDE Plasma's does, don't pick
that: it is a new, empty screen, not the one you see. To choose again, see
[Choosing the monitor again](#choosing-the-monitor-again).

If something stops JitenRT from working, `start` says what instead, and exits
with status 1.

Stop it with:

```bash
./JitenRT-1.4.2-x86_64.AppImage stop
```

Run with no command, the AppImage lists every command.

## The trigger key

```bash
./JitenRT-1.4.2-x86_64.AppImage shortcut
./JitenRT-1.4.2-x86_64.AppImage shortcut "Right Ctrl"
./JitenRT-1.4.2-x86_64.AppImage shortcut Control_R
```

The offered keys are Left and Right Shift, Ctrl and Alt. Any other X keysym
that types no text works too, such as `F13` on a keyboard or mouse that has
it. Keys that type text and the Super keys are refused. A change applies the
next time JitenRT starts.

How strict "alone" is can be tuned in `~/.config/jitenrt/config.json`:

```json
"live": {
  "solo_window_ms": 150,
  "cancel_on_mouse_button": true
}
```

- `solo_window_ms`: another key or mouse button this soon after the press
  cancels the peek. `0` opens on the press, with no check.
- `cancel_on_mouse_button`: whether mouse buttons count as another key.

## Games under gamescope

Gamescope runs each game on a private X server. JitenRT finds these as games
start and stop, and listens on each, so peeks work over gamescope games with no
setup. Set `live.watch_gamescope` to `false` to listen on the desktop's X
server only.

## Reading only part of the screen

A peek reads the whole frame, with the line under the pointer first. To have
peeks read only one box - a game's dialogue box, say - draw it once while
JitenRT runs:

```bash
./JitenRT-1.4.2-x86_64.AppImage live-region
```

```
Switch to the game: the screen is captured in 5 s.
Then drag around the text peeks should read, such as the dialogue box. Esc cancels.
Live region saved: peeks read only this box, so detection runs 2 of 6 tiles.
```

`--delay SECONDS` changes the countdown, `--show` prints the saved box and
`--clear` removes it. The box is one setting for every game, kept with the
size of the frame it was drawn on, and ignored on frames of any other size.
JitenRT does not need it: it is an optional speed-up.

## Dictionaries

Popups need at least one Yomitan dictionary, imported from its original ZIP.
Term dictionaries such as Jitendex and JMdict are supported, as are kanji
dictionaries.

```bash
./JitenRT-1.4.2-x86_64.AppImage dict-import-all
./JitenRT-1.4.2-x86_64.AppImage dict-import-all --yes ~/Downloads/*.zip
./JitenRT-1.4.2-x86_64.AppImage dict-import jitendex-yomitan.zip
./JitenRT-1.4.2-x86_64.AppImage dict-list
./JitenRT-1.4.2-x86_64.AppImage dict-remove 3
```

`dict-import-all` opens the file chooser with multiple selection, checks every
file picked, lists what each one is, and asks before importing:

```
Selected 3 files:

  Importable:
    jitendex-yomitan.zip  Jitendex.org [2026-07-09] [2026.07.09.0]  (217 banks)
    JMnedict.zip          JMnedict [2026-07-18]                      (45 banks)

  Not importable:
    arial-font.zip  This ZIP does not contain a Yomitan index.json

Import 2 dictionaries? [Y/n]
```

Files listed on the command line skip the chooser, and `--yes` skips the
question. `dict-remove` takes the number in the first column of `dict-list`.
Keep the original ZIPs: JitenRT stores their entries, not the files.

Each language keeps its own dictionaries, and these commands act on the
selected language's. A dictionary for the other language is refused, with the
command that switches to it: JitenRT tells them apart by what the dictionary
declares, or else by whether its readings are kana or pinyin.

Inflected words are looked up by their dictionary form - 食べさせられた finds
食べる - using the inflection rules ported from Yomitan.

## How to use

- **Hold the trigger key alone.** Pressed together with another key or a mouse
  button it does nothing, so Shift+W still sprints and capitals still type.
  JitenRT takes the frame the moment you press, so the peek shows what was on
  screen then, even in a game that keeps moving.
- **Hover the text.** The line under the pointer is read first, so it is
  ready before the rest of the screen. Hovering a word opens its dictionary
  entry; the hovered characters are redrawn on a dark tile so outlined game
  text stays legible.
- **Click a word to lock its popup.** The pointer can then cross other text
  to reach the card and scroll it. See [Locking the popup](#locking-the-popup).
- **Click + to make an Anki card** of a word, with the sentence it was in.
  See [Anki cards](#anki-cards).
- **Release the key** to close the overlay. The game keeps running throughout;
  JitenRT never pauses it.

## The popup

### Locking the popup

In dense text the popup may open some way from the word, and moving the
pointer to it can pass over other words or leave the text, which changes or
hides it. A left click on the word locks its popup in place: the padlock in
the card's corner closes and turns blue, and the card stays put while the
pointer goes anywhere.

- Click the same word again, or the padlock, to unlock.
- Click another word to move the lock to it.
- Click empty space to unlock; the popup then hides as usual. While unlocked,
  a click on empty space still closes the overlay.
- Releasing the trigger key closes the overlay, and the lock with it.

### Hover backdrop

```bash
./JitenRT-1.4.2-x86_64.AppImage hover-backdrop
./JitenRT-1.4.2-x86_64.AppImage hover-backdrop binarized
```

- `binarized` (default) redraws the hovered characters in white on black.
- `translucent` darkens the original pixels without replacing them.
- `off` uses a gold tint and no dark backdrop.

### Possible misreadings

Recognition sometimes picks a kanji that looks like the right one - 迂遠 read
as 辻遠. The popup then shows, under *If the scan misread a character*, the
words the line would spell had the recogniser's runner-up been right. Only
kanji swaps that spell a dictionary word are offered, most likely first, at
most five; set `overlay.alternative_readings` to change the limit, `0` to turn
the section off.

## Anki cards

With Anki open and its [AnkiConnect](https://ankiweb.net/shared/info/2055492159)
add-on installed (Tools → Add-ons → Get Add-ons, code `2055492159`), each word
in a popup gets a **+** that makes a card of it.

```bash
./JitenRT-1.4.2-x86_64.AppImage anki-setup
./JitenRT-1.4.2-x86_64.AppImage anki-change-deck
./JitenRT-1.4.2-x86_64.AppImage anki-change-deck "Japanese::Mining"
./JitenRT-1.4.2-x86_64.AppImage anki-update-cards
./JitenRT-1.4.2-x86_64.AppImage anki-source "Example Quest"
./JitenRT-1.4.2-x86_64.AppImage anki-source --clear
```

`anki-setup` lists your decks - pick one, or a new deck named `JitenRT` - and
creates a `JitenRT` note type with the fields Word, Reading, Meaning,
Different From, Sentence and Source. `anki-change-deck` moves new cards to another deck; given a name,
the deck must already exist. Both apply from the next peek.

A card holds:

- the dictionary headword and its reading, not the inflected form on screen;
- its English meaning from that dictionary entry - the definitions alone,
  numbered when there are several senses, without part-of-speech tags or the
  dictionary's name;
- Different From, left empty for you: words with look-alike kanji not to
  confuse this one with, such as 誓う on the card for 暫く. Fill it in from
  Anki's editor; the back of the card shows it under the meaning, as "Not to
  be confused with", only once it holds something;
- the sentence the word was hovered in, the word picked out in colour, shown
  at the top of the popup before you add it. On the card every other word
  has its reading above its kanji, so the sentence can be read around the
  word being learnt; the word itself gets none;
- its source: the game and the date, such as
  `Example Quest · 2026-11-12`.

The game is named from its window on the X server the trigger key was heard
on. A game launched through Steam gets Steam's own name for it, from the
manifest in your Steam library; any other game gets its window title. When
neither says anything useful, `anki-source "Name"` puts a name of your choice
on every card until `anki-source --clear`.

The readings come from MeCab with the UniDic dictionary, bundled in the
AppImage, which reads each word as it is used in the sentence - 今日は as
きょうは. Names it does not know get no reading rather than a guess. The
Sentence field keeps them in Anki's own furigana form, `その 報酬[ほうしゅう]を`,
which the card template shows above the kanji through Anki's built-in
`furigana:` filter, on the desktop and on AnkiDroid and AnkiMobile alike; no
add-on is needed. To hide them, change `{{furigana:Sentence}}` in the
template to `{{kanji:Sentence}}`.

A note type made by an older JitenRT gains its new fields and this version's
template and styling the first time a card is added. `anki-update-cards` does
that at once, removes fields this version no longer uses - an earlier Picture
field, whose images stay in Anki's media folder until Tools → Check Media
deletes them - and fills in the Meaning of cards made before it existed, from
your dictionaries by each card's word and reading; a Meaning already filled in
is never replaced. It also adds furigana to the sentence of cards made before
they had them, unless you edited that sentence yourself. Styling you changed
yourself is left alone. Close Anki's
card browser first - a note open in it does not take the change.

The sentence is put together from the hovered line and the lines that
continue it - same text size, same margin or a wrapped line above - and cut at
。！？. A name plate, a tag above the dialogue, furigana and other text boxes
are left out. If recognition missed a 。, two sentences can run together; the
preview shows it before you add the card, and Anki can edit it after.

The + is disabled until the whole screen has been read, says **In deck** if
the deck already holds that word with that reading, and says **Anki closed**
when nothing answers - click it again once Anki is open. Kanji-dictionary
entries get no +. A possible misreading's + adds the corrected word, with the
sentence spelled the corrected way.

## Choosing the OCR

```bash
./JitenRT-1.4.2-x86_64.AppImage ocr-backend
./JitenRT-1.4.2-x86_64.AppImage ocr-backend meiki
./JitenRT-1.4.2-x86_64.AppImage ocr-backend default
```

For Japanese:

- `meiki`, the default and the recommended choice, uses MeikiOCR, whose two
  models are trained on Japanese game text.
  It reads the whole screen in one pass - around 150 ms rather than one to
  three seconds - and reads long dialogue lines whole. On the frames it was
  measured on, its dialogue was the most accurate of the two, but it misread
  or missed stylised name plates, sometimes swaps 「」 and 『』, and reads
  horizontal text only. Its runner-up kanji for *If the scan misread a
  character* are fewer.
- `default` finds text with PaddleOCR and reads it with MangaOCR, which is
  trained on manga and visual-novel typography.

Chinese has one engine, `paddle`: PaddleOCR with its simplified-Chinese model.

The choice applies the next time JitenRT starts. `doctor` shows whether the
MeikiOCR models are present; without them, `meiki` falls back to `default`.
A setup saved before MeikiOCR became the default, with the old default still in
place, moves to `meiki`.

## Reading Chinese

JitenRT can read simplified Chinese instead of Japanese:

```bash
./JitenRT-1.4.2-x86_64.AppImage language
./JitenRT-1.4.2-x86_64.AppImage language zh
./JitenRT-1.4.2-x86_64.AppImage language ja
```

`language` alone shows the selected language, its OCR engines - `*` marks the
one in use - and its dictionaries. `zh` or `chinese` selects Chinese, and `ja`,
`jp` or `japanese` selects Japanese again; the change applies the next time
JitenRT starts.

With Chinese selected:

- Text is read by PaddleOCR's simplified-Chinese model. Your Japanese engine
  choice is kept for when you switch back.
- Popups use Chinese dictionaries in Yomitan format, such as CC-CEDICT
  converted for Yomitan, imported while Chinese is selected. Readings show as
  pinyin with tone marks, also when the dictionary writes tone numbers.
- Anki cards are not available yet: popups have no +, and the `anki-*`
  commands say so.

Chinese support is new and has not yet been measured on real games.

## When something goes wrong

- Commands you run - `install`, `start`, `stop`, `live-region`,
  `change-monitor` - report in the terminal.
- Problems while you play, such as the screen no longer being captured or the
  trigger key no longer heard, appear once as a desktop notification. It never
  takes keyboard focus from the game.
- `doctor` checks every part JitenRT depends on and says which is missing.
- On a Wayland compositor that would crash GTK, such as some virtual machines
  without GPU acceleration, JitenRT draws its windows through XWayland
  instead. `doctor` shows this as "GTK display".
- The running service logs to `~/.local/state/jitenrt/service.log`; the
  previous run's log is kept as `service.log.1`.
- `debug 1` records more: peek timings and Fontconfig's warnings in the service
  log, and overlay geometry and pointer mapping in
  `~/.cache/jitenrt/debug.log`. `debug 0` turns it off. Both apply from the
  next start.

### Choosing the monitor again

If a peek shows only your wallpaper, or a different monitor from the game's,
JitenRT is capturing the wrong screen. To choose again:

```bash
./JitenRT-1.4.2-x86_64.AppImage change-monitor
```

This restarts JitenRT, and your desktop asks which monitor to capture. Pick the
one the game is on, not a virtual screen. If JitenRT isn't running, you are
asked the next time it starts.

## Files and uninstalling

JitenRT keeps its files in four folders, all named `jitenrt`, and shares
nothing with other applications:

| Folder | Holds |
| --- | --- |
| `~/.config/jitenrt` | settings, and the desktop's permission to capture the monitor |
| `~/.local/share/jitenrt` | imported dictionaries |
| `~/.cache/jitenrt` | caches, and the debug log |
| `~/.local/state/jitenrt` | the service log |

(Or wherever `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME` and
`XDG_STATE_HOME` point.)

```bash
./JitenRT-1.4.2-x86_64.AppImage uninstall
```

`uninstall` stops a running JitenRT, then removes exactly those four folders
after asking, and offers to delete the AppImage itself.

## Known limitations

- Native Wayland windows: the trigger key is heard only through X servers, so
  JitenRT never sees it pressed in a native Wayland window.
- One monitor: a peek shows the monitor picked in the capture dialog. Setups
  with several monitors have not been tested.
- The X11-session capture path has not been run on a real X11 session, only
  under test.
- A peek is a frozen frame, not a live view: release and press again to read
  what has changed.
- A leading `……` is sometimes read as a single `…`, and heavily stylised
  name plates can misread.
- Yomitan structured definitions are shown as text; images, audio and pitch
  diagrams are not rendered.

## Building

The AppImage is built either in a container, on any distribution, or directly
on a Debian-based system. Both ways need network access and the models of both
Japanese engines. Run every command from the root of the repository.

The result is `build/JitenRT-<version>-x86_64.AppImage`.

### Building in a container

Requires podman or Docker. For Docker, replace `podman` with `docker` in
step 2.

1. Download the two MeikiOCR models:

   ```bash
   curl -fL --create-dirs -o ~/models/meiki/meiki.text.detect.v0.1.960x544.onnx https://huggingface.co/rtr46/meiki.text.detect.v0/resolve/main/meiki.text.detect.v0.1.960x544.onnx
   ```

   ```bash
   curl -fL --create-dirs -o ~/models/meiki/meiki.text.rec.v0.960x32.onnx https://huggingface.co/rtr46/meiki.txt.recognition.v0/resolve/main/meiki.text.rec.v0.960x32.onnx
   ```

2. Prepare the MangaOCR model. This downloads it and converts it to the format
   JitenRT uses, and is needed only once:

   ```bash
   podman run --rm --security-opt label=disable -v "$PWD":/src:ro -v ~/models:/models -w /src docker.io/library/python:3.13-slim sh -c "pip install -r tools/requirements-mangaocr.txt && python tools/prepare_mangaocr.py /models/manga-ocr-onnx-int8"
   ```

3. Build with podman:

   ```bash
   JITENRT_MANGAOCR_MODEL=~/models/manga-ocr-onnx-int8 JITENRT_MEIKI_MODELS=~/models/meiki ./buildAppImage.sh
   ```

   or with Docker:

   ```bash
   JITENRT_MANGAOCR_MODEL=~/models/manga-ocr-onnx-int8 JITENRT_MEIKI_MODELS=~/models/meiki ./buildAppImageDocker.sh
   ```

   Rootful Docker leaves the AppImage owned by root; the script prints the
   `chown` to fix that.

### Building on Debian-based systems

No container is needed on Debian 13, Ubuntu 24.04 or newer, or on
distributions based on them, such as Kubuntu, Linux Mint 22 and Pop!_OS 24.04,
on x86_64. The AppImage runs only on systems whose glibc is at least as new as
the one on the system that built it.

1. Install the build packages. On Ubuntu and its flavours, some are in the
   `universe` repository, which must be enabled:

   ```bash
   sudo apt-get update
   ```

   ```bash
   sudo apt-get install --no-install-recommends python3 python3-pip python3-venv file libglib2.0-bin curl ca-certificates python3-cairo gsettings-desktop-schemas fontconfig-config tesseract-ocr adwaita-icon-theme libgtk-4-1 gstreamer1.0-plugins-base gstreamer1.0-pipewire pipewire-bin x11-xserver-utils python3-gi python3-gi-cairo
   ```

2. Download the two MeikiOCR models:

   ```bash
   curl -fL --create-dirs -o ~/models/meiki/meiki.text.detect.v0.1.960x544.onnx https://huggingface.co/rtr46/meiki.text.detect.v0/resolve/main/meiki.text.detect.v0.1.960x544.onnx
   ```

   ```bash
   curl -fL --create-dirs -o ~/models/meiki/meiki.text.rec.v0.960x32.onnx https://huggingface.co/rtr46/meiki.txt.recognition.v0/resolve/main/meiki.text.rec.v0.960x32.onnx
   ```

3. Prepare the MangaOCR model. This downloads it and converts it to the format
   JitenRT uses, and is needed only once:

   ```bash
   python3 -m venv ~/models/venv
   ```

   ```bash
   ~/models/venv/bin/pip install -r tools/requirements-mangaocr.txt
   ```

   ```bash
   ~/models/venv/bin/python tools/prepare_mangaocr.py ~/models/manga-ocr-onnx-int8
   ```

   `~/models/venv` can be deleted afterwards.

4. Build:

   ```bash
   JITENRT_MANGAOCR_MODEL=~/models/manga-ocr-onnx-int8 JITENRT_MEIKI_MODELS=~/models/meiki ./buildAppImageDebian.sh
   ```

### About the build

A missing model stops the build. `JITENRT_ALLOW_NO_MEIKI=1` builds without
MeikiOCR, and `JITENRT_ALLOW_NO_MANGAOCR=1` without MangaOCR, deliberately.
The MeikiOCR models placed in `~/.local/share/jitenrt/models/meiki` take
precedence over bundled ones.

The build bundles the shared-library closure of everything it ships and stops
if the build host cannot supply a library, rather than shipping an AppImage
that would load the user's own copy and fail. Passing `--version`, `doctor`
and `ocr-file` does not prove a build works: only a peek opens the overlay.

`./packaging/build_source_archive.sh` writes the Corresponding Source to
`build/JitenRT-<version>-source.zip`.

## Development

Requirements:

- Python 3.11 or newer
- GTK 4 and PyGObject, with cairo support
- GStreamer with its base plugins and the PipeWire plugin
- ONNX Runtime, OpenCV and `pponnxcr`
- `xvfb-run` and `dbus-run-session` for the tests (optional)

From a checkout:

```bash
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e .
.venv/bin/jitenrt doctor
```

The tests need no display; those that drive the real overlay and service
start their own Xvfb and D-Bus session, and skip when `xvfb-run`,
`dbus-run-session` or GTK is missing:

```bash
.venv/bin/python -m pytest
```

`ocr-file IMAGE` prints the text JitenRT reads in an image file, with
`--json` for geometry and confidence; `tools/` holds the OCR benchmark and
diagnosis scripts.

## Licensing

JitenRT is licensed under the GNU Affero General Public License v3.0 or later;
the full text is in `LICENSE`.

The Japanese inflection rules in `src/jitenrt/transforms/japanese.py` are
ported from Yomitan, copyright the Yomitan Authors and licensed
GPL-3.0-or-later (`licenses/GPL-3.0.txt`). GPL-3.0 section 13 permits combining
a GPL-3.0 work with an AGPL-3.0 one, so the combination is conveyed under
AGPL-3.0-or-later while those rules keep their own grant.
`src/jitenrt/transforms/NOTICE` records their provenance.

The MeikiOCR models are rtr46's, licensed LGPL-3.0
(`licenses/LGPL-3.0.txt`), and shipped unmodified.

The application icon is the GNOME Project's "accessories-dictionary" icon,
used unmodified under LGPL-3.0-or-later.

`THIRD-PARTY-NOTICES.md` lists everything JitenRT incorporates or
redistributes; the AppImage carries it in `usr/share/doc/jitenrt`. Imported
dictionaries are user-supplied, keep their own licences, and are never
redistributed with JitenRT.

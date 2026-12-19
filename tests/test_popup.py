from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from jitenrt.models import DictionaryEntry, Example, LookupResult, Sense, WordForm
from jitenrt.overlay import BODY, FLUSH, SENSE, format_lookup, popup_lines


def test_popup_uses_a_light_high_contrast_yomitan_inspired_card():
    css = (Path(__file__).resolve().parents[1] / "data" / "style.css").read_text(
        encoding="utf-8"
    )

    assert "background: rgba(250, 250, 252, 0.985)" in css
    assert "color: #1f2937" in css
    assert "border-left-width: 3px" in css
    assert "border-radius: 8px" in css




def test_popup_renders_each_sense_separately_with_its_own_example():
    """白黒 has two unrelated meanings; merging them loses the distinction."""

    result = LookupResult(
        source="白黒",
        matched="白黒",
        consumed=2,
        entries=(
            DictionaryEntry(
                expression="白黒",
                reading="しろくろ",
                definitions=(
                    "black and white",
                    "monochrome",
                    "good and evil",
                    "right and wrong",
                ),
                dictionary="Jitendex.org [2026-07-09]",
                tags=("noun", "no-adj"),
                senses=(
                    Sense(
                        glosses=("black and white", "monochrome"),
                        tags=("noun", "no-adj"),
                        examples=(
                            Example(
                                "白黒の熊はパンダ。",
                                "The black and white bear is a panda.",
                                "白黒",
                            ),
                        ),
                    ),
                    Sense(
                        glosses=("good and evil", "right and wrong"),
                        tags=("noun",),
                    ),
                ),
                attribution="JMdict · Tatoeba",
            ),
        ),
    )

    markup = format_lookup(result)
    ET.fromstring(f"<markup>{markup}</markup>")

    assert "1.</span>" in markup
    assert "2.</span>" in markup
    assert markup.index("black and white") < markup.index("good and evil")
    # The keyword is coloured, so the sentence is split around it.
    assert "<span foreground='#0f766e' weight='bold'>白黒</span>の熊はパンダ。" in markup
    assert markup.index("の熊はパンダ。") < markup.index("good and evil")
    assert "The black and white bear is a panda." in markup
    assert "Source: JMdict · Tatoeba" in markup


def test_popup_keeps_forms_and_attribution_out_of_the_definition_list():
    """The reported bug: variants and provenance rendered as meanings."""

    result = LookupResult(
        source="意味深",
        matched="意味深",
        consumed=3,
        entries=(
            DictionaryEntry(
                expression="意味深",
                reading="いみしん",
                definitions=("meaningful", "suggestive"),
                dictionary="Jitendex.org [2026-07-09]",
                tags=("na-adj", "colloquial"),
                senses=(
                    Sense(
                        glosses=("meaningful", "suggestive"),
                        references=("See also 意味深長",),
                    ),
                ),
                forms=(
                    WordForm("意味深"),
                    WordForm("いみしん"),
                    WordForm("いみぶか", "irregular"),
                ),
                attribution="JMdict · Tatoeba",
            ),
        ),
    )

    markup = format_lookup(result)
    ET.fromstring(f"<markup>{markup}</markup>")

    assert "meaningful; suggestive" in markup
    for leaked in ("•  いみぶか", "•  JMdict", "•  See also", "; いみぶか", "; JMdict"):
        assert leaked not in markup
    assert "See also 意味深長" in markup
    assert "Forms" in markup
    assert "いみぶか" in markup
    assert "(irregular)" in markup
    assert markup.index("meaningful; suggestive") < markup.index("Forms")
    assert markup.index("Forms") < markup.index("Source: JMdict · Tatoeba")
    # A forms table labels itself, and that label must not become a badge.
    assert " forms " not in markup
    assert "irregular form" not in markup


def test_popup_renders_a_dictionary_without_structured_content():
    """A plain glossary still has to work, with no sense numbering."""

    result = LookupResult(
        source="文庫",
        matched="文庫",
        consumed=2,
        entries=(
            DictionaryEntry(
                expression="文庫",
                reading="ぶんこ",
                definitions=("library book collection", "paperback edition"),
                dictionary="Some Dictionary",
                tags=("noun",),
            ),
        ),
    )

    markup = format_lookup(result)
    ET.fromstring(f"<markup>{markup}</markup>")

    assert "size='xx-large'" in markup
    assert markup.index("ぶんこ") < markup.index("文庫")
    assert "background='#7c3aed'" in markup
    assert " noun " in markup
    assert "library book collection; paperback edition" in markup
    assert "1.</span>" not in markup
    assert "Forms" not in markup
    assert "Source:" not in markup


def _entry_with_senses(*senses):
    return LookupResult(
        source="脇",
        matched="脇",
        consumed=1,
        entries=(
            DictionaryEntry(
                expression="脇",
                reading="わき",
                definitions=tuple(
                    gloss for sense in senses for gloss in sense.glosses
                ),
                dictionary="Jitendex.org [2026-07-09]",
                tags=("noun",),
                senses=senses,
            ),
        ),
    )


def test_glosses_hang_beside_the_sense_number_without_bullets():
    """A bullet list starting a line below its number reads as a gap."""

    result = _entry_with_senses(
        Sense(glosses=("armpit", "under one's arm", "side", "flank")),
        Sense(glosses=("aside", "to the side", "away", "out of the way")),
    )
    markup = format_lookup(result)
    ET.fromstring(f"<markup>{markup}</markup>")

    assert "•" not in markup
    # The first gloss shares the number's line; the rest hang under it.
    assert "<span foreground='#9ca3af'>1.</span>  <span foreground='#374151'>armpit" in markup
    assert "<span foreground='#9ca3af'>2.</span>  <span foreground='#374151'>aside" in markup
    lines = popup_lines(result)
    # The marker is its own piece so a wrapped first gloss hangs under itself.
    assert [level for level, marker, _ in lines if marker] == [BODY, BODY]
    assert (BODY, "", "<span foreground='#374151'>side</span>") in lines


def test_senses_are_separated_by_a_blank_line():
    """A sense ending on a continuation line (five glosses) is separated too."""

    markup = format_lookup(
        _entry_with_senses(
            Sense(glosses=("figure", "body shape", "build", "physique", "form")),
            Sense(glosses=("somatotype", "biotype", "habitus", "(type of) physique")),
        )
    )

    lines = markup.splitlines()
    first = next(i for i, line in enumerate(lines) if "figure</span>" in line)
    second = next(i for i, line in enumerate(lines) if "2.</span>" in line)
    assert lines[second - 1] == ""
    assert second > first


def test_a_single_sense_is_neither_numbered_nor_indented():
    markup = format_lookup(
        _entry_with_senses(Sense(glosses=("armpit", "under one's arm", "side", "flank")))
    )

    assert "1.</span>" not in markup
    assert "<span foreground='#374151'>side</span>" in markup


def test_an_example_without_a_stored_keyword_renders_unmarked():
    """Dictionaries imported before format 7 carry no keyword."""

    markup = format_lookup(
        _entry_with_senses(
            Sense(
                glosses=("armpit",),
                examples=(Example("脇に抱えた。", "Held under the arm."),),
            )
        )
    )
    ET.fromstring(f"<markup>{markup}</markup>")

    assert "<span foreground='#374151'>脇に抱えた。</span>" in markup
    assert "foreground='#0f766e' weight='bold'" not in markup


def test_the_reading_is_larger_than_before_but_below_the_headword():
    markup = format_lookup(_entry_with_senses(Sense(glosses=("armpit",))))

    assert "<span size='medium' foreground='#0f766e'>わき</span>" in markup
    assert "size='xx-large'" in markup


def test_continuation_lines_are_padded_to_the_width_of_the_marker():
    """FIGURE SPACE plus PUNCTUATION SPACE match "N." in any font; plain spaces don't."""

    result = _entry_with_senses(
        Sense(glosses=("aim", "object", "purpose", "end")),
        Sense(glosses=("expectations",)),
    )
    markup = format_lookup(result)

    _, _, after_marker = markup.partition("<span foreground='#9ca3af'>1.</span>")
    assert after_marker.startswith("  <span foreground='#374151'>aim</span>")
    # In the text form a level becomes padding: the tab, then FIGURE SPACE and
    # PUNCTUATION SPACE, which are a digit and a period wide.
    assert "      <span foreground='#374151'>object</span>" in markup
    assert (BODY, "", "<span foreground='#374151'>object</span>") in popup_lines(result)


def test_the_first_sense_keeps_its_original_spacing_below_the_badges():
    """Only the gaps between senses were meant to grow."""

    markup = format_lookup(
        _entry_with_senses(Sense(glosses=("aim",)), Sense(glosses=("object",)))
    )

    lines = markup.splitlines()
    badges = next(i for i, line in enumerate(lines) if "background='#7c3aed'" in line)
    first = next(i for i, line in enumerate(lines) if "1.</span>" in line)
    second = next(i for i, line in enumerate(lines) if "2.</span>" in line)
    # A quarter-height spacer below the badges, a full blank line between
    # senses. Both are deliberate and must not be swapped for each other.
    assert lines[badges + 1] == "<span size='2560'> </span>"
    assert first - badges == 2
    assert lines[second - 1] == ""


def test_a_multi_word_badge_cannot_wrap_across_two_lines():
    result = LookupResult(
        source="当て",
        matched="当て",
        consumed=2,
        entries=(
            DictionaryEntry(
                expression="当て",
                reading="あて",
                definitions=("aim",),
                dictionary="Jitendex.org",
                tags=("priority form",),
            ),
        ),
    )

    markup = format_lookup(result)

    assert "priority form" in markup
    assert "priority form" not in markup


def test_indents_render_at_body_size_not_at_the_size_of_their_line():
    """A note is small; its indent must not shrink with it and drift left."""

    result = _entry_with_senses(
        Sense(
            glosses=("aim", "object", "purpose"),
            notes=("also written as \u5145\u3066",),
            examples=(Example("\u5f7c\u306f\u6765\u305f\u3002", "He came."),),
            references=("See also \u5f53\u3066\u5b57",),
        ),
        Sense(glosses=("per",)),
    )
    markup = format_lookup(result)
    lines = markup.splitlines()

    # Note, caption, sentence, translation and reference share the body level.
    levels = [level for level, marker, _ in popup_lines(result) if not marker]
    assert levels.count(BODY) == 5
    # Padding is never inside a span: a sized one would scale it and the line
    # would drift left of the glosses above it.
    assert sum(line.startswith("  \u2007\u2008  ") for line in lines) == 5
    assert not re.search(r"size='(?:x{0,2}small|medium|x{0,2}large)'[^>]*>  \u2007", markup)


def test_the_headword_is_followed_by_a_thin_gap_not_a_blank_line():
    """A full blank line put a whole body-size line of air above the badges."""

    markup = format_lookup(_entry_with_senses(Sense(glosses=("aim",))))
    lines = markup.splitlines()

    headword = next(i for i, line in enumerate(lines) if "xx-large" in line)
    badges = next(i for i, line in enumerate(lines) if "background='#7c3aed'" in line)
    assert badges - headword == 2
    assert lines[headword + 1] == "<span size='xx-small'> </span>"


def test_a_lone_sense_takes_bullets_in_the_marker_column():
    """With no number to hang beneath, the glosses need their own marker."""

    result = _entry_with_senses(
        Sense(glosses=("armpit", "under one's arm", "side", "flank"))
    )
    lines = popup_lines(result)

    assert "1.</span>" not in format_lookup(result)
    markers = [marker for _, marker, _ in lines if marker]
    assert markers == ["<span foreground='#9ca3af'>•</span>"] * 4
    # Same column and hang as a numbered sense, so the two read alike.
    assert [level for level, marker, _ in lines if marker] == [BODY] * 4


def test_a_short_lone_sense_stays_on_one_line_without_a_bullet():
    """One bullet on one line is decoration, not structure."""

    result = _entry_with_senses(
        Sense(glosses=("concurrent connections", "simultaneous connections"))
    )
    markup = format_lookup(result)

    assert "•" not in markup
    assert "concurrent connections; simultaneous connections" in markup
    # No marker column and only one line, so nothing is indented at all.
    assert (FLUSH, "", "<span foreground='#374151'>"
            "concurrent connections; simultaneous connections</span>") in popup_lines(result)


def test_a_lone_compact_sense_keeps_its_extras_at_the_same_level():
    """Nothing hangs when there is no marker column, so nothing should."""

    result = _entry_with_senses(
        Sense(
            glosses=("mirror", "looking-glass"),
            examples=(Example("海は鏡のようだ。", "The sea is like glass."),),
        )
    )

    assert all(
        level == FLUSH for level, marker, _ in popup_lines(result) if not marker
    )


def test_a_bulleted_sense_shapes_its_example_block_like_forms():
    """Flush caption, contents one step in - the same shape as Forms."""

    result = _entry_with_senses(
        Sense(
            glosses=("with profound meaning", "pregnant with significance",
                     "meaningful", "suggestive"),
            examples=(Example("意味深な言葉。", "A profound remark."),),
            references=("See also 意味深長",),
        )
    )
    levels = {}
    for level, marker, markup in popup_lines(result):
        if "Example</span>" in markup:
            levels["caption"] = level
        elif "意味深な言葉" in markup:
            levels["sentence"] = level
        elif "A profound remark" in markup:
            levels["translation"] = level
        elif "See also" in markup:
            levels["reference"] = level
        elif marker:
            levels["gloss"] = level

    assert levels["caption"] == FLUSH
    assert levels["sentence"] == SENSE
    assert levels["translation"] == SENSE
    assert levels["reference"] == SENSE
    # The bullets themselves are unaffected.
    assert levels["gloss"] == BODY


def test_a_numbered_sense_keeps_its_example_beside_its_glosses():
    """Only the bulleted shape changed; a numbered one hangs as before."""

    result = _entry_with_senses(
        Sense(
            glosses=("to plunge into", "to charge into", "to rush into"),
            examples=(Example("ボートで突っ込んだ。", "We plunged in by boat."),),
        ),
        Sense(glosses=("to delve into",)),
    )
    levels = {
        "caption" if "Example</span>" in markup else "sentence": level
        for level, _, markup in popup_lines(result)
        if "Example</span>" in markup or "ボートで" in markup
    }

    assert levels == {"caption": BODY, "sentence": BODY}


def test_a_resolved_pointer_opens_its_own_heading():
    """A pointer's meanings came from elsewhere, so it gets its own heading."""

    result = LookupResult(
        source="鏡",
        matched="鏡",
        consumed=1,
        entries=(
            DictionaryEntry("鏡", "かがみ", ("mirror",), "Jitendex.org", ("noun",)),
            DictionaryEntry(
                "鏡",
                "かがみ",
                ("model", "paragon"),
                "Jitendex.org",
                ("noun",),
                redirect="鑑",
            ),
        ),
    )
    markup = format_lookup(result)

    assert markup.count("size='xx-large'") == 2
    assert markup.count("<span size='medium' foreground='#0f766e'>かがみ</span>") == 2
    assert "⟶ " in markup
    assert markup.index("mirror") < markup.index("⟶ ")


def test_an_entry_that_is_not_a_pointer_still_shares_a_heading():
    result = LookupResult(
        source="鏡",
        matched="鏡",
        consumed=1,
        entries=(
            DictionaryEntry("鏡", "かがみ", ("mirror",), "Jitendex.org", ("noun",)),
            DictionaryEntry("鏡", "かがみ", ("barrel head",), "Jitendex.org", ("noun",)),
        ),
    )
    markup = format_lookup(result)

    assert markup.count("size='xx-large'") == 1
    assert "⟶" not in markup


def test_possible_misreadings_follow_the_reading_the_scan_chose():
    """辻遠 is shown as read, with 迂遠 offered below under its own caption."""

    from jitenrt.models import AlternativeReading

    chosen = LookupResult(
        source="辻",
        matched="辻",
        consumed=1,
        entries=(
            DictionaryEntry(
                expression="辻",
                reading="つじ",
                definitions=("crossroads",),
                dictionary="Jitendex.org",
            ),
        ),
    )
    alternative = AlternativeReading(
        source="迂遠",
        probability=0.3,
        entry=DictionaryEntry(
            expression="迂遠",
            reading="うえん",
            definitions=("roundabout", "circuitous"),
            dictionary="Jitendex.org",
        ),
    )

    lines = popup_lines(chosen, (alternative,))
    markup = "\n".join(line[2] for line in lines)
    ET.fromstring(f"<markup>{markup}</markup>")

    assert markup.index("crossroads") < markup.index("misread") < markup.index("迂遠")
    assert "うえん" in markup
    assert "30%" in markup
    assert "roundabout; circuitous" in markup


def test_misreadings_are_offered_even_when_nothing_matched():
    from jitenrt.models import AlternativeReading

    nothing = LookupResult(source="辻", matched="辻", consumed=1)
    alternative = AlternativeReading(
        source="迂遠",
        probability=0.3,
        entry=DictionaryEntry(
            expression="迂遠",
            reading="うえん",
            definitions=("roundabout",),
            dictionary="Jitendex.org",
        ),
    )

    markup = "\n".join(line[2] for line in popup_lines(nothing, (alternative,)))

    assert "No dictionary match" in markup
    assert markup.index("No dictionary match") < markup.index("迂遠")


def test_no_alternatives_leaves_the_card_exactly_as_before():
    result = LookupResult(
        source="文庫",
        matched="文庫",
        consumed=2,
        entries=(
            DictionaryEntry(
                expression="文庫",
                reading="ぶんこ",
                definitions=("library",),
                dictionary="Some Dictionary",
            ),
        ),
    )

    assert popup_lines(result, ()) == popup_lines(result)

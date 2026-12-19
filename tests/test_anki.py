"""The AnkiConnect client and card building (anki.py), against a stand-in
AnkiConnect on 127.0.0.1 that records every request."""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from jitenrt.anki import (
    BACK,
    CARD_CSS,
    FIELDS,
    FRONT,
    OLDER_CARD_CSS,
    OLDER_FRONTS,
    NOTE_TYPE,
    AnkiConnect,
    AnkiDuplicate,
    AnkiError,
    AnkiUnavailable,
    make_card,
    meaning_html,
    sentence_html,
    with_furigana,
)
from jitenrt.furigana import Ruby
from jitenrt.models import DictionaryEntry, Sense
from jitenrt.sentence import Sentence


class StandIn:
    """What a stand-in Anki holds, and what it was asked."""

    def __init__(self):
        self.decks = ["Default", "Japanese::Mining"]
        self.models: dict[str, list[str]] = {"Basic": ["Front", "Back"]}
        self.templates: dict[str, dict] = {}
        self.styling: dict[str, str] = {}
        self.notes: list[dict] = []
        self.requests: list[dict] = []
        self.version = 6

    def answer(self, request: dict):
        action, params = request["action"], request.get("params", {})
        if action == "version":
            return self.version
        if action == "deckNames":
            return list(self.decks)
        if action == "createDeck":
            self.decks.append(params["deck"])
            return 1
        if action == "modelNames":
            return list(self.models)
        if action == "modelFieldNames":
            return self.models[params["modelName"]]
        if action == "createModel":
            self.models[params["modelName"]] = params["inOrderFields"]
            self.styling[params["modelName"]] = params["css"]
            self.templates[params["modelName"]] = {t["Name"]: t for t in params["cardTemplates"]}
            return {}
        if action == "modelFieldAdd":
            self.models[params["modelName"]].insert(params["index"], params["fieldName"])
            return None
        if action == "modelTemplates":
            return self.templates.get(params["modelName"], {})
        if action == "updateModelTemplates":
            for name, template in params["model"]["templates"].items():
                self.templates.setdefault(params["model"]["name"], {})[name] = template
            return None
        if action == "updateModelStyling":
            self.styling[params["model"]["name"]] = params["model"]["css"]
            return None
        if action == "modelStyling":
            return {"css": self.styling.get(params["modelName"], "")}
        if action == "notesInfo":
            return [
                {"noteId": index, "fields": {name: {"value": value} for name, value in self.notes[index]["fields"].items()}}
                for index in params["notes"]
            ]
        if action == "updateNoteFields":
            self.notes[params["note"]["id"]]["fields"].update(params["note"]["fields"])
            return None
        if action == "findNotes":
            if params["query"] == f'"note:{NOTE_TYPE}"':
                return [index for index, note in enumerate(self.notes) if note["modelName"] == NOTE_TYPE]
            return [
                index for index, note in enumerate(self.notes)
                if f'"Word:{note["fields"]["Word"]}"' in params["query"]
                and f'"Reading:{note["fields"]["Reading"]}"' in params["query"]
                and f'"deck:{note["deckName"]}"' in params["query"]
            ]
        if action == "modelFieldRemove":
            self.models[params["modelName"]].remove(params["fieldName"])
            for note in self.notes:
                note["fields"].pop(params["fieldName"], None)
            return None
        if action == "addNote":
            self.notes.append(params["note"])
            return 1000 + len(self.notes)
        raise ValueError(f"unsupported action {action}")


@pytest.fixture
def anki():
    state = StandIn()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.requests.append(request)
            try:
                reply = {"result": state.answer(request), "error": None}
            except Exception as exc:  # pragma: no cover - a test's own mistake
                reply = {"result": None, "error": str(exc)}
            body = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.client = AnkiConnect(f"http://127.0.0.1:{server.server_address[1]}")
    yield state
    server.shutdown()
    server.server_close()


def entry(expression="設備", reading="せつび"):
    return DictionaryEntry(
        expression=expression,
        reading=reading,
        definitions=("equipment",),
        dictionary="Jitendex",
        senses=(Sense(glosses=("equipment", "facilities"), tags=("n", "vs")), Sense(glosses=("<arrangements>",))),
    )


SENTENCE = Sentence(text="手伝ったお礼に設備を貸してもらえば、新しい模型を早く作れるだろう?", start=7, pieces=((0, 0, 33),))


def test_only_this_machine_is_ever_contacted():
    for url in ("http://192.168.1.4:8765", "http://anki.example:8765", "https://127.0.0.1:8765"):
        with pytest.raises(AnkiError, match="not on this machine"):
            AnkiConnect(url)


def test_nothing_answering_says_anki_is_not_open():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with pytest.raises(AnkiUnavailable, match="AnkiConnect"):
        AnkiConnect(f"http://127.0.0.1:{port}", timeout=1).deck_names()


def test_an_old_ankiconnect_is_named(anki):
    anki.version = 5
    with pytest.raises(AnkiError, match="too old"):
        anki.client.check_version()


def test_the_note_type_is_created_once_with_every_field(anki):
    assert anki.client.ensure_note_type() == "created"
    assert anki.models[NOTE_TYPE] == list(FIELDS)
    created = next(r for r in anki.requests if r["action"] == "createModel")["params"]
    assert "{{Word}}" in created["cardTemplates"][0]["Front"]
    assert "{{Meaning}}" in created["cardTemplates"][0]["Back"]
    assert anki.client.ensure_note_type() == ""
    assert [r["action"] for r in anki.requests].count("createModel") == 1


def test_an_older_note_type_gains_meaning_in_place(anki):
    # As 1.3.0 made it, and as the user's Anki holds it.
    anki.models[NOTE_TYPE] = ["Word", "Reading", "Sentence", "Picture", "Source"]
    anki.templates[NOTE_TYPE] = {"Recognise": {"Front": "old", "Back": "old"}}
    assert anki.client.ensure_note_type() == "updated"
    assert anki.models[NOTE_TYPE] == ["Word", "Reading", "Meaning", "Different From", "Sentence", "Picture", "Source"]
    assert "{{Meaning}}" in anki.templates[NOTE_TYPE]["Recognise"]["Back"]
    assert ".meaning" in anki.styling[NOTE_TYPE]
    assert anki.client.ensure_note_type() == ""


def test_a_restyled_current_note_type_is_left_alone(anki):
    anki.models[NOTE_TYPE] = list(FIELDS)
    anki.templates[NOTE_TYPE] = {"Mine": {"Front": "mine", "Back": "mine"}}
    anki.styling[NOTE_TYPE] = ".card { color: hotpink; }"
    assert anki.client.ensure_note_type() == ""
    assert anki.templates[NOTE_TYPE] == {"Mine": {"Front": "mine", "Back": "mine"}}
    assert anki.styling[NOTE_TYPE] == ".card { color: hotpink; }"


@pytest.mark.parametrize("older", OLDER_CARD_CSS)
def test_styling_an_earlier_version_installed_is_brought_up_to_date(anki, older):
    anki.models[NOTE_TYPE] = list(FIELDS)
    anki.styling[NOTE_TYPE] = older
    assert anki.client.ensure_note_type() == "updated"
    assert anki.styling[NOTE_TYPE] == CARD_CSS
    assert anki.client.ensure_note_type() == ""


def test_the_sentence_is_shown_through_ankis_furigana_filter():
    assert "{{furigana:Sentence}}" in FRONT and FRONT not in OLDER_FRONTS
    assert ".sentence rt" in CARD_CSS and ".nightMode .sentence rt" in CARD_CSS


def test_a_note_type_from_1_3_1_takes_the_furigana_template(anki):
    anki.models[NOTE_TYPE] = list(FIELDS)
    anki.templates[NOTE_TYPE] = {"Recognise": {"Front": OLDER_FRONTS[0], "Back": BACK}}
    anki.styling[NOTE_TYPE] = OLDER_CARD_CSS[0]
    assert anki.client.ensure_note_type() == "updated"
    assert anki.templates[NOTE_TYPE]["Recognise"]["Front"] == FRONT
    assert anki.styling[NOTE_TYPE] == CARD_CSS
    assert anki.client.ensure_note_type() == ""


def test_an_older_front_is_replaced_under_the_users_own_styling(anki):
    # Left as it was, the cards would show 報酬[ほうしゅう] as text.
    anki.models[NOTE_TYPE] = list(FIELDS)
    anki.templates[NOTE_TYPE] = {"Recognise": {"Front": OLDER_FRONTS[0], "Back": "my back"}}
    anki.styling[NOTE_TYPE] = ".card { color: hotpink; }"
    assert anki.client.ensure_note_type() == "updated"
    assert anki.templates[NOTE_TYPE]["Recognise"] == {"Front": FRONT, "Back": "my back"}
    assert anki.styling[NOTE_TYPE] == ".card { color: hotpink; }"
    assert anki.client.ensure_note_type() == ""


def test_the_word_in_the_sentence_is_coloured_not_bold():
    # #4f46e5 on Anki's night-mode background was unreadable, and bold glyphs
    # were hard to read in either mode.
    rule = next(line for line in CARD_CSS.splitlines() if line.startswith(".sentence b"))
    assert "font-weight: normal" in rule and "color: #4f46e5" in rule
    assert ".night_mode .sentence b" in CARD_CSS and ".nightMode .sentence b" in CARD_CSS
    night = CARD_CSS[CARD_CSS.index(".nightMode .sentence b"):]
    assert "#a5b4fc" in night


def test_adding_to_an_older_note_type_upgrades_it_first_but_keeps_its_fields(anki):
    anki.models[NOTE_TYPE] = ["Word", "Reading", "Sentence", "Picture", "Source"]
    anki.templates[NOTE_TYPE] = {"Recognise": {"Front": "old", "Back": "old"}}
    anki.client.add("Default", make_card(entry(), None, 2, ""))
    assert "Meaning" in anki.models[NOTE_TYPE]
    # Retiring a field deletes its contents from every card; adding never does.
    assert "Picture" in anki.models[NOTE_TYPE]
    assert "{{Picture}}" not in anki.templates[NOTE_TYPE]["Recognise"]["Back"]
    actions = [r["action"] for r in anki.requests]
    assert actions.index("modelFieldAdd") < actions.index("addNote")


def test_a_card_goes_into_the_chosen_deck(anki):
    anki.client.ensure_note_type()
    card = make_card(entry(), SENTENCE, 2, "2026-11-11")
    note_id = anki.client.add("Japanese::Mining", card)
    assert note_id == 1001
    note = anki.notes[0]
    assert note["deckName"] == "Japanese::Mining" and note["modelName"] == NOTE_TYPE
    assert note["fields"]["Word"] == "設備" and note["fields"]["Reading"] == "せつび"
    assert note["fields"]["Sentence"].startswith(" 手伝[てつだ]ったお 礼[れい]に<b>設備</b>を 貸[か]して")
    assert "Picture" not in note["fields"]
    assert not any(r["action"] == "storeMediaFile" for r in anki.requests)
    assert note["tags"] == ["jitenrt"]


def test_the_same_word_and_reading_is_refused_but_another_reading_is_not(anki):
    anki.client.ensure_note_type()
    anki.client.add("Default", make_card(entry("生物", "せいぶつ"), None, 2, ""))
    with pytest.raises(AnkiDuplicate):
        anki.client.add("Default", make_card(entry("生物", "せいぶつ"), None, 2, ""))
    anki.client.add("Default", make_card(entry("生物", "なまもの"), None, 2, ""))
    assert len(anki.notes) == 2


def test_a_deck_that_is_gone_is_named_and_nothing_is_added(anki):
    anki.client.ensure_note_type()
    with pytest.raises(AnkiError, match='deck "Japanese::Vocab" not found - run anki-change-deck'):
        anki.client.add("Japanese::Vocab", make_card(entry(), None, 2, ""))
    assert anki.notes == []


def test_search_terms_are_matched_literally(anki):
    anki.client.holds('Deck "with" *stars*', "a_b", "c\\d")
    query = next(r for r in anki.requests if r["action"] == "findNotes")["params"]["query"]
    assert '"deck:Deck \\"with\\" \\*stars\\*"' in query
    assert '"Word:a\\_b"' in query and '"Reading:c\\\\d"' in query


def test_the_meaning_is_the_english_definitions_and_nothing_else():
    card = make_card(entry(), SENTENCE, 2, "2026-11-11")
    assert set(card.fields) == set(FIELDS) == {"Word", "Reading", "Meaning", "Different From", "Sentence", "Source"}
    # Two senses, numbered; no part of speech, no dictionary name, escaped.
    assert card.fields["Meaning"] == "1. equipment; facilities<br>2. &lt;arrangements&gt;"


def test_different_from_is_left_for_the_user_and_shown_on_the_back_once_filled():
    # Look-alike kanji, such as 誓う for 暫く: the user's to fill in, never JitenRT's.
    card = make_card(entry(), SENTENCE, 2, "2026-11-12")
    assert card.fields["Different From"] == ""
    assert "Different From" not in FRONT
    shown = BACK[BACK.index("{{#Different From}}"):BACK.index("{{/Different From}}")]
    assert "{{Different From}}" in shown and "Not to be confused with" in shown
    assert BACK.index("{{Meaning}}") < BACK.index("{{#Different From}}") < BACK.index("{{Source}}")


def test_a_note_type_from_1_3_4_gains_different_from(anki):
    anki.models[NOTE_TYPE] = ["Word", "Reading", "Meaning", "Sentence", "Source"]
    anki.templates[NOTE_TYPE] = {"Recognise": {"Front": FRONT, "Back": "old back"}}
    anki.styling[NOTE_TYPE] = OLDER_CARD_CSS[0]
    assert anki.client.ensure_note_type() == "updated"
    assert anki.models[NOTE_TYPE] == list(FIELDS)
    assert anki.templates[NOTE_TYPE]["Recognise"]["Back"] == BACK
    assert anki.styling[NOTE_TYPE] == CARD_CSS
    assert anki.client.ensure_note_type() == ""


def test_the_source_names_the_game_and_the_day():
    from jitenrt.anki import card_source

    assert card_source("Example Quest: The Long Road", "2026-11-12") == "Example Quest: The Long Road · 2026-11-12"
    assert card_source("  Example  Quest  ", "2026-11-12") == "Example Quest · 2026-11-12"
    assert card_source("", "2026-11-12") == "2026-11-12"


def test_a_source_name_can_be_set_and_cleared(home, capsys):
    from jitenrt.cli import _anki_source

    assert _anki_source(None, False) == 0
    assert "Steam's name for it, else its window title" in capsys.readouterr().out
    assert _anki_source("  Example  Quest ", False) == 0
    assert home().get("anki.source") == "Example Quest"
    assert 'Cards name "Example Quest"' in capsys.readouterr().out
    assert _anki_source("   ", False) == 2
    assert home().get("anki.source") == "Example Quest"
    assert _anki_source(None, True) == 0
    assert home().get("anki.source") == ""


def test_one_sense_is_not_numbered():
    single = DictionaryEntry("報酬", "ほうしゅう", ("remuneration",), "Jitendex",
                             senses=(Sense(glosses=("remuneration", "reward", "pay"), tags=("n",)),))
    assert meaning_html(single) == "remuneration; reward; pay"
    # A plain glossary list is the glosses of one meaning.
    plain = DictionaryEntry("報酬", "ほうしゅう", ("remuneration", "reward"), "JMdict")
    assert meaning_html(plain) == "remuneration; reward"


class Dictionaries:
    """A stand-in for DictionaryDatabase.lookup over a few entries."""

    def __init__(self, *entries):
        self.entries = entries

    def lookup(self, text, start=0):
        from jitenrt.models import LookupResult

        found = tuple(item for item in self.entries if item.expression == text)
        return LookupResult(text, text, len(text) if found else 1, found)


def test_existing_cards_get_the_meaning_of_their_word_and_reading(anki, home, capsys):
    from jitenrt.cli import _anki_setup, _anki_update_cards

    # Two cards as 1.3.0 made them, one word the dictionaries do not know.
    anki.models[NOTE_TYPE] = ["Word", "Reading", "Sentence", "Picture", "Source"]
    anki.templates[NOTE_TYPE] = {"Recognise": {"Front": "old", "Back": "old"}}
    for word, reading, sentence in (("生物", "なまもの", "その<b>生物</b>を貸して"), ("謎語", "なぞご", "")):
        anki.notes.append({"deckName": "Default", "modelName": NOTE_TYPE,
                           "fields": {"Word": word, "Reading": reading, "Sentence": sentence, "Picture": "", "Source": ""}})
    _anki_setup("Default", connect=lambda _config: anki.client)
    capsys.readouterr()
    dictionaries = Dictionaries(
        entry("生物", "せいぶつ"),
        DictionaryEntry("生物", "なまもの", (), "Jitendex", senses=(Sense(glosses=("raw food", "perishables")),)),
    )
    assert _anki_update_cards(connect=lambda _config: anki.client, dictionaries=dictionaries) == 0
    assert anki.notes[0]["fields"]["Meaning"] == "raw food; perishables", "the reading picks the entry"
    assert "Meaning" not in anki.notes[1]["fields"] or not anki.notes[1]["fields"]["Meaning"]
    # The retired Picture field is gone from the note type and the cards.
    assert anki.models[NOTE_TYPE] == list(FIELDS)
    assert all("Picture" not in note["fields"] for note in anki.notes)
    out = capsys.readouterr().out
    assert "Filled in the meaning of 1 card." in out and "No dictionary entry for: 謎語" in out
    assert anki.notes[0]["fields"]["Sentence"] == "その<b>生物</b>を 貸[か]して"
    assert "Added furigana to the sentence of 1 card." in out
    assert 'Removed the "Picture" field' in out and "Check Media" in out
    # Run again: nothing left to fill, and a filled meaning is never replaced.
    anki.notes[0]["fields"]["Meaning"] = "my own words"
    _anki_update_cards(connect=lambda _config: anki.client, dictionaries=dictionaries)
    assert anki.notes[0]["fields"]["Meaning"] == "my own words"


def test_the_matched_word_is_bold_and_the_rest_escaped():
    sentence = Sentence(text="a<b>設備を", start=4, pieces=())
    assert sentence_html(sentence, 2) == "a&lt;b&gt;<b>設備</b>を"


def test_readings_go_over_every_word_but_the_one_learnt():
    sentence = Sentence(text="その報酬を受け取った", start=2, pieces=())
    rubies = [Ruby(2, 4, "ほうしゅう"), Ruby(5, 6, "う"), Ruby(7, 8, "と")]
    assert sentence_html(sentence, 2, rubies) == "その<b>報酬</b>を 受[う]け 取[と]った"
    # A reading reaching into the word is dropped, not split.
    assert sentence_html(sentence, 4, [Ruby(4, 6, "x")]) == "その<b>報酬を受</b>け取った"


def test_brackets_in_the_text_are_never_taken_for_a_reading():
    sentence = Sentence(text="[報酬]を", start=1, pieces=())
    assert sentence_html(sentence, 2) == "&#91;<b>報酬</b>&#93;を"


def test_a_sentence_written_before_furigana_gains_them_once():
    old = "手伝ったお礼に<b>設備</b>を貸して&lt;!&gt;"
    updated = with_furigana(old)
    assert updated == " 手伝[てつだ]ったお 礼[れい]に<b>設備</b>を 貸[か]して&lt;!&gt;"
    assert with_furigana(updated) is None
    assert with_furigana("") is None
    # A field the user rewrote is theirs.
    assert with_furigana("手伝<i>った</i>お礼に<b>設備</b>") is None


@pytest.fixture
def home(tmp_path, monkeypatch):
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name))
    from jitenrt.config import Config

    return Config


def answers(*replies):
    queue = list(replies)

    def reader(_prompt):
        if not queue:
            raise EOFError
        return queue.pop(0)

    return reader


def test_the_deck_menu_offers_existing_decks_and_a_new_one(capsys):
    from jitenrt.cli import choose_deck

    assert choose_deck(["Default", "Japanese::Mining"], input_func=answers("2")) == "Japanese::Mining"
    shown = capsys.readouterr().out
    assert "  1. Default\n  2. Japanese::Mining\n  3. A new deck named \"JitenRT\"" in shown
    # Enter takes the current deck, or the new one when there is none.
    assert choose_deck(["Default", "Japanese::Mining"], "Default", input_func=answers("")) == "Default"
    assert choose_deck(["Default"], input_func=answers("")) == "JitenRT"
    assert choose_deck(["Default"], input_func=answers("7", "1")) == "Default"
    assert "Enter a number from 1 to 2." in capsys.readouterr().err
    assert choose_deck(["Default"], input_func=answers()) is None


def test_setup_into_an_existing_deck_turns_the_button_on(anki, home):
    from jitenrt.cli import _anki_setup

    assert _anki_setup(None, connect=lambda _config: anki.client, input_func=answers("2")) == 0
    config = home()
    assert config.get("anki.enabled") is True and config.get("anki.deck") == "Japanese::Mining"
    assert NOTE_TYPE in anki.models
    assert "JitenRT" not in anki.decks, "no deck is made when an existing one is chosen"


def test_setup_can_make_a_new_jitenrt_deck(anki, home):
    from jitenrt.cli import _anki_setup

    assert _anki_setup(None, connect=lambda _config: anki.client, input_func=answers("3")) == 0
    assert "JitenRT" in anki.decks and home().get("anki.deck") == "JitenRT"


def test_setup_with_anki_closed_changes_nothing(home, capsys):
    from jitenrt.cli import _anki_setup

    def closed(_config):
        raise AnkiUnavailable("Anki isn't answering")

    assert _anki_setup(None, connect=closed) == 1
    assert "Anki isn't answering" in capsys.readouterr().err
    assert home().get("anki.enabled") is False


def test_changing_the_deck_by_name_checks_it_exists(anki, home, capsys):
    from jitenrt.cli import _anki_change_deck, _anki_setup

    assert _anki_change_deck("Default", connect=lambda _config: anki.client) == 1
    assert "anki-setup" in capsys.readouterr().err
    _anki_setup("Default", connect=lambda _config: anki.client)
    assert _anki_change_deck("Japanese::Vocab", connect=lambda _config: anki.client) == 1
    refused = capsys.readouterr().err
    assert 'Anki has no deck named "Japanese::Vocab"' in refused and "  Japanese::Mining" in refused
    assert home().get("anki.deck") == "Default"
    assert _anki_change_deck("Japanese::Mining", connect=lambda _config: anki.client) == 0
    assert home().get("anki.deck") == "Japanese::Mining"
    assert "Japanese::Vocab" not in anki.decks


def test_changing_the_deck_from_the_menu(anki, home):
    from jitenrt.cli import _anki_change_deck, _anki_setup

    _anki_setup("Default", connect=lambda _config: anki.client)
    assert _anki_change_deck(None, connect=lambda _config: anki.client, input_func=answers("2")) == 0
    assert home().get("anki.deck") == "Japanese::Mining"


def test_doctor_contacts_nothing_until_setup(home):
    from jitenrt.cli import anki_diagnostic

    def never(_url):
        raise AssertionError("doctor reached for Anki before setup")

    ok, detail = anki_diagnostic(home(), connect=never)
    assert ok and "anki-setup" in detail


def test_doctor_names_a_missing_deck_but_not_a_closed_anki(anki, home):
    from jitenrt.cli import _anki_setup, anki_diagnostic

    _anki_setup("Default", connect=lambda _config: anki.client)
    config = home()
    assert anki_diagnostic(config, connect=lambda _url: anki.client) == (True, 'cards go to "Default" through AnkiConnect')
    anki.decks.remove("Default")
    ok, detail = anki_diagnostic(config, connect=lambda _url: anki.client)
    assert not ok and "anki-change-deck" in detail

    def closed(_url):
        raise AnkiUnavailable("closed")

    assert anki_diagnostic(config, connect=closed)[0] is True

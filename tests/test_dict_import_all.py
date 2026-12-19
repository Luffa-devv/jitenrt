from __future__ import annotations

import json
import zipfile

import pytest

from jitenrt import cli
from jitenrt.dictionaries import inspect_archive


def make_archive(path, title="Test Dictionary", banks=True, index=True):
    with zipfile.ZipFile(path, "w") as bundle:
        if index:
            bundle.writestr(
                "index.json",
                json.dumps({"title": title, "revision": "1", "format": 3}),
            )
        if banks:
            bundle.writestr(
                "term_bank_1.json",
                json.dumps([["犬", "いぬ", "", "", 1, ["dog"], 1, ""]], ensure_ascii=False),
            )
    return path


def make_junk(path):
    path.write_bytes(b"not a zip")
    return path


def test_inspect_reports_what_an_archive_is(tmp_path):
    summary = inspect_archive(make_archive(tmp_path / "good.zip", "Jitendex.org"))

    assert summary.valid is True
    assert summary.title == "Jitendex.org"
    assert summary.revision == "1"
    assert summary.bank_count == 1
    assert summary.problem == ""


@pytest.mark.parametrize(
    "prepare, expected",
    (
        (lambda path: path, "not a file"),
        (make_junk, "not a ZIP archive"),
        (
            lambda path: make_archive(path, index=False),
            "does not contain a Yomitan index.json",
        ),
        (
            lambda path: make_archive(path, banks=False),
            "No term_bank*.json or kanji_bank*.json files were found",
        ),
    ),
)
def test_inspect_explains_why_an_archive_is_unusable(tmp_path, prepare, expected):
    summary = inspect_archive(prepare(tmp_path / "candidate.zip"))

    assert summary.valid is False
    assert expected in summary.problem


def test_import_all_summarises_then_imports_on_yes(tmp_path, monkeypatch, capsys):
    good = make_archive(tmp_path / "good.zip", "Good Dictionary")
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"not a zip")
    imported = []
    monkeypatch.setattr(cli, "_dictionary_import", lambda path, *_, **__: imported.append(path) or 0)

    code = cli._dictionary_import_all(
        chooser=lambda: (good, broken),
        input_func=lambda prompt: "y",
    )

    output = capsys.readouterr().out
    assert code == 0
    assert imported == [good]
    assert "Selected 2 files" in output
    assert "Good Dictionary" in output
    assert "not a ZIP archive" in output
    assert "Imported: 1 of 1" in output


def test_import_all_imports_nothing_on_no(tmp_path, monkeypatch, capsys):
    good = make_archive(tmp_path / "good.zip")
    imported = []
    monkeypatch.setattr(cli, "_dictionary_import", lambda path, *_, **__: imported.append(path) or 0)

    code = cli._dictionary_import_all(
        chooser=lambda: (good,),
        input_func=lambda prompt: "n",
    )

    assert code == 0
    assert imported == []
    assert "Nothing was imported." in capsys.readouterr().out


def test_import_all_never_imports_the_same_file_twice(tmp_path, monkeypatch):
    good = make_archive(tmp_path / "good.zip")
    imported = []
    monkeypatch.setattr(cli, "_dictionary_import", lambda path, *_, **__: imported.append(path) or 0)

    cli._dictionary_import_all(chooser=lambda: (good, good), assume_yes=True)

    assert imported == [good]


def test_import_all_fails_when_nothing_is_a_dictionary(tmp_path, capsys):
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"not a zip")

    code = cli._dictionary_import_all(chooser=lambda: (broken,))

    assert code == 1
    assert "None of the selected files" in capsys.readouterr().err


def test_cancelling_the_chooser_is_not_an_error(capsys):
    code = cli._dictionary_import_all(chooser=lambda: ())

    assert code == 0
    assert "No dictionary archives were selected." in capsys.readouterr().out


def test_a_failed_import_is_reported_and_changes_the_exit_code(tmp_path, monkeypatch, capsys):
    first = make_archive(tmp_path / "a.zip", "A")
    second = make_archive(tmp_path / "b.zip", "B")
    monkeypatch.setattr(cli, "_dictionary_import", lambda path, *_, **__: 0 if path == first else 1)

    code = cli._dictionary_import_all(chooser=lambda: (first, second), assume_yes=True)

    captured = capsys.readouterr()
    assert code == 1
    assert "Imported: 1 of 2" in captured.out
    assert "Failed:   1" in captured.err


def test_explicit_paths_skip_the_chooser(tmp_path, monkeypatch):
    good = make_archive(tmp_path / "good.zip")
    imported = []
    monkeypatch.setattr(cli, "_dictionary_import", lambda path, *_, **__: imported.append(path) or 0)

    def refuse():
        raise AssertionError("the chooser must not open when paths are given")

    cli._dictionary_import_all([good], assume_yes=True, chooser=refuse)

    assert imported == [good]


def test_the_command_is_registered_and_reaches_the_handler(tmp_path, monkeypatch):
    good = make_archive(tmp_path / "good.zip")
    seen = {}
    monkeypatch.setattr(
        cli,
        "_dictionary_import_all",
        lambda archives, yes: seen.update(archives=archives, yes=yes) or 0,
    )

    assert cli.main(["dict-import-all", str(good), "--yes"]) == 0
    assert seen == {"archives": [good], "yes": True}

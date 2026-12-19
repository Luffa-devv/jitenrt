from __future__ import annotations

import io
from pathlib import Path

import pytest

from jitenrt import APP_SLUG
from jitenrt.config import Config
from jitenrt.installation import (
    InstallationError,
    InstallationPaths,
    _remove_owned_directory,
    choose_trigger_key,
    persistent_installation_targets,
    run_install,
    run_uninstall,
)


def answers(*values):
    replies = iter(values)

    def reply(_prompt):
        value = next(replies)
        if isinstance(value, BaseException):
            raise value
        return value

    return reply


def paths_under(tmp_path: Path) -> InstallationPaths:
    return InstallationPaths(
        tmp_path / "config" / APP_SLUG,
        tmp_path / "data" / APP_SLUG,
        tmp_path / "cache" / APP_SLUG,
        tmp_path / "state" / APP_SLUG,
    )


def resolve(text):
    """Stands in for cli.resolve_trigger_key, which needs GTK."""

    return {"F13": ("F13", None)}.get(text, (None, "types text"))


def install(paths, *replies, imports=None, doctor=0, output=None, error=None):
    return run_install(
        paths=paths,
        import_dictionaries=lambda language: (
            imports.append(language) if imports is not None else None
        ) or 0,
        run_doctor=lambda: doctor,
        resolve_key=resolve,
        command="/apps/JitenRT.AppImage",
        input_func=answers(*replies),
        stdout=output or io.StringIO(),
        stderr=error or io.StringIO(),
    )


def test_cache_and_log_alone_do_not_block_first_time_install(tmp_path):
    paths = paths_under(tmp_path)
    for directory in (paths.cache_dir, paths.state_dir):
        directory.mkdir(parents=True)
        (directory / "file").write_text("x")

    assert persistent_installation_targets(paths) == ()


@pytest.mark.parametrize("where", ["config", "data"])
def test_an_existing_install_exits_before_any_prompt(tmp_path, where):
    paths = paths_under(tmp_path)
    folder = paths.config_dir if where == "config" else paths.data_dir
    folder.mkdir(parents=True)
    (folder / "file").write_text("{}")
    error = io.StringIO()

    status = run_install(
        paths=paths,
        import_dictionaries=lambda: pytest.fail("imported"),
        run_doctor=lambda: pytest.fail("ran doctor"),
        resolve_key=resolve,
        input_func=lambda _prompt: pytest.fail("installer prompted despite existing state"),
        stdout=io.StringIO(),
        stderr=error,
    )

    assert status == 1
    assert "already set up" in error.getvalue()
    assert "uninstall" in error.getvalue()


def test_install_defaults_to_left_shift_imports_until_done_and_writes_marker(tmp_path):
    paths = paths_under(tmp_path)
    imports = []
    output = io.StringIO()

    status = install(paths, "", "", "yes", "yes", "no", imports=imports, output=output)

    assert status == 0
    assert imports == ["ja", "ja"]
    assert Config(paths.config_file).get("live.trigger_key") == "Shift_L"
    assert Config(paths.config_file).get("language") == "ja"
    assert paths.marker.is_file()
    rendered = output.getvalue()
    assert "1. Left Shift  (default)" in rendered
    assert "Trigger key: Left Shift" in rendered
    assert "/apps/JitenRT.AppImage start" in rendered
    assert "is set up." in rendered


def test_install_takes_a_menu_number_or_a_keysym_and_asks_again_after_a_bad_one(tmp_path):
    error = io.StringIO()
    key = choose_trigger_key(
        resolve, input_func=answers("w", "9", "F13"), output=io.StringIO(), error=error
    )
    assert key == "F13"
    assert "Cannot use w: types text." in error.getvalue()
    assert "Enter a number from 1 to 6" in error.getvalue()

    paths = paths_under(tmp_path)
    assert install(paths, "", "4", "no") == 0
    assert Config(paths.config_file).get("live.trigger_key") == "Control_R"


def test_chinese_chosen_at_install_is_saved_and_its_dictionaries_imported(tmp_path):
    paths = paths_under(tmp_path)
    imports = []
    output = io.StringIO()
    error = io.StringIO()

    assert install(paths, "7", "chinese", "", "yes", "no", imports=imports, output=output, error=error) == 0
    assert "Enter a number from 1 to 2." in error.getvalue()
    assert "Language: Chinese (simplified)" in output.getvalue()
    assert "Chinese (simplified) Yomitan dictionary" in output.getvalue()
    assert imports == ["zh"]
    assert Config(paths.config_file).get("language") == "zh"


def test_install_without_dictionaries_still_completes(tmp_path):
    paths = paths_under(tmp_path)
    imports = []
    output = io.StringIO()

    assert install(paths, "", "", "no", imports=imports, output=output) == 0
    assert imports == []
    assert "Dictionary import was skipped." in output.getvalue()
    assert "dict-import-all" in output.getvalue()


def test_doctor_problems_are_reported_but_the_install_stands(tmp_path):
    paths = paths_under(tmp_path)
    error = io.StringIO()

    assert install(paths, "", "", "no", doctor=1, error=error) == 1
    assert "doctor reported problems" in error.getvalue()
    assert paths.marker.is_file()


def test_a_cancelled_install_writes_no_configuration(tmp_path):
    paths = paths_under(tmp_path)

    assert install(paths, "", "", EOFError()) == 130
    assert not paths.config_file.exists()
    assert not paths.marker.exists()


def test_the_file_chooser_without_a_display_fails_instead_of_crashing(tmp_path):
    import os
    import subprocess
    import sys

    pytest.importorskip("gi")
    script = (
        "from jitenrt.installation import InstallationError, select_dictionary_archives\n"
        "try:\n"
        "    select_dictionary_archives()\n"
        "except InstallationError as exc:\n"
        "    print(exc)\n"
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE")
    }
    env["XDG_RUNTIME_DIR"] = str(tmp_path)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    result = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert "no display" in result.stdout


def _populate(paths):
    for directory in paths.owned:
        directory.mkdir(parents=True)
        (directory / "owned").write_text("data")


def test_uninstall_stops_the_service_then_removes_all_four_folders(tmp_path):
    paths = paths_under(tmp_path)
    _populate(paths)
    order = []

    status = run_uninstall(
        paths=paths,
        stop_service=lambda: order.append([d.exists() for d in paths.owned]) or True,
        input_func=answers("yes"),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )

    assert status == 0
    assert order == [[True, True, True, True]]
    assert not any(directory.exists() for directory in paths.owned)


def test_uninstall_keeps_everything_when_the_service_will_not_stop(tmp_path):
    paths = paths_under(tmp_path)
    _populate(paths)

    def refuse():
        raise InstallationError("the running JitenRT could not be stopped")

    status = run_uninstall(
        paths=paths,
        stop_service=refuse,
        input_func=answers("yes"),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )

    assert status == 1
    assert all(directory.exists() for directory in paths.owned)


def test_uninstall_asks_first_and_does_nothing_on_no(tmp_path):
    paths = paths_under(tmp_path)
    _populate(paths)

    status = run_uninstall(
        paths=paths,
        stop_service=lambda: pytest.fail("stopped"),
        input_func=answers(""),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )

    assert status == 0
    assert all(directory.exists() for directory in paths.owned)


def test_uninstall_with_nothing_installed_says_so(tmp_path, monkeypatch):
    monkeypatch.delenv("APPIMAGE", raising=False)
    output = io.StringIO()

    status = run_uninstall(
        paths=paths_under(tmp_path),
        input_func=lambda _prompt: pytest.fail("prompted"),
        stdout=output,
        stderr=io.StringIO(),
    )

    assert status == 0
    assert "was found" in output.getvalue()


def test_uninstall_can_schedule_running_appimage_removal(tmp_path, monkeypatch):
    paths = paths_under(tmp_path)
    paths.cache_dir.mkdir(parents=True)
    executable = tmp_path / "JitenRT.AppImage"
    executable.write_bytes(b"AppImage")
    scheduled = []
    monkeypatch.setenv("APPIMAGE", str(executable))

    status = run_uninstall(
        paths=paths,
        stop_service=lambda: False,
        schedule_delete=scheduled.append,
        input_func=answers("yes", "yes"),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )

    assert status == 0
    assert scheduled == [executable.resolve()]


def test_recursive_removal_refuses_broad_or_misnamed_targets(tmp_path):
    with pytest.raises(InstallationError, match="unsafe uninstall target"):
        _remove_owned_directory(tmp_path / "not-jitenocr")


def test_recursive_removal_never_touches_jitenocr_data(tmp_path):
    # JitenRT runs beside JitenOCR; its uninstall must refuse JitenOCR's folders.
    target = tmp_path / "jitenocr"
    target.mkdir()
    with pytest.raises(InstallationError, match="unsafe uninstall target"):
        _remove_owned_directory(target)
    assert target.exists()

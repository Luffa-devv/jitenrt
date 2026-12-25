from __future__ import annotations

import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from jitenrt import APP_SLUG
from jitenrt.cli import (
    _format_import_progress,
    build_parser,
    live_trigger_diagnostic,
    main,
    resolve_trigger_key,
)
from jitenrt.config import Config
from jitenrt.dictionaries import DictionaryDatabase, ImportProgress
from jitenrt.installation import InstallationPaths


def _install_marker(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    marker = InstallationPaths.current().marker
    marker.parent.mkdir(parents=True)
    marker.write_text("{}", encoding="utf-8")


def test_no_arguments_before_install_points_to_install(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("APPIMAGE", raising=False)

    assert main([]) == 1
    error = capsys.readouterr().err
    assert f"{APP_SLUG} install" in error


def test_no_arguments_after_install_prints_help_without_starting_anything(
    tmp_path, monkeypatch, capsys
):
    _install_marker(tmp_path, monkeypatch)
    monkeypatch.setattr("jitenrt.cli._launch_service", lambda: pytest.fail("launched"))

    assert main([]) == 0
    output = capsys.readouterr().out
    assert f"usage: {APP_SLUG}" in output
    for command in ("start", "stop", "shortcut", "dict-import-all"):
        assert command in output


def test_the_appimage_names_itself_in_the_install_hint(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("APPIMAGE", "/home/me/Apps/JitenRT 1.0.0.AppImage")

    main([])
    assert "'/home/me/Apps/JitenRT 1.0.0.AppImage' install" in capsys.readouterr().err


def test_start_before_install_refuses_and_launches_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr("jitenrt.cli._launch_service", lambda: pytest.fail("launched"))

    assert main(["start"]) == 1
    assert "install" in capsys.readouterr().err


def test_start_reports_a_service_that_never_came_up(tmp_path, monkeypatch, capsys):
    _install_marker(tmp_path, monkeypatch)
    monkeypatch.setattr("jitenrt.cli.service_running", lambda: False)
    monkeypatch.setattr("jitenrt.cli._launch_service", lambda: False)
    monkeypatch.setattr("jitenrt.cli._forward", lambda _arguments: pytest.fail("forwarded"))

    assert main(["start"]) == 1
    assert "could not start" in capsys.readouterr().err


def test_start_hands_over_to_a_running_service(tmp_path, monkeypatch):
    _install_marker(tmp_path, monkeypatch)
    forwarded = []
    monkeypatch.setattr("jitenrt.cli.service_running", lambda: True)
    monkeypatch.setattr("jitenrt.cli._launch_service", lambda: pytest.fail("launched"))
    monkeypatch.setattr("jitenrt.cli._forward", lambda arguments: forwarded.append(arguments) or 0)

    assert main(["start"]) == 0
    assert forwarded == [["start"]]


# The environment `start` runs in from the AppImage: what AppRun set, around
# the user's own. /tmp/.mount_JitenRaaeYU9 goes away when `start` exits.
MOUNT = "/tmp/.mount_JitenRaaeYU9"
APPIMAGE_ENVIRONMENT = {
    "HOME": "/home/me",
    "DISPLAY": ":0",
    "WAYLAND_DISPLAY": "wayland-0",
    "APPIMAGE": "/home/me/AppImage/JitenRT.AppImage",
    "APPDIR": MOUNT,
    "PATH": f"{MOUNT}/usr/bin:/usr/local/bin:/usr/bin",
    "LD_LIBRARY_PATH": f"{MOUNT}/usr/lib:{MOUNT}/usr/lib/x86_64-linux-gnu:{MOUNT}/lib/x86_64-linux-gnu",
    "XDG_DATA_DIRS": f"{MOUNT}/usr/share:/usr/local/share:/usr/share",
    "PYTHONHOME": f"{MOUNT}/usr",
    "PYTHONNOUSERSITE": "1",
    "PYTHONPATH": f"{MOUNT}/usr/lib/jitenrt/python",
    "GI_TYPELIB_PATH": f"{MOUNT}/usr/lib/x86_64-linux-gnu/girepository-1.0",
    "GST_REGISTRY": "/home/me/.cache/jitenrt/gstreamer-registry.bin",
    "JITENRT_RESOURCE_ROOT": f"{MOUNT}/usr/share/jitenrt",
}


def test_the_service_s_appimage_inherits_nothing_from_this_mount():
    from jitenrt.cli import _service_environment

    clean = _service_environment(APPIMAGE_ENVIRONMENT)
    # Above all LD_LIBRARY_PATH: through it the service's AppImage runtime
    # loaded libz from this mount, and died of SIGBUS once it was gone.
    assert "LD_LIBRARY_PATH" not in clean
    assert not any(MOUNT in value for value in clean.values()), clean
    assert clean["PATH"] == "/usr/local/bin:/usr/bin"
    assert clean["XDG_DATA_DIRS"] == "/usr/local/share:/usr/share"
    for name in ("APPDIR", "PYTHONHOME", "PYTHONNOUSERSITE", "PYTHONPATH", "GST_REGISTRY"):
        assert name not in clean
    # The user's own environment is untouched.
    assert clean["HOME"] == "/home/me" and clean["DISPLAY"] == ":0" and clean["WAYLAND_DISPLAY"] == "wayland-0"


def test_a_library_path_of_the_user_s_own_survives():
    from jitenrt.cli import _service_environment

    environment = dict(APPIMAGE_ENVIRONMENT)
    environment["LD_LIBRARY_PATH"] += ":/opt/vendor/lib"
    # A directory merely named like the mount is not inside it.
    environment["PATH"] = f"{MOUNT}/usr/bin:{MOUNT}-other/bin:/usr/bin"
    clean = _service_environment(environment)
    assert clean["LD_LIBRARY_PATH"] == "/opt/vendor/lib"
    assert clean["PATH"] == f"{MOUNT}-other/bin:/usr/bin"


def test_start_launches_the_appimage_with_the_clean_environment(tmp_path, monkeypatch):
    from jitenrt import cli

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    for name, value in APPIMAGE_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    launched = []

    class Process:
        def poll(self):
            return None

    def popen(command, **options):
        launched.append((command, options))
        return Process()

    monkeypatch.setattr(cli.subprocess, "Popen", popen)
    monkeypatch.setattr(cli, "service_running", lambda: True)
    assert cli._launch_service(timeout=1) is True
    (command, options), = launched
    assert command == ["/home/me/AppImage/JitenRT.AppImage", "--service"]
    assert options["start_new_session"] is True
    assert "LD_LIBRARY_PATH" not in options["env"]
    assert not any(MOUNT in value for value in options["env"].values())


def test_from_source_the_service_keeps_the_environment(tmp_path, monkeypatch):
    from jitenrt import cli

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.delenv("APPIMAGE", raising=False)
    launched = []

    class Process:
        def poll(self):
            return None

    monkeypatch.setattr(cli.subprocess, "Popen", lambda command, **options: launched.append(options) or Process())
    monkeypatch.setattr(cli, "service_running", lambda: True)
    cli._launch_service(timeout=1)
    assert launched[0]["env"] is None


def test_stop_and_live_region_without_a_service_start_nothing(monkeypatch, capsys):
    monkeypatch.setattr("jitenrt.cli.service_running", lambda: False)
    monkeypatch.setattr("jitenrt.cli._forward", lambda _arguments: pytest.fail("forwarded"))

    assert main(["stop"]) == 0
    assert "not running" in capsys.readouterr().out
    assert main(["live-region", "--delay", "1"]) == 1
    assert "start" in capsys.readouterr().err


def test_live_region_forwards_its_own_arguments(monkeypatch):
    forwarded = []
    monkeypatch.setattr("jitenrt.cli.service_running", lambda: True)
    monkeypatch.setattr("jitenrt.cli._forward", lambda arguments: forwarded.append(arguments) or 0)

    assert main(["live-region", "--delay", "2"]) == 0
    assert forwarded == [["live-region", "--delay", "2"]]


@pytest.fixture
def monitor_choice(tmp_path, monkeypatch):
    """Installed on a portal session, with a monitor already picked."""

    _install_marker(tmp_path, monkeypatch)
    monkeypatch.setattr("jitenrt.cli._display_usable", lambda report: True)
    monkeypatch.setattr("jitenrt.cli.capture_backend_name", lambda _config: "portal")
    Config().set("capture.restore_token", "old choice")
    Config().set("live.trigger_key", "Control_R")


def test_change_monitor_without_a_service_waits_for_the_next_start(
    monitor_choice, monkeypatch, capsys
):
    monkeypatch.setattr("jitenrt.cli.service_running", lambda: False)
    monkeypatch.setattr("jitenrt.cli._launch_service", lambda: pytest.fail("launched"))

    assert main(["change-monitor"]) == 0
    assert "next start" in capsys.readouterr().out
    assert Config().get("capture.restore_token") == ""
    assert Config().get("live.trigger_key") == "Control_R"


def test_change_monitor_clears_the_choice_between_stop_and_start(monitor_choice, monkeypatch):
    running = [True]
    seen = []

    def record(command):
        seen.append((command, Config().get("capture.restore_token")))
        running[0] = command == "start"
        return 0

    def run(command, **_options):
        return subprocess.CompletedProcess(command, record(command[-1]))

    monkeypatch.setattr("jitenrt.cli.service_running", lambda: running[0])
    monkeypatch.setattr("jitenrt.cli._launch_service", lambda: True)
    monkeypatch.setattr("jitenrt.cli.subprocess.run", run)
    monkeypatch.setattr("jitenrt.cli._forward", lambda arguments: record(arguments[0]))

    assert main(["change-monitor"]) == 0
    assert seen == [("stop", "old choice"), ("start", "")]


def test_change_monitor_keeps_the_choice_when_the_service_does_not_stop(
    monitor_choice, monkeypatch, capsys
):
    monkeypatch.setattr("jitenrt.cli.service_running", lambda: True)
    monkeypatch.setattr(
        "jitenrt.cli.subprocess.run",
        lambda command, **_options: subprocess.CompletedProcess(command, 1),
    )

    assert main(["change-monitor"]) == 1
    assert "did not stop" in capsys.readouterr().err
    assert Config().get("capture.restore_token") == "old choice"


def test_change_monitor_has_nothing_to_choose_on_x11(monitor_choice, monkeypatch, capsys):
    monkeypatch.setattr("jitenrt.cli.capture_backend_name", lambda _config: "x11")
    monkeypatch.setattr("jitenrt.cli._forward", lambda _arguments: pytest.fail("forwarded"))

    assert main(["change-monitor"]) == 0
    assert "pointer" in capsys.readouterr().out


def test_one_off_scan_commands_are_gone():
    commands = build_parser()._subparsers._group_actions[0].choices
    for removed in ("scan", "scan-mode", "mangaocr-prepare"):
        assert removed not in commands


def test_shortcut_sets_the_trigger_key_by_keysym_or_label(tmp_path, monkeypatch, capsys):
    pytest.importorskip("gi")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr("jitenrt.cli.service_running", lambda: False)

    assert main(["shortcut"]) == 0
    assert "Trigger key: Left Shift (Shift_L)" in capsys.readouterr().out
    assert main(["shortcut", "Control_R"]) == 0
    assert Config().get("live.trigger_key") == "Control_R"
    assert main(["shortcut", "left alt"]) == 0
    assert Config().get("live.trigger_key") == "Alt_L"
    assert "Trigger key: Left Alt (Alt_L)" in capsys.readouterr().out


def test_shortcut_refuses_keys_that_type_or_do_not_exist(tmp_path, monkeypatch, capsys):
    pytest.importorskip("gi")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    for key in ("w", "space", "Super_L", "NoSuchKey"):
        assert main(["shortcut", key]) == 2
    error = capsys.readouterr().err
    assert "types text" in error and "not an X keysym" in error
    assert Config().get("live.trigger_key") == "Shift_L"


def test_resolve_trigger_key_accepts_keys_that_type_nothing():
    pytest.importorskip("gi")
    assert resolve_trigger_key("Right Shift") == ("Shift_R", None)
    assert resolve_trigger_key("F13") == ("F13", None)


def test_dictionary_list_empty(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert main(["dict-list"]) == 0
    assert "No Japanese dictionaries imported" in capsys.readouterr().out


def test_dictionary_remove_uses_listed_numeric_id(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    archive = tmp_path / "kanji.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(
            "index.json",
            json.dumps({"title": "Removable Kanji", "revision": "1", "format": 3}),
        )
        bundle.writestr(
            "kanji_bank_1.json",
            json.dumps([["字", "ジ", "あざ", "", ["character"], {}]], ensure_ascii=False),
        )
    database = DictionaryDatabase()
    installed = database.import_yomitan(archive)

    assert main(["dict-remove", str(installed.id)]) == 0
    output = capsys.readouterr().out
    assert f"Removed dictionary {installed.id}: Removable Kanji" in output
    assert database.list_dictionaries() == ()


def test_dictionary_remove_reports_unknown_id(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))

    assert main(["dict-remove", "999"]) == 1
    assert "Dictionary ID 999 was not found" in capsys.readouterr().err


def test_ocr_file_arguments():
    parsed = build_parser().parse_args(["ocr-file", "sample.png", "--json"])
    assert parsed.command == "ocr-file"
    assert parsed.image == Path("sample.png")
    assert parsed.json is True


def test_removed_dictionary_window_command_is_not_available():
    commands = build_parser()._subparsers._group_actions[0].choices
    assert "dictionaries" not in commands


def test_hover_backdrop_cli_persists_mode(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr("jitenrt.cli.service_running", lambda: False)

    assert main(["hover-backdrop", "translucent"]) == 0
    assert Config().get("overlay.hover_backdrop") == "translucent"
    output = capsys.readouterr().out
    assert "Hover backdrop: translucent" in output
    assert "Available options:" in output
    for mode in ("off", "translucent", "binarized"):
        assert mode in output
    assert f"{APP_SLUG} hover-backdrop <off|translucent|binarized>" in output


def test_hover_backdrop_cli_accepts_all_modes():
    parser = build_parser()

    for mode in ("off", "translucent", "binarized"):
        parsed = parser.parse_args(["hover-backdrop", mode])
        assert parsed.command == "hover-backdrop"
        assert parsed.mode == mode


def test_dictionary_progress_line_includes_bank_counts_entries_rate_and_time():
    progress = ImportProgress(
        phase="importing",
        elapsed=2.5,
        title="Jitendex",
        action="replaced",
        bank_index=3,
        bank_count=44,
        processed_entries=20_100,
        stored_entries=20_000,
        skipped_entries=100,
    )

    line = _format_import_progress(progress)
    assert "bank 3/44" in line
    assert "20,100 read" in line
    assert "20,000 stored" in line
    assert "/s" in line
    assert "2.5s" in line


def test_cli_exposes_first_time_install_and_full_uninstall():
    parser = build_parser()

    assert parser.parse_args(["install"]).command == "install"
    assert parser.parse_args(["uninstall"]).command == "uninstall"


def test_live_trigger_diagnostic_reports_libraries_and_displays(tmp_path, monkeypatch):
    config = Config(tmp_path / "config.json")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr("jitenrt.displays.gamescope_displays", lambda: ())

    ok, detail = live_trigger_diagnostic(config, load_library=lambda name: object())
    assert ok and detail == "Shift_L on :0 (desktop)"

    ok, detail = live_trigger_diagnostic(
        config, load_library=lambda name: None if name == "Xi" else object()
    )
    assert not ok and "libXi not found" in detail

    monkeypatch.delenv("DISPLAY")
    ok, detail = live_trigger_diagnostic(config, load_library=lambda name: object())
    assert not ok and "no X display" in detail

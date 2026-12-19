from __future__ import annotations

import json

from jitenrt.config import Config


def test_config_merges_defaults_and_persists(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"ocr": {"confidence": 0.7}}), encoding="utf-8")
    config = Config(path)
    assert config.get("ocr.confidence") == 0.7
    # MeikiOCR, which falls back to MangaOCR, then PaddleOCR, without its models.
    assert config.get("ocr.backend") == "meiki"
    assert config.get("language") == "ja"
    assert config.get("live.trigger_key") == "Shift_L"
    assert config.get("capture.backend") == "auto"
    assert config.get("shortcut") is None
    assert config.get("overlay.hover_backdrop") == "binarized"

    config.set("capture.restore_token", "token-123")
    loaded = Config(path)
    assert loaded.get("capture.restore_token") == "token-123"


def test_legacy_config_migrates_the_stale_paddle_default(tmp_path):
    """0.2.x wrote the old default into every saved file, so it must move."""

    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"ocr": {"backend": "paddle", "confidence": 0.7}}), encoding="utf-8"
    )
    config = Config(path)
    # Through "auto", itself the stale default before version 3.
    assert config.get("ocr.backend") == "meiki"
    # Migration must not disturb unrelated settings.
    assert config.get("ocr.confidence") == 0.7
    assert config.get("config_version") == 3


def test_backend_chosen_after_upgrading_is_preserved(tmp_path):
    """A versioned file records a deliberate choice and must not be rewritten."""

    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"config_version": 1, "ocr": {"backend": "paddle"}}),
        encoding="utf-8",
    )
    assert Config(path).get("ocr.backend") == "paddle"


def test_the_old_split_cap_frozen_into_a_saved_file_moves_to_8(tmp_path):
    """Every save wrote the whole dictionary, so a 1.0.0 install holds 12."""

    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"config_version": 1, "ocr": {"manga_split_aspect": 12.0, "backend": "paddle"}}),
        encoding="utf-8",
    )
    config = Config(path)
    assert config.get("ocr.manga_split_aspect") == 8.0
    # Only the steps for version 1 files ran: a version-1 "paddle" was chosen.
    assert config.get("ocr.backend") == "paddle"
    assert config.get("config_version") == 3


def test_the_old_auto_default_frozen_into_a_saved_file_moves_to_meiki(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"config_version": 2, "ocr": {"backend": "auto"}}), encoding="utf-8")
    assert Config(path).get("ocr.backend") == "meiki"
    path.write_text(json.dumps({"config_version": 3, "ocr": {"backend": "auto"}}), encoding="utf-8")
    assert Config(path).get("ocr.backend") == "auto"


def test_a_split_cap_chosen_by_hand_is_kept(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"config_version": 1, "ocr": {"manga_split_aspect": 10.0}}), encoding="utf-8")
    assert Config(path).get("ocr.manga_split_aspect") == 10.0
    path.write_text(json.dumps({"config_version": 2, "ocr": {"manga_split_aspect": 12.0}}), encoding="utf-8")
    assert Config(path).get("ocr.manga_split_aspect") == 12.0


def test_migration_leaves_other_legacy_backends_alone(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"ocr": {"backend": "tesseract"}}), encoding="utf-8")
    assert Config(path).get("ocr.backend") == "tesseract"


def test_debug_is_off_by_default(tmp_path):
    """Diagnostics must never be on unless asked for."""

    from jitenrt.debugging import DebugLog, configured_level

    config = Config(tmp_path / "config.json")
    assert configured_level(config) == 0
    assert DebugLog.from_config(config).enabled() is False


def test_debug_level_persists_and_selects_a_log(tmp_path):
    from jitenrt.debugging import DebugLog, log_path

    path = tmp_path / "config.json"
    config = Config(path)
    config.set("debug.level", 1)
    reloaded = Config(path)
    assert reloaded.get("debug.level") == 1
    assert DebugLog.from_config(reloaded).enabled() is True
    assert log_path(reloaded).name == "debug.log"


def test_a_custom_log_path_is_honoured(tmp_path):
    from jitenrt.debugging import log_path

    config = Config(tmp_path / "config.json")
    config.set("debug.log_path", str(tmp_path / "elsewhere.log"), save=False)
    assert log_path(config) == tmp_path / "elsewhere.log"


def test_logging_never_raises_when_the_destination_is_unusable(tmp_path):
    """A diagnostic that breaks a scan is worse than no diagnostic."""

    from jitenrt.debugging import DebugLog

    blocked = tmp_path / "a-file"
    blocked.write_text("not a directory", encoding="utf-8")
    log = DebugLog(1, blocked / "nested" / "debug.log")
    log.write("this must not raise")


def test_a_disabled_log_writes_nothing(tmp_path):
    from jitenrt.debugging import DebugLog

    destination = tmp_path / "debug.log"
    DebugLog(0, destination).write("should not appear")
    assert not destination.exists()

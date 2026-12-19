"""First-time setup, and removal of JitenRT's config, data, cache and state folders."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, TextIO

from . import APP_NAME, APP_SLUG, __version__
from .config import Config, cache_home, config_home, data_home, state_home
from .language import DEFAULT_LANGUAGE, LANGUAGE_NAMES, language_code, language_name
from .trigger import DEFAULT_TRIGGER_KEY, TRIGGER_KEYS, key_label


class InstallationError(RuntimeError):
    pass


class InstallationCancelled(InstallationError):
    pass


@dataclass(frozen=True)
class InstallationPaths:
    config_dir: Path
    data_dir: Path
    cache_dir: Path
    state_dir: Path

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.json"

    @property
    def marker(self) -> Path:
        return self.config_dir / "installation.json"

    @property
    def owned(self) -> tuple[Path, ...]:
        return (self.config_dir, self.data_dir, self.cache_dir, self.state_dir)

    @classmethod
    def current(cls) -> "InstallationPaths":
        return cls(config_home(), data_home(), cache_home(), state_home())


def _print(message: str = "", *, stream: TextIO) -> None:
    print(message, file=stream)


def ask_yes_no(
    prompt: str,
    *,
    default: bool = False,
    input_func: Callable[[str], str] | None = None,
) -> bool:
    reader = input if input_func is None else input_func
    suffix = " [Y/n] " if default else " [y/N] "
    while True:
        try:
            answer = reader(prompt + suffix).strip().casefold()
        except (EOFError, KeyboardInterrupt) as exc:
            raise InstallationCancelled("Installation cancelled.") from exc
        if not answer:
            return default
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        print("Please answer yes or no.", file=sys.stderr)


def choose_language(
    *,
    input_func: Callable[[str], str] | None = None,
    output: TextIO | None = None,
    error: TextIO | None = None,
) -> str:
    """Ask which language to read: a number from the menu, or its name."""

    stream = sys.stdout if output is None else output
    error_stream = sys.stderr if error is None else error
    reader = input if input_func is None else input_func
    codes = list(LANGUAGE_NAMES)
    default = codes.index(DEFAULT_LANGUAGE) + 1
    _print("", stream=stream)
    _print("Choose the language to read. It can be changed later with 'language'.", stream=stream)
    for number, code in enumerate(codes, 1):
        suffix = "  (default)" if number == default else ""
        _print(f"  {number}. {LANGUAGE_NAMES[code]}{suffix}", stream=stream)
    while True:
        try:
            answer = reader(f"Language [1-{len(codes)}, default {default}]: ").strip()
        except (EOFError, KeyboardInterrupt) as exc:
            raise InstallationCancelled("Installation cancelled.") from exc
        if not answer:
            code = DEFAULT_LANGUAGE
        elif answer.isdigit() and 1 <= int(answer) <= len(codes):
            code = codes[int(answer) - 1]
        elif language_code(answer):
            code = language_code(answer)
        else:
            _print(f"Enter a number from 1 to {len(codes)}.", stream=error_stream)
            continue
        _print(f"Language: {language_name(code)}", stream=stream)
        return code


def choose_trigger_key(
    resolve: Callable[[str], tuple[str | None, str | None]],
    *,
    input_func: Callable[[str], str] | None = None,
    output: TextIO | None = None,
    error: TextIO | None = None,
) -> str:
    """Ask for the trigger key: a number from the menu, or a keysym name."""

    stream = sys.stdout if output is None else output
    error_stream = sys.stderr if error is None else error
    reader = input if input_func is None else input_func
    keys = list(TRIGGER_KEYS)
    default = keys.index(DEFAULT_TRIGGER_KEY) + 1
    _print("", stream=stream)
    _print("Choose the trigger key. Hold it alone over a game to read the screen;", stream=stream)
    _print("pressed with another key or a mouse button it does nothing.", stream=stream)
    for number, key in enumerate(keys, 1):
        suffix = "  (default)" if number == default else ""
        _print(f"  {number}. {TRIGGER_KEYS[key]}{suffix}", stream=stream)
    _print("  Or type another key's X keysym name, such as F13.", stream=stream)
    while True:
        try:
            answer = reader(f"Trigger key [1-{len(keys)}, default {default}]: ").strip()
        except (EOFError, KeyboardInterrupt) as exc:
            raise InstallationCancelled("Installation cancelled.") from exc
        if not answer:
            key = DEFAULT_TRIGGER_KEY
        elif answer.isdigit():
            if not 1 <= int(answer) <= len(keys):
                _print(f"Enter a number from 1 to {len(keys)}, or a keysym name.", stream=error_stream)
                continue
            key = keys[int(answer) - 1]
        else:
            key, problem = resolve(answer)
            if key is None:
                _print(f"Cannot use {answer}: {problem}.", stream=error_stream)
                continue
        _print(f"Trigger key: {key_label(key)}", stream=stream)
        return key


def _directory_has_contents(path: Path) -> bool:
    if path.is_symlink():
        return True
    if not path.exists():
        return False
    if not path.is_dir():
        return True
    try:
        return next(path.iterdir(), None) is not None
    except OSError:
        return True


def persistent_installation_targets(paths: InstallationPaths) -> tuple[Path, ...]:
    """Existing config and data that a fresh install would collide with.
    Cache and state are left out: AppRun may create the cache before any command runs."""

    return tuple(
        path
        for path in (paths.config_dir, paths.data_dir)
        if _directory_has_contents(path)
    )


def select_dictionary_archives() -> tuple[Path, ...]:
    """Open a transient GTK/portal file chooser and return local ZIP paths."""

    from .display_check import check_display

    # Before importing Gtk, which connects to the display.
    display = check_display()
    if not display.usable:
        raise InstallationError(display.detail)
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Gdk", "4.0")
        from gi.repository import Gdk, Gio, GLib, Gtk
    except Exception as exc:
        raise InstallationError(f"The dictionary file chooser is unavailable: {exc}") from exc

    Gtk.init()
    # Without a display (such as over SSH), GTK crashes opening the dialog.
    if Gdk.Display.get_default() is None:
        raise InstallationError(
            "there is no display to show it on. Pass the ZIP files instead: "
            "dict-import-all FILE.zip ..."
        )
    selected: list[Path] = []
    errors: list[Exception] = []

    if hasattr(Gtk, "FileDialog"):
        loop = GLib.MainLoop()
        dialog = Gtk.FileDialog(title="Select Yomitan dictionary ZIPs")
        file_filter = Gtk.FileFilter()
        file_filter.set_name("Yomitan dictionaries (*.zip)")
        file_filter.add_pattern("*.zip")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(file_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(file_filter)

        def completed(source, result) -> None:
            try:
                files = source.open_multiple_finish(result)
                for index in range(files.get_n_items()):
                    item = files.get_item(index)
                    local_path = item.get_path()
                    if local_path:
                        selected.append(Path(local_path))
            except GLib.Error as exc:
                if not exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                    errors.append(exc)
            except Exception as exc:
                errors.append(exc)
            finally:
                loop.quit()

        dialog.open_multiple(None, None, completed)
        loop.run()
    else:
        loop = GLib.MainLoop()
        chooser = Gtk.FileChooserNative.new(
            "Select Yomitan dictionary ZIPs",
            None,
            Gtk.FileChooserAction.OPEN,
            "Select",
            "Cancel",
        )
        chooser.set_select_multiple(True)
        file_filter = Gtk.FileFilter()
        file_filter.set_name("Yomitan dictionaries (*.zip)")
        file_filter.add_pattern("*.zip")
        chooser.add_filter(file_filter)

        def responded(source, response) -> None:
            if response == Gtk.ResponseType.ACCEPT:
                files = source.get_files()
                for index in range(files.get_n_items()):
                    local_path = files.get_item(index).get_path()
                    if local_path:
                        selected.append(Path(local_path))
            source.destroy()
            loop.quit()

        chooser.connect("response", responded)
        chooser.show()
        loop.run()

    if errors:
        raise InstallationError(f"Could not select dictionary files: {errors[0]}")
    return tuple(selected)


def _write_installation_marker(paths: InstallationPaths) -> None:
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "format": 2,
        "version": __version__,
        "installed_at": datetime.now(timezone.utc).isoformat(),
    }
    temporary = paths.marker.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(paths.marker)


def run_install(
    *,
    paths: InstallationPaths | None = None,
    import_dictionaries: Callable[[str], int],
    run_doctor: Callable[[], int],
    resolve_key: Callable[[str], tuple[str | None, str | None]],
    command: str = APP_SLUG,
    input_func: Callable[[str], str] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Set JitenRT up: the language, the trigger key, dictionaries, then the config.
    `command` is the AppImage's own path, as the summary tells the user to call it."""

    output = sys.stdout if stdout is None else stdout
    error = sys.stderr if stderr is None else stderr
    selected_paths = paths or InstallationPaths.current()
    existing = persistent_installation_targets(selected_paths)
    if existing:
        _print(f"{APP_NAME} is already set up here (or a setup was interrupted):", stream=error)
        for path in existing:
            _print(f"  {path}", stream=error)
        _print(f"To set it up again, run '{command} uninstall' first.", stream=error)
        return 1

    _print(f"{APP_NAME} {__version__} setup", stream=output)
    try:
        language = choose_language(input_func=input_func, output=output, error=error)
        key = choose_trigger_key(
            resolve_key, input_func=input_func, output=output, error=error
        )
        _print("", stream=output)
        _print(
            f"Popups need at least one {language_name(language)} Yomitan dictionary (a .zip file).",
            stream=output,
        )
        if ask_yes_no(
            "Import dictionaries now? Several can be picked at once.",
            default=True,
            input_func=input_func,
        ):
            while True:
                import_dictionaries(language)
                if not ask_yes_no(
                    "Import more dictionaries?",
                    default=False,
                    input_func=input_func,
                ):
                    break
        else:
            _print("Dictionary import was skipped.", stream=output)
    except InstallationCancelled as exc:
        _print(str(exc), stream=error)
        return 130

    # Written last, so an interrupted setup leaves no configuration behind.
    config = Config(selected_paths.config_file)
    config.set("language", language, save=False)
    config.set("live.trigger_key", key)
    _write_installation_marker(selected_paths)

    _print("", stream=output)
    _print("Add or check dictionaries later with:", stream=output)
    _print(f"  {command} dict-import-all", stream=output)
    _print(f"  {command} dict-list", stream=output)
    _print("", stream=output)
    _print(f"{APP_NAME} keeps its files here:", stream=output)
    _print(f"  Config: {selected_paths.config_dir}", stream=output)
    _print(f"  Data:   {selected_paths.data_dir}", stream=output)
    _print(f"  Cache:  {selected_paths.cache_dir}", stream=output)
    _print(f"  Log:    {selected_paths.state_dir}", stream=output)
    _print("", stream=output)
    doctor_status = run_doctor()
    _print("", stream=output)
    if doctor_status == 0:
        _print(f"{APP_NAME} is set up.", stream=output)
    else:
        _print(f"{APP_NAME} is set up, but doctor reported problems above.", stream=error)
    _print(f"Start it with:  {command} start", stream=output)
    _print(f"Stop it with:   {command} stop", stream=output)
    return doctor_status


def _lexical_absolute(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(path.expanduser())))


def _validate_owned_directory(path: Path) -> Path:
    absolute = _lexical_absolute(path)
    home = _lexical_absolute(Path.home())
    if absolute.name != APP_SLUG or absolute in (Path("/"), home) or absolute.parent == Path("/"):
        raise InstallationError(f"Refusing unsafe uninstall target: {absolute}")
    return absolute


def _remove_owned_directory(path: Path) -> bool:
    target = _validate_owned_directory(path)
    if target.is_symlink():
        target.unlink()
        return True
    if not target.exists():
        return False
    if not target.is_dir():
        raise InstallationError(f"Refusing to recursively remove non-directory: {target}")
    shutil.rmtree(target)
    return True


def _appimage_path() -> Path | None:
    value = os.environ.get("APPIMAGE")
    if not value:
        return None
    candidate = Path(value).expanduser().resolve()
    if not candidate.is_file():
        return None
    return candidate


def _schedule_delete_after_exit(path: Path) -> None:
    shell = Path("/bin/sh")
    remover = Path("/bin/rm")
    if not shell.is_file() or not remover.is_file():
        raise InstallationError("The host /bin/sh and /bin/rm commands are required for self-removal.")
    script = (
        'pid="$1"; target="$2"; '
        'while [ -e "/proc/$pid" ]; do sleep 0.2; done; '
        'exec /bin/rm -f -- "$target"'
    )
    subprocess.Popen(
        (str(shell), "-c", script, f"{APP_SLUG}-uninstall", str(os.getpid()), str(path)),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


def _stop_running_service() -> bool:
    """Stop a running service over D-Bus; False if none was running."""

    from .cli import _forward, service_running

    if not service_running():
        return False
    if _forward(["stop"]) != 0:
        raise InstallationError(f"the running {APP_NAME} could not be stopped")
    return True


def _uninstall_targets(paths: InstallationPaths) -> tuple[Path, ...]:
    return tuple(path for path in paths.owned if path.exists() or path.is_symlink())


def run_uninstall(
    *,
    paths: InstallationPaths | None = None,
    input_func: Callable[[str], str] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    stop_service: Callable[[], bool] = _stop_running_service,
    schedule_delete: Callable[[Path], None] = _schedule_delete_after_exit,
) -> int:
    output = sys.stdout if stdout is None else stdout
    error = sys.stderr if stderr is None else stderr
    selected_paths = paths or InstallationPaths.current()
    targets = _uninstall_targets(selected_paths)
    appimage = _appimage_path()

    if not targets:
        _print(f"No {APP_NAME} configuration, data, cache or log was found.", stream=output)
        if appimage is None:
            return 0
    else:
        _print(f"{APP_NAME} uninstall will remove:", stream=output)
        for target in targets:
            _print(f"  {target}", stream=output)

    try:
        if not ask_yes_no(
            f"Permanently remove {APP_NAME}'s settings and dictionaries?",
            default=False,
            input_func=input_func,
        ):
            _print("Uninstall cancelled; nothing was removed.", stream=output)
            return 0
    except InstallationCancelled as exc:
        _print(str(exc), stream=error)
        return 130

    try:
        if stop_service():
            _print(f"Stopped the running {APP_NAME}.", stream=output)
    except Exception as exc:
        _print(f"Uninstall stopped before deleting anything: {exc}", stream=error)
        return 1

    warnings: list[str] = []
    try:
        for target in selected_paths.owned:
            if _remove_owned_directory(target):
                _print(f"Removed {target}", stream=output)
    except (OSError, InstallationError) as exc:
        _print(f"Uninstall could not remove all persistent data: {exc}", stream=error)
        return 1

    delete_appimage = False
    if appimage is not None:
        _print("", stream=output)
        _print(f"Running AppImage: {appimage}", stream=output)
        try:
            delete_appimage = ask_yes_no(
                f"Also delete this AppImage after {APP_NAME} exits?",
                default=False,
                input_func=input_func,
            )
        except InstallationCancelled:
            delete_appimage = False
    if delete_appimage and appimage is not None:
        try:
            schedule_delete(appimage)
            _print(f"Scheduled AppImage removal: {appimage}", stream=output)
        except (OSError, InstallationError) as exc:
            warnings.append(f"Could not schedule AppImage removal: {exc}")
    elif appimage is not None:
        _print("The AppImage was kept.", stream=output)

    for warning in warnings:
        _print(f"Warning: {warning}", stream=error)
    if warnings:
        _print(f"{APP_NAME} persistent data was removed with the warning above.", stream=error)
        return 1
    _print(f"{APP_NAME} was uninstalled successfully.", stream=output)
    return 0

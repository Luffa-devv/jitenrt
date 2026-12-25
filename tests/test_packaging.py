from __future__ import annotations

import re
import subprocess
import zipfile
from pathlib import Path

from jitenrt import APP_NAME, APP_SLUG, __version__


ROOT = Path(__file__).resolve().parents[1]


def test_appimage_bundles_complete_pipewire_runtime():
    build_script = (ROOT / "packaging" / "build_appimage.sh").read_text()
    apprun = (ROOT / "packaging" / "AppRun").read_text()

    for package in ("libpipewire-0.3-modules", "libspa-0.2-modules", "pipewire-bin"):
        assert package in build_script
    for variable in ("SPA_PLUGIN_DIR", "PIPEWIRE_MODULE_DIR", "PIPEWIRE_CONFIG_DIR"):
        assert f"export {variable}=" in apprun


def test_start_knows_every_variable_apprun_sets():
    """Every variable AppRun points into its mount is removed before `start`
    launches the service, or the service's runtime loads libraries from a dead mount."""

    from jitenrt.cli import APPRUN_PATH_LISTS, APPRUN_VARIABLES

    apprun = (ROOT / "packaging" / "AppRun").read_text()
    exported = re.findall(r"^export ([A-Z0-9_]+)=(.*)$", apprun, flags=re.MULTILINE)
    assert exported
    for name, value in exported:
        assert name in APPRUN_VARIABLES or name in APPRUN_PATH_LISTS, f"{name} would reach the service's AppImage"
        if f"${name}" in value or f"${{{name}" in value:
            # Prepended to the user's own value: only its entries are taken out.
            assert name in APPRUN_PATH_LISTS, name
    assert "APPDIR" in APPRUN_VARIABLES


def test_appimage_bundles_the_furigana_analyzer():
    """Without it, cards are made without furigana and nothing says why."""

    requirements = (ROOT / "packaging" / "requirements-appimage.txt").read_text()
    assert "fugashi==" in requirements and "unidic-lite==" in requirements
    notices = (ROOT / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8")
    assert "fugashi" in notices and "UniDic" in notices and "MeCab" in notices


def test_appimage_bundles_and_registers_cairo_bridge():
    build_script = (ROOT / "packaging" / "build_appimage.sh").read_text()
    overlay = (ROOT / "src" / "jitenrt" / "overlay.py").read_text()

    assert "python3-cairo" in build_script
    assert "python3-gi-cairo" in build_script
    assert 'gi.require_foreign("cairo")' in overlay


def test_appimage_bundles_x11_monitor_discovery():
    build_script = (ROOT / "packaging" / "build_appimage.sh").read_text()

    assert "x11-xserver-utils" in build_script


def test_build_fails_when_the_host_cannot_supply_a_bundled_library():
    """A library ldd reports "not found" on the build host stops the build;
    it would otherwise fall back to the user's own at runtime."""

    script = (ROOT / "packaging" / "build_appimage.sh").read_text(encoding="utf-8")
    assert "=> not found" in script
    assert "unresolved_libraries" in script
    # It has to run after the closure is populated, or it inspects nothing.
    assert script.index("missing_libraries=") > script.index("\ncopy_library_closure\n")
    # ...and must abort rather than warn.
    assert "exit 1" in script[script.index("missing_libraries=") :]
    # Wheel-vendored libraries resolve through their own RUNPATH and would
    # otherwise be reported as false positives.
    assert '-not -path "$PYTHON_TARGET/*"' in script
    # ldd fails on a static object; under pipefail that once ended the build silently.
    assert "awk '/=> not found/ {print $1}' || true" in script


def test_the_bundled_font_settings_do_not_link_to_the_users(tmp_path):
    """fontconfig's conf.d links into /usr/share; a newer system's files there
    are ones the bundled library can't read."""

    script = (ROOT / "packaging" / "build_appimage.sh").read_text(encoding="utf-8")
    loop = re.search(r'^for link in "\$APPDIR".*?^done$', script, flags=re.DOTALL | re.MULTILINE).group(0)
    shipped = tmp_path / "app" / "usr" / "share" / "shipped.conf"
    conf = tmp_path / "app" / "etc" / "fonts" / "conf.d"
    shipped.parent.mkdir(parents=True)
    conf.mkdir(parents=True)
    shipped.write_text("shipped")
    host = tmp_path / "host.conf"
    host.write_text("host")
    (conf / "10-shipped.conf").symlink_to("/usr/share/shipped.conf")
    (conf / "20-host.conf").symlink_to(host)
    (conf / "30-gone.conf").symlink_to("/nowhere/gone.conf")
    (conf / "40-inside.conf").symlink_to("10-shipped.conf")
    (conf / "README").write_text("plain")

    subprocess.run(
        ["bash", "-euo", "pipefail", "-c", loop],
        check=True,
        env={"PATH": "/usr/bin:/bin", "APPDIR": str(tmp_path / "app")},
    )

    assert {path.name: path.read_text() for path in conf.iterdir()} == {
        "10-shipped.conf": "shipped",
        "20-host.conf": "host",
        "40-inside.conf": "shipped",
        "README": "plain",
    }


def test_build_image_installs_the_runtime_library_closure():
    """Runtime packages are installed on the build host, where ldd resolves them."""

    containerfile = (ROOT / "packaging" / "Containerfile").read_text(encoding="utf-8")
    for package in (
        "libgtk-4-1",
        "gstreamer1.0-plugins-base",
        "gstreamer1.0-pipewire",
        "python3-gi",
    ):
        assert package in containerfile, f"{package} must be installed on the build host"
    assert "hb_free" in containerfile, "the reason must stay recorded next to the fix"


def test_the_debian_build_uses_the_containers_packages():
    """buildAppImageDebian.sh and the README install what the Containerfile does."""

    containerfile = (ROOT / "packaging" / "Containerfile").read_text(encoding="utf-8")
    script = (ROOT / "buildAppImageDebian.sh").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    blocks = re.findall(r"--no-install-recommends \\\n(.*?)&&", containerfile, flags=re.DOTALL)
    container = {name for block in blocks for name in block.replace("\\", " ").split()}
    checked = set(re.search(r"^PACKAGES=\((.*?)\)", script, flags=re.DOTALL | re.MULTILINE).group(1).split())
    command = re.search(r"sudo apt-get install --no-install-recommends (.*)", readme).group(1)

    assert "libgtk-4-1" in container
    assert checked == container
    # The virtual environment is only for preparing the MangaOCR model.
    assert set(command.split()) == container | {"python3-venv"}


def test_license_files_are_the_actual_texts_not_a_summary():
    """AGPL-3.0 s4 and GPL-3.0 s4 require conveying the licence texts themselves."""

    agpl = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in agpl
    assert "TERMS AND CONDITIONS" in agpl
    # The clause that distinguishes the AGPL from the plain GPL.
    assert "Remote Network Interaction" in agpl

    gpl = (ROOT / "licenses" / "GPL-3.0.txt").read_text(encoding="utf-8")
    assert "GNU GENERAL PUBLIC LICENSE" in gpl
    assert "TERMS AND CONDITIONS" in gpl
    assert "Remote Network Interaction" not in gpl


def test_third_party_notices_cover_every_vendored_work():
    notices = (ROOT / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8")
    for component in ("Yomitan", "pponnxcr", "PaddleOCR", "MangaOCR", "MeikiOCR", "Tesseract"):
        assert component in notices, f"{component} is redistributed but undocumented"
    assert "GPL-3.0-or-later" in notices
    # The ported rules must be traceable to the file that carries them.
    assert "src/jitenrt/transforms/japanese.py" in notices


def test_appimage_conveys_the_licences_after_pruning_docs():
    """The build removes usr/share/doc wholesale; staging must follow it."""

    script = (ROOT / "packaging" / "build_appimage.sh").read_text(encoding="utf-8")
    pruned = script.index('"$APPDIR/usr/share/doc"')
    staged = script.index("LICENSE_TARGET=")
    assert staged > pruned, "licences would be deleted by the doc pruning"
    for required in ("THIRD-PARTY-NOTICES.md", "GPL-3.0.txt", "LGPL-3.0.txt", "NOTICE.yomitan"):
        assert required in script
    # The MeikiOCR weights are LGPL-3.0; the text must be the licence itself.
    lgpl = (ROOT / "licenses" / "LGPL-3.0.txt").read_text(encoding="utf-8")
    assert "GNU LESSER GENERAL PUBLIC LICENSE" in lgpl and "Version 3" in lgpl
    assert "refusing to convey without it" in script


def test_the_build_never_reads_a_data_folder_for_its_model():
    """The bundled model comes only from JITENRT_MANGAOCR_MODEL."""

    for script in (
        "packaging/build_appimage.sh",
        "buildAppImage.sh",
        "buildAppImageDocker.sh",
        "buildAppImageDebian.sh",
    ):
        text = (ROOT / script).read_text(encoding="utf-8")
        assert ".local/share" not in text, script
        assert "JITENRT_MANGAOCR_MODEL" in text, script
    assert (ROOT / "tools" / "prepare_mangaocr.py").is_file()


def test_the_appimage_installs_nothing_into_the_desktop():
    script = (ROOT / "packaging" / "build_appimage.sh").read_text(encoding="utf-8")

    assert "usr/share/applications" not in script
    assert "metainfo" not in script
    # appimagetool's own requirement, at the AppDir root only.
    assert 'cp "$ROOT/data/io.github.JitenRT.desktop" "$APPDIR/"' in script


def test_the_readme_names_what_the_appimage_takes_from_the_system():
    """The README lists what the AppImage runtime takes from the host (FUSE 2, zlib)."""

    requirements = (ROOT / "README.md").read_text(encoding="utf-8").split("## Requirements", 1)[1].split("\n## ", 1)[0]
    assert "libfuse.so.2" in requirements and "fusermount" in requirements
    assert "libz.so.1" in requirements
    assert "glibc" in requirements


def test_documentation_contains_no_user_specific_home_path():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert re.search(r"/home/[A-Za-z0-9._-]+/", readme) is None


def test_source_archive_has_one_jitenrt_root(tmp_path):
    script = ROOT / "packaging" / "build_source_archive.sh"
    completed = subprocess.run(
        ["bash", str(script), str(tmp_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    archive = tmp_path / f"{APP_NAME}-{__version__}-source.zip"

    assert str(archive) in completed.stdout
    assert archive.is_file()
    with zipfile.ZipFile(archive) as bundle:
        names = bundle.namelist()

    root = f"{APP_SLUG}/"
    assert names
    assert all(name == root or name.startswith(root) for name in names)
    assert f"{root}README.md" in names
    assert f"{root}src/jitenrt/overlay.py" in names
    assert not any("/__pycache__/" in name for name in names)
    assert not any(".egg-info/" in name for name in names)
    assert not any(name.startswith(f"{root}build/") for name in names)
    assert not any(name.startswith(f"{root}.git/") for name in names)


def test_source_archive_accepts_a_relative_output_directory(tmp_path):
    script = ROOT / "packaging" / "build_source_archive.sh"
    completed = subprocess.run(
        ["bash", str(script), "artifacts"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )

    archive = tmp_path / "artifacts" / f"{APP_NAME}-{__version__}-source.zip"
    assert archive.is_file()
    assert str(archive) in completed.stdout

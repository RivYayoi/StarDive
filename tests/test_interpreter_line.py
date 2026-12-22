"""Describe the embedded interpreter in the brain's startup line."""

import pytest

from freefall.cli import interpreter_line


def _line(prefix, base=None):
    return interpreter_line(executable="python", prefix=str(prefix), base_prefix=str(base or prefix))


@pytest.mark.parametrize("desktop", [False, True])
@pytest.mark.parametrize("manifest", [False, True])
def test_windows_runtime_is_bundled_for_both_installers(tmp_path, manifest, desktop):
    # The desktop installer extends the same stage as the MSI.
    root = tmp_path / "StarDive (test)"
    py = root / "brain" / "python"
    py.mkdir(parents=True)
    (root / "stardive-brain.cmd").write_text("@echo off\n")
    if desktop:
        (root / "StarDiveDesktop.exe").touch()
    if manifest:
        (py.parent / "manifest.json").write_text("{}")
    assert _line(py).endswith(", bundled in StarDive for Windows)")


def test_windows_layout_requires_the_launcher_file_and_embedded_prefix(tmp_path):
    py = tmp_path / "brain" / "python"
    py.mkdir(parents=True)
    launcher = tmp_path / "stardive-brain.cmd"
    assert _line(py).endswith(", not bundled)")
    launcher.mkdir()
    assert _line(py).endswith(", not bundled)")
    launcher.rmdir()
    launcher.touch()
    assert _line(py, tmp_path / "other").endswith(f", venv {py})")


def test_other_runtime_labels(tmp_path):
    mac = tmp_path / "StarDive.app" / "Contents" / "Resources" / "brain" / "python"
    mac.mkdir(parents=True)
    (mac.parent / "manifest.json").write_text("{}")
    assert _line(mac).endswith(", bundled in StarDive.app)")
    linux = tmp_path / "AppDir"
    (linux / "usr" / "bin").mkdir(parents=True)
    (linux / "AppRun").touch()
    (linux / "usr" / "bin" / "stardive-linux").touch()
    assert _line(linux / "python").endswith(", bundled in StarDive AppImage)")
    assert _line(tmp_path / "base").endswith(", not bundled)")

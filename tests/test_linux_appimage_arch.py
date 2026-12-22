"""Check the native AppImage inputs, runtime and checksum destination without a build or downloads."""

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="The Linux AppImage builder uses Bash")
BUILD = Path(__file__).resolve().parents[1] / "clients/linux/packaging/build-appimage.sh"
PROBE = r"""
set -eu
uname() {
  case "$1" in
    -s) echo "$TEST_OS" ;;
    -m) echo "$TEST_ARCH" ;;
    *) exit 1 ;;
  esac
}
OUT="/fixture/StarDive build"
"""


def probe(tmp_path, system, arch):
    # Run only the selector and final invocation. Both tools are shell functions and PATH is empty.
    script = BUILD.read_text(encoding="utf-8")
    start = script.index("\n", script.index('&& FEATURES=""'))
    selection = script[start : script.index("\nfetch() {", start)]
    package = script[script.index("\nARCH=") :]
    report = r"""
printf '%s\n' "$PYTHON" "$TOOL" "$RUNTIME"
APPDIR="$OUT/StarDive.AppDir"
TOOL_PATH=package
RUNTIME_PATH="${RUNTIME%%|*}"
package() { printf '%s\n' "$ARCH" "$3" "${@: -1}"; }
sha256sum() { printf '%s\n' "$1"; }
"""
    return subprocess.run(
        [shutil.which("bash") or "bash", "-c", PROBE + selection + "\n" + report + package],
        env={"TEST_OS": system, "TEST_ARCH": arch, "PATH": str(tmp_path)},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=10,
    )


@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_native_appimage_inputs(tmp_path, arch):
    result = probe(tmp_path, "Linux", arch)
    assert result.returncode == 0, result.stderr
    python, tool, runtime, packed, runtime_file, image, checksum_file, _ = result.stdout.splitlines()
    assert packed == arch
    assert runtime_file == runtime.split("|", 1)[0]
    assert image == checksum_file == f"/fixture/StarDive build/StarDive-{arch}.AppImage"
    for spec, prefix in ((python, "cpython-"), (tool, "appimagetool-"), (runtime, "runtime-")):
        filename, url, digest = spec.split("|")
        asset = url.rsplit("/", 1)[1]
        assert filename.startswith(prefix) and asset.startswith(prefix)
        assert arch in filename and arch in asset
        assert re.fullmatch("[0-9a-f]{64}", digest)


@pytest.mark.parametrize(("system", "arch"), [("Linux", "riscv64"), ("Darwin", "x86_64"), ("Darwin", "arm64")])
def test_unsupported_appimage_host(tmp_path, system, arch):
    assert probe(tmp_path, system, arch).returncode == 2

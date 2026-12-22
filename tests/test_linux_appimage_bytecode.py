"""Check the AppImage's bytecode recipe on a synthetic Python module."""

import importlib.util
import marshal
import py_compile
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "clients/linux/packaging/build-appimage.sh"


@pytest.mark.skipif(sys.platform == "win32", reason="The AppImage uses POSIX paths")
def test_the_brain_in_the_image_is_compiled_without_build_paths(tmp_path):
    step = SCRIPT.read_text(encoding="utf-8").split('echo "4/6', 1)[1].split('echo "5/6', 1)[0]
    # Check the packaged interpreter and options without running the shell or pip.
    command = step.replace("\\\n", " ").splitlines()
    compile_step = [line for line in command if " -m compileall " in line]
    assert len(compile_step) == 1
    assert step.index("-name '__pycache__'") < step.index(" -m compileall ")
    flags = ["-I", "-B", "-m", "compileall", "-f", "-q"]
    options = ["--invalidation-mode", "unchecked-hash"]
    assert shlex.split(compile_step[0]) == [
        "$APPDIR/python/bin/python3",
        *flags,
        "-j",
        "0",
        *options,
        "-s",
        "$APPDIR/python",
        "-p",
        "/",
        "$APPDIR/python/lib",
    ]

    root = tmp_path / "image with spaces" / "python"
    module = root / "lib/python3.12/site-packages/freefall/__init__.py"
    module.parent.mkdir(parents=True)
    module.write_text("def start():\n    return 1\n", encoding="utf-8")
    # A pre-existing cache may refer to the original build directory.
    cached = Path(py_compile.compile(str(module), doraise=True))
    subprocess.run(
        [sys.executable, *flags, "-j", "1", *options, "-s", root, "-p", "/", root / "lib"],
        check=True,
        timeout=30,
    )
    assert cached == Path(importlib.util.cache_from_source(str(module)))
    data = cached.read_bytes()
    assert data[:4] == importlib.util.MAGIC_NUMBER
    assert int.from_bytes(data[4:8], "little") == 0b01
    assert data[8:16] == importlib.util.source_hash(module.read_bytes())
    assert str(tmp_path).encode() not in data
    assert marshal.loads(data[16:]).co_filename == "/lib/python3.12/site-packages/freefall/__init__.py"

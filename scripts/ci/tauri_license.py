"""Limit Tauri's GTK license exception to the existing clients pin, outside Windows builds."""

import os
import subprocess
import tomllib
from pathlib import Path

LOCK = Path("clients/windows-app/src-tauri/Cargo.lock")
PIN = {
    "name": "target-lexicon",
    "version": "0.13.5",
    "source": "registry+https://github.com/rust-lang/crates.io-index",
    "checksum": "adb6935a6f5c20170eeceb1a3835a49e12e19d792f6dd344ccc76a985ca5a6ca",
}


def exception(locks, windows_tree):
    # dependency-review compares package names without versions, even for a
    # versioned PURL. The main clients lock already had this exact pin.
    matches = [
        (path, package)
        for path, lock in locks.items()
        for package in lock["package"]
        if package["name"].lower() == PIN["name"]
    ]
    if not any(path == LOCK for path, _ in matches):
        return ""
    if any(path not in {LOCK, Path("clients/Cargo.lock")} or package != PIN for path, package in matches):
        raise SystemExit("target-lexicon version, checksum, source or lockfile changed: review required")
    if not windows_tree.strip():
        raise SystemExit("Missing Windows dependency tree")
    for line in windows_tree.splitlines():
        if line.split(" ", 1)[0] in {"target-lexicon", "dbus", "libdbus-sys"}:
            raise SystemExit("Unexpected Linux dependency in the Windows build: " + line)
    return "pkg:cargo/target-lexicon@0.13.5"


if __name__ == "__main__":
    paths = subprocess.check_output(["git", "ls-files", "-z", "*Cargo.lock"]).decode().split("\0")
    locks = {Path(path): tomllib.loads(Path(path).read_text(encoding="utf8")) for path in paths if path}
    tree = subprocess.check_output(
        [
            "cargo",
            "+" + os.environ["RUST_TOOLCHAIN"],
            "tree",
            "--locked",
            "--manifest-path",
            str(LOCK.with_name("Cargo.toml")),
            "--target",
            "x86_64-pc-windows-msvc",
            "--prefix",
            "none",
        ],
        text=True,
    )
    print("exception=" + exception(locks, tree))

"""Run with the bundled interpreter. Add --rust to exercise the actual launch pipe."""

import base64
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time


def rust_probe(stage, home, pcm):
    # Popen's Windows pipe permits SetNamedPipeHandleState. Rust's read-only
    # child stdin does not. Compile the app's launcher without starting the UI.
    source = (Path(__file__).resolve().parents[1] / "src-tauri/src/main.rs").read_text("utf-8")
    launch = source[source.index("fn launch(") : source.index("fn execute(")]
    probe = Path(home) / "voice_probe.rs"
    exe = probe.with_suffix(".exe")
    probe.write_text(
        """
use std::{io::{Read, Write}, os::windows::process::CommandExt,
          path::PathBuf, process::{Command, Stdio}, time::Instant};
"""
        + launch
        + r"""
fn main() {
    let stage = PathBuf::from(std::env::args_os().nth(1).unwrap());
    let mut request = String::new();
    std::io::stdin().read_to_string(&mut request).unwrap();
    let mut child = launch(&stage).unwrap().spawn().unwrap();
    let mut pipe = child.stdin.take().unwrap();
    pipe.write_all(request.as_bytes()).unwrap();
    let start = Instant::now();
    while child.try_wait().unwrap().is_none() {
        if start.elapsed().as_secs() > 30 {
            child.kill().unwrap();
            child.wait().unwrap();
            panic!("voice bridge stalled");
        }
        std::thread::sleep(std::time::Duration::from_millis(30));
    }
    std::io::copy(&mut child.stdout.take().unwrap(), &mut std::io::stdout()).unwrap();
    std::process::exit(child.wait().unwrap().code().unwrap_or(1));
}
""",
        encoding="utf-8",
    )
    subprocess.run(["rustc", "--edition", "2021", str(probe), "-o", str(exe)], check=True)
    req = dict(op="voice", speech="local", pcm=base64.b64encode(pcm).decode())
    line = json.dumps(req).encode() + b"\n"
    for stop in (False, True):
        result = subprocess.run(
            [str(exe), str(stage)],
            input=line + (b'{"stop":true}\n' if stop else b""),
            stdout=subprocess.PIPE,
            env=dict(os.environ, LOCALAPPDATA=home),
            timeout=40,
        )
        if stop:
            assert result.returncode == 2 and not result.stdout, result
        else:
            assert result.returncode == 0, result
            msg = json.loads(result.stdout)
            assert msg["event"] == "result" or "没有识别到语音" in msg["text"], msg
    print("Rust launch: local inference and queued stop passed")


def probe(stage, home, pcm, cancel=None):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("STARDIVE_", "FREEFALL_", "SEEDDIVE_", "RAIXIS_", "PYTHON"))
        and not k.endswith(("_API_KEY", "_BASE_URL"))
    }
    env.update(USERPROFILE=home, HOME=home, STARDIVE_DESKTOP_UI="1")
    req = dict(op="voice", speech="local", pcm=base64.b64encode(pcm).decode())
    with subprocess.Popen(
        [sys.executable, "-I", "-B", "-X", "utf8", "-u", "bridge.py"],
        cwd=stage,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as proc:
        try:
            proc.stdin.write(json.dumps(req).encode() + b"\n")
            proc.stdin.flush()
            # Tauri retains the write end for cancellation. communicate() would
            # close it and fail to reproduce the Windows native import stall.
            if cancel:
                time.sleep(0.15)
                if cancel == "stop":
                    proc.stdin.write(b'{"stop":true}\n')
                    proc.stdin.flush()
                else:
                    proc.stdin.close()
            proc.wait(timeout=5 if cancel else 30)
            if cancel:
                assert proc.returncode == 2 and not proc.stdout.read()
                return
            assert proc.returncode == 0
            return json.loads(proc.stdout.read())
        finally:
            if proc.poll() is None:
                proc.kill()


if __name__ == "__main__":
    stage = Path(sys.executable).parents[2]
    tone = b"".join(struct.pack("<h", int(2000 * math.sin(i / 10))) for i in range(24000))
    with tempfile.TemporaryDirectory() as home:
        silent = probe(stage, home, bytes(24000))
        assert silent["event"] == "failure" and "声音太轻" in silent["text"]
        for cancel in ("stop", "eof"):
            probe(stage, home, tone, cancel)
        result = probe(stage, home, tone)
        # A pure tone can legitimately yield an empty transcript.
        assert result["event"] == "result" or "没有识别到语音" in result["text"], result
        print("voice pipe: silence, stop, EOF, inference with stdin open passed")
        if "--rust" in sys.argv:
            rust_probe(stage, home, tone)

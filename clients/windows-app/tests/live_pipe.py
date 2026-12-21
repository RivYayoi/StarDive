"""Offline regression: the last PCM write must not kill the receipt reader."""

from pathlib import Path
import io
import json
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(sys.executable).parents[2]))
from bridge import Task


def check():
    for exc in (BrokenPipeError(), ValueError()):
        task = Task()
        task.live_id, task.live_ready = "test", True
        task.service = MagicMock()
        task.service.poll.return_value = None
        task.service.stdin.write.side_effect = exc
        phases = []
        task.record = phases.append
        raw = json.dumps(dict(stream="test", pcm="A" * 2731 + "=")).encode() + b"\n"
        stream = io.BytesIO(raw + raw + b'{"stop":true}\n')
        with patch("sys.stdin") as source, patch("os._exit") as end:
            source.buffer = stream
            task.commands()
            end.assert_called_once_with(2)
        assert phases == ["live_audio_closed", "manual"], phases
        assert task.service.stdin.write.call_count == 1
        assert task.cancelled.is_set()
    print("PASS audio close race and explicit stop")


if __name__ == "__main__":
    check()

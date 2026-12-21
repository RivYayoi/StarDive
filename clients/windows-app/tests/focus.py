"""No live UI or network. Exercise the handoff, first-key refusal and replan."""
import os
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(sys.executable).parents[2]) if "--staged" in sys.argv
                else str(Path(__file__).resolve().parents[1]))
import bridge
def test_replan():
    for variant in ("recover", "twice", "clicked", "accepted", "stop", "unknown", "lost"):
        task = bridge.Task()
        task.record = lambda p: task.trace.append([0, p])
        attempts = []

        def run_one(req, island, selected):
            attempts.append(selected)
            if len(attempts) == 2 and variant == "recover":
                assert selected is attempts[0] and island and task.binding == ("Sample", "1,2")
                return "done"
            task.binding = None if variant == "unknown" else ("Sample", "1,2")
            if variant == "stop":
                task.cancelled.set()
            if variant == "clicked":
                task.record("ack_click")
            task.record("press")
            task.record("refused_off_target_window")
            if variant == "lost":
                raise bridge.Failure("missing native proof")
            outcome = "SD accepted\n" if variant == "accepted" else ""
            return task.finish("SD verified\n" + outcome + "SD refused\nSD terminal task_stopped\n", 0)

        with (patch.dict(os.environ, STARDIVE_ISLAND_INPUT="1", STARDIVE_DESKTOP_UI="1"),
              patch.object(bridge, "scope", return_value=("Sample", "mock", {})),
              patch.object(bridge, "emit"), patch.object(bridge.threading, "Thread"),
              patch.object(task, "run_once", side_effect=run_one)):
            try:
                assert task.run({"mode": "drive"}) == "done" and variant == "recover"
            except bridge.Failure:
                assert variant != "recover"
        assert len(attempts) == (2 if variant in ("recover", "twice") else 1), variant
    print("PASS fresh replan once, no retry after input, missing proof, stop or lost binding")


if __name__ == "__main__":
    test_replan()
    import json
    import tempfile
    import threading
    import time
    with tempfile.TemporaryDirectory() as root, patch.object(Path, "home", return_value=Path(root)):
        t = bridge.Task()
        t.record("planner_done")
        log = Path(root) / ".stardive/desktop-last.json"
        reader = log.open("rb")
        worker = threading.Thread(target=t.record, args=("done",))
        worker.start()
        time.sleep(.045)
        reader.close()
        worker.join()
        assert json.loads(log.read_text())[-1][1] == "done"
        print("PASS final status during concurrent log read")

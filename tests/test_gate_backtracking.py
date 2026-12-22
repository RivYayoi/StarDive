"""The deny patterns stay linear on adversarial input (review of #321).

Every prefix with every unit of clients/brain/gate/tests/fixtures/backtracking.json
(pieces of each alternative of the deny patterns) is repeated n times and to
the 2,000-character `type` cap. A search must not grow faster than linear and
must finish in a few ms at the cap. clients/brain/gate/tests/backtracking.rs
runs the same list on the Rust engine.
"""

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

from freefall.safety import gate as g

DATA = json.loads(
    (Path(__file__).resolve().parents[1] / "clients/brain/gate/tests/fixtures/backtracking.json").read_text(
        encoding="utf-8"
    )
)
CHECKS = {
    "deny": lambda t: g.DENY_TEXT.search(g.normalize_for_deny(t)),
    "windows": g.windows_deny,
    "windows_ask": g.windows_asks,
}
# Below this a timing is mostly noise, so growth is not judged on it.
FLOOR_MS = 0.5
# Linear growth doubles the time when the input doubles; quadratic is 4x.
MAX_RATIO = 3.0
# Python 3.11 to 3.13 on an M-series Mac: the slowest unit takes about 2.5 ms.
CAP_MS = 10.0
# A search this slow at a small size is exponential: fail before larger ones.
ABORT_MS = 200.0


# Use CPU time to exclude waits for a shared runner. Keep the wall
# samples from those same calls for clocks too coarse to time one call.
def _single_times(check, text, runs, clock, wall, *, cpu_scale=1000):
    best = best_wall = float("inf")
    longest = 0.0
    first = end = 0.0
    for i in range(runs):
        began = wall()
        start = clock()
        check(text)
        end = clock()
        if i == 0:
            first = start
        elapsed = end - start
        best_wall = min(best_wall, wall() - began)
        best = min(best, elapsed)
        longest = max(longest, elapsed)
    return best * cpu_scale, best_wall * 1000, longest * cpu_scale, (end - first) * cpu_scale


def _ms(check, text: str, runs: int = 5, clock=time.process_time, *, limit_ms=None, wall=time.perf_counter) -> float:
    """Use bounded batches only when the single-call clock reads zero."""
    best, best_wall, longest, span = _single_times(check, text, runs, clock, wall)
    if limit_ms is not None and best_wall > limit_ms:
        # User and kernel time can round separately. Allow one observed
        # tick for each counter. The full span includes between-call gaps.
        if not (longest > 0 and span + 2 * longest < runs * limit_ms):
            return best_wall
    if best > 0:
        return best
    if limit_ms is not None and (best_wall <= limit_ms or longest == 0):
        return best_wall
    calls = runs
    for _ in range(6):
        start = clock()
        for _ in range(calls):
            check(text)
        took = clock() - start
        if limit_ms is not None and not (0 < took * 1000 < calls * limit_ms - 2 * longest):
            return best_wall
        if took > 0:
            return took * 1000 / calls
        calls *= 4
    return 0.0


def _over_limit(check, text, runs: int, limit_ms: float, *, wall=time.perf_counter) -> bool:
    if runs == 1:
        start = wall()
        check(text)
        return (wall() - start) * 1000 > limit_ms
    return _ms(check, text, runs, limit_ms=limit_ms, wall=wall) > limit_ms


# Best-of runs for each try: a pair or a cap time fails only when every try
# fails (other work on the machine makes single timings noisy).
TRIES = (5, 15, 31)


def _grows(check, small, big, clock=None, wall=time.perf_counter):
    """The two timings when the bigger text grows faster than linear on every try."""

    def seconds_as_ns():
        # Existing injected test clocks return seconds. Convert before subtraction.
        return round(clock() * 1_000_000_000)

    cpu_ns = time.process_time_ns if clock is None else seconds_as_ns
    floor_ns = int(FLOOR_MS * 1_000_000)
    num, den = MAX_RATIO.as_integer_ratio()
    last = None
    for runs in TRIES:
        s, sw, _, _ = _single_times(check, small, runs, cpu_ns, wall, cpu_scale=1)
        b, bw, _, _ = _single_times(check, big, runs, cpu_ns, wall, cpu_scale=1)
        # Keep the CPU comparison in integer nanoseconds, including the half floor.
        # The original wall comparison independently guards those same calls.
        if s > 0 and b > floor_ns and 2 * b * den > num * max(2 * s, floor_ns):
            last = (s / 1_000_000, b / 1_000_000)
        elif bw > FLOOR_MS and bw > MAX_RATIO * max(sw, FLOOR_MS / 2):
            last = (sw, bw)
        else:
            return None
    return last


def _whole(prefix: str, unit: str, length: int) -> str:
    """The prefix and as many whole units as fit in length characters (a cut
    unit can end in a match, which answers early and hides the growth)."""
    return prefix + unit * max(1, (length - len(prefix)) // len(unit))


# Python cannot interrupt a running regex, so the sweep runs in a child
# process. The child says "ready" once it has imported the gate (a cold start
# on a CI runner takes seconds and is not a case), names each case before it
# starts and times it itself: a case over CASE_S fails with its time. A case
# that never answers is exponential: after STALL_S of silence the test stops
# the child and fails with that case. Labels are ASCII (`!a`), so the pipe's
# encoding cannot crash the child (Windows writes pipes in the ANSI code page).
STARTUP_S = 120.0
CASE_S = 10.0
STALL_S = 120.0


def _sweep(say) -> None:
    say("ready")
    for prefix in DATA["prefixes"]:
        for unit in DATA["units"]:
            for name, check in CHECKS.items():
                label = f"{name} {prefix!a} + {unit!a}"
                say(f"case {label}")
                # Wall clock, deliberately: this is how long the case took,
                # including any time the process was not running, and it is the
                # timeout that stops a case the search never returns from.
                start = time.perf_counter()
                # Preserve the first-call wall deadline before trying a larger size.
                aborted = next((n for n in DATA["sizes"] if _over_limit(check, prefix + unit * n, 1, ABORT_MS)), None)
                if aborted is not None:
                    say(f"slow {label} x {aborted}: over {ABORT_MS} ms")
                    continue
                small_n, big_n = DATA["sizes"][-2:]
                pairs = [(prefix + unit * small_n, prefix + unit * big_n, "x 40 to x 80")]
                half_text = _whole(prefix, unit, DATA["cap"] // 2)
                cap_text = _whole(prefix, unit, DATA["cap"])
                # Only runs with the same answer compare: a match ends early.
                if bool(check(half_text)) == bool(check(cap_text)):
                    pairs.append((half_text, cap_text, "half cap to cap"))
                for small, big, what in pairs:
                    grown = _grows(check, small, big)
                    if grown:
                        say(f"slow {label}: {what} {grown[0]:.2f} -> {grown[1]:.2f} ms")
                if all(_over_limit(check, cap_text, runs, CAP_MS) for runs in TRIES):
                    say(f"slow {label}: over {CAP_MS} ms at the cap")
                took = time.perf_counter() - start
                if took > CASE_S:
                    say(f"slow {label}: the case took {took:.1f} s")
    say("done")


def test_positive_cpu_rounding_cannot_hide_the_wall_cap():
    def trial(tick_us, work_us, now):
        def cpu():
            return (now // tick_us) * tick_us / 1_000_000

        def wall():
            return now / 1_000_000

        def work(_):
            nonlocal now
            now += work_us

        assert all(_ms(work, None, n, cpu, limit_ms=CAP_MS, wall=wall) > CAP_MS for n in TRIES)

    for tick, elapsed in ((1_000, 10_250), (4_000, 11_000), (10_000, 10_250), (15_625, 12_000)):
        for offset in (0, tick // 4, tick // 2, 3 * tick // 4):
            trial(tick, elapsed, offset)


def test_positive_cpu_rounding_keeps_the_paired_growth_check():
    now = 0

    def cpu():
        return (now // 15_625) * 15_625 / 1_000_000

    def wall():
        return now / 1_000_000

    def work(duration):
        nonlocal now
        now += duration

    assert _grows(work, 17_000, 53_000, cpu, wall) is not None
    assert _grows(work, 17_000, 34_000, cpu, wall) is None


def test_a_fine_process_clock_can_still_distinguish_scheduling_time():
    calls = 0

    def work(_):
        nonlocal calls
        calls += 1

    def cpu():
        return calls / 1_000

    def wall():
        return calls * 0.050

    assert abs(_ms(work, None, 5, cpu, limit_ms=CAP_MS, wall=wall) - 1.0) < 1e-6
    assert calls == 5


def test_an_inconclusive_batch_keeps_the_wall_overrun():
    calls = 0

    def work(_):
        nonlocal calls
        calls += 1

    def cpu():
        return 0.001 if calls else 0.0

    def wall():
        return calls * 0.012

    assert _ms(work, None, 5, cpu, limit_ms=CAP_MS, wall=wall) > CAP_MS
    assert calls <= 10


def test_two_independently_rounded_clock_components_still_reject_the_overrun():
    calls = 0

    def cpu():
        elapsed = calls * 5_125
        ticks = (elapsed // 15_625) + ((elapsed + 250) // 15_625)
        return ticks * 15_625 / 1_000_000

    def wall():
        return calls * 10_250 / 1_000_000

    def work(_):
        nonlocal calls
        calls += 1

    assert all(_ms(work, None, n, cpu, limit_ms=CAP_MS, wall=wall) > CAP_MS for n in TRIES)


def test_coarse_process_time_with_consistent_scheduling_delays():
    calls = 0

    def cpu():
        return ((calls * 1_000) // 15_625) * 15_625 / 1_000_000

    def wall():
        return calls * 0.050

    def work(_):
        nonlocal calls
        calls += 1

    assert not all(_ms(work, None, n, cpu, limit_ms=CAP_MS, wall=wall) > CAP_MS for n in TRIES)


def test_growth_at_a_three_tick_boundary_is_not_excessive():
    # Subtracting the seconds as floats once turned 30 ms into more than
    # three times 10 ms for both of these initial clock positions.
    def trial(now_us):
        def cpu():
            return (now_us // 10_000) * 10_000 / 1_000_000

        def wall():
            return now_us / 1_000_000

        def work(duration_us):
            nonlocal now_us
            now_us += duration_us

        assert _grows(work, 17_000, 34_000, cpu, wall) is None

    trial(0)
    trial(625)


def test_growth_keeps_one_nanosecond_above_the_exact_ratio(monkeypatch):
    # A large epoch makes converting absolute seconds to floats lose this ns.
    now_ns = 1 << 55
    calls = 0

    def work(cost_ns):
        nonlocal now_ns, calls
        now_ns += cost_ns
        calls += 1

    def wall():
        return calls * 0.010

    monkeypatch.setattr(time, "process_time_ns", lambda: now_ns)
    assert _grows(work, 1_000_000, 3_000_000, wall=wall) is None
    assert _grows(work, 1_000_000, 3_000_001, wall=wall) is not None


def test_the_first_preflight_overrun_is_not_retried():
    calls = 0

    def work(_text):
        nonlocal calls
        calls += 1

    def elapsed():
        return 0.205 if calls else 0.0

    assert _over_limit(work, None, 1, ABORT_MS, wall=elapsed)
    assert calls == 1


def test_a_coarse_tick_cannot_average_a_sustained_overrun_below_the_limit():
    tick_us = 15_625
    now_us = 0

    def cpu():
        return (now_us // tick_us) * tick_us / 1_000_000

    def wall():
        return now_us / 1_000_000

    def work(_text):
        nonlocal now_us
        now_us += 12_000

    for offset in (0, 3_906, 7_812, 11_718):
        now_us = offset
        assert all(_ms(work, None, n, cpu, limit_ms=CAP_MS, wall=wall) > CAP_MS for n in TRIES)


def test_growth_uses_the_same_clock_for_both_sizes():
    elapsed_us = 0

    def cpu():
        return (elapsed_us // 15_625) * 15_625 / 1_000_000

    def wall():
        return elapsed_us / 1_000_000

    def work(duration_us):
        nonlocal elapsed_us
        elapsed_us += duration_us

    for offset in (0, 3_906, 7_812, 11_718):
        elapsed_us = offset
        assert _grows(work, 1_000, 2_000, cpu, wall) is None
        elapsed_us = offset
        assert _grows(work, 1_000, 4_500, cpu, wall) is not None


def test_a_coarse_clock_still_tells_linear_from_superlinear():
    """The growth rule does not depend on a fine clock.

    A deterministic clock that only moves in whole ticks, and two workloads that
    cost the same at the small size: one that doubles with the text, one that
    quadruples. Each call is a whole number of ticks, so the readings are exact
    and nothing here depends on how the machine is loaded.
    """
    tick = 1e-3
    now = [0.0]

    def coarse() -> float:
        return (now[0] // tick) * tick

    def linear(text: str) -> None:
        now[0] += (len(text) // 50) * tick  # 2 ticks at 100 characters, 4 at 200

    def quadratic(text: str) -> None:
        now[0] += ((len(text) // 50) ** 2 / 2) * tick  # 2 ticks at 100, 8 at 200

    def about(got: float, want: float) -> bool:
        return abs(got - want) < 1e-6  # tick arithmetic is not exact in binary

    small, big = "x" * 100, "x" * 200
    # Both cost the same at the small size, so only the shape can tell them apart.
    assert about(_ms(linear, small, 5, coarse), 2.0)
    assert about(_ms(quadratic, small, 5, coarse), 2.0)

    assert _grows(linear, small, big, coarse) is None, "linear growth must not be flagged"
    flagged = _grows(quadratic, small, big, coarse)
    assert flagged is not None, "superlinear growth must be flagged even on a coarse clock"
    assert flagged[1] > MAX_RATIO * flagged[0]


def test_a_call_shorter_than_one_tick_is_measured_as_a_batch():
    """Several calls inside one tick read 0 one at a time. The reading is taken
    as a batch and divided, so a short sample is a number rather than free."""
    tick = 1e-3
    now = [0.0]

    def coarse() -> float:
        return (now[0] // tick) * tick

    def short(text: str) -> None:
        now[0] += 0.4 * tick

    assert abs(_ms(short, "x" * 10, 5, coarse) - 0.4) < 1e-6  # five calls are two whole ticks


def test_linear_subtick_calls_are_not_flagged_at_different_clock_offsets():
    # Keep the work exact in microseconds. Only clock reads round down to a tick.
    tick_us = 15_625
    now_us = 0

    def coarse() -> float:
        return (now_us // tick_us) * tick_us / 1_000_000

    def linear(text: str) -> None:
        nonlocal now_us
        now_us += 10 * len(text)  # 1 ms for 100 characters, 2 ms for 200

    for offset_us in (0, 3_906, 7_812, 11_718):
        now_us = offset_us
        assert _grows(linear, "x" * 100, "x" * 200, coarse) is None, f"clock offset {offset_us} us"


def test_a_subtick_sample_stops_growing_the_batch_at_a_bounded_cost():
    """A clock that never moves is the worst case for the batch: every try reads
    0, so the batch grows to its limit before the sample is given up on. The
    growth is bounded, and a tree with thousands of cases multiplies whatever it
    costs by every case, so the ceiling is asserted here rather than assumed."""
    calls = 0
    runs = 5

    def frozen() -> float:
        return 0.0

    def work(_text: str) -> None:
        nonlocal calls
        calls += 1

    assert _ms(work, "x", runs, frozen) == 0.0
    # The single samples, then one batch per try: runs, then runs * 4 each time.
    ceiling = runs + runs * (4**6 - 1) // 3
    assert calls <= ceiling, f"the batch grew to {calls} calls, past the {ceiling} ceiling"


def test_the_batch_stops_growing_once_the_clock_moves():
    """The growth is proportional, not the ceiling: a coarse clock that moves
    during the second batch ends the sample there instead of running out the
    rest of the tries."""
    tick = 1e-3
    now = [0.0]
    calls = 0

    def coarse() -> float:
        return now[0]

    def work(_text: str) -> None:
        nonlocal calls
        calls += 1
        if calls % 30 == 0:  # the clock moves once every 30 calls
            now[0] += tick

    got = _ms(work, "x", 5, coarse)
    assert got > 0
    assert calls <= 45, f"the batch ran {calls} calls after the clock had already moved"


def test_fast_limit_checks_do_not_wait_for_a_cpu_tick():
    calls = 0

    def fast(text: str) -> None:
        nonlocal calls
        calls += 1

    def wall() -> float:
        return calls * 0.0001  # 0.1 ms per call

    for runs, limit in ((3, ABORT_MS), (5, CAP_MS)):
        calls = 0
        elapsed = _ms(fast, "x", runs, lambda: 0.0, limit_ms=limit, wall=wall)
        assert 0 < elapsed < limit
        assert calls == runs


def test_a_pause_above_the_limit_still_measures_cpu_work():
    calls = 0

    def work(text: str) -> None:
        nonlocal calls
        calls += 1

    def cpu() -> float:
        return (calls // 5) * 0.005  # 1 ms per call on a 5 ms clock

    def wall() -> float:
        return calls * 0.050  # includes a 49 ms scheduling delay per call

    assert abs(_ms(work, "x", 5, cpu, limit_ms=CAP_MS, wall=wall) - 1.0) < 1e-6
    assert calls == 10


def test_every_deny_pattern_stays_linear_on_adversarial_repeats():
    child = subprocess.Popen(
        [sys.executable, __file__],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    lines: queue.Queue = queue.Queue()

    def read() -> None:
        with child.stdout as output:
            for line in output:
                lines.put(line)
        lines.put(None)  # end of output: the child exited

    threading.Thread(target=read, daemon=True).start()
    slow, other, current, ready, finished = [], [], "start", False, False
    try:
        while not finished:
            try:
                line = lines.get(timeout=STALL_S if ready else STARTUP_S)
            except queue.Empty:
                wait = f"no answer in {STALL_S:.0f} s (exponential)" if ready else f"not ready in {STARTUP_S:.0f} s"
                slow.append(f"{current}: {wait}")
                break
            if line is None:
                break
            line = line.rstrip("\n")
            if line == "ready":
                ready = True
            elif line.startswith("case "):
                current = line[5:]
            elif line.startswith("slow "):
                slow.append(line[5:])
            elif line == "done":
                finished = True
            else:
                other.append(line)
    finally:
        child.kill()
        child.wait()
    output = "\n".join(other[-30:])
    assert finished or slow, f"the sweep stopped at {current} (exit {child.returncode}):\n{output}"
    assert not slow, "\n".join(slow)


if __name__ == "__main__":
    _sweep(lambda line: print(line, flush=True))

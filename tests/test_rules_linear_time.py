"""Each rules pass is linear in input size (nightly only: ``LCC_TIMING=1``).

PR #103 fixed a quadratic regex that no output invariant could see. This doubles a fixed hostile
shape and requires at most ``LIMIT`` times the time. The shapes are the ones that hurt before or
can: one long run of word characters with no separator in a result, in the goal and in a command,
and a long transcript with many calls on the same files.

How it is timed (``doubling_ratio``): one untimed run per size first, so caches and each size's
stash are in their steady state; then ``ROUNDS`` rounds that alternate the two sizes, each run
with the garbage collector off (as ``timeit`` does); the ratio is the fastest large run over the
fastest small run. Each size has its own stash directory, so a cost that grows with the stash
(one listing per stored blob, say) still shows: the large input fills a stash twice as big.

What it does not time: writing a new blob. The stash is content-addressed, so after the warm-up
every timed ``put`` finds its blob already there and only re-reads and touches it; the first
write of a blob (``_write_private``) runs only in the untimed warm-up. The old measure missed it
too: locally its best of 3 was a second or third run every time (6 of 6), after the first run
had written the blobs and taken about twice as long.

Until December 2026 it took the best of 3 runs of the small input and then of the large one,
both in one stash. On some GitHub runners that read 2.4x to 2.9x for ``calls``/``stashed``, the
case that writes a file per call, while the same host gave 1.9x to 2.1x with this measure (ten
runners sampled on 2026-12-11), so it failed nights for no change in the code.
"""

from __future__ import annotations

import gc
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from invariants import PRODUCT_MODES, compact

pytestmark = pytest.mark.skipif(
    not os.environ.get("LCC_TIMING"), reason="timing property: nightly only (LCC_TIMING=1)"
)

LIMIT = 2.5
ROUNDS = 9
FLOOR_NS = 5_000_000  # a small run under 5 ms is compared as 5 ms: too short to time
STUB_SIZE = 2_000_000
MODES = ("lossy", *PRODUCT_MODES[1:])
Shape = Callable[[int], tuple[list[dict[str, Any]], str]]


@pytest.fixture(autouse=True)
def _private_stash(tmp_path, monkeypatch):
    monkeypatch.setenv("LCC_STASH_DIR", str(tmp_path / "stash"))


def _call(n: int, tool: str, args: dict[str, Any], text: str) -> list[dict[str, Any]]:
    return [{"role": "assistant", "text": "", "toolUses": [
                {"tool_use_id": f"c{n}", "tool": tool, "input": args}]},
            {"role": "user", "text": "", "toolResults": [{"tool_use_id": f"c{n}", "text": text}]}]


def _tail() -> list[dict[str, Any]]:
    return [{"role": "user", "text": f"next {i}"} for i in range(7)]


def run_in_result(size: int) -> tuple[list[dict[str, Any]], str]:
    return [{"role": "user", "text": "fix the parser"},
            *_call(0, "Bash", {"command": "cat dump"}, "a1" * (size // 2)), *_tail()], "parser"


def run_in_goal(size: int) -> tuple[list[dict[str, Any]], str]:
    return [{"role": "user", "text": "fix"}, *_call(0, "Read", {"file_path": "/w/a.py"}, "x\n" * 99),
            *_tail()], "a-" * (size // 2)


def run_in_command(size: int) -> tuple[list[dict[str, Any]], str]:
    return [{"role": "user", "text": "fix"},
            *_call(0, "Bash", {"command": "echo " + "a/" * (size // 2)}, "ok\n" * 99),
            *_tail()], "parser"


def many_calls(size: int) -> tuple[list[dict[str, Any]], str]:
    n = size // 100  # 100 chars of transcript per call
    messages = [{"role": "user", "text": "fix a.py"}]
    for i in range(n):
        path = f"/w/src/m{i % 9}.py"
        tool, args = [("Read", {"file_path": path}), ("Edit", {"file_path": path}),
                      ("Bash", {"command": f"grep -rn m{i % 9} src"})][i % 3]
        messages += _call(i, tool, args, f"line {i}\n" * 12)
    return [*messages, *_tail()], "a.py"


SHAPES = {"result": (run_in_result, 20_000), "goal": (run_in_goal, 20_000),
          "command": (run_in_command, 20_000), "calls": (many_calls, 80_000)}


def _timed(run: Callable[[], object]) -> int:
    gc.collect()
    was_on = gc.isenabled()
    gc.disable()
    try:
        started = time.perf_counter_ns()
        run()
        return time.perf_counter_ns() - started
    finally:
        if was_on:
            gc.enable()


def doubling_ratio(small: Callable[[], object], large: Callable[[], object]) -> tuple[float, str]:
    """Fastest ``large()`` over fastest ``small()`` (see the module docstring), and the samples."""
    small()
    large()
    times: tuple[list[int], list[int]] = ([], [])
    for _ in range(ROUNDS):
        times[0].append(_timed(small))
        times[1].append(_timed(large))
    fast_small, fast_large = min(times[0]), min(times[1])
    ratio = fast_large / max(fast_small, FLOOR_NS)
    ms = [" ".join(f"{t / 1e6:.1f}" for t in sizes) for sizes in times]
    return ratio, (f"{fast_small / 1e6:.1f} ms -> {fast_large / 1e6:.1f} ms, {ratio:.2f}x "
                   f"(limit {LIMIT}x); small runs [{ms[0]}] ms, large runs [{ms[1]}] ms")


@pytest.mark.parametrize("shape, mode", [(shape, mode) for shape in SHAPES for mode in MODES])
def test_doubling_the_input_at_most_doubles_the_time(
    shape: str, mode: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    build, size = SHAPES[shape]

    def run(n: int) -> Callable[[], object]:
        payload, goal = build(n)
        stash = str(tmp_path / f"stash-{n}")

        def once() -> object:
            monkeypatch.setenv("LCC_STASH_DIR", stash)
            return compact(payload, mode, goal)

        return once

    ratio, detail = doubling_ratio(run(size), run(size * 2))
    print(f"{mode} on '{shape}' {size} -> {size * 2}: {detail}")
    assert ratio <= LIMIT, f"{mode} on '{shape}': {size} -> {size * 2} took {detail}"


def _spin(units: int) -> int:
    total = 0
    for i in range(units):
        total += i
    return total


@pytest.mark.parametrize("share, fails", [(0.0, False), (0.5, True)])
def test_the_measure_fails_a_pass_with_a_quadratic_term(share: float, fails: bool) -> None:
    """Linear work passes; the same work plus an n**2 term worth half the small run fails (3x).

    Guards the measure itself: a change to ``doubling_ratio`` or ``LIMIT`` that would let a
    quadratic pass through fails here.
    """

    def run(n: int) -> Callable[[], object]:
        return lambda: _spin(n + int(share / (1 - share) * n * n / STUB_SIZE))

    ratio, detail = doubling_ratio(run(STUB_SIZE), run(2 * STUB_SIZE))
    print(f"stub with a {share:.0%} quadratic share: {detail}")
    assert (ratio > LIMIT) is fails, detail

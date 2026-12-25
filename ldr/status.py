"""Show runs in progress, followed by the latest saved result; never execute a target."""

from __future__ import annotations

import os
import sys
import time

from .supervisor import RUNS, read_state






def _output(path: str) -> list[str]:
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError:
        return []
    return data.decode("utf-8", "replace").splitlines()


def render(directory: str) -> str:
    from .waiter import describe_progress

    state = read_state(directory) or {}
    run = state.get("run") or os.path.basename(directory)
    lines = []
    if state.get("state") != "finished":
        lines.append(f"RUN {run}: {state.get('state', 'unknown')}")
        if state.get("state") == "running":
            lines.append(describe_progress(state))
            if state.get("started_at"):
                lines.append(f"started {time.time() - state['started_at']:.0f}s ago")
    else:
        spent = (state.get("ended_at") or 0) - (state.get("started_at") or 0)
        lines.append(f"RUN {run}: finished in {spent:.1f}s, exit code {state.get('exit_code')}")
        if state.get("store_run_id"):
            lines.append(f"stored run: {state['store_run_id']}  ")
        if state.get("message"):
            lines.append(state["message"])
        lines.append("result: .ldr/latest/result.txt and .ldr/latest/result.json")
    for name, label in (("stdout.log", "output"), ("stderr.log", "errors")):
        tail = _output(os.path.join(directory, name))
        if tail:
            lines.append(f"{'end of ' if state.get('state') == 'finished' else 'latest '}{label}:")
            lines.extend(f"  {line}" for line in tail)
    return "\n".join(lines)


def main(argv, ldr_dir: str | None = None) -> int:
    ldr_dir = ldr_dir or os.path.join(os.getcwd(), ".ldr")
    if argv:
        print("usage: ldr status", file=sys.stderr)
        return 2
    directory = os.path.join(ldr_dir, RUNS)
    running = []
    if os.path.isdir(directory):
        for name in sorted(os.listdir(directory)):
            path = os.path.join(directory, name)
            state = read_state(path)
            if (state and state.get("state") != "finished") or (state is None and os.path.isdir(path) and not os.path.isfile(os.path.join(path, "result.json"))):
                running.append(path)
    for path in running:
        print(render(path))
    latest = os.path.join(ldr_dir, "latest", "result.txt")
    try:
        with open(latest, encoding="utf-8") as handle:
            print(handle.read(), end="")
    except FileNotFoundError:
        if not running:
            print("No runs recorded here.", file=sys.stderr)
            return 2
    return 0

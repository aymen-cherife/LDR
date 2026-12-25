"""Token-bounded human and agent-readable trace rendering."""

from __future__ import annotations

import shlex

from .node import Node

C = {
    "dim": "\033[90m",
    "fn": "\033[36m",
    "val": "\033[32m",
    "err": "\033[31m",
    "warn": "\033[33m",
    "off": "\033[0m",
}

MAX_ARGS = 6


def _compact_value(value: str, limit: int = 260) -> str:
    if len(value) <= limit:
        return value
    head = (limit * 2) // 3
    tail = limit - head - 23
    return value[:head] + f"... <{len(value)-head-tail} characters omitted; full stored detail: .ldr/traces.sqlite3> ..." + value[-tail:]


def _sig(node: Node, color: bool) -> str:
    items = list(node.in_.items())
    cap = len(items) if node.error and not node.handled else MAX_ARGS
    extra = len(items) - cap
    arguments = ", ".join(f"{key}={value}" for key, value in items[:cap])
    if extra > 0:
        arguments += f", +{extra} more (full stored detail: .ldr/traces.sqlite3)"
    name = f"{C['fn']}{node.name}{C['off']}" if color else node.name
    head = f"{name}({arguments})"
    if node.error and node.handled:
        tail = f" ~ handled {node.error}"
    elif node.error:
        tail = f" ! {C['err']}{node.error}{C['off']}" if color else f" ! {node.error}"
    elif node.out is not None:
        tail = f" -> {C['val']}{node.out}{C['off']}" if color else f" -> {node.out}"
    else:
        tail = ""
    location = f" @ {node.location}" if node.location else ""
    return head + tail + location


def _failing(node: Node) -> bool:
    return (node.error is not None and not node.handled) or any(
        _failing(child) for child in node.children
    )


def _collapse(children: list[Node]) -> list[tuple[Node, int]]:
    output: list[list] = []
    for child in children:
        key = (
            child.code_id,
            tuple(sorted(child.in_.items())),
            child.out,
            child.error,
            child.handled,
            tuple(
                (name, change.get("before"), change.get("after"))
                for name, change in sorted(child.input_changes.items())
            ),
            len(child.children),
        )
        if output and output[-1][2] == key and not child.children:
            output[-1][1] += 1
        else:
            output.append([child, 1, key])
    return [(child, count) for child, count, _ in output]


def _informative(node: Node) -> bool:
    if node.error:
        return True
    if node.in_ or node.out not in (None, "None"):
        return True
    return any(_informative(child) for child in node.children)


def tree(
    node: Node,
    color: bool = False,
    depth: int = 0,
    max_depth: int = 99,
    prune: bool = False,
    count: int = 1,
    failure_only: bool = False,
) -> list[str]:
    if depth > max_depth:
        return ["  " * depth + f"[{node.count()} displayed call(s) omitted below this depth; recorded evidence: .ldr/traces.sqlite3]"]
    head = "  " * depth + _sig(node, color)
    if count > 1:
        head += f"   x{count}"
    output = [head]
    for line in node.lines:
        output.append("  " * (depth + 1) + line)
    for name, change in list(node.input_changes.items())[:3]:
        before = _compact_value(change.get("before", "<unavailable>"))
        after = _compact_value(change.get("after", "<unavailable>"))
        output.append(
            "  " * (depth + 1)
            + f"INPUT MUTATION {name}: {before} -> {after}"
        )
    if len(node.input_changes) > 3:
        output.append(
            "  " * (depth + 1)
            + f"[{len(node.input_changes) - 3} more mutated input(s); full stored detail: .ldr/traces.sqlite3]"
        )
    children = node.children
    if failure_only:
        failing_children = [child for child in children if _failing(child)]
        context_children: list[Node] = []
        if node.error is not None and not node.handled:
            context_children = [
                child for child in children if not _failing(child) and _informative(child)
            ][-8:]
        selected = {id(child) for child in failing_children + context_children}
        children = [child for child in children if id(child) in selected]
    elif prune:
        children = [child for child in children if _informative(child)]
    hidden = [child for child in node.children if all(child is not shown for shown in children)]
    if hidden:
        output.append("  " * (depth + 1) + f"[{sum(child.count() for child in hidden)} displayed call(s) omitted; recorded evidence: .ldr/traces.sqlite3]")
    for child, repetitions in _collapse(children):
        output.extend(
            tree(
                child,
                color,
                depth + 1,
                max_depth,
                prune,
                repetitions,
                failure_only and _failing(child),
            )
        )
    return output


def _bounded(lines: list[str], max_lines: int) -> list[str]:
    if max_lines <= 0 or len(lines) <= max_lines:
        return lines
    if max_lines < 8:
        return lines[:max_lines] + [f"[... {len(lines)-max_lines} rendered lines omitted; recorded evidence: .ldr/traces.sqlite3 ...]"]
    head = max(3, (max_lines * 2) // 3)
    tail = max_lines - head - 1
    omitted = len(lines) - head - tail
    return lines[:head] + [f"[... {omitted} rendered lines omitted; recorded evidence: .ldr/traces.sqlite3 ...]"] + lines[-tail:]


def _render_capture_limits(
    truncated: bool,
    dropped_nodes: int,
    sampled_nodes: int,
    max_nodes: int | None,
    recorded: int | None,
) -> list[str]:
    parts = [f"recorded={recorded}"]
    if max_nodes is not None:
        parts.append(f"max-nodes={max_nodes}")
    parts.extend(
        (
            f"truncated={truncated}",
            f"overflow={dropped_nodes}",
            f"sampled={sampled_nodes}",
        )
    )
    return ["", "CAPTURE LIMITS: " + " ".join(parts)]


def _render_suggested_inspections(suggestions: list[dict]) -> list[str]:
    lines: list[str] = ["", "SUGGESTED PLACES TO LOOK"]
    if not suggestions:
        lines.append("  No completed project frame could be ranked from this capture.")
        lines.append("  Review .ldr/latest/result.json frame_index or correct the source scope.")
        return lines
    for position, suggestion in enumerate(suggestions, 1):
        location = (
            f" @ {suggestion.get('location')}"
            if suggestion.get("location")
            else ""
        )
        lines.append(
            f"{position}. frame {suggestion.get('id')} — "
            f"{suggestion.get('function')}{location}"
        )
        for reason in suggestion.get("reasons", []):
            lines.append(f"   Reason: {reason}")
        if suggestion.get("match_strategy") == "all_calls":
            calls = suggestion.get("evidence", {}).get("recorded_calls")
            lines.append(f"   Inspect: all {calls} recorded calls of this function")
        lines.append(f"   Address: {suggestion.get('frame_id')}")
    lines.append("  These are evidence-ranked follow-ups, not claimed bug locations.")
    return lines


def render_run(
    roots: list[Node],
    color: bool = False,
    truncated: bool = False,
    full: bool = False,
    max_lines: int = 200,
    dropped_nodes: int = 0,
    sampled_nodes: int = 0,
    *,
    frame_index: dict | None = None,
    suggestions: list[dict] | None = None,
    command_target: str | None = None,
    scope: list[str] | None = None,
    status: dict | None = None,
    max_nodes: int | None = None,
    total_calls: int | None = None,
) -> str:
    blocks: list[str] = []
    failed = [root for root in roots if _failing(root)]
    if failed and not full:
        blocks.append("FAILED PATH")
        for root in failed:
            blocks.extend(tree(root, color, prune=True, failure_only=True))
        total = total_calls if total_calls is not None else sum(root.count() for root in roots)
        shown = sum(root.count() for root in failed)
        if total > shown:
            blocks.extend(("", f"[{total - shown} recorded call(s) outside this failure context; recorded evidence: .ldr/traces.sqlite3]"))
    else:
        blocks.append("FULL TRACE")
        top = roots if full else [root for root in roots if _informative(root)]
        for root, repetitions in _collapse(top):
            blocks.extend(tree(root, color, prune=not full, count=repetitions))
        if total_calls is not None:
            omitted = total_calls - sum(root.count() for root in top)
            if omitted > 0:
                blocks.append(f"[{omitted} recorded call(s) omitted from this view; recorded evidence: .ldr/traces.sqlite3]")
    if truncated and dropped_nodes:
        detail = (
            f"; {dropped_nodes} overflow path(s) switched to exception-only monitoring"
            if dropped_nodes
            else ""
        )
        blocks.extend(
            ("", f"[trace node budget reached{detail}; late exceptions remain visible]")
        )
    elif truncated and not sampled_nodes:
        blocks.extend(("", "[trace capture is incomplete; consult CAPTURE LIMITS]"))
    if sampled_nodes:
        blocks.extend((
            "",
            f"[{sampled_nodes} repetitive call(s) sampled; early and power-of-two calls retained]",
        ))
    if suggestions is not None:
        blocks.extend(_render_suggested_inspections(suggestions))
    if truncated or sampled_nodes:
        recorded = (
            status.get("recorded_nodes")
            if status is not None
            else sum(root.count() for root in roots)
        )
        blocks.extend(
            _render_capture_limits(
                truncated, dropped_nodes, sampled_nodes, max_nodes, recorded
            )
        )
    return "\n".join(_bounded(blocks, max_lines))

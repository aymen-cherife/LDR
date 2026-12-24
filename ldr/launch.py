"""Start recording in the project interpreter, or dispatch a public command."""

from __future__ import annotations

import os
import sys



def _light_run(argv: list[str]):
    """Choose the source root for a recording before loading the full CLI."""
    if len(argv) < 2 or argv[0] != "run" or argv[1].startswith("-"):
        return None
    before = argv[:argv.index("--")] if "--" in argv else argv
    if {"-h", "--help", "--version"} & set(before) or os.environ.get("LDR_RUN_CHILD"):
        return None
    from .project import detect_runner, infer_project_root
    try:
        mode = detect_runner(argv[1], argv[2:])
    except ValueError:
        return None
    return mode, infer_project_root(mode, argv[1], argv[2:], os.path.realpath(os.getcwd()))


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if sys.version_info < (3, 12):
        from .cli import main as full  # prints the version message

        return full(argv)
    if argv and argv[0] == "status":
        from .status import main as status

        return status(argv[1:])
    light = _light_run(argv)
    if light is None:
        from .cli import main as full

        return full(argv)
    from .redact import register_argv_secrets

    register_argv_secrets(argv)
    from .waiter import run

    return run(argv, light[1])


if __name__ == "__main__":
    raise SystemExit(main())

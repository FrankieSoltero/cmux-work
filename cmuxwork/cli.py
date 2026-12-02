"""Command-line dispatch for cmux-work. Command modules are imported lazily."""
import sys

from cmuxwork import config

USAGE = (
    "usage: cmux-work [pick]\n"
    "       cmux-work <project> [--resume <id>]\n"
    "       cmux-work stop [<project>] [--force] [--worker <name>]\n"
    "       cmux-work forget <project>\n"
    "       cmux-work add <project>\n"
    "       cmux-work home\n"
    "       cmux-work watch [--wait]"
)


def _clean(text: str) -> str:
    """`text` with every non-printable character replaced by `?`.

    Exception text can echo a project name or cmux's output; printed raw, an
    escape or newline in it could drive the terminal.
    """
    return "".join(ch if ch.isprintable() else "?" for ch in text)


def _usage_error(message: str) -> int:
    print(f"cmux-work: {message}\n{USAGE}", file=sys.stderr)
    return config.EXIT_USAGE


def _dispatch(argv: list[str]) -> int:
    if not argv or argv == ["pick"]:
        from cmuxwork import picker
        return picker.cmd_pick()
    first, rest = argv[0], argv[1:]
    if first == "pick":
        return _usage_error("pick takes no arguments")
    if first == "home":
        if rest:
            return _usage_error("home takes no arguments")
        from cmuxwork import workspace
        return workspace.cmd_home()
    if first == "watch":
        if rest not in ([], ["--wait"]):
            return _usage_error("watch takes no arguments except --wait")
        from cmuxwork import watch
        return watch.cmd_watch(True) if rest else watch.cmd_watch()
    if first == "forget":
        if len(rest) != 1 or rest[0].startswith("-"):
            return _usage_error("forget needs exactly one project name")
        from cmuxwork import stop_cli
        return stop_cli.cmd_forget(rest[0])
    if first == "add":
        if len(rest) != 1 or rest[0].startswith("-"):
            return _usage_error("add needs exactly one project name")
        from cmuxwork import workspace
        return workspace.cmd_add(rest[0])
    if first == "stop":
        return _stop(rest)
    if first.startswith("-"):
        return _usage_error(f"unknown option {first}")
    resume = None
    if rest:
        if len(rest) == 2 and rest[0] == "--resume" and not rest[1].startswith("-"):
            resume = rest[1]
        else:
            return _usage_error("expected: --resume <id>")
    from cmuxwork import workspace
    return workspace.cmd_open(first, resume)


def _stop(rest: list[str]) -> int:
    """`stop [<project>] [--force] [--worker <name>]`, `--force` in any position.

    `--worker` needs a project name and one of `WORKER_NAMES`; the main
    session cannot be stopped on its own.
    """
    worker = None
    others: list[str] = []
    index = 0
    while index < len(rest):
        arg = rest[index]
        if arg == "--worker":
            if worker is not None:
                return _usage_error("--worker may be given only once")
            if index + 1 >= len(rest):
                return _usage_error("--worker needs a worker name")
            worker = rest[index + 1]
            index += 2
            continue
        others.append(arg)
        index += 1
    force = "--force" in others
    names = [a for a in others if a != "--force"]
    if len(names) > 1 or any(n.startswith("-") for n in names):
        return _usage_error("invalid arguments for stop")
    if worker is None:
        from cmuxwork import stop_cli
        return stop_cli.cmd_stop(names[0] if names else None, force)
    from cmuxwork import workers
    if worker not in workers.WORKER_NAMES:
        return _usage_error(
            f"--worker takes one of {', '.join(workers.WORKER_NAMES)}"
            " (the main session cannot be stopped on its own)")
    if not names:
        return _usage_error("--worker needs a project name")
    from cmuxwork import stop_cli
    return stop_cli.cmd_stop(names[0], force, worker)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        return _dispatch(list(args))
    except Exception as exc:
        if isinstance(exc, ValueError) or type(exc).__name__ == "CmuxError":
            print(f"cmux-work: {_clean(str(exc))}", file=sys.stderr)
            return config.EXIT_FAIL
        raise

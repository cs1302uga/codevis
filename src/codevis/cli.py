"""Reports the installed Codevis version and supported commands."""

import argparse
import importlib.metadata


def main() -> None:
    """Prints help or the installed version and rejects unfinished commands.

    Raises:
        SystemExit: Help and version exit with 0. Invalid or unsupported
            requests exit with 2 before reading a file or starting a guest.
    """
    parser = argparse.ArgumentParser(
        prog="codevis",
        description="Codevis installation preview. Product commands are "
        "not yet supported.",
        allow_abbrev=False,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {importlib.metadata.version('codevis')}",
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=("trace", "render", "visualize", "breakpoints", "list"),
        help="Planned commands (unsupported in this preview).",
    )
    parser.add_argument(
        "inputs", nargs=argparse.REMAINDER, help=argparse.SUPPRESS
    )
    args = parser.parse_args()
    if args.command:
        parser.error(f"{args.command} is not yet supported")
    parser.print_help()

"""CLI entry point for asciinema-edit."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from asciinema_edit.cast import Cast


def _output(cast: Cast, dest: str | None) -> None:
    if dest:
        cast.save(dest)
    else:
        sys.stdout.write(cast.dumps())


def cmd_embed(args: argparse.Namespace) -> None:
    cast = Cast.load(args.cast_file)
    snippet = cast.embed(
        cdn_version=args.cdn_version,
        cols=args.cols,
        rows=args.rows,
        autoplay=args.autoplay,
        loop=args.loop,
        theme=args.theme,
        poster=args.poster,
        offline=args.offline,
    )
    if args.output:
        Path(args.output).write_text(snippet, encoding="utf-8")
    else:
        sys.stdout.write(snippet + "\n")


def cmd_redact(args: argparse.Namespace) -> None:
    cast = Cast.load(args.cast_file)
    for pattern in args.pattern:
        cast = cast.redact(pattern=pattern, replacement=args.replacement)
    _output(cast, args.output)


def cmd_insert_relative(args: argparse.Namespace) -> None:
    cast = Cast.load(args.cast_file)
    cast = cast.insert_relative(
        text=args.text,
        line=args.line,
        col=args.col,
        color=args.color,
        start=args.start,
        end=args.end,
    )
    _output(cast, args.output)


def cmd_insert_absolute(args: argparse.Namespace) -> None:
    cast = Cast.load(args.cast_file)
    cast = cast.insert_absolute(
        text=args.text,
        line=args.line,
        col=args.col,
        color=args.color,
        start=args.start,
        end=args.end,
    )
    _output(cast, args.output)


def cmd_cut(args: argparse.Namespace) -> None:
    cast = Cast.load(args.cast_file)
    cast = cast.cut(start=args.start, end=args.end)
    _output(cast, args.output)


def cmd_join(args: argparse.Namespace) -> None:
    casts = [Cast.load(f) for f in args.cast_files]
    merged = Cast.join(casts, pause=args.pause)
    _output(merged, args.output)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="asciinema-edit",
        description="Post-processing tool for asciinema v2/v3 cast files",
    )
    parser.add_argument("--version", action="version", version="%(prog)s 1.0.0")
    sub = parser.add_subparsers(dest="command", required=True)

    # -- embed --------------------------------------------------------------
    p = sub.add_parser("embed", help="Generate self-contained HTML snippet")
    p.add_argument("cast_file", help="Input .cast file")
    p.add_argument("--cdn-version", default="3.15.1", help="asciinema-player version")
    p.add_argument("--cols", type=int, default=None)
    p.add_argument("--rows", type=int, default=None)
    p.add_argument("--autoplay", action="store_true")
    p.add_argument("--loop", action="store_true")
    p.add_argument("--theme", default=None)
    p.add_argument("--poster", default=None)
    p.add_argument("--offline", action="store_true", help="Inline player JS/CSS for offline use")
    p.add_argument("-o", "--output", default=None, help="Output file (default: stdout)")
    p.set_defaults(func=cmd_embed)

    # -- redact -------------------------------------------------------------
    p = sub.add_parser("redact", help="Redact text matching patterns")
    p.add_argument("cast_file", help="Input .cast file")
    p.add_argument("--pattern", "-p", action="append", required=True, help="Regex pattern (repeatable)")
    p.add_argument("--replacement", "-r", default="X", help="Replacement character/string")
    p.add_argument("-o", "--output", default=None)
    p.set_defaults(func=cmd_redact)

    # -- insert-relative ----------------------------------------------------
    _insert_help = dict(
        cast_file="Input .cast file",
        text=None,
        line="1-based line",
        col="1-based column",
        color="Color name, SGR code, or #hex",
        start="Start time (seconds)",
        end="End time (seconds)",
    )

    p = sub.add_parser("insert-relative", help="Insert text overlay (no scroll protection)")
    p.add_argument("cast_file", help=_insert_help["cast_file"])
    p.add_argument("--text", required=True)
    p.add_argument("--line", type=int, required=True, help=_insert_help["line"])
    p.add_argument("--col", type=int, required=True, help=_insert_help["col"])
    p.add_argument("--color", default=None, help=_insert_help["color"])
    p.add_argument("--start", type=float, required=True, help=_insert_help["start"])
    p.add_argument("--end", type=float, required=True, help=_insert_help["end"])
    p.add_argument("-o", "--output", default=None)
    p.set_defaults(func=cmd_insert_relative)

    # -- insert-absolute ----------------------------------------------------
    p = sub.add_parser("insert-absolute", help="Insert text overlay pinned with scroll margins")
    p.add_argument("cast_file", help=_insert_help["cast_file"])
    p.add_argument("--text", required=True)
    p.add_argument("--line", type=int, required=True, help=_insert_help["line"])
    p.add_argument("--col", type=int, required=True, help=_insert_help["col"])
    p.add_argument("--color", default=None, help=_insert_help["color"])
    p.add_argument("--start", type=float, required=True, help=_insert_help["start"])
    p.add_argument("--end", type=float, required=True, help=_insert_help["end"])
    p.add_argument("-o", "--output", default=None)
    p.set_defaults(func=cmd_insert_absolute)

    # -- cut ----------------------------------------------------------------
    p = sub.add_parser("cut", help="Remove a time range")
    p.add_argument("cast_file", help="Input .cast file")
    p.add_argument("--start", type=float, required=True)
    p.add_argument("--end", type=float, required=True)
    p.add_argument("-o", "--output", default=None)
    p.set_defaults(func=cmd_cut)

    # -- join ---------------------------------------------------------------
    p = sub.add_parser("join", help="Concatenate cast files")
    p.add_argument("cast_files", nargs="+", help="Two or more .cast files")
    p.add_argument("--pause", type=float, default=1.0, help="Pause between recordings (seconds)")
    p.add_argument("-o", "--output", default=None)
    p.set_defaults(func=cmd_join)

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()

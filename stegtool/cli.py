"""Command-line interface for the Image Steganography Tool."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .analysis import save_analysis_json, save_comparison_figure
from .core import (
    SteganographyError,
    embed_file,
    extract_file,
    inspect_stego,
    max_payload_bytes,
    raw_capacity_bytes,
)


def _print_json(data: dict[str, object]) -> None:
    print(json.dumps(data, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stegtool",
        description="Hide supported files in PNG images using RGB LSB steganography.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    capacity = subparsers.add_parser("capacity", help="Show a cover image's capacity.")
    capacity.add_argument("cover", type=Path)
    capacity.add_argument("--filename", default="secret.txt")

    hide = subparsers.add_parser("hide", help="Hide a secret file in a cover image.")
    hide.add_argument("cover", type=Path)
    hide.add_argument("secret", type=Path)
    hide.add_argument("output", type=Path)

    inspect = subparsers.add_parser("inspect", help="Read stego metadata without extracting.")
    inspect.add_argument("stego", type=Path)

    extract = subparsers.add_parser("extract", help="Extract and verify a hidden file.")
    extract.add_argument("stego", type=Path)
    extract.add_argument("output_directory", type=Path)
    extract.add_argument("--overwrite", action="store_true")

    analyze = subparsers.add_parser("analyze", help="Compare cover and stego images.")
    analyze.add_argument("cover", type=Path)
    analyze.add_argument("stego", type=Path)
    analyze.add_argument("--figure", type=Path, help="Write a PNG comparison figure.")
    analyze.add_argument("--json", dest="json_path", type=Path, help="Write metrics as JSON.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "capacity":
            _print_json(
                {
                    "cover": str(args.cover.resolve()),
                    "raw_capacity_bytes": raw_capacity_bytes(args.cover),
                    "max_payload_bytes": max_payload_bytes(args.cover, args.filename),
                    "filename": Path(args.filename).name,
                }
            )
        elif args.command == "hide":
            _print_json(embed_file(args.cover, args.secret, args.output).to_dict())
        elif args.command == "inspect":
            _print_json(inspect_stego(args.stego).to_dict())
        elif args.command == "extract":
            _print_json(
                extract_file(
                    args.stego,
                    args.output_directory,
                    overwrite=args.overwrite,
                ).to_dict()
            )
        elif args.command == "analyze":
            figure_path = args.figure or args.stego.with_name(f"{args.stego.stem}_analysis.png")
            result = save_comparison_figure(args.cover, args.stego, figure_path)
            if args.json_path:
                save_analysis_json(result, args.json_path)
            response = result.to_dict()
            response["figure_path"] = str(figure_path.resolve())
            if args.json_path:
                response["json_path"] = str(args.json_path.resolve())
            _print_json(response)
    except (SteganographyError, FileExistsError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


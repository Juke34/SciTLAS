#!/usr/bin/env python3
"""Convert a YAML file to JSON (JSON output path derived from input filename)."""
import argparse
import json
import sys
import yaml
from pathlib import Path


def parse_args():
    help_text = """\
Usage: pixi run scripts/convert_yml_to_json.py [INPUT_YAML]

Convert a YAML file to JSON. The JSON output path is always derived from
the input filename by replacing the extension (.yml/.yaml -> .json).

Positional arguments:
  INPUT_YAML        Path to the input YAML file
                    (default: data/db.yml -> data/db.json)

Options:
  --gz              Also write a gzip-compressed <name>.json.gz

Example:
  pixi run scripts/convert_yml_to_json.py data/mydata.yml --gz
  -> data/mydata.json + data/mydata.json.gz

Rule: the JSON filename is always the same as the YAML filename, only the
extension changes.
"""
    parser = argparse.ArgumentParser(
        description=help_text,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "input",
        type=Path,
        nargs="?",
        default=Path("data/db.yml"),
        help="Path to the input YAML file (default: data/db.yml)",
    )
    parser.add_argument(
        "--gz",
        action="store_true",
        help="Also produce a gzip-compressed version (<name>.json.gz)",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    yml_path = args.input.resolve()

    if not yml_path.exists():
        print(f"ERROR: {yml_path} not found")
        sys.exit(1)

    if yml_path.suffix not in (".yml", ".yaml"):
        print(f"WARNING: '{yml_path.suffix}' is not a .yml/.yaml extension, but proceeding anyway.")

    # Output: same name, .json extension
    json_path = yml_path.with_suffix(".json")

    try:
        with yml_path.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as e:
        print(f"ERROR: Failed to parse YAML: {e}")
        sys.exit(1)

    with json_path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    size = json_path.stat().st_size
    print(f"Converted {yml_path} -> {json_path} ({size:,} bytes)")

    if args.gz:
        # Also produce a gzip-compressed version for faster network transfer
        import gzip

        gz_path = json_path.with_suffix(".json.gz")
        with json_path.open("rb") as f_in:
            with gzip.open(gz_path, "wb", compresslevel=9) as f_out:
                f_out.write(f_in.read())

        gz_size = gz_path.stat().st_size
        ratio = (1 - gz_size / size) * 100
        print(f"Compressed {json_path} -> {gz_path} ({gz_size:,} bytes, {ratio:.0f}% reduction)")


if __name__ == "__main__":
    main()

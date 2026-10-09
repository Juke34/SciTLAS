#!/usr/bin/env python3
"""
Populate data/db.yml with manual values from a CSV/TSV file.

The input file must contain a key column (default: `journal`) used to match
journals in the database, plus one or more value columns to populate. The key
column is never written to the database.

Values are stored as manual overrides:

    <field>:
      manual: {value: ..., date: "YYYY-MM-DD"}

so they are preserved across `build_dataset.py` runs.

Rules:
- Field absent in the database  -> populated as manual.
- Field present with same value -> no-op.
- Field present with different value -> NOT replaced, a warning is printed.
- Key matching no journal -> warning (listed at the end).
- Key matching several journals -> all are populated, an ambiguity warning is printed.

The script is idempotent: running it twice produces the same database.

Usage:
    python3 scripts/populate_manual.py --file data/data_raw/publisher_type/publisher_type.csv \
        --key publisher --fields publisher_type [--dry-run]
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import importlib
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_dataset import clean_string, norm_name, normalize_publisher  # noqa: E402


def get_yaml():
    try:
        return importlib.import_module("yaml")
    except ModuleNotFoundError as exc:
        raise RuntimeError("Missing PyYAML — run: pip install pyyaml") from exc


# ──────────────────────────────────────────────────────────────────────────────
# Input file loading
# ──────────────────────────────────────────────────────────────────────────────

def detect_separator(path: Path, first_line: str) -> str:
    """Detect the separator from the file extension, falling back to the header content."""
    name = path.name
    if name.endswith(".gz"):
        name = name[:-3]
    if name.endswith(".tsv"):
        return "\t"
    if name.endswith(".csv"):
        return ","
    # Unknown extension: guess from the header line
    if "\t" in first_line:
        return "\t"
    return ","


def load_input_file(path: Path, separator: str | None) -> list[dict[str, str]]:
    """Load a CSV/TSV file (optionally .gz) into a list of row dicts."""
    if not path.exists():
        raise FileNotFoundError(f"Input file not found: {path}")

    if path.name.endswith(".gz"):
        f = gzip.open(path, "rt", encoding="utf-8", newline="")
    else:
        f = path.open("r", encoding="utf-8", newline="")

    with f:
        first_line = f.readline()
        if not first_line:
            raise ValueError(f"Input file is empty: {path}")
        if separator is None:
            separator = detect_separator(path, first_line)
        f.seek(0)
        reader = csv.DictReader(f, delimiter=separator)
        rows = [dict(row) for row in reader]

    return rows


# ──────────────────────────────────────────────────────────────────────────────
# Value resolution and normalization
# ──────────────────────────────────────────────────────────────────────────────

def resolve_value(val: Any) -> Any:
    """Resolve a db value to a single value.

    Multi-source fields are stored as {source: value} dicts; the first
    non-empty value (in insertion order) is returned. Manual entries are
    stored as {value: ..., date: ...} and are unwrapped to their value.
    Plain values pass through.
    """
    if val is None:
        return None
    if isinstance(val, dict):
        # Manual entry: {value: ..., date: ...}
        if "value" in val and "date" in val:
            return resolve_value(val.get("value"))
        for v in val.values():
            if v is not None and str(v).strip() not in ("", "nan", "none"):
                return resolve_value(v)
        return None
    s = str(val).strip()
    if s == "" or s.lower() in ("nan", "none"):
        return None
    return val


def key_normalizer(key_col: str):
    """Return the normalization function used to match the key column."""
    if key_col.lower() == "publisher":
        return normalize_publisher
    return norm_name


def normalize_value(value: Any) -> str:
    """Normalize a value for comparison (case/diacritics/whitespace insensitive)."""
    return norm_name(str(value))


# ──────────────────────────────────────────────────────────────────────────────
# Population
# ──────────────────────────────────────────────────────────────────────────────

def populate(
    db_path: Path,
    rows: list[dict[str, str]],
    key_col: str,
    fields: list[str],
    date: str,
    dry_run: bool,
) -> int:
    yaml = get_yaml()
    with db_path.open("r", encoding="utf-8") as f:
        db = yaml.safe_load(f) or {}

    journals = db.get("journals", [])
    norm_key = key_normalizer(key_col)

    # Index journals by normalized key value
    index: dict[str, list[int]] = {}
    for i, j in enumerate(journals):
        k = resolve_value(j.get(key_col))
        if k is None:
            continue
        nk = norm_key(str(k))
        if nk:
            index.setdefault(nk, []).append(i)

    n_populated = 0
    n_same = 0
    n_conflicts = 0
    not_found: list[str] = []
    ambiguous: dict[str, int] = {}

    for row in rows:
        raw_key = (row.get(key_col) or "").strip()
        if not raw_key:
            continue
        nk = norm_key(raw_key)
        if not nk:
            not_found.append(raw_key)
            continue

        matches = index.get(nk, [])
        if not matches:
            not_found.append(raw_key)
            continue
        if len(matches) > 1:
            ambiguous[raw_key] = len(matches)

        for i in matches:
            entry = journals[i]
            for field in fields:
                raw_val = (row.get(field) or "").strip()
                if not raw_val:
                    continue
                existing = resolve_value(entry.get(field))
                if existing is None:
                    if not dry_run:
                        entry[field] = {"manual": {"value": raw_val, "date": date}}
                    n_populated += 1
                    jname = resolve_value(entry.get("journal"))
                    print(f"[populate] {jname}: {field} = {raw_val}")
                elif normalize_value(existing) == normalize_value(raw_val):
                    n_same += 1
                else:
                    n_conflicts += 1
                    jname = resolve_value(entry.get("journal"))
                    print(
                        f"[populate] WARNING: {jname}: {field} already has value "
                        f"'{existing}' (db) != '{raw_val}' (file) — keeping db value"
                    )

    if ambiguous:
        print(f"[populate] WARNING: {len(ambiguous)} key(s) matched multiple journals:")
        for k, n in sorted(ambiguous.items()):
            print(f"[populate]   - {k} -> {n} journals (all populated)")

    if not_found:
        print(f"[populate] WARNING: {len(not_found)} key(s) from the file matched no journal:")
        for k in sorted(set(not_found)):
            print(f"[populate]   - {k}")

    print(
        f"[populate] Summary: {n_populated} populated, {n_same} already present (same value), "
        f"{n_conflicts} conflict(s) (db value kept), {len(set(not_found))} key(s) not found"
    )

    if dry_run:
        print("[populate] Dry run: no changes written.")
        return 0

    if n_populated == 0:
        print("[populate] Nothing to write.")
        return 0

    with db_path.open("w", encoding="utf-8") as f:
        yaml.dump(db, f, allow_unicode=True, sort_keys=False, default_flow_style=False)
    print(f"[populate] Written: {db_path}")

    # Regenerate db.json (and db.json.gz)
    json_path = db_path.with_suffix(".json")
    with db_path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    with json_path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"[populate] Regenerated: {json_path}")

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Populate data/db.yml with manual values from a CSV/TSV file"
    )
    parser.add_argument(
        "--file", required=True,
        help="Input CSV/TSV file (.gz supported). Must contain a key column and value columns."
    )
    parser.add_argument(
        "--key", default="journal",
        help="Key column used to match journals in the db (default: journal). Never populated."
    )
    parser.add_argument(
        "--fields", default=None,
        help="Comma-separated list of columns to populate. Default: all columns except the key."
    )
    parser.add_argument(
        "--separator", default=None, choices=[",", "\t"],
        help="CSV separator (default: auto-detect from the file extension, .tsv -> tab, .csv -> comma)"
    )
    parser.add_argument(
        "--db", default="data/db.yml",
        help="Path to the database YAML file (default: data/db.yml)"
    )
    parser.add_argument(
        "--date", default=None,
        help="Date recorded in manual entries (default: today, YYYY-MM-DD)"
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Show what would change (and all warnings) without writing anything"
    )
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"ERROR: database not found: {db_path}")
        return 1

    date = args.date or dt.date.today().isoformat()

    try:
        rows = load_input_file(Path(args.file), args.separator)
    except (FileNotFoundError, ValueError) as exc:
        print(f"ERROR: {exc}")
        return 1

    if not rows:
        print("ERROR: input file has no data rows")
        return 1

    if args.fields:
        fields = [f.strip() for f in args.fields.split(",") if f.strip()]
    else:
        fields = [c for c in rows[0].keys() if c and c != args.key]

    if not fields:
        print("ERROR: no value columns to populate (all columns are the key?)")
        return 1

    header = list(rows[0].keys())
    missing = [f for f in fields if f not in header]
    if missing:
        print(f"ERROR: column(s) not found in input file: {', '.join(missing)}")
        print(f"Available columns: {', '.join(c for c in header if c)}")
        return 1

    if args.key not in header:
        print(f"ERROR: key column '{args.key}' not found in input file")
        print(f"Available columns: {', '.join(c for c in header if c)}")
        return 1

    print(f"[populate] File: {args.file} ({len(rows)} rows)")
    print(f"[populate] Key: {args.key} | Fields: {', '.join(fields)} | Date: {date}")
    if args.dry_run:
        print("[populate] DRY RUN — no changes will be written")

    return populate(db_path, rows, args.key, fields, date, args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""
Build data/db.yml from external sources configured
in config/column_mapping.yml.

Manual overrides added directly in data/db.yml under
    fieldname:
        manual: {value: ..., date: "YYYY-MM-DD"}
are preserved across runs (auto values are refreshed, manual ones never overwritten).

Usage:
    python3 scripts/build_dataset.py [--config config/column_mapping.yml] [--limit N] [--sample]
"""
from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path
from typing import Any

import polars as pl

from libraries import get_yaml, load_config, norm_name, normalize_key
from loaders import (
    HOOK_OUTPUTS, SourceConfigError, _parse_columns, field_options, load_source,
    validate_hook_settings, validate_source,
)

OUTPUT_YAML = Path("data/db.yml")


def _build_field_map(config: dict) -> tuple[dict[str, list[str]], list[str], list[str]]:
    """Keep frontend fields produced by each source, including hook outputs."""
    frontend_columns = config.get("frontend", {}).get("columns", [])
    keep_columns = [c["field"] for c in frontend_columns if not c["field"].startswith("_")]
    private = sorted(c["field"] for c in frontend_columns if c["field"].startswith("_"))
    if private:
        print(f"[build] Warning: private frontend fields excluded from output: {', '.join(private)}")
    frontend_fields = set(keep_columns)
    sources_cfg: dict[str, dict] = config.get("sources", {})
    fields_by_source = {}
    source_fields: set[str] = set()
    for src_name, src_cfg in sources_cfg.items():
        targets = {target for _, target, _ in _parse_columns(src_cfg.get("columns")).values()}
        targets.update(src_cfg.get("static_fields", {}))
        targets.update(HOOK_OUTPUTS.get(src_name, set()))
        public_targets = {t for t in targets if not t.startswith("_")}
        source_fields.update(public_targets)
        fields_by_source[src_name] = sorted(public_targets & frontend_fields)
    missing = frontend_fields - source_fields
    if missing:
        print(f"[build] Warning: frontend fields not defined by any source: {', '.join(sorted(missing))}")
    unlisted = source_fields - frontend_fields
    if unlisted:
        print(f"[build] Warning: source targets not listed in frontend and excluded from output: {', '.join(sorted(unlisted))}")
    return fields_by_source, sorted(frontend_fields), keep_columns


# ──────────────────────────────────────────────────────────────────────────────
# Source joining
# ──────────────────────────────────────────────────────────────────────────────

def _clean_val(v: Any) -> Any:
    """Return None for empty / NaN values."""
    if v is None:
        return None
    s = str(v).strip()
    if s == "" or s.lower() in ("nan", "none"):
        return None
    return v


def source_to_journals(
    df: pl.DataFrame,
    source_name: str,
    fields: list[str],
    journals: dict[str, dict[str, Any]],
) -> None:
    """Add all journal entries from a source DataFrame into the journals dict.

    Creates entries where they don't exist, or adds the source data to existing ones.
    """
    for row in df.to_dicts():
        jname = row.get("journal")
        if not jname:
            continue
        nj = norm_name(str(jname))
        if not nj:
            continue

        if nj not in journals:
            journals[nj] = {
                "journal": str(jname).strip(),
                "_norm_journal": nj,
                "fields": [],
            }
        entry = journals[nj]

        for field in fields:
            v = _clean_val(row.get(field))
            if v is None:
                continue
            if field not in entry or not isinstance(entry[field], dict):
                entry[field] = {}
            entry[field][source_name] = v


# ──────────────────────────────────────────────────────────────────────────────
# Manual overrides: load from existing YAML and re-inject
# ──────────────────────────────────────────────────────────────────────────────

def load_existing_manual_entries(path: Path, multi_source_fields: list[str]) -> dict[str, dict[str, Any]]:
    """Return {norm_journal: {field: manual_value}} from existing db.yml.

    Field names are matched with `normalize_key`, so manual values stored under an
    older spelling (e.g. "scimago rank") carry over to the canonical field.
    """
    if not path.exists():
        return {}
    yaml = get_yaml()
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    field_by_key: dict[str, str] = {}
    for field in multi_source_fields:
        key = normalize_key(field)
        if key in field_by_key and field_by_key[key] != field:
            raise ValueError(f"Ambiguous output fields: {field_by_key[key]!r} and {field!r}")
        field_by_key[key] = field
    result: dict[str, dict] = {}
    excluded_manual_fields: set[str] = set()
    for j in data.get("journals", []):
        journal_names = j.get("journal") or ""
        if isinstance(journal_names, dict):
            journal_names = [
                value.get("value") if isinstance(value, dict) else value
                for value in journal_names.values()
            ]
        else:
            journal_names = [journal_names]
        normalized_names = {norm_name(name) for name in journal_names if isinstance(name, str)}
        normalized_names.discard("")
        manual_fields: dict[str, Any] = {}
        for key, val in j.items():
            field = field_by_key.get(normalize_key(key))
            if field is None and isinstance(val, dict) and "manual" in val:
                excluded_manual_fields.add(key)
            if field and isinstance(val, dict) and "manual" in val:
                if field in manual_fields and manual_fields[field] != val["manual"]:
                    raise ValueError(f"Conflicting manual overrides for {j.get('journal')!r}, field {field!r}")
                manual_fields[field] = val["manual"]
        if manual_fields:
            for nj in normalized_names:
                if nj in result and result[nj] != manual_fields:
                    raise ValueError(f"Conflicting manual overrides for normalized journal {nj!r}")
                result[nj] = manual_fields
    if excluded_manual_fields:
        print("[build] Warning: manual fields not listed in frontend and excluded from output: "
              + ", ".join(sorted(excluded_manual_fields)))
    return result


def inject_manual_overrides(
    journals: dict[str, dict], manual_entries: dict[str, dict]
) -> None:
    for j in journals.values():
        overrides = manual_entries.get(j["_norm_journal"])
        if not overrides:
            continue
        for field, manual_val in overrides.items():
            if field not in j:
                j[field] = {}
            if not isinstance(j[field], dict):
                j[field] = {"base": j[field]}
            j[field]["manual"] = manual_val


# ──────────────────────────────────────────────────────────────────────────────
# Output serialization
# ──────────────────────────────────────────────────────────────────────────────

def _to_native(v: Any) -> Any:
    """Convert polars / numpy types and NaN to plain Python types."""
    if v is None:
        return None
    if isinstance(v, float) and v != v:  # NaN
        return None
    if hasattr(v, "item"):
        return v.item()
    return v


def journal_to_dict(j: dict, multi_source_fields: list[str]) -> dict | None:
    """Produce a clean, serialisable dict for one journal entry."""
    name = _to_native(j.get("journal", ""))
    if not name:
        return None
    out: dict[str, Any] = {"journal": name}

    fields_list = j.get("fields") or []
    if fields_list:
        out["fields"] = sorted(fields_list)

    for field in multi_source_fields:
        val = j.get(field)
        if val is None:
            continue
        if isinstance(val, dict):
            clean = {src: _to_native(sv) for src, sv in val.items() if _to_native(sv) is not None}
            if clean:
                out[field] = clean
        else:
            v = _to_native(val)
            if v is not None:
                out[field] = {"base": v}

    return out


def write_output(
    journals: dict[str, dict],
    source_dates: dict[str, str],
    multi_source_fields: list[str],
    keep_columns: list[str] | None = None,
    limit: int | None = None,
    frontend_columns: list[dict] | None = None,
) -> None:
    """Write the final db.yml output.

    If `keep_columns` is provided, only those columns are included in the output.
    If `frontend_columns` is provided, it is embedded as `_frontend_config` in the output.
    """
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    sources_meta = {src: {"date": date} for src, date in source_dates.items()}
    journal_list = [d for j in journals.values() if (d := journal_to_dict(j, multi_source_fields)) is not None]

    if keep_columns:
        for entry in journal_list:
            for k in [k for k in entry if k not in ("journal", "fields") + tuple(keep_columns)]:
                del entry[k]

    if limit is not None:
        journal_list = journal_list[:limit]

    payload: dict[str, Any] = {
        "generated": now,
        "sources": sources_meta,
        "journals": journal_list,
    }
    if frontend_columns:
        payload["_frontend_config"] = {"columns": frontend_columns}

    OUTPUT_YAML.parent.mkdir(parents=True, exist_ok=True)
    yaml = get_yaml()
    with OUTPUT_YAML.open("w", encoding="utf-8") as f:
        yaml.dump(payload, f, allow_unicode=True, sort_keys=False, default_flow_style=False)
    print(f"[build] Written: {OUTPUT_YAML}  ({len(journal_list)} journals)")


# ──────────────────────────────────────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────────────────────────────────────

def _apply_sample_mode(sources_cfg: dict[str, dict]) -> dict[str, dict]:
    """Replace configured raw file paths with their sample paths."""
    sample_sources = {}
    for src_name, src_cfg in sources_cfg.items():
        copy = dict(src_cfg)
        for file_key in ("file", "issn_type_file"):
            sample_file_key = f"sample_{file_key}"
            if sample_file_key in copy:
                copy[file_key] = copy.pop(sample_file_key)
        sample_sources[src_name] = copy

    return sample_sources


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build data/db.yml from external sources"
    )
    parser.add_argument(
        "--config", default="config/column_mapping.yml", help="Path to column mapping config"
    )
    parser.add_argument(
        "--limit", type=int, default=None,
        help="Limit the number of journal entries written to output (for testing)"
    )
    parser.add_argument(
        "--sample", action="store_true",
        help="Use 5% sample files from tests/fixtures/ instead of raw data"
    )
    args = parser.parse_args()

    config_path = Path(args.config)
    if not config_path.exists():
        print(f"ERROR: config not found: {config_path}")
        return 1

    config = load_config(config_path)
    sources_cfg: dict[str, dict] = config.get("sources", {})
    try:
        options = field_options(config)
        for src_name, src_cfg in sources_cfg.items():
            if src_cfg.get("enabled", True):
                validate_source(src_name, src_cfg)
                validate_hook_settings(src_name, options)
    except (ValueError, KeyError) as exc:
        print(f"ERROR: invalid configuration: {exc}")
        return 1

    if args.sample:
        print("[sample] Using 5% sample files from tests/fixtures/ …")
        sources_cfg = _apply_sample_mode(sources_cfg)

    fields_by_source, multi_source_fields, keep_columns = _build_field_map(config)

    # ── Preserve manual overrides from previous run's output ───────
    print("[build] Loading existing manual overrides …")
    try:
        manual_entries = load_existing_manual_entries(OUTPUT_YAML, multi_source_fields)
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 1
    if manual_entries:
        print(f"[build]   Preserving manual entries for {len(manual_entries)} journal(s)")

    journals: dict[str, dict[str, Any]] = {}
    source_dates: dict[str, str] = {}
    failures: list[str] = []

    print("[build] Loading sources …")

    for src_name, src_cfg in sources_cfg.items():
        if not src_cfg.get("enabled", True):
            print(f"[build] {src_name}: disabled")
            continue

        source_dates[src_name] = str(src_cfg.get("date") or "")

        src_file = src_cfg.get("file", "")
        if not Path(src_file).exists():
            print(f"[build] {src_name}: file not found ({src_file}), skipping")
            failures.append(src_name)
            continue

        print(f"[build] Loading source: {src_name} …")
        try:
            df = load_source(src_name, src_cfg, options)
        except SourceConfigError as exc:
            print(f"ERROR: {exc}")
            return 1
        except Exception as exc:
            print(f"[build] {src_name}: error during loading: {exc}")
            failures.append(src_name)
            continue

        if df is None or df.height == 0:
            print(f"[build]   No data for {src_name}")
            continue

        print(f"[build]   {df.height} rows")
        source_to_journals(df, src_name, fields_by_source.get(src_name, []), journals)

    inject_manual_overrides(journals, manual_entries)

    print("[build] Writing output …")
    write_output(
        journals,
        source_dates,
        multi_source_fields,
        keep_columns=keep_columns,
        limit=args.limit,
        frontend_columns=[
            column for column in config.get("frontend", {}).get("columns", [])
            if not column["field"].startswith("_")
        ],
    )

    if failures:
        print(f"[build] Note: {len(failures)} source(s) skipped: {', '.join(failures)}")

    print("[build] Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

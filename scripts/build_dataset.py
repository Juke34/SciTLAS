#!/usr/bin/env python3
"""
Build data/db.yml from external sources configured
in config/column_mapping.yml.

Manual overrides added directly in data/db.yml under
    fieldname:
        manual: {value: ..., date: "YYYY-MM-DD"}
are preserved across runs (auto values are refreshed, manual ones never overwritten).

Usage:
    python3 scripts/build_dataset.py [--config config/column_mapping.yml] [--limit N]
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import importlib
import re
import sys
from pathlib import Path
from typing import Any

import polars as pl

sys.path.insert(0, str(Path(__file__).parent))
from libraries import (
    format_APC,
    format_Scimago_Rank,
    format_issn,
    format_url,
    load_csv,
    norm_name,
    normalize_institution,
    normalize_publisher,
    standardize_country_name,
)

CURRENT_YEAR = dt.datetime.now().year
OUTPUT_YAML = Path("data/db.yml")
ISSN_TYPE_FILE: Path = Path("")


def _build_field_map(config: dict) -> tuple[dict[str, list[str]], list[str]]:
    """Derive FIELDS_BY_SOURCE and MULTI_SOURCE_FIELDS from the column mapping config.

    Canonical field names are those mapped from source columns that do not start
    with underscore (underscore-prefixed names are private/transform-only).
    Static fields defined under each source's ``static_fields`` key are also
    included.
    """
    sources_cfg: dict[str, dict] = config.get("sources", {})
    fields_by_source: dict[str, list[str]] = {}
    all_canonical: set[str] = set()

    for src_name, src_cfg in sources_cfg.items():
        fields: list[str] = []
        seen: set[str] = set()

        # From column mappings
        for col_map in (src_cfg.get("columns") or {}).values():
            if isinstance(col_map, str) and not col_map.startswith("_"):
                if col_map not in seen:
                    fields.append(col_map)
                    seen.add(col_map)
                    all_canonical.add(col_map)

        # From static fields
        for sf in (src_cfg.get("static_fields") or {}).values():
            if isinstance(sf, str) and sf not in seen:
                fields.append(sf)
                seen.add(sf)
                all_canonical.add(sf)

        fields_by_source[src_name] = fields

    multi_source_fields = sorted(all_canonical)
    return fields_by_source, multi_source_fields


# ──────────────────────────────────────────────────────────────────────────────
# YAML helper
# ──────────────────────────────────────────────────────────────────────────────

def get_yaml():
    try:
        return importlib.import_module("yaml")
    except ModuleNotFoundError as exc:
        raise RuntimeError("Missing PyYAML — run: pip install pyyaml") from exc


def load_config(path: Path) -> dict:
    yaml = get_yaml()
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


# ──────────────────────────────────────────────────────────────────────────────
# Scimago helpers (classify ISSNs and format quartiles)
# ──────────────────────────────────────────────────────────────────────────────

def load_issn_type_lookup(issn_type_file: Path | None = None) -> dict[str, str]:
    """Return {ISSN: type_codes_string} from the configured ISSN type CSV.
    
    Handles both plain .csv and gzip-compressed .csv.gz files.
    """
    fpath = issn_type_file or ISSN_TYPE_FILE
    if not fpath or not fpath.exists():
        return {}
    try:
        if fpath.name.endswith(".gz"):
            with gzip.open(fpath, "rt", encoding="utf-8", errors="replace") as f:
                df = pl.read_csv(f, separator=",")
        else:
            df = pl.read_csv(fpath, separator=",")
        return dict(zip(df["ISSN"].to_list(), df["Type"].to_list()))
    except Exception:
        return {}


def classify_scimago_issns(
    issns_str: str | None, issn_type_lookup: dict[str, str]
) -> tuple[str | None, str | None, str | None]:
    """Classify Scimago comma-separated ISSNs into (e_issn, p_issn, issn_l)."""
    if issns_str is None:
        return None, None, None
    e_issn = p_issn = issn_l = None
    for part in str(issns_str).split(","):
        formatted = format_issn(part.strip())
        if formatted is None:
            continue
        type_str = issn_type_lookup.get(formatted)
        if type_str is None:
            continue
        codes = set(type_str.split(";"))
        if "e" in codes and e_issn is None:
            e_issn = formatted
        if "p" in codes and p_issn is None:
            p_issn = formatted
        if "l" in codes and issn_l is None:
            issn_l = formatted
    return e_issn, p_issn, issn_l


def _normalize_doaj_field(field_str: str | None) -> str | None:
    """Normalize DOAJ Subjects field.
    
    Input:  "Language and Literature: Greek language and literature. Latin language and literature"
    Output: "Greek language and literature; Latin language and literature"
    
    Splits on "|" and extracts sub-fields after the main category.
    """
    if not field_str:
        return None
    parts = field_str.split("|")
    names = []
    for part in parts:
        part = part.strip()
        # Take everything after the first ":" as the sub-field
        if ":" in part:
            sub = part.split(":", 1)[1].strip()
            if sub:
                names.append(sub)
        elif part:
            names.append(part)
    return "; ".join(names) if names else None


# ──────────────────────────────────────────────────────────────────────────────
# Generic CSV loader with column rename from mapping config
# ──────────────────────────────────────────────────────────────────────────────

def load_raw_source(src_cfg: dict) -> pl.DataFrame | None:
    """Load CSV file and rename columns per mapping; return None if file missing."""
    file_path = Path(src_cfg.get("file", ""))
    if not file_path.exists():
        return None
    sep = src_cfg.get("separator", ",")
    enc = src_cfg.get("encoding", "utf-8")
    col_map: dict[str, str] = src_cfg.get("columns", {})
    try:
        df = load_csv(str(file_path), separator=sep, encoding=enc)
    except Exception as exc:
        print(f"  Warning: could not load {file_path}: {exc}")
        return None
    missing = [c for c in col_map if c not in df.columns]
    if missing:
        print(f"  Warning: columns not found in {file_path.name}: {missing}")
    existing = {c: r for c, r in col_map.items() if c in df.columns}
    if not existing:
        return None
    return df.select(list(existing.keys())).rename(existing)


# ──────────────────────────────────────────────────────────────────────────────
# Source-specific loaders with transforms
# ──────────────────────────────────────────────────────────────────────────────

def load_doaj(src_cfg: dict) -> pl.DataFrame | None:
    df = load_raw_source(src_cfg)
    if df is None:
        return None

    # APC: parse "1000 EUR" -> int; null if non-EUR currency
    if "apc_euros" in df.columns:
        def extract_eur(v: str | None) -> int | None:
            if v is None:
                return None
            s = str(v).strip()
            if "EUR" not in s.upper():
                return None
            digits = format_APC(s)
            return int(digits) if digits else None
        df = df.with_columns(
            pl.col("apc_euros").map_elements(extract_eur, return_dtype=pl.Int64).alias("apc_euros")
        )

    for col in ("issn_e", "issn_p"):
        if col in df.columns:
            df = df.with_columns(
                pl.col(col).map_elements(format_issn, return_dtype=pl.Utf8).alias(col)
            )
    if "publisher" in df.columns:
        df = df.with_columns(
            pl.col("publisher").map_elements(normalize_publisher, return_dtype=pl.Utf8).alias("publisher")
        )
    if "institution" in df.columns:
        df = df.with_columns(
            pl.col("institution").map_elements(normalize_institution, return_dtype=pl.Utf8).alias("institution")
        )
    if "country" in df.columns:
        df = df.with_columns(
            pl.col("country").map_elements(standardize_country_name, return_dtype=pl.Utf8).alias("country")
        )
    if "website" in df.columns:
        df = df.with_columns(
            pl.col("website").map_elements(format_url, return_dtype=pl.Utf8).alias("website")
        )
    if "field" in df.columns:
        df = df.with_columns(
            pl.col("field").map_elements(
                lambda v: _normalize_doaj_field(v) if v else None,
                return_dtype=pl.Utf8,
            ).alias("field")
        )
    return df


def load_openapc(src_cfg: dict) -> pl.DataFrame | None:
    df = load_raw_source(src_cfg)
    if df is None:
        return None

    if "apc_euros" in df.columns:
        df = df.with_columns(
            pl.col("apc_euros")
            .cast(pl.Utf8)
            .map_elements(format_APC, return_dtype=pl.Utf8)
            .cast(pl.Int64, strict=False)
            .alias("apc_euros")
        )

    if "_year" in df.columns:
        df = df.with_columns(pl.col("_year").cast(pl.Int64, strict=False).alias("_year"))
        max_year_df = df.group_by("journal").agg(pl.col("_year").max().alias("_max_year"))
        df = df.join(max_year_df, on="journal", how="left")
        # Exclude journals whose most recent data is older than 3 years
        df = df.filter(pl.col("_max_year") >= (CURRENT_YEAR - 3))
        # Keep only most-recent-year rows
        df = df.filter(pl.col("_year") == pl.col("_max_year")).drop(["_year", "_max_year"])

    # Derive business_model from is_hybrid before aggregation
    if "_is_hybrid" in df.columns:
        df = df.with_columns(
            pl.col("_is_hybrid").cast(pl.Utf8).str.to_lowercase().alias("_is_hybrid")
        )

    # Aggregate per journal
    agg_exprs: list[pl.Expr] = []
    if "apc_euros" in df.columns:
        agg_exprs.append(pl.col("apc_euros").mean().cast(pl.Int64, strict=False).alias("apc_euros"))
    if "publisher" in df.columns:
        agg_exprs.append(pl.col("publisher").mode().first().alias("publisher"))
    if "_is_hybrid" in df.columns:
        agg_exprs.append(
            pl.when(
                pl.col("_is_hybrid").map_elements(
                    lambda v: 1.0 if v in ("1", "true", "yes") else 0.0, return_dtype=pl.Float64
                ).mean() > 0.5
            )
            .then(pl.lit("Hybrid"))
            .otherwise(pl.lit(None))
            .first()
            .alias("business_model")
        )
    for col in ("issn_e", "issn_p", "issn_l"):
        if col in df.columns:
            agg_exprs.append(pl.col(col).drop_nulls().first().alias(col))

    if agg_exprs:
        df = df.group_by("journal").agg(agg_exprs)
    if "_is_hybrid" in df.columns:
        df = df.drop("_is_hybrid")

    for col in ("issn_e", "issn_p", "issn_l"):
        if col in df.columns:
            df = df.with_columns(
                pl.col(col).map_elements(format_issn, return_dtype=pl.Utf8).alias(col)
            )
    if "publisher" in df.columns:
        df = df.with_columns(
            pl.col("publisher").map_elements(normalize_publisher, return_dtype=pl.Utf8).alias("publisher")
        )
    return df


def load_scimago(src_cfg: dict) -> pl.DataFrame | None:
    df = load_raw_source(src_cfg)
    if df is None:
        return None

    if "scimago_rank" in df.columns:
        df = format_Scimago_Rank(df, "scimago_rank")

    # Derive business_model from OA flags
    if "_open_access" in df.columns and "_open_access_diamond" in df.columns:
        df = df.with_columns(
            pl.when(pl.col("_open_access_diamond") == "Yes")
            .then(pl.lit("OA diamond"))
            .when(pl.col("_open_access") == "Yes")
            .then(pl.lit("OA"))
            .otherwise(pl.lit(None))
            .alias("business_model")
        ).drop(["_open_access", "_open_access_diamond"])

    # Extract category names from "_categories" for the 'field' column
    # No longer needed — Categories is mapped directly to 'field' in config
    if "_categories" in df.columns:
        df = df.drop(["_categories", "_best_quartile"])

    # Classify ISSNs from Scimago raw field
    if "_issn_raw" in df.columns:
        issn_lookup = load_issn_type_lookup()
        df = df.with_columns([
            pl.col("_issn_raw").map_elements(
                lambda x: classify_scimago_issns(x, issn_lookup)[0], return_dtype=pl.Utf8
            ).alias("issn_e"),
            pl.col("_issn_raw").map_elements(
                lambda x: classify_scimago_issns(x, issn_lookup)[1], return_dtype=pl.Utf8
            ).alias("issn_p"),
            pl.col("_issn_raw").map_elements(
                lambda x: classify_scimago_issns(x, issn_lookup)[2], return_dtype=pl.Utf8
            ).alias("issn_l"),
        ]).drop("_issn_raw")

    if "publisher" in df.columns:
        df = df.with_columns(
            pl.col("publisher").map_elements(normalize_publisher, return_dtype=pl.Utf8).alias("publisher")
        )
    if "country" in df.columns:
        df = df.with_columns(
            pl.col("country").map_elements(standardize_country_name, return_dtype=pl.Utf8).alias("country")
        )
    if "h_index" in df.columns:
        df = df.with_columns(pl.col("h_index").cast(pl.Int64, strict=False).alias("h_index"))

    return df


def load_pci_friendly(src_cfg: dict) -> pl.DataFrame | None:
    """Return DataFrame with journal names and pci_partner = 'PCI friendly'."""
    df = load_raw_source(src_cfg)
    if df is None or "journal" not in df.columns:
        return None
    return df.with_columns(pl.lit("PCI friendly").alias("pci_partner"))


def load_apc_dataverse(src_cfg: dict) -> pl.DataFrame | None:
    df = load_raw_source(src_cfg)
    if df is None:
        return None

    # Keep only rows where APC was actually provided
    if "_apc_provided" in df.columns:
        df = df.filter(
            pl.col("_apc_provided").cast(pl.Utf8).str.to_lowercase() == "yes"
        ).drop("_apc_provided")

    if "apc_euros" in df.columns:
        df = df.with_columns(
            pl.col("apc_euros")
            .cast(pl.Utf8)
            .map_elements(format_APC, return_dtype=pl.Utf8)
            .cast(pl.Int64, strict=False)
            .alias("apc_euros")
        )
        df = df.filter(pl.col("apc_euros").is_not_null() & (pl.col("apc_euros") > 0))

    # Map OA status to business model
    if "_oa_status" in df.columns:
        df = df.with_columns(
            pl.col("_oa_status").map_elements(
                lambda v: "OA" if v == "Gold" else ("Hybrid" if v == "Hybrid" else None),
                return_dtype=pl.Utf8,
            ).alias("business_model")
        ).drop("_oa_status")

    # Keep last 5 years per journal
    if "_year" in df.columns:
        df = df.with_columns(pl.col("_year").cast(pl.Int64, strict=False).alias("_year"))
        max_year_df = df.group_by("journal").agg(pl.col("_year").max().alias("_max_year"))
        df = df.join(max_year_df, on="journal", how="left")
        df = df.filter(pl.col("_year") > (pl.col("_max_year") - 5)).drop(["_year", "_max_year"])

    # Aggregate
    agg_exprs = []
    if "apc_euros" in df.columns:
        agg_exprs.append(pl.col("apc_euros").mean().cast(pl.Int64, strict=False).alias("apc_euros"))
    if "publisher" in df.columns:
        agg_exprs.append(pl.col("publisher").mode().first().alias("publisher"))
    if "business_model" in df.columns:
        agg_exprs.append(pl.col("business_model").mode().first().alias("business_model"))
    if agg_exprs:
        df = df.group_by("journal").agg(agg_exprs)

    if "publisher" in df.columns:
        df = df.with_columns(
            pl.col("publisher").map_elements(normalize_publisher, return_dtype=pl.Utf8).alias("publisher")
        )
    return df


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
    rows = df.to_dicts()
    for row in rows:
        jname = row.get("journal")
        if not jname:
            continue
        nj = norm_name(str(jname))
        if not nj:
            continue

        if nj not in journals:
            entry: dict[str, Any] = {
                "journal": str(jname).strip(),
                "_norm_journal": nj,
                "fields": [],
            }
            journals[nj] = entry
        else:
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
    """Return {norm_journal: {field: manual_value}} from existing db.yml."""
    if not path.exists():
        return {}
    yaml = get_yaml()
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    result: dict[str, dict] = {}
    for j in data.get("journals", []):
        nj = norm_name(j.get("journal", "") or "")
        if not nj:
            continue
        manual_fields: dict[str, Any] = {}
        for field in multi_source_fields:
            val = j.get(field)
            if isinstance(val, dict) and "manual" in val:
                manual_fields[field] = val["manual"]
        if manual_fields:
            result[nj] = manual_fields
    return result


def inject_manual_overrides(
    journals: dict[str, dict], manual_entries: dict[str, dict]
) -> None:
    for j in journals.values():
        nj = j["_norm_journal"]
        overrides = manual_entries.get(nj)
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

    for f in ("publisher_type", "institution_type", "alternative_journal_name"):
        v = _to_native(j.get(f))
        if v is not None:
            out[f] = v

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


def write_output(journals: dict[str, dict], source_dates: dict[str, str], multi_source_fields: list[str], limit: int | None = None) -> None:
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    sources_meta = {src: {"date": date} for src, date in source_dates.items()}
    journal_list = [d for j in journals.values() if (d := journal_to_dict(j, multi_source_fields)) is not None]
    if limit is not None:
        journal_list = journal_list[:limit]

    payload = {
        "generated": now,
        "sources": sources_meta,
        "journals": journal_list,
    }

    OUTPUT_YAML.parent.mkdir(parents=True, exist_ok=True)

    # YAML
    yaml = get_yaml()
    with OUTPUT_YAML.open("w", encoding="utf-8") as f:
        yaml.dump(payload, f, allow_unicode=True, sort_keys=False, default_flow_style=False)
    print(f"[build] Written: {OUTPUT_YAML}  ({len(journal_list)} journals)")

# ──────────────────────────────────────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────────────────────────────────────

def load_daphnee(src_cfg: dict) -> pl.DataFrame | None:
    df = load_raw_source(src_cfg)
    if df is None:
        return None

    if "apc_euros" in df.columns:
        df = df.with_columns(
            pl.col("apc_euros")
            .cast(pl.Utf8)
            .map_elements(format_APC, return_dtype=pl.Utf8)
            .cast(pl.Int64, strict=False)
            .alias("apc_euros")
        )

    if "business_model" in df.columns:
        df = df.with_columns(
            pl.col("business_model").map_elements(
                lambda v: v.lower().replace("_", " ") if v else None,
                return_dtype=pl.Utf8,
            ).alias("business_model")
        )

    if "pci_partner" in df.columns:
        df = df.with_columns(
            pl.col("pci_partner").map_elements(
                lambda v: "PCI friendly" if "pci" in str(v).lower() else None,
                return_dtype=pl.Utf8,
            ).alias("pci_partner")
        )

    if "website" in df.columns:
        df = df.with_columns(
            pl.col("website").map_elements(format_url, return_dtype=pl.Utf8).alias("website")
        )
    if "publisher" in df.columns:
        df = df.with_columns(
            pl.col("publisher").map_elements(normalize_publisher, return_dtype=pl.Utf8).alias("publisher")
        )
    if "institution" in df.columns:
        df = df.with_columns(
            pl.col("institution").map_elements(normalize_institution, return_dtype=pl.Utf8).alias("institution")
        )
    if "scimago_rank" in df.columns:
        df = df.with_columns(
            pl.col("scimago_rank").cast(pl.Float64, strict=False).alias("scimago_rank")
        )

    return df


LOADERS = {
    "doaj": load_doaj,
    "openapc": load_openapc,
    "scimago": load_scimago,
    "daphnee": load_daphnee,
    "apc_dataverse": load_apc_dataverse,
    "pci_friendly": load_pci_friendly,
}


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
    args = parser.parse_args()

    config_path = Path(args.config)
    if not config_path.exists():
        print(f"ERROR: config not found: {config_path}")
        return 1

    config = load_config(config_path)
    sources_cfg: dict[str, dict] = config.get("sources", {})
    global ISSN_TYPE_FILE
    issn_type_file_str = config.get("issn_type_file", "config/ISSN_type.csv")
    if issn_type_file_str:
        ISSN_TYPE_FILE = Path(issn_type_file_str)

    fields_by_source, multi_source_fields = _build_field_map(config)

    # ── Preserve manual overrides from previous run's output ───────
    print("[build] Loading existing manual overrides …")
    manual_entries = load_existing_manual_entries(OUTPUT_YAML, multi_source_fields)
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

        date = str(src_cfg.get("date") or "")
        source_dates[src_name] = date

        src_file = src_cfg.get("file", "")
        if not Path(src_file).exists():
            print(f"[build] {src_name}: file not found ({src_file}), skipping")
            failures.append(src_name)
            continue

        print(f"[build] Loading source: {src_name} …")

        loader = LOADERS.get(src_name)
        if loader is None:
            print(f"[build] Unknown source '{src_name}', skipping")
            continue

        try:
            df = loader(src_cfg)
        except Exception as exc:
            print(f"[build] {src_name}: error during loading: {exc}")
            failures.append(src_name)
            continue

        if df is None or df.height == 0:
            print(f"[build]   No data for {src_name}")
            continue

        print(f"[build]   {df.height} rows")
        fields_to_enrich = fields_by_source.get(src_name, [])
        source_to_journals(df, src_name, fields_to_enrich, journals)

    # ── Inject manual overrides ────────────────────────────────────
    inject_manual_overrides(journals, manual_entries)

    # ── Write output ───────────────────────────────────────────────
    print("[build] Writing output …")
    write_output(journals, source_dates, multi_source_fields, limit=args.limit)

    if failures:
        print(f"[build] Note: {len(failures)} source(s) skipped: {', '.join(failures)}")

    print("[build] Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
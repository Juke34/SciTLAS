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

import polars as pl
import unicodedata
import argparse
import datetime as dt
import gzip
import importlib
import re
import sys
from pathlib import Path
from typing import Any

CURRENT_YEAR = dt.datetime.now().year
OUTPUT_YAML = Path("data/db.yml")
ISSN_TYPE_FILE: Path = Path("")


def _build_field_map(config: dict) -> tuple[dict[str, list[str]], list[str], list[str]]:
    """Derive FIELDS_BY_SOURCE, MULTI_SOURCE_FIELDS, and KEEP_COLUMNS from the frontend config.
    
    Uses the `frontend.columns` list to determine which fields are output columns.
    All sources share the same set of columns.
    """
    frontend_columns = config.get("frontend", {}).get("columns", [])
    keep_columns = [c["field"] for c in frontend_columns]
    sources_cfg: dict[str, dict] = config.get("sources", {})
    fields_by_source: dict[str, list[str]] = {}

    for src_name, src_cfg in sources_cfg.items():
        fields_by_source[src_name] = keep_columns

    multi_source_fields = sorted(keep_columns)
    return fields_by_source, multi_source_fields, keep_columns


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
# Generic CSV loader — lowercases columns, applies value_replacements, NO filtering
# ──────────────────────────────────────────────────────────────────────────────

def load_raw_source(src_cfg: dict) -> pl.DataFrame | None:
    """Load CSV file, lowercase ALL column names, apply value_replacements,
    then rename columns per mapping; return None if file missing.

    All CSV column names are lowercased to ensure consistent matching.
    Value replacements are applied using case-insensitive matching against
    the lowercased values.

    No column filtering is performed — all CSV columns are kept.
    No column renaming is performed unless the target differs from the source.
    """
    file_path = Path(src_cfg.get("file", ""))
    if not file_path.exists():
        return None
    sep = src_cfg.get("separator", ",")
    enc = src_cfg.get("encoding", "utf-8")
    raw_columns = src_cfg.get("columns", {})

    # Load CSV and lowercase ALL column names
    try:
        df = load_csv(str(file_path), separator=sep, encoding=enc)
    except Exception as exc:
        print(f"  Warning: could not load {file_path}: {exc}")
        return None
    df = df.rename({col: col.lower() for col in df.columns})

    # Build flat_map: lowercase source col name → target name
    # Also build lowercase lookup for value_replacements
    flat_map: dict[str, str] = {}
    raw_columns_lower: dict[str, Any] = {}
    for source_col, mapping in raw_columns.items():
        lower_source = source_col.lower()
        flat_map[lower_source] = (
            mapping if isinstance(mapping, str)
            else mapping.get("target", lower_source)
        )
        raw_columns_lower[lower_source] = mapping

    # Apply column renames (only for columns that exist)
    existing = {c: r for c, r in flat_map.items() if c in df.columns}
    if existing:
        df = df.rename(existing)

    # ── Apply value_replacements on renamed columns (case-insensitive) ──
    for source_col, mapping in raw_columns_lower.items():
        if not isinstance(mapping, dict):
            continue
        target = mapping.get("target", source_col)
        replacements = mapping.get("value_replacements")
        if not replacements or target not in df.columns:
            continue
        # Build case-insensitive lookup: lowercase key → replacement value
        str_replacements: dict[str, str] = {str(k).lower(): str(v) for k, v in replacements.items()}
        df = df.with_columns(
            pl.col(target).map_elements(
                lambda v: str_replacements.get(v.lower(), v) if v else v,
                return_dtype=pl.Utf8,
            ).alias(target)
        )

    return df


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

    if "period" in df.columns:
        df = df.with_columns(pl.col("period").cast(pl.Int64, strict=False).alias("period"))
        max_year_df = df.group_by("journal").agg(pl.col("period").max().alias("_max_year"))
        df = df.join(max_year_df, on="journal", how="left")
        # Exclude journals whose most recent data is older than 3 years
        df = df.filter(pl.col("_max_year") >= (CURRENT_YEAR - 3))
        # Keep only most-recent-year rows
        df = df.filter(pl.col("period") == pl.col("_max_year")).drop(["period", "_max_year"])

    # Derive business_model from is_hybrid before aggregation
    if "is_hybrid" in df.columns:
        df = df.with_columns(
            pl.col("is_hybrid").cast(pl.Utf8).str.to_lowercase().alias("is_hybrid")
        )

    # Aggregate per journal
    agg_exprs: list[pl.Expr] = []
    if "apc_euros" in df.columns:
        agg_exprs.append(pl.col("apc_euros").mean().cast(pl.Int64, strict=False).alias("apc_euros"))
    if "publisher" in df.columns:
        agg_exprs.append(pl.col("publisher").mode().first().alias("publisher"))
    if "is_hybrid" in df.columns:
        agg_exprs.append(
            pl.when(
                pl.col("is_hybrid").map_elements(
                    lambda v: 1.0 if v in ("1", "true", "yes") else 0.0, return_dtype=pl.Float64
                ).mean() > 0.5
            )
            .then(pl.lit("Hybrid"))
            .otherwise(pl.lit(None))
            .first()
            .alias("business model")
        )
    for col in ("issn_e", "issn_p", "issn_l"):
        if col in df.columns:
            agg_exprs.append(pl.col(col).drop_nulls().first().alias(col))

    if agg_exprs:
        df = df.group_by("journal").agg(agg_exprs)
    if "is_hybrid" in df.columns:
        df = df.drop("is_hybrid")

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

    if "scimago rank" in df.columns:
        df = format_Scimago_Rank(df, "scimago rank")

    # Derive business_model from OA flags (values are "Yes"/"No" in raw data)
    if "open access" in df.columns and "open access diamond" in df.columns:
        df = df.with_columns(
            pl.when(pl.col("open access diamond").cast(pl.Utf8).str.to_lowercase() == "yes")
            .then(pl.lit("Diamond OA"))
            .when(pl.col("open access").cast(pl.Utf8).str.to_lowercase() == "yes")
            .then(pl.lit("Gold OA"))
            .otherwise(pl.lit(None))
            .alias("business model")
        ).drop(["open access", "open access diamond"])

    # Classify ISSNs from Scimago raw field
    if "issn" in df.columns:
        issn_lookup = load_issn_type_lookup()
        df = df.with_columns([
            pl.col("issn").map_elements(
                lambda x: classify_scimago_issns(x, issn_lookup)[0], return_dtype=pl.Utf8
            ).alias("issn_e"),
            pl.col("issn").map_elements(
                lambda x: classify_scimago_issns(x, issn_lookup)[1], return_dtype=pl.Utf8
            ).alias("issn_p"),
            pl.col("issn").map_elements(
                lambda x: classify_scimago_issns(x, issn_lookup)[2], return_dtype=pl.Utf8
            ).alias("issn_l"),
        ]).drop("issn")

    if "publisher" in df.columns:
        df = df.with_columns(
            pl.col("publisher").map_elements(normalize_publisher, return_dtype=pl.Utf8).alias("publisher")
        )
    if "country" in df.columns:
        df = df.with_columns(
            pl.col("country").map_elements(standardize_country_name, return_dtype=pl.Utf8).alias("country")
        )
    if "h index" in df.columns:
        df = df.with_columns(pl.col("h index").cast(pl.Int64, strict=False).alias("h index"))

    return df


def load_pci_friendly(src_cfg: dict) -> pl.DataFrame | None:
    """Return DataFrame with journal names and pci_partner = 'PCI friendly'."""
    df = load_raw_source(src_cfg)
    if df is None or "journal" not in df.columns:
        return None
    return df.with_columns(pl.lit("PCI friendly").alias("pci partner"))


def load_apc_dataverse(src_cfg: dict) -> pl.DataFrame | None:
    df = load_raw_source(src_cfg)
    if df is None:
        return None

    # Keep only rows where APC was actually provided
    if "apc_provided" in df.columns:
        df = df.filter(
            pl.col("apc_provided").cast(pl.Utf8).str.to_lowercase() == "yes"
        ).drop("apc_provided")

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
    if "oa_status" in df.columns:
        df = df.with_columns(
            pl.col("oa_status").map_elements(
                lambda v: "Gold OA" if v == "Gold" else ("Hybrid" if v == "Hybrid" else None),
                return_dtype=pl.Utf8,
            ).alias("business model")
        ).drop("oa_status")

    # Keep last 5 years per journal
    if "apc_year" in df.columns:
        df = df.with_columns(pl.col("apc_year").cast(pl.Int64, strict=False).alias("apc_year"))
        max_year_df = df.group_by("journal").agg(pl.col("apc_year").max().alias("_max_year"))
        df = df.join(max_year_df, on="journal", how="left")
        df = df.filter(pl.col("apc_year") > (pl.col("_max_year") - 5)).drop(["apc_year", "_max_year"])

    # Aggregate
    agg_exprs = []
    if "apc_euros" in df.columns:
        agg_exprs.append(pl.col("apc_euros").mean().cast(pl.Int64, strict=False).alias("apc_euros"))
    if "publisher" in df.columns:
        agg_exprs.append(pl.col("publisher").mode().first().alias("publisher"))
    if "business model" in df.columns:
        agg_exprs.append(pl.col("business model").mode().first().alias("business model"))
    if agg_exprs:
        df = df.group_by("journal").agg(agg_exprs)

    if "publisher" in df.columns:
        df = df.with_columns(
            pl.col("publisher").map_elements(normalize_publisher, return_dtype=pl.Utf8).alias("publisher")
        )
    return df

def load_daphnee(src_cfg: dict) -> pl.DataFrame | None:
    """Return DataFrame with normalized values from daphnee."""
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

    if "pci partner" in df.columns:
        df = df.with_columns(
            pl.col("pci partner").map_elements(
                lambda v: "PCI friendly" if "pci" in str(v).lower() else None,
                return_dtype=pl.Utf8,
            ).alias("pci partner")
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
    if "scimago rank" in df.columns:
        df = df.with_columns(
            pl.col("scimago rank").cast(pl.Float64, strict=False).alias("scimago rank")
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

    for f in ("publisher type", "institution type", "alternative journal name"):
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

    # Filter to only keep_columns if specified
    if keep_columns:
        for entry in journal_list:
            keys_to_remove = [k for k in entry if k not in ("journal", "fields") + tuple(keep_columns)]
            for k in keys_to_remove:
                del entry[k]

    if limit is not None:
        journal_list = journal_list[:limit]

    payload = {
        "generated": now,
        "sources": sources_meta,
        "journals": journal_list,
    }

    # Embed frontend config for the frontend to consume
    if frontend_columns:
        payload["_frontend_config"] = {"columns": frontend_columns}

    OUTPUT_YAML.parent.mkdir(parents=True, exist_ok=True)

    # YAML
    yaml = get_yaml()
    with OUTPUT_YAML.open("w", encoding="utf-8") as f:
        yaml.dump(payload, f, allow_unicode=True, sort_keys=False, default_flow_style=False)
    print(f"[build] Written: {OUTPUT_YAML}  ({len(journal_list)} journals)")


#
# Extra
#

def load_csv(file_path, **kwargs):
    """
    Load a CSV file, handling both compressed (.gz) and uncompressed files.
    By default, all columns are read as Utf8 to avoid type inference issues.
    """
    if file_path.endswith(".gz"):
        with gzip.open(file_path, "rb") as f:
            return pl.read_csv(f, **kwargs)
    else:
        return pl.read_csv(file_path, **kwargs)

def format_issn(issn: str) -> str | None:
    """Normalize an ISSN string to standard XXXX-XXXX format.
    - Strips whitespace and non-alphanumeric characters except dashes
    - If 8 consecutive digits (no dash), inserts dash at position 4
    - Returns None if the result is not a valid-looking ISSN (not 9 chars XXXX-XXXX)
    """
    if issn is None:
        return None
    s = str(issn).strip()
    if not s or s.upper() == "NA":
        return None
    # Remove all non-alphanumeric chars except dash
    s = re.sub(r"[^0-9Xx]", "", s)
    if len(s) == 8:
        s = s[:4] + "-" + s[4:]
    elif len(s) == 9 and s[4] == "-":
        pass  # already formatted
    else:
        return None
    # Validate: XXXX-XXXX where X is digit or 'X'
    if not re.match(r"^[0-9]{4}-[0-9]{3}[0-9Xx]$", s):
        return None
    return s.upper()

def ascii_fallbacks(s: str) -> str:
    """Handle characters that are not removed by unicode normalization.
    """
    # e.g. bad decoding of UTF-8 as Latin-1 or similar
    mojibake = [("¬†", " "), ("√°√±", "an"), ("√º", "u"), ("√§", "a"),
                ("√ß", "ç"), ("‚Äô", "'"), ("√©", "é"), ("√∫", "u"),
                ("√o", "u"), ("√≠", "i"), ("√†", "à"), ("Äö", "")]
    for a, b in mojibake:
        if a in s:
            s = s.replace(a, b)
    # Normalize various dashes to ASCII hyphen
    s = s.replace("–", "-").replace("—", "-").replace("−", "-")
    return s


def clean_string(name: str) -> str:
    """General-purpose string cleaner for display/storage.
    - Return empty string for None
    - Unicode normalize to NFKC (compatibility decomposition + composition)
    - Remove control and formatting characters (categories Cc, Cf)
    - Replace non-breaking spaces with regular spaces
    - Apply ASCII fallbacks for special letters and mojibake
    - Collapse all whitespace runs to a single space and trim
    """
    if name is None:
        return ""
    s = str(name)
    # Normalize the text to handle compatibility characters
    s = unicodedata.normalize("NFKC", s)
    # Remove control and formatting characters (e.g., zero-width joiners)
    s = "".join(ch for ch in s if unicodedata.category(ch) not in {"Cc", "Cf"})
    # Normalize various space types
    s = s.replace("\u00A0", " ")  # non-breaking space to regular space
    # Apply ASCII fallbacks and dash normalization (also fixes mojibake)
    s = ascii_fallbacks(s)
    # Collapse whitespace and trim
    s = re.sub(r"\s+", " ", s).strip()
    return s


def strip_diacritics(text: str) -> str:
    """Remove diacritics from a unicode string using NFKD normalization."""
    if text is None:
        return ""
    norm = unicodedata.normalize("NFKD", str(text))
    return "".join(ch for ch in norm if not unicodedata.combining(ch))


def norm_name(text: str) -> str:
    """Normalize names for duplicate detection.
    - Lowercase
    - Remove diacritics
    - Replace any sequence of non-alphanumeric characters with a single space
    - Collapse multiple spaces, strip leading/trailing spaces
    """
    if text is None:
        return ""
    s = strip_diacritics(clean_string(text)).lower()
    if s.startswith("the "):
        s = s.replace("the ", "", 1)
    if s.startswith("la "):
        s = s.replace("la ", "", 1)
    if s.startswith("le "):
        s = s.replace("le ", "", 1)
    if s.startswith("les "):
        s = s.replace("les ", "", 1)
    if s.startswith("el "):
        s = s.replace("el ", "", 1)
    if s.startswith("los "):
        s = s.replace("los ", "", 1)
    if s.startswith("las "):
        s = s.replace("las ", "", 1)
    if s.startswith("a "):
        s = s.replace("a ", "", 1)
    if s.startswith("l'"):
        s = s.replace("l'", "", 1)
    if " an " in s:
        s = s.replace(" an ", " ")
    if " of " in s:
        s = s.replace(" of ", " ")
    if " l'" in s:
        s = s.replace(" l'", " ")
    if " and " in s:
        s = s.replace(" and ", " ")
    if "&" in s:
        s = s.replace("&", " ")
    # Remove anything between parentheses
    s = re.sub(r"\(.*?\)", "", s)
    # Remove any non [a-z0-9]
    s = re.sub(r"[^a-z0-9]+", "", s)
    # Collapse spaces and trim
    s = re.sub(r"\s+", " ", s).strip()
    return s


def format_url(url: str) -> str:
    """Format a single URL to normalized form."""
    # Add https:// if http/https scheme is missing
    if url is None:
        return ""
    s = str(url).strip()
    if not re.match(r"^https?://", s, re.IGNORECASE):
        s = "https://" + s
    # if http instead of https, convert to https
    if s.lower().startswith("http://"):
        s = "https://" + s[7:]
    return s

def format_APC(apc: str) -> str:
    """Format a single APC value to extract the integer part before any comma or period, removing non-digit characters."""
    if apc is None:
        return ""
    s = str(apc)
    # Their can be ";" as separator for multiple values, take the one that contains EUR
    if ";" in s:
        parts = s.split(";")
        eur_parts = [p for p in parts if "eur" in p.lower()]
        if eur_parts:
            s = eur_parts[0]
        else:
            s = parts[0]
    # Extract part before comma or period
    s = re.split(r"[,.]", s)[0]
    # Remove non-digit characters
    s = re.sub(r"[^\d]", "", s)
    return s


def format_APC_Euros(df: pl.DataFrame, col: str = "APC Euros") -> pl.DataFrame:
    """Format the 'APC Euros' column to be integer, extracting only the part before any comma or period, then removing non-digit characters."""
    df = df.with_columns(
        pl.col(col).map_elements(format_APC, return_dtype=pl.Utf8).cast(pl.Int64, strict=True)
        .alias(col)
    )
    # assert there is no APC < 0 and APC > 20000
    filter_invalid = df.filter((pl.col(col).is_not_null()) & ((pl.col(col) < 0) | (pl.col(col) > 20000)))
    if filter_invalid.height > 0:
        print("Invalid APC Euros values found:")
        print(filter_invalid)
    return df


def format_Scimago_Rank(df: pl.DataFrame, col: str = "Scimago Rank") -> pl.DataFrame:
    """Format the 'Scimago Rank' column to be a float, removing non-numeric characters."""
    return df.with_columns(
        pl.col(col)
        .cast(pl.Utf8)
        .str.replace_all(",", ".")
        .str.replace_all(r"[^\d.]", "")
        .cast(pl.Float64, strict=True)
        .alias(col)
    )


def normalize_publisher(name: str) -> str:
    """
    Normalize publisher names to standard forms.
    1. Map known variants to standard names.
    2. Remove " Inc." suffix.
    3. Handle specific known encoding issues.
    4. Trim leading/trailing spaces.
    5. Return empty string if name is None.
    """
    if name is None:
        return ""
    name_lower = name.lower()
    if "BMC" in name or "biomed central" in name_lower:
        return "Springer Nature (BioMed Central)"
    elif "springer" in name_lower or "nature" == name_lower or "nature publishing group" in name_lower or "nature research" in name_lower or "nature portfolio" in name_lower:
        return "Springer Nature"
    elif "wiley" in name_lower:
        return "John Wiley & Sons"
    elif "de gruyter" in name_lower or "brill" in name_lower:
        return "De Gruyter Brill"
    elif "karger" in name_lower:
        return "Karger Publishers"
    elif "inderscience" in name_lower:
        return "Inderscience Publishers"
    elif ("taylor" in name_lower) and ("francis" in name_lower) and ("(" not in name_lower):
        return "Taylor & Francis Group"
    elif ("taylor" in name_lower) and ("francis" in name_lower):
        return "Taylor & Francis Group (" + name.split("(", 1)[1]
    elif "PeerJ" in name:
        return "Taylor & Francis Group (PeerJ)"
    elif ("sage" in name_lower) and ("(" not in name_lower):
        return "Sage Publishing"
    elif "sage publishing" in name_lower:
        return "Sage Publishing (" + name.split("(", 1)[1]
    elif "Cell" == name or "cell press" in name_lower:
        return "Elsevier (Cell Press)"
    elif "academic press" in name_lower:
        return "Elsevier (Academic Press)"
    elif "elsevier" in name_lower:
        return "Elsevier"
    elif "frontiers" in name_lower:
        return "Frontiers Media SA"
    elif "BMJ" in name:
        return "BMJ Group"
    elif "BioOne Complete" in name:
        return "BioOne"
    elif "OUP" in name or "oxford university press" in name_lower:
        return "Oxford University Press (OUP)"
    elif "CUP" in name or "cambridge university press" in name_lower:
        return "Cambridge University Press (CUP)"
    elif "AAAS" in name or "american association for the advancement of science" in name_lower:
        return "American Association for the Advancement of Science (AAAS)"
    elif "AACR" in name or "american association for cancer research" in name_lower:
        return "American Association for Cancer Research (AACR)"
    elif "ACS" in name or "american chemical society" in name_lower:
        return "American Chemical Society (ACS)"
    elif "AMA" in name or "american medical association" in name_lower:
        return "American Medical Association (AMA)"
    elif "APA" in name or "american psychological association" in name_lower:
        return "American Psychological Association (APA)"
    elif "APS" in name or "american physiological society" in name_lower:
        return "American Physiological Society (APS)"
    elif "ASM" in name or "american society for microbiology" in name_lower:
        return "American Society for Microbiology (ASM)"
    elif "ERS" in name or "european respiratory society" in name_lower:
        return "European Respiratory Society (ERS)"
    elif "public library of science" in name_lower or "plos" in name_lower:
        return "Public Library of Science (PLoS)"
    elif "PCI" in name or "peer community in" in name_lower:
        return "Peer Community In"
    elif "annual reviews" in name_lower:
        return "Annual Reviews"
    elif "lippincott" in name_lower and "williams" in name_lower and "wilkins" in name_lower:
        return "Wolters Kluwer (Lippincott)"
    elif "ovid technologies" in name_lower:
        return "Wolters Kluwer (Ovid Technologies)"
    elif "wolters kluwer" in name_lower and "(" not in name_lower and ")" not in name_lower:
        return "Wolters Kluwer"
    elif "bioscientifica" in name_lower:
        return "Bioscientifica Ltd"
    elif "mary ann liebert" in name_lower:
        return "Sage Publishing (Mary Ann Liebert)"
    elif "pensoft publishers" in name_lower or "pensoft" in name_lower:
        return "Pensoft Publishers"
    elif "CSIRO" in name or "commonwealth scientific and industrial research organisation" in name_lower:
        return "CSIRO Publishing"
    elif "MIT" in name and "mit press" in name_lower:
        return "MIT Press"
    elif "john libbey" in name_lower or "JLE" in name:
        return "John Libbey Eurotext"
    elif "national" in name_lower and "histoire" in name_lower and "naturelle" in name_lower:
        return "Muséum national d'Histoire naturelle (MNHN)"
    elif "korean society for microbiology and biotechnology" in name_lower or "KSBMB" in name:
        return "Korean Society for Microbiology and Biotechnology (KSBMB)"
    elif "cold spring harbor" in name_lower:
        return "Cold Spring Harbor (CSH) Laboratory Press"
    elif "pagepress" in name_lower or "page press publications" in name_lower:
        return "PAGEPress Publications"
    elif "PUF" in name or "presses universitaires de france" in name_lower:
        return "Presses Universitaires de France (PUF)"
    elif "company of biologists" in name_lower:
        return "The Company of Biologists"
    elif "royal society publishing" in name_lower or "the royal society" in name_lower:
        return "The Royal Society"
    elif "EDP Sciences" in name or "china science publishing & media" in name_lower:
        return "China Science Publishing & Media (EDP Sciences)"
    return str(clean_string(name))


def standardize_country_name(name: str) -> str:
    """Standardize country names to common abbreviations and names.
    Maps various country name variants to standard forms.
    """
    if name is None:
        return ""
    s = str(name).strip()
    if not s:
        return ""

    s_lower = s.lower()
    mapping = {
        "united states": "USA",
        "united states of america": "USA",
        "us": "USA",
        "usa": "USA",
        "united kingdom": "UK",
        "great britain": "UK",
        "uk": "UK",
        "england": "UK",
        "netherlands": "Netherlands",
        "the netherlands": "Netherlands",
        "holland": "Netherlands",
        "germany": "Germany",
        "deutschland": "Germany",
        "uk / germany": "Germany / UK",
        "france": "France",
        "switzerland": "Switzerland",
        "swiss": "Switzerland",
        "spain": "Spain",
        "españa": "Spain",
        "italy": "Italy",
        "italia": "Italy",
        "canada": "Canada",
        "australia": "Australia",
        "china": "China",
        "japan": "Japan",
        "india": "India",
        "brazil": "Brazil",
        "brasil": "Brazil",
        "mexico": "Mexico",
        "méxico": "Mexico",
        "argentina": "Argentina",
        "russia": "Russia",
        "russian federation": "Russia",
        "south korea": "Republic of Korea (South Korea)",
        "republic of Korea (south korea)": "Republic of Korea (South Korea)",
        "korea": "Republic of Korea (South Korea)",
        "republic of korea": "Republic of Korea (South Korea)",
        "(republic of) korea": "Republic of Korea (South Korea)",
        "new zealand": "New Zealand",
        "poland": "Poland",
        "portugal": "Portugal",
        "austria": "Austria",
        "belgium": "Belgium",
        "denmark": "Denmark",
        "finland": "Finland",
        "sweden": "Sweden",
        "norway": "Norway",
        "ireland": "Ireland",
        "czech republic": "Czech Republic",
        "czechia": "Czech Republic",
        "hungary": "Hungary",
        "romania": "Romania",
        "greece": "Greece",
        "turkey": "Turkey",
        "türkiye": "Turkey",
        "south africa": "South Africa",
        "egypt": "Egypt",
        "iran": "Iran",
        "islamic republic of iran": "Iran",
        "israel": "Israel",
        "saudi arabia": "Saudi Arabia",
    }

    if s_lower in mapping:
        return mapping[s_lower]
    # Return capitalized version if not in mapping
    return s


def normalize_institution(name: str) -> str:
    """ Normalize institution names by stripping leading/trailing spaces.
    Return empty string if name is None.
    """
    if name is None:
        return ""
    return str(clean_string(name))

# ──────────────────────────────────────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────────────────────────────────────

LOADERS = {
    "doaj": load_doaj,
    "openapc": load_openapc,
    "scimago": load_scimago,
    "apc_dataverse": load_apc_dataverse,
    "pci_friendly": load_pci_friendly,
    "daphnee": load_daphnee,
}


# Mapping of source names to their sample file replacements
SOURCE_SAMPLE_MAP = {
    "doaj": "tests/fixtures/doaj_sample.csv",
    "openapc": "tests/fixtures/openapc_sample.csv",
    "scimago": "tests/fixtures/scimago_sample.csv",
    "pci_friendly": "tests/fixtures/pci_friendly_sample.csv",
    "apc_dataverse": "tests/fixtures/apc_dataverse_sample.csv",
    "daphnee": "tests/fixtures/daphnee_sample.csv",
}

# ISSN type file for test mode
ISSN_TYPE_SAMPLE = "tests/fixtures/ISSN_type_sample.csv"


def _apply_sample_mode(sources_cfg: dict[str, dict], issn_type_file: Path | None) -> tuple[dict[str, dict], Path | None]:
    """When --sample is used, replace file paths with their sample equivalents."""
    sample_sources = {}
    for src_name, src_cfg in sources_cfg.items():
        copy = dict(src_cfg)
        orig_file = src_cfg.get("file", "")
        if src_name in SOURCE_SAMPLE_MAP:
            sample_file = SOURCE_SAMPLE_MAP[src_name]
            if Path(sample_file).exists():
                copy["file"] = sample_file
                print(f"[sample] {src_name}: {orig_file} -> {sample_file}")
        sample_sources[src_name] = copy

    sample_issn = None
    if issn_type_file and issn_type_file.name.startswith("ISSN_type"):
        sample_issn = Path(ISSN_TYPE_SAMPLE)
        if not sample_issn.exists():
            sample_issn = None

    return sample_sources, sample_issn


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
    global ISSN_TYPE_FILE
    # issn_type_file is now read from the scimago source block
    scimago_cfg = sources_cfg.get("scimago", {})
    issn_type_file_str = scimago_cfg.get("issn_type_file", "")
    if issn_type_file_str:
        ISSN_TYPE_FILE = Path(issn_type_file_str)

    # ── Apply sample mode if requested ───────────────────────────────
    if args.sample:
        print("[sample] Using 5% sample files from tests/fixtures/ …")
        sources_cfg, ISSN_TYPE_FILE = _apply_sample_mode(sources_cfg, ISSN_TYPE_FILE)

    fields_by_source, multi_source_fields, keep_columns = _build_field_map(config)
    frontend_columns = config.get("frontend", {}).get("columns", [])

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

        # Loaders emit "business model" (space); canonical field is business_model
        if "business model" in df.columns:
            df = df.rename({"business model": "business_model"})

        print(f"[build]   {df.height} rows")
        fields_to_enrich = fields_by_source.get(src_name, [])
        source_to_journals(df, src_name, fields_to_enrich, journals)

    # ── Inject manual overrides ────────────────────────────────────
    inject_manual_overrides(journals, manual_entries)

    # ── Write output ───────────────────────────────────────────────
    print("[build] Writing output …")
    frontend_config = config.get("frontend", {})
    frontend_columns = frontend_config.get("columns", [])
    write_output(
        journals,
        source_dates,
        multi_source_fields,
        keep_columns=keep_columns,
        limit=args.limit,
        frontend_columns=frontend_columns,
    )

    if failures:
        print(f"[build] Note: {len(failures)} source(s) skipped: {', '.join(failures)}")

    print("[build] Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

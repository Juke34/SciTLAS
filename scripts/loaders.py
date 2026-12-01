"""Generic source loader driven by config/column_mapping.yml, plus source-specific hooks.

Every source goes through the same steps (`load_source`):
  1. read the CSV and match configured columns by `normalize_key`
     (case-, space- and underscore-insensitive);
  2. apply `value_replacements` (case-insensitive) and `static_fields`;
  3. normalize shared fields (APC, ISSN, publisher, country, ...);
  4. run the optional source hook from `SOURCE_HOOKS`;
  5. standardize categorical values (first letter uppercased).
"""
from __future__ import annotations

import datetime as dt
import gzip
import re
from pathlib import Path
from typing import Any, Callable

import polars as pl

from libraries import (
    format_APC,
    format_issn,
    format_url,
    load_csv,
    normalize_institution,
    normalize_key,
    normalize_publisher,
    standardize_country_name,
)

CURRENT_YEAR = dt.datetime.now().year

# ──────────────────────────────────────────────────────────────────────────────
# Generic loader
# ──────────────────────────────────────────────────────────────────────────────

def _parse_columns(raw_columns: dict | None) -> dict[str, tuple[str, str, dict | None]]:
    """Return {normalized source key: (source label, canonical target, value_replacements)}."""
    parsed: dict[str, tuple[str, str, dict | None]] = {}
    for source_col, mapping in (raw_columns or {}).items():
        if isinstance(mapping, dict):
            target = mapping.get("target") or source_col
            replacements = mapping.get("value_replacements")
        else:
            target, replacements = mapping, None
        key = normalize_key(source_col)
        if key in parsed:
            raise ValueError(f"Ambiguous source columns: {parsed[key][0]!r} and {source_col!r}")
        if not isinstance(target, str) or not target:
            raise ValueError(f"Invalid target for source column {source_col!r}")
        parsed[key] = (source_col, target, replacements)
    return parsed


def _apply_value_replacements(df: pl.DataFrame, column: str, replacements: dict) -> pl.DataFrame:
    lookup = {str(k).strip().lower(): str(v) for k, v in replacements.items()}
    original = pl.col(column).cast(pl.Utf8)
    lowered = original.str.strip_chars().str.to_lowercase()
    return df.with_columns(
        pl.when(lowered.is_in(list(lookup)))
        .then(lowered.replace(lookup))
        .otherwise(original)
        .alias(column)
    )


def read_mapped_columns(src_cfg: dict) -> pl.DataFrame | None:
    """Read the source CSV and keep only the configured columns under their target names."""
    file_path = Path(src_cfg.get("file", ""))
    if not file_path.exists():
        return None
    try:
        raw = load_csv(
            str(file_path),
            separator=src_cfg.get("separator", ","),
            encoding=src_cfg.get("encoding", "utf-8"),
        )
    except Exception as exc:
        print(f"  Warning: could not load {file_path}: {exc}")
        return None

    csv_columns: dict[str, str] = {}
    for column in raw.columns:
        key = normalize_key(column)
        if key in csv_columns:
            raise SourceConfigError(f"Ambiguous CSV columns: {csv_columns[key]!r} and {column!r}")
        csv_columns[key] = column

    selections: dict[str, pl.Expr] = {}
    replacements_by_target: dict[str, dict] = {}
    missing: list[str] = []
    for key, (label, target, replacements) in _parse_columns(src_cfg.get("columns")).items():
        csv_column = csv_columns.get(key)
        if csv_column is None:
            missing.append(label)
            continue
        if target in selections:
            raise SourceConfigError(f"Multiple source columns map to target {target!r}")
        selections[target] = pl.col(csv_column).alias(target)
        if replacements:
            replacements_by_target[target] = replacements
    if missing:
        print(f"  Warning: configured columns not found in {file_path.name}: {', '.join(missing)}")

    df = raw.select(list(selections.values())) if selections else raw
    for target, replacements in replacements_by_target.items():
        df = _apply_value_replacements(df, target, replacements)

    static_fields = src_cfg.get("static_fields") or {}
    overlap = set(static_fields) & set(selections)
    if overlap:
        raise SourceConfigError(f"Static fields duplicate mapped targets: {', '.join(sorted(overlap))}")
    if static_fields:
        df = df.with_columns([pl.lit(value).alias(field) for field, value in static_fields.items()])
    if not selections:
        df = df.select(list(static_fields))
    return df if df.width else None


def _parse_euros(value: Any) -> int | None:
    text = str(value).strip()
    if re.search(r"[a-zA-Z]", text) and "eur" not in text.lower():
        return None
    parsed = format_APC(text)
    return int(parsed) if parsed else None


PARSERS = {
    "euros": (_parse_euros, pl.Int64),
    "issn": (format_issn, pl.Utf8),
    "publisher": (normalize_publisher, pl.Utf8),
    "country": (standardize_country_name, pl.Utf8),
    "institution": (normalize_institution, pl.Utf8),
    "url": (format_url, pl.Utf8),
}
FIELD_TYPES = {"text", "categorical", "integer", "float"}
PARSER_NAMES = set(PARSERS) | {"decimal", "pci_partner"}


def field_options(config: dict) -> dict[str, dict]:
    """Collect and validate processing settings from the YAML."""
    result = {}
    entries = [(c["field"], c) for c in config.get("frontend", {}).get("columns", [])]
    entries += list(config.get("fields", {}).items())
    for name, options in entries:
        if name in result:
            raise ValueError(f"Duplicate field settings for {name!r}")
        kind = options.get("type", "text")
        parser = options.get("parser")
        if kind not in FIELD_TYPES:
            raise ValueError(f"Unknown type {kind!r} for field {name!r}")
        if parser is not None and parser not in PARSER_NAMES:
            raise ValueError(f"Unknown parser {parser!r} for field {name!r}")
        result[name] = options
    return result


def normalize_fields(df: pl.DataFrame, options: dict[str, dict], *, parse: bool) -> pl.DataFrame:
    """Apply configured parsers before hooks and output types after hooks."""
    expressions = []
    for column, settings in options.items():
        if column not in df.columns:
            continue
        expr = pl.col(column)
        parser = settings.get("parser") if parse else None
        if parser in PARSERS:
            function, dtype = PARSERS[parser]
            expr = expr.map_elements(function, return_dtype=dtype)
        elif parser == "decimal":
            expr = expr.cast(pl.Utf8).str.replace_all(",", ".").str.replace_all(r"[^\d.]", "")
        elif parser == "pci_partner":
            expr = (pl.when(expr.cast(pl.Utf8).str.to_lowercase().str.contains("pci"))
                    .then(pl.lit("PCI friendly")).otherwise(pl.lit(None, dtype=pl.Utf8)))
        kind = settings.get("type", "text")
        if kind == "integer":
            expr = expr.cast(pl.Int64, strict=False)
        elif kind == "float":
            expr = expr.cast(pl.Float64, strict=False)
        elif kind == "categorical" and not parse:
            text = expr.cast(pl.Utf8).str.strip_chars()
            expr = (pl.when(text.str.len_chars() > 0)
                    .then(text.str.slice(0, 1).str.to_uppercase() + text.str.slice(1))
                    .otherwise(pl.lit(None, dtype=pl.Utf8)))
        elif kind == "text" and settings.get("type") == "text":
            expr = expr.cast(pl.Utf8)
        expressions.append(expr.alias(column))
    return df.with_columns(expressions) if expressions else df


def latest_window_and_aggregate(
    df: pl.DataFrame,
    year_column: str,
    years: int,
    aggregations: list[pl.Expr],
    min_latest_year: int | None = None,
    key: str = "journal",
) -> pl.DataFrame:
    """Keep each journal's last `years` years of data, then aggregate to one row per journal.

    Journals whose most recent year is below `min_latest_year` are dropped.
    """
    if year_column in df.columns:
        df = df.with_columns(pl.col(year_column).cast(pl.Int64, strict=False))
        df = df.with_columns(pl.col(year_column).max().over(key).alias("_max_year"))
        if min_latest_year is not None:
            df = df.filter(pl.col("_max_year") >= min_latest_year)
        df = df.filter(pl.col(year_column) > pl.col("_max_year") - years)
        df = df.drop([year_column, "_max_year"])
    return df.group_by(key).agg(aggregations) if aggregations else df


# ──────────────────────────────────────────────────────────────────────────────
# Source-specific hooks: hook(df, src_cfg) -> df
# ──────────────────────────────────────────────────────────────────────────────

def load_issn_type_lookup(issn_type_file: str | Path | None) -> dict[str, str]:
    """Return {ISSN: type_codes_string} from an ISSN type CSV (plain or .gz)."""
    if not issn_type_file or not Path(issn_type_file).exists():
        return {}
    path = Path(issn_type_file)
    try:
        if path.name.endswith(".gz"):
            with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
                df = pl.read_csv(f, separator=",")
        else:
            df = pl.read_csv(path, separator=",")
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
    names = []
    for part in field_str.split("|"):
        part = part.strip()
        # Take everything after the first ":" as the sub-field
        if ":" in part:
            sub = part.split(":", 1)[1].strip()
            if sub:
                names.append(sub)
        elif part:
            names.append(part)
    return "; ".join(names) if names else None


def _is_yes(column: str) -> pl.Expr:
    return pl.col(column).cast(pl.Utf8).str.strip_chars().str.to_lowercase() == "yes"


def _doaj_hook(df: pl.DataFrame, src_cfg: dict) -> pl.DataFrame:
    if "field" not in df.columns:
        return df
    return df.with_columns(
        pl.col("field").map_elements(_normalize_doaj_field, return_dtype=pl.Utf8).alias("field")
    )


def _openapc_hook(df: pl.DataFrame, src_cfg: dict) -> pl.DataFrame:
    aggregations: list[pl.Expr] = []
    if "apc_euros" in df.columns:
        aggregations.append(pl.col("apc_euros").mean().cast(pl.Int64, strict=False).alias("apc_euros"))
    if "publisher" in df.columns:
        aggregations.append(pl.col("publisher").mode().first().alias("publisher"))
    if "_is_hybrid" in df.columns:
        hybrid = pl.col("_is_hybrid").cast(pl.Utf8).str.strip_chars().str.to_lowercase().is_in(["1", "true", "yes"])
        aggregations.append(
            pl.when(hybrid.cast(pl.Float64).mean() > 0.5)
            .then(pl.lit("Hybrid"))
            .otherwise(pl.lit(None, dtype=pl.Utf8))
            .alias("business_model")
        )
    for column in ("issn_e", "issn_p", "issn_l"):
        if column in df.columns:
            aggregations.append(pl.col(column).drop_nulls().first().alias(column))
    handled = {"journal", "_period", "_is_hybrid", "apc_euros", "publisher", "issn_e", "issn_p", "issn_l", "business_model"}
    aggregations.extend(pl.col(c).drop_nulls().first().alias(c) for c in df.columns if c not in handled)
    # Most recent year only; journals without data in the last 3 years are excluded.
    return latest_window_and_aggregate(
        df, "_period", 1, aggregations, min_latest_year=CURRENT_YEAR - 3
    )


def _scimago_hook(df: pl.DataFrame, src_cfg: dict) -> pl.DataFrame:
    # Diamond OA takes priority over Gold OA.
    if "_open_access" in df.columns and "_open_access_diamond" in df.columns:
        df = df.with_columns(
            pl.when(_is_yes("_open_access_diamond"))
            .then(pl.lit("Diamond OA"))
            .when(_is_yes("_open_access"))
            .then(pl.lit("Gold OA"))
            .otherwise(pl.lit(None, dtype=pl.Utf8))
            .alias("business_model")
        ).drop(["_open_access", "_open_access_diamond"])

    # Scimago lists several untyped ISSNs in one cell; the ISSN type cache splits them.
    if "_issn" in df.columns:
        lookup = load_issn_type_lookup(src_cfg.get("issn_type_file"))
        names = ("issn_e", "issn_p", "issn_l")
        df = (
            df.with_columns(
                pl.col("_issn")
                .map_elements(
                    lambda x: dict(zip(names, classify_scimago_issns(x, lookup))),
                    return_dtype=pl.Struct({n: pl.Utf8 for n in names}),
                )
                .alias("_issns")
            )
            .unnest("_issns")
            .drop("_issn")
        )
    return df


def _apc_dataverse_hook(df: pl.DataFrame, src_cfg: dict) -> pl.DataFrame:
    if "_apc_provided" in df.columns:
        df = df.filter(_is_yes("_apc_provided")).drop("_apc_provided")
    if "apc_euros" in df.columns:
        df = df.filter(pl.col("apc_euros").is_not_null() & (pl.col("apc_euros") > 0))
    if "_oa_status" in df.columns:
        status = pl.col("_oa_status").cast(pl.Utf8).str.strip_chars().str.to_lowercase()
        df = df.with_columns(
            pl.when(status == "gold").then(pl.lit("Gold OA"))
            .when(status == "hybrid").then(pl.lit("Hybrid"))
            .otherwise(pl.lit(None, dtype=pl.Utf8))
            .alias("business_model")
        ).drop("_oa_status")

    aggregations: list[pl.Expr] = []
    if "apc_euros" in df.columns:
        aggregations.append(pl.col("apc_euros").mean().cast(pl.Int64, strict=False).alias("apc_euros"))
    for column in ("publisher", "business_model"):
        if column in df.columns:
            aggregations.append(pl.col(column).mode().first().alias(column))
    handled = {"journal", "_apc_year", "apc_euros", "publisher", "business_model"}
    aggregations.extend(pl.col(c).drop_nulls().first().alias(c) for c in df.columns if c not in handled)
    return latest_window_and_aggregate(df, "_apc_year", 5, aggregations)


SOURCE_HOOKS: dict[str, Callable[[pl.DataFrame, dict], pl.DataFrame]] = {
    "doaj": _doaj_hook,
    "openapc": _openapc_hook,
    "scimago": _scimago_hook,
    "apc_dataverse": _apc_dataverse_hook,
}

HOOK_REQUIRED = {
    "doaj": {"field"},
    "openapc": {"journal", "apc_euros", "_period", "_is_hybrid"},
    "scimago": {"_issn", "_open_access", "_open_access_diamond"},
    "apc_dataverse": {"journal", "apc_euros", "_apc_year", "_apc_provided", "_oa_status"},
}
HOOK_OUTPUTS = {
    "openapc": {"business_model"},
    "scimago": {"business_model", "issn_e", "issn_p", "issn_l"},
    "apc_dataverse": {"business_model"},
}
HOOK_SETTINGS = {
    "doaj": {"field"},
    "openapc": {"apc_euros", "business_model"},
    "scimago": {"business_model", "issn_e", "issn_p", "issn_l"},
    "apc_dataverse": {"apc_euros", "business_model"},
}


class SourceConfigError(ValueError):
    """Source configuration or its required input columns are invalid."""


def validate_source(name: str, src_cfg: dict) -> None:
    mapped = [target for _, target, _ in _parse_columns(src_cfg.get("columns")).values()]
    if len(mapped) != len(set(mapped)):
        raise SourceConfigError(f"{name}: multiple columns map to the same target")
    static_fields = set(src_cfg.get("static_fields", {}))
    if set(mapped) & static_fields:
        raise SourceConfigError(f"{name}: static fields duplicate mapped targets")
    targets = set(mapped) | static_fields
    missing = (HOOK_REQUIRED.get(name, set()) | {"journal"}) - targets
    if missing:
        raise SourceConfigError(f"{name}: required target(s) missing from configuration: {', '.join(sorted(missing))}")


def validate_hook_settings(name: str, options: dict[str, dict]) -> None:
    missing = HOOK_SETTINGS.get(name, set()) - set(options)
    if missing:
        raise SourceConfigError(f"{name}: required field settings missing: {', '.join(sorted(missing))}")
    if name in {"openapc", "apc_dataverse"} and options["apc_euros"].get("type") != "integer":
        raise SourceConfigError(f"{name}: apc_euros must have type integer")


def load_source(name: str, src_cfg: dict, options: dict[str, dict] | None = None) -> pl.DataFrame | None:
    """Load one configured source into a DataFrame of canonical columns."""
    validate_source(name, src_cfg)
    df = read_mapped_columns(src_cfg)
    if df is None:
        return None
    missing = (HOOK_REQUIRED.get(name, set()) | {"journal"}) - set(df.columns)
    if missing:
        raise SourceConfigError(f"{name}: required column(s) missing from CSV: {', '.join(sorted(missing))}")
    options = options or {}
    df = normalize_fields(df, options, parse=True)
    hook = SOURCE_HOOKS.get(name)
    if hook is not None:
        df = hook(df, src_cfg)
    return normalize_fields(df, options, parse=False)

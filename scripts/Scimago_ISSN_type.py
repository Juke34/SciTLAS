"""Classify ISSNs from the Scimago dataset as print (p), electronic (e), or linking (l).

Uses the ISSN Portal JSON-LD API (no external library required).
Results are cached in config/ISSN_type.csv. Already-cached ISSNs are skipped.

Cache format: one row per ISSN; the "Type" column holds a semicolon-joined set of
type codes sorted by TYPE_ORDER, e.g. "p;l", "e;l", "e", "p".

Usage (from repo root):
    python scripts/Scimago_ISSN_type.py [--limit N]

Options:
    --limit N    Process at most N new ISSNs per run (default: unlimited).
                 Use for incremental runs; re-run until all ISSNs are classified.
                 The full Scimago dataset contains ~50k ISSNs; first run is slow.

Input files: accepts both .csv and .csv.gz files.
"""

import argparse
import gzip
import json
import os
import sys
import time
import urllib.error
import urllib.request
import polars as pl


DEFAULT_ISSN_TYPE_FILE = os.path.join("config", "ISSN_type.csv")
# Populated at runtime by main() from CLI args
_scimago_file = ""
_issn_type_file = DEFAULT_ISSN_TYPE_FILE
ISSN_PORTAL_BASE = "https://portal.issn.org/resource/ISSN"
RATE_LIMIT_DELAY = 0.0  # seconds between API calls
SAVE_INTERVAL = 100  # flush cache to disk every N newly classified ISSNs

# Mapping from ISSN Portal medium values to type codes
MEDIUM_TO_TYPE = {
    "medium:Print": "p",
    "medium:Online": "e",
}

# Sort order for type codes within a combined type string (e before p before l)
TYPE_ORDER = {"e": 0, "p": 1, "l": 2}


class PassthroughHTTPErrorProcessor(urllib.request.HTTPErrorProcessor):
    """Return the response object for all HTTP status codes instead of raising.

    This allows the caller to inspect response.status without try/except.
    """

    def http_response(self, request, response):
        return response

    https_response = http_response


OPENER = urllib.request.build_opener(PassthroughHTTPErrorProcessor())


def query_issn_portal(issn):
    """Fetch JSON-LD data for an ISSN from the ISSN Portal.

    Returns the parsed dict, or None if the ISSN was not found (HTTP 404).
    Asserts on unexpected HTTP status codes so unexpected failures are visible.
    """
    url = f"{ISSN_PORTAL_BASE}/{issn}"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/ld+json",
            "User-Agent": "WhereToPublish/1.0 (mailto:contact@wheretopublish.github.io)",
        },
    )
    # urllib.error.URLError (timeout, connection reset, DNS failure) has no non-try/except solution.
    try:
        response = OPENER.open(req, timeout=15)
    except urllib.error.URLError as exc:
        print(f"WARNING: network error for ISSN {issn}: {exc}", file=sys.stderr)
        return None
    if response.status in (400, 404):
        # 404 = ISSN not registered; 400 = ISSN fails portal validation (bad checksum etc.)
        return None
    assert response.status == 200, (
        f"Unexpected HTTP {response.status} for ISSN {issn} at {url}"
    )
    return json.loads(response.read())


def classify_issn(issn):
    """Return type codes for the given ISSN.

    Possible types: 'p' (print), 'e' (electronic), 'l' (linking ISSN).
    An ISSN can have both a medium type ('p' or 'e') and the 'l' type.
    Returns [] if the ISSN is not found or has an unrecognised format.
    """
    data = query_issn_portal(issn)
    if data is None:
        print(f"WARNING: ISSN {issn} not found in ISSN Portal", file=sys.stderr)
        return []

    medium = data.get("format")
    if medium not in MEDIUM_TO_TYPE:
        print(
            f"WARNING: ISSN {issn} has unrecognised format {medium!r}, skipping",
            file=sys.stderr,
        )
        return []

    types = [MEDIUM_TO_TYPE[medium]]

    # If this ISSN is the linking ISSN for its journal, add 'l'
    issn_l_value = data.get("identifiedBy", {}).get("#ISSN-L", {}).get("value")
    if issn_l_value == issn:
        types.append("l")

    return types


def _is_gzipped(path):
    """Return True if the path ends with .gz (compressed)."""
    return path.lower().endswith(".gz")


def _load_csv(path, separator=";"):
    """Load a CSV file, transparently handling gzip compression."""
    if _is_gzipped(path):
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
            return pl.read_csv(f, separator=separator)
    return pl.read_csv(path, separator=separator)


def _save_csv(df, path, separator=","):
    """Save a DataFrame to CSV, gzip-compressing the output if the path ends with .gz."""
    if _is_gzipped(path):
        with gzip.open(path, "wb") as f:
            df.write_csv(f, separator=separator)
    else:
        df.write_csv(path, separator=separator)


def load_issn_cache():
    """Return a dict mapping ISSN → combined type string for all ISSNs in _issn_type_file.

    The combined type string is a semicolon-joined set of type codes sorted by TYPE_ORDER,
    e.g. "p;l", "e;l", "e", "p".
    """
    if not os.path.exists(_issn_type_file):
        return {}
    try:
        df = _load_csv(_issn_type_file, separator=",")
    except Exception:
        return {}
    assert list(df.columns) == ["ISSN", "Type"], (
        f"Unexpected columns in {_issn_type_file}: {df.columns}"
    )
    assert df["ISSN"].n_unique() == df.height, (
        f"_issn_type_file has duplicate ISSNs: {df.height} rows, {df['ISSN'].n_unique()} unique"
    )
    # Validate type codes
    valid_codes = set(TYPE_ORDER.keys())
    for row in df.iter_rows(named=True):
        codes = set(row["Type"].split(";"))
        assert codes <= valid_codes, (
            f"ISSN {row['ISSN']} has unexpected type codes: {codes - valid_codes}"
        )
    return dict(zip(df["ISSN"].to_list(), df["Type"].to_list()))


def save_issn_cache(new_rows):
    """Append new_rows to _issn_type_file (one unique row per ISSN), sorted by ISSN.

    Each entry in new_rows must have 'ISSN' and 'Type' keys, where 'Type' is a
    semicolon-joined combined type string (e.g. "p;l"). No ISSN in new_rows may
    already exist in the cache.
    """
    assert new_rows, "save_issn_cache called with empty new_rows"
    assert all("ISSN" in r and "Type" in r for r in new_rows), (
        "Each entry in new_rows must have 'ISSN' and 'Type' keys"
    )

    existing_cache = load_issn_cache()  # dict[ISSN → Type]
    for r in new_rows:
        assert r["ISSN"] not in existing_cache, (
            f"BUG: ISSN {r['ISSN']} already in cache; should not be in new_rows"
        )

    # Merge: combine existing and new into one dict, then write sorted
    combined_cache = {**existing_cache, **{r["ISSN"]: r["Type"] for r in new_rows}}
    combined = (
        pl.DataFrame({"ISSN": list(combined_cache.keys()), "Type": list(combined_cache.values())})
        .sort("ISSN")
    )

    assert list(combined.columns) == ["ISSN", "Type"], (
        f"Column mismatch after merge: {combined.columns}"
    )
    assert combined["ISSN"].n_unique() == combined.height, (
        f"BUG: duplicates after merge: {combined.height} rows, {combined['ISSN'].n_unique()} unique"
    )

    _save_csv(combined, _issn_type_file)


# ─── Scimago ISSN Extraction ──────────────────────────────────────────────────


def extract_scimago_df():
    """Load the Scimago CSV file, handling both compressed (.csv.gz) and uncompressed (.csv)."""
    if _scimago_file.lower().endswith(".csv.gz") or _scimago_file.lower().endswith(".gz"):
        with gzip.open(_scimago_file, "rt", encoding="utf-8", errors="replace") as f:
            return pl.read_csv(f, separator=";")
    else:
        return pl.read_csv(_scimago_file, separator=";")


def extract_scimago_issns():
    """Extract and count all unique ISSNs from the Scimago dataset.
    
    Returns a dict mapping formatted ISSN -> count of occurrences.
    """
    df = extract_scimago_df()
    assert "Issn" in df.columns, f"'Issn' column not found in {_scimago_file}"

    issn_counts = {}
    for raw_cell in df["Issn"].to_list():
        if raw_cell is None:
            continue
        for part in str(raw_cell).split(","):
            formatted = format_issn(part.strip())
            if formatted is not None:
                issn_counts[formatted] = issn_counts.get(formatted, 0) + 1

    assert len(issn_counts) > 0, f"No valid ISSNs extracted from {_scimago_file}"
    return issn_counts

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

def main():
    parser = argparse.ArgumentParser(
        description=(
            "Classify Scimago ISSNs as print (p), electronic (e), or linking (l) "
            "using the ISSN Portal API. Results are cached in config/ISSN_type.csv."
        )
    )
    parser.add_argument(
    "--input",
    required=True,
    metavar="FILE",
    help="Path to the Scimago CSV or CSV.GZ file.",
    )
    parser.add_argument(
        "--output",
        default=DEFAULT_ISSN_TYPE_FILE,
        metavar="FILE",
        help=f"Path to the ISSN type cache CSV (default: {DEFAULT_ISSN_TYPE_FILE}).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        metavar="N",
        help="Process at most N new ISSNs per run (for incremental runs).",
    )
    args = parser.parse_args()

    global _scimago_file, _issn_type_file
    _scimago_file = args.input
    _issn_type_file = args.output

    if not os.path.exists(_scimago_file):
        print(f"ERROR: input file not found: {_scimago_file}", file=sys.stderr)
        sys.exit(1)

    scimago_issns = extract_scimago_issns()
    cached_issns = set(load_issn_cache().keys())
    new_issns = sorted(set(scimago_issns.keys()) - cached_issns)

    print(f"Scimago ISSNs total : {len(scimago_issns)}")
    print(f"Already cached      : {len(cached_issns)}")
    print(f"To classify         : {len(new_issns)}")

    if not new_issns:
        print("Nothing to do.")
        return

    if args.limit is not None:
        new_issns = new_issns[: args.limit]
        print(f"Processing first {len(new_issns)} (--limit applied)")

    batch = []  # accumulates rows since the last save
    total_rows_written = 0
    classified = 0
    skipped = 0

    for i, issn in enumerate(new_issns, 1):
        types = classify_issn(issn)
        if types:
            combined_type = ";".join(sorted(types, key=lambda t: TYPE_ORDER.get(t, 99)))
            batch.append({"ISSN": issn, "Type": combined_type})
            classified += 1
        else:
            skipped += 1

        # Flush to disk every SAVE_INTERVAL ISSNs so progress survives a crash
        if classified % SAVE_INTERVAL == 0 and batch:
            save_issn_cache(batch)
            total_rows_written += len(batch)
            batch = []

        if i % 100 == 0 or i == len(new_issns):
            print(f"  {i}/{len(new_issns)} processed  "
                  f"(classified: {classified}, skipped: {skipped}) …")

        time.sleep(RATE_LIMIT_DELAY)

    # Final flush for any remaining rows
    if batch:
        save_issn_cache(batch)
        total_rows_written += len(batch)

    print(f"\nDone. Classified: {classified}  |  Skipped (not found): {skipped}")
    print(f"config/ISSN_type.csv updated with {total_rows_written} new rows.")


if __name__ == "__main__":
    main()

# AGENTS.md

Guidelines for AI agents working on this project.

---

## Project Overview

**Where to Publish** — interactive database of for-profit and non-profit
scientific journals. Builds a master dataset from multiple external sources
and serves it via a static website.

- **Language**: Python 3.9+, HTML/CSS/JS
- **Data Processing**: [Polars](https://pola.rs/) (DataFrame library)
- **Data Format**: YAML (`data/db.yml`) → JSON (`data/db.json`) for frontend
- **Hosting**: GitHub Pages
- **Dependency Manager**: Pixi (`pixi.toml`)

---

## Project Structure

```
├── index.html                  # Main webpage
├── css/styles.css              # Stylesheet
├── js/scripts.js               # Application logic
├── config/
│   ├── data_resources.yml      # Download URLs for external sources
│   ├── column_mapping.yml      # Column name mappings per source
│   └── ISSN_type.csv.gz        # ISSN type lookup (p/e/l codes)
├── data/
│   ├── db.yml                  # Master dataset (generated, editable)
│   ├── db.json                 # Same as db.yml in JSON (read by frontend)
│   ├── wait/                   # Intermediate working copy
│   └── data_raw/               # Raw downloaded files (one folder per source)
│       ├── doaj/
│       ├── openapc/
│       ├── scimago/
│       ├── pci_friendly/
│       └── apc_dataverse/
├── scripts/                    # Processing scripts (see below)
├── tests/                      # Test suite (see Testing section)
├── vendor/                     # Third-party JS/CSS libraries
├── img/                        # Images and logo
├── pixi.toml                   # Pixi dependency + task configuration
└── README.md
```

---

## Data Flow

```
external URLs ──→ download_external_data.py ──→ data/data_raw/
                                              ──→ build_dataset.py ──→ data/db.yml ──→ data/db.json
```

### Step 1: Download
`python3 scripts/download_external_data.py --config config/data_resources.yml`

- Downloads from URLs in `config/data_resources.yml`
- Files are saved as `.csv.gz` (gzip compressed)
- Failures are non-blocking: logs error and continues
- Manual download is allowed: place files at configured output paths

### Step 2: Build
`python3 scripts/build_dataset.py [--config config/column_mapping.yml] [--limit N] [--sample]`

- Reads raw CSVs from `data/data_raw/`
- Applies column mappings from `config/column_mapping.yml`
- Runs per-source transformations (see **Per-source transforms**)
- Merges all sources into a single journal registry
- Preserves manual overrides in `data/db.yml` across runs
- Writes `data/db.yml` + `data/db.json`

**CLI flags**:
- `--limit N` — write only first N journals to output (for quick iteration)
- `--sample` — use 5% sample files from `tests/fixtures/` instead of raw data

---

## Key Scripts

| Script | Purpose |
|--------|---------|
| `scripts/download_external_data.py` | Downloads external sources per `data_resources.yml` |
| `scripts/build_dataset.py` | Merges loaded sources, preserves manual overrides, writes `db.yml` + `db.json` |
| `scripts/loaders.py` | Generic `load_source` driven by the YAML config + `SOURCE_HOOKS` for source-specific logic |
| `scripts/Scimago_ISSN_type.py` | Classifies Scimago ISSNs via ISSN Portal API (cached in `ISSN_type.csv.gz`) |
| `scripts/libraries.py` | Shared utility functions: key matching, formatting, normalization, loading |
| `scripts/convert_yml_to_json.py` | Converts `db.yml` to `db.json` |

---

## Column Mapping (`config/column_mapping.yml`)

Each external source has a block with:
- `enabled` — skip if `false`
- `date` — snapshot date (update when re-downloading)
- `file` — path to raw file under `data/data_raw/`
- `separator` / `encoding` — CSV parsing options
- `columns` — maps source column names → exact target names
- `static_fields` — constant values injected into every row

### Format for value replacements

```yaml
"business model":
  target: business_model
  value_replacements:
    "diamond_oa": "OA diamond"
    "subscribe_to_open": "S2O"
```

Public targets are included with their source only if listed in `frontend.columns`.
Private targets (prefixed with `_`) are used internally and not written to output.
The build warns about frontend fields undefined by any configured source, source
targets not listed in the frontend, and excluded manual fields. `journal` is the
required merge key.

Configure processing on each `frontend.columns` entry. `type` is `text` (default), `categorical`, `integer`,
or `float`; `parser` optionally selects `euros`, `decimal`, `issn`, `publisher`,
`country`, `institution`, `url`, or `pci_partner`. For example, `apc_euros` has
`type: integer` and `parser: euros`. Hook input and output contracts are declared
in `HOOK_REQUIRED`, `HOOK_SETTINGS`, and `HOOK_OUTPUTS` in `scripts/loaders.py`.

### Output format (`data/db.yml`)

Each journal entry has a `journal` name, optional `fields` array, and fields
grouped by source:

```yaml
- journal: "Nature"
  fields: ["Generalist"]
  apc_euros:
    doaj: 11690
    openapc: 9800
    manual: {value: 9500, date: "2026-01-15"}
  publisher:
    doaj: "Springer Nature"
    scimago: "Springer Nature"
```

Manual overrides are **preserved** on every `build_dataset.py` run.
Auto values from sources are refreshed.

---

## External Data Sources

| Source | Raw folder | Key fields | Notes |
|--------|-----------|------------|-------|
| DOAJ | `data/data_raw/doaj/` | journal, publisher, country, website, apc_euros, issn_p, issn_e, field | APCs are in "amount EUR" format |
| OpenAPC | `data/data_raw/openapc/` | journal, publisher, apc_euros, issn_p, issn_e, issn_l | Aggregated per journal by most recent year |
| Scimago | `data/data_raw/scimago/` | journal, scimago_rank, quartile, h_index, country, field | ISSN classified via `ISSN_type.csv.gz` |
| PCI Friendly | `data/data_raw/pci_friendly/` | journal | `pci_partner` = "PCI friendly" for all |
| APC Dataverse | `data/data_raw/apc_dataverse/` | journal, publisher, apc_euros | Last 5 years averaged per journal |
| Daphnee | `data/data_raw/daphnee/` | journal, publisher, institution, website, publisher_type, business_model, apc_euros, scimago_rank, pci_partner | Non-profit/society journals in ecology/evolution |

---

## Utility Functions (`scripts/libraries.py`)

All functions handle `None` input gracefully (return `None`, `""`, or empty string).

| Function | Purpose |
|----------|---------|
| `load_csv(file_path, **kwargs)` | Loads CSV, handles `.gz` transparently |
| `clean_string(text)` | Unicode normalize, strip control chars, trim |
| `strip_diacritics(text)` | Remove accent marks (NFKD) |
| `norm_name(text)` | Normalize name for duplicate detection (lowercase, no diacritics, stripped prefixes) |
| `format_url(url)` | Ensure `https://` scheme |
| `format_issn(issn)` | Normalize to `XXXX-XXXX`, return `None` if invalid |
| `format_APC(apc)` | Extract integer from APC string (e.g. "1000 EUR" → "1000") |
| `format_Scimago_Rank(df, col)` | Convert rank column to float |
| `normalize_publisher(name)` | Map variants to canonical names (Elsevier, Springer Nature, etc.) |
| `standardize_country_name(name)` | Title-case country names (with lowercase "of"); preserve special aliases (USA, UK, etc.) |
| `normalize_institution(name)` | Strip and clean institution name |

---

## Per-Source Transforms

Each source loader in `build_dataset.py` applies source-specific logic:

| Source | Key transforms |
|--------|---------------|
| **DOAJ** | Parse APC from "XXXX EUR" string; format ISSNs; normalize publisher/country/website; extract sub-fields from Subjects |
| **OpenAPC** | Cast APC to int; keep only most recent year per journal (>3 years old excluded); aggregate APC by mean; derive `business_model` from `is_hybrid` |
| **Scimago** | Cast Scimago rank to float; derive `business_model` from OA flags; classify ISSNs using `ISSN_type.csv.gz`; normalize publisher/country |
| **PCI Friendly** | Add `pci_partner: "PCI friendly"` static field |
| **APC Dataverse** | Filter to `APC_provided == yes`; derive `business_model` from `OA_status`; keep last 5 years; aggregate APC by mean |
| **Daphnee** | Parse APC; normalize `pci_partner`; format URL; normalize publisher/institution; cast scimago_rank to float |

### Key transform: ISSN classification (Scimago)

Scimago has a comma-separated ISSN column with no type info. The `ISSN_type.csv.gz`
file maps each ISSN to a semicolon-joined type code (`p` = print, `e` = electronic,
`l` = linking). The loader splits the ISSNs, looks up each in the cache, and splits
into `issn_e`, `issn_p`, `issn_l`.

---

## Testing

Tests use 5% sample files from `tests/fixtures/` instead of raw data.

### Running tests

```bash
pixi run test
# or
python -m pytest tests/ -v
```

### Test files

| File | Coverage |
|------|----------|
| `tests/test_loaders.py` | Unit tests for each source loader + utility functions |
| `tests/test_build.py` | Integration test running `build_dataset.py --limit N` |

### Sample fixtures

| Fixture | Source | Rows | Purpose |
|---------|--------|------|---------|
| `tests/fixtures/doaj_sample.csv` | DOAJ raw | ~1,165 | APC parsing, ISSN format, URL normalization |
| `tests/fixtures/openapc_sample.csv` | OpenAPC raw | ~13,407 | Aggregation, period filtering |
| `tests/fixtures/scimago_sample.csv` | Scimago raw | ~1,609 | Rank formatting, ISSN classification |
| `tests/fixtures/pci_friendly_sample.csv` | PCI Friendly | ~106 | Static field injection |
| `tests/fixtures/apc_dataverse_sample.csv` | APC Dataverse raw | ~1,830 | Filter, year window, aggregation |
| `tests/fixtures/daphnee_sample.csv` | Daphnee raw | ~699 | Value replacements, normalization |
| `tests/fixtures/ISSN_type_sample.csv` | ISSN lookup | ~53,914 | ISSN type classification |

### Running full dataset build for testing

```bash
# Use sample data (5% of each source) instead of full raw files
python3 scripts/build_dataset.py --config config/column_mapping.yml --sample --limit 100
```

---

## Pixi Commands

```bash
pixi install                          # Install all dependencies
pixi run build                        # Copy vendor assets (npm build)
pixi run download-data                # Download external data sources
pixi run build-dataset                # Build the master dataset
pixi run setup                        # Full setup: deps + build + download + build dataset
pixi run test                         # Run the test suite
pixi run serve                        # Start local preview (http://localhost:8000)
pixi run preview                      # Full setup + serve (one-command dev loop)
```

---

## Common Tasks

### Adding a new external source

1. Download the raw CSV to `data/data_raw/<source>/<filename>` (both `.csv` and `.csv.gz`)
2. Add a block to `config/column_mapping.yml` with source config
3. If the source needs specific handling, register a hook in `SOURCE_HOOKS` and declare its required inputs, field settings and outputs in the corresponding hook contracts.
4. Create a sample fixture in `tests/fixtures/<source>_sample.csv` (5% random sample).
5. Add tests in `tests/test_loaders.py`.
6. Update `ISSN_type.csv.gz` if the source has ISSNs that need classification.

### Updating manual values

Edit `data/db.yml` directly:

```yaml
- journal: "Example Journal"
  apc_euros:
    doaj: 3000
    manual: {value: 2950, date: "2026-07-09"}
```

Manual values are preserved on rebuild. Run `build_dataset.py` after editing.

### Adding a value replacement

In `config/column_mapping.yml`, use the nested column format:

```yaml
"business model":
  target: business_model
  value_replacements:
    "old_value": "new_value"
```

Replacements are matched case-insensitively (trimmed, lowercased). Categorical fields
(`business_model`, `publisher_type`, `institution_type`, `quartile`, `field`) are then
standardized: first letter uppercased, the rest left untouched.

### Updating a source snapshot

1. Re-download: `pixi run download-data`
2. Update `date` in `config/column_mapping.yml` for that source
3. Rebuild: `pixi run build-dataset`

---

## File Formats

### Raw data files

All raw files are gzip-compressed (`.csv.gz`) in `data/data_raw/`.
Each source folder also has an uncompressed copy.

CSV headers and YAML `columns` keys are matched with `normalize_key` (lowercase,
alphanumerics only). Target names are used exactly as written. Hook-required target
names are validated before building. Manual values stored in `db.yml` under an
older field spelling are matched on read.

### Output files

- `data/db.yml` — master dataset, human-editable, manual overrides live here
- `data/db.json` — JSON version for frontend consumption

### ISSN type lookup

`config/ISSN_type.csv.gz` — CSV with columns `ISSN,Type`.
Type codes: `p` (print), `e` (electronic), `l` (linking).
Semicolon-joined: e.g. `p;e;l` means print + electronic + linking ISSN.

---

## Important Guidelines

### Do NOT rebuild the dataset for frontend-only changes

When only modifying HTML, CSS, or JavaScript files (`index.html`, `css/styles.css`, `js/scripts.js`), **do NOT** run `pixi run build-dataset` or `pixi run test`. These commands build the Python dataset (db.yml/db.json) which is unrelated to frontend changes.

Only run `pixi run build-dataset` when Python scripts (`scripts/build_dataset.py`, `scripts/libraries.py`, etc.) or data configuration files (`config/column_mapping.yml`, `data/db.yml`) have been modified.

### Do NOT apply test if javascript has been modified only
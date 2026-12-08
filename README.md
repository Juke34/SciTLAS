[![CC BY 4.0][cc-by-shield]][cc-by]

# SciTLAS

A transparent and interactive database for exploring the scientific publishing landscape.

🌐 **Website**: [https://itrop.pages.ird.fr/tools/scitlas/](https://itrop.pages.ird.fr/tools/scitlas/) or [https://juke34.github.io/SciTLAS/](https://juke34.github.io/SciTLAS/)

Each column's **Display source** menu controls which source values are shown.
Select **Keep only rows with selected sources** to also filter that column to
rows containing at least one selected, globally enabled source.

Use **Download** to export the visible columns in TSV or CSV format.
The **Show/Hide more columns** menu lists all columns; mandatory columns remain
visible and cannot be unchecked. On narrow screens, use the horizontal
scrollbar above the table to see all selected columns.

## Contributing

Corrections and additions to existing journals are welcome:

1. Fork the repository or create a branch, and open [`data/db.yml`](data/db.yml).
   Find the journal under `journals`, checking its name and ISSN.
2. Add a `manual` value under the relevant field, or edit the existing `manual`
   entry. If the field is missing, add it; keep the other sources unchanged.
   For example:

   ```yaml
   - journal:
       doaj: Example Journal
     apc_euros:
       doaj: 3000
       manual: {value: 2950, date: "2026-12-01"}
   ```

   Use the date of your correction and the field names listed in
   [`config/column_mapping.yml`](config/column_mapping.yml). Manual values for
   existing source journals are preserved when the dataset is rebuilt.
3. Open a pull request (called a merge request on the project forge), explain
   the change, and link to evidence such as the journal's official website so
   others can review it openly.

Only the YAML needs to be changed for review. After a merge to the default
branch, GitHub Actions and GitLab CI generate the website and
deploy the site with Pages.

The build only preserves manual values for journals found in the configured
sources. To suggest a journal that is not already in the YAML, open an issue
with its name, ISSN and supporting source rather than adding a standalone entry.

---
## Developer Documentation

### Technology Stack

- **Frontend**: HTML, CSS, JavaScript
- **Libraries**: [DataTables](https://datatables.net/) with extensions (buttons, column visibility, fixed header)
- **Data Processing**: Python 3 with [Polars](https://pola.rs/)
- **Hosting**: Git Pages

### Deployment

The GitHub Actions and GitLab CI Pages pipelines build the site from the default
branch. Enable GitHub Pages with **GitHub Actions** as its source, or enable
GitLab Pages with an available runner, as appropriate for the repository.
Generated JSON is included in the deployed site, not committed to Git.

### Project Structure

```
├── index.html                      # Main webpage
├── css/styles.css                  # Stylesheet
├── js/scripts.js                   # Application logic
├── config/
│   ├── data_resources.yml          # Data sources and URLs configuration
│   └── column_mapping.yml          # Column name mappings per external source
├── data/
│   ├── db.yml                      # Master multi-source dataset (generated)
│   ├── db.json                     # Same as journals.yml, used by the frontend
│   └── data_raw/                   # Raw downloaded files, one folder per source
│       ├── doaj/
│       ├── openapc/
│       ├── scimago/
│       |   └── ISSN_type.csv.gzip   # ISSN type cache — built by Scimago_ISSN_type.py
│       ├── pci_friendly/
│       └── apc_dataverse/
├── scripts/                        # Processing scripts
├── vendor/                         # Third-party JS/CSS libraries
└── img/                            # Images and logo
```

### Data Resources and Dataset Building

The data is generated in two steps:

**Step 1** downloads external sources from URLs defined in `config/data_resources.yml`
into `data/data_raw/`.

```bash
# Step 1 — download external sources
python3 scripts/download_external_data.py --config config/data_resources.yml
```

**Step 2** reads:
- `data_raw/<source>/*.csv` — hand-curated base journal lists (one file per field)
- each external source file via the column mappings in `config/column_mapping.yml`
- manual overrides from the existing `data/db.yml`

```bash
# Step 2 — build master dataset
python3 scripts/build_dataset.py --config config/column_mapping.yml
```


It produces two output files:

| File | Purpose |
|------|---------|
| `data/db.yml` | Master multi-source dataset — editable (manual values live here) |
| `data/db.json` / `data/db.json.gz` | Same content, read by the frontend |


### Output Structure (`db.yml`)

Each journal entry groups values by source:

```yaml
journals:
- journal:
    doaj: "Example Journal"
  apc_euros:
    doaj: 3000
    manual: {value: 2950, date: "2026-12-01"}
```

See [Contributing](#contributing) for editing and reviewing manual values.
To remove an override, delete its `manual` entry and regenerate the JSON.

### Populating Manual Values in Bulk (`scripts/populate_manual.py`)

To fill many journals at once from a CSV/TSV file, use the generic
`populate_manual.py` script. It stores values as `manual` overrides (so they
survive rebuilds) and never replaces an existing value:

```bash
python3 scripts/populate_manual.py --file <csv|tsv> [--key journal] [--fields f1,f2] [--force] [--overwrite] [--dry-run]
```

- `--file` — input CSV/TSV (`.gz` supported; separator auto-detected from the
  extension). The key column (default `journal`) is used for matching only and
  is **never** written to the db. Lines starting with `#` are comments.
- `--fields` — columns to populate (default: all columns except the key).
- `--key` — matching column (default `journal`; use `publisher` to match on publisher).
- `--dry-run` — show the changes and all warnings without writing anything.
- `--force` — on conflict, add a `manual` entry next to the existing value
  instead of keeping the db value:

  ```yaml
  publisher_type:
    daphnee: non-profit
    manual: {value: for-profit, date: "2026-10-10"}
  ```
- `--overwrite` — on conflict, (re)write the `manual` entry, replacing any
  existing manual value; source values are preserved (takes precedence over
  `--force`):

  ```yaml
  publisher_type:
    daphnee: non-profit
    manual: {value: for-profit, date: "2026-10-10"}
  ```

Rules: missing values are populated; existing values are kept (a warning is
printed if the file value differs, unless `--force` or `--overwrite`); keys
matching no journal produce a warning.
The script is idempotent and only writes `data/db.yml`; regenerate the JSON
with `python3 scripts/convert_yml_to_json.py data/db.yml --gz` when needed.

Example — populate `publisher_type` from the publisher classification file:

```bash
pixi run populate-publisher-type
# = python3 scripts/populate_manual.py --file data/data_raw/publisher_type/publisher_type.csv --key publisher --fields publisher_type
```

### Column Mapping (`config/column_mapping.yml`)

Each external source is described by a block with:

- `date` — snapshot date (update this when you re-download the source)
- `file` — path to the raw file in `data/data_raw/`
- `sample_file` — optional fixture path used for that source by `--sample`
- `sample_issn_type_file` — optional Scimago ISSN lookup fixture for `--sample`
- `separator` / `encoding` — CSV options
- `columns` — mapping of source column names → exact output target names

Column matching is case-, space- and underscore-insensitive (`APC_EUR`, `apc eur` and
`Apc Eur` are the same column). Target names are used exactly as written. Public
targets from `columns`, `static_fields`, and source hooks are included with their
source only when listed in `frontend.columns`; targets prefixed with `_` are
private to the loader. The build warns about frontend fields not defined by any
configured source and public source targets not listed in the frontend.
Optional missing CSV columns produce a warning; missing columns required by a
source hook stop the build.

Field processing is configured on the `frontend.columns` entry. `type` is `text` (default), `integer`,
`float`, or `categorical`. An optional `parser` interprets the raw value before
conversion. For example:

```yaml
frontend:
  columns:
    - field: apc_euros
      type: integer
      parser: euros
      display: "APC (€)"
```

Parsers are `euros`, `decimal`, `issn`, `publisher`, `country`, `institution`,
`url`, and `pci_partner`. Categorical values have their first letter uppercased.
Source-specific logic lives in `SOURCE_HOOKS`; its required target names and
derived outputs are declared in `HOOK_REQUIRED` and `HOOK_OUTPUTS`. Update those
contracts and the hook together if a required target changes.
Manual fields no longer listed in the frontend are excluded on rebuild; the
builder warns when it finds such overrides.

Example (OpenAPC):

```yaml
openapc:
  date: "2026-01-05"
  file: data/data_raw/openapc/openapc.csv.gz
  separator: ","
  encoding: "utf-8"
  columns:
    "journal_full_title": journal
    "euro":               apc_euros
    "publisher":          publisher
    "issn_print":         issn_p
    "issn_electronic":    issn_e
    "issn_l":             issn_l
    "period":             _period
    "is_hybrid":          _is_hybrid
```

Columns mapped to names prefixed with `_` are temporary inputs for source
transforms, not output fields. For example, Scimago's `Issn` cell can contain
multiple comma-separated ISSNs without indicating which is print, electronic,
or linking. The builder keeps it temporarily as `_issn`, uses the ISSN type
cache to create `issn_p`, `issn_e`, and `issn_l`, then drops `_issn`. Likewise,
the temporary Scimago open-access flags are combined into `business_model`.

The three classification fields shown near the top of the journal table are
derived from these source columns:

| Output field | Source columns |
|--------------|----------------|
| `publisher_type` | Daphnee `Publisher type`; publisher classification CSV `publisher_type` (added as a manual value) |
| `business_model` | OpenAPC `is_hybrid`; Scimago `Open Access` and `Open Access Diamond`; Dataverse `OA_status`; Daphnee `Business model` |
| `institution_type` | Daphnee `Institution type` |

### Key Scripts

| Script | Purpose |
|--------|---------|
| `scripts/download_external_data.py` | Downloads external sources following the `URL` and `output` keys specified into `config/data_resources.yml`. Download failures are non-blocking: the script logs the error and continues with the next source. |
| `scripts/build_dataset.py` | Loads the dataset from `file`key specified in `config/column_mapping.yml` and fill up the database following mapping information defined into `config/column_mapping.yml`. This script preserves manual entries from the existing `db.yml`, and writes a new version of `data/db.yml` + `data/db.json`. |
| `scripts/Scimago_ISSN_type.py` | Classifies Scimago ISSNs as print/electronic/linking via the [ISSN Portal API](https://portal.issn.org/); results cached in `config/ISSN_type.csv`. Run with `--limit N` for incremental processing (~50k ISSNs total, first run is slow). |
| `scripts/populate_manual.py` | Populates `data/db.yml` with `manual` values from any CSV/TSV file (generic bulk editor, see above). |

### External Data Sources

| Source | Folder | Description |
|--------|--------|-------------|
| [Scimago](https://www.scimagojr.com/) | `data/data_raw/scimago/` | Journal rankings, quartiles, H-index |
| [OpenAPC](https://openapc.net/) | `data/data_raw/openapc/` | Article Processing Charges — most recent year per journal; journals with no data within the last 3 years are excluded |
| [DOAJ](https://doaj.org/) | `data/data_raw/doaj/` | Open access journal metadata |
| [Dataverse](https://doi.org/10.7910/DVN/CR1MMV) | `data/data_raw/apc_dataverse/` | Open dataset of annual APCs (last 5 years averaged) |
| PCI Friendly | `data/data_raw/pci_friendly/` | Journals recognised by Peer Community In |
| [Daphnee](https://dafnee.isem-evolution.fr/) | `data/data_raw/daphnee/` | The DAFNEE database offers a list of non-profit, learned society, museum or university-associated journals relevant to ecology and evolutionary biology. |
| [WhereToPublish](https://github.com/WhereToPublish/WhereToPublish.github.io) | `data/data_raw/publisher_type/` | Publisher classification (For-profit / Predatory For-profit / University Press / Non-profit) as a static CSV (`publisher,publisher_type,country`), applied as manual values via `pixi run populate-publisher-type`. |

To update the snapshot date of a source after downloading it, edit the `date` field
in the corresponding block in `config/column_mapping.yml`.

### Local Development

We use **Pixi** because it's easy to use and offers good reproducibility.
Pixi manages both Python and Node.js dependencies in an isolated environment,
so you don't need to install anything locally.

[Install pixi](https://pixi.prefix.dev/latest/#installation) then:

```bash
# Installer pixi si ce n'est pas déjà fait
curl -fsSL https://pixi.sh/install.sh | bash

# Installer les dépendances
pixi install
```

```bash
# Clone the repository
git clone XXX
cd XXX

# Install all dependencies and build everything in one command
pixi run setup

# Or do it step by step:
pixi install                           # Install Python + Node.js dependencies
pixi run build                         # Copy vendor assets
pixi run download-data                 # Download external data sources
pixi run build-dataset                 # Build the master dataset (add publisher_type as manual values)

# Start the local preview server
pixi run serve
# Then open http://localhost:8000

### Tests

The test suite uses 5% sample files from each raw data source, so it runs
in about a minute with full coverage of all sources.

```bash
# Run all tests
pixi run test

# Or with pytest directly
python -m pytest tests/ -v
```

The test suite is split into two files:

| File | Purpose |
|------|---------|
| `tests/test_loaders.py` | Unit tests for each source loader and utility functions |
| `tests/test_build.py` | Integration test that runs `build_dataset.py --limit N` and checks output |

Fixture data lives in `tests/fixtures/`. Each fixture is a 5% random sample
of its corresponding raw source file:

| Fixture file | Source | Rows |
|--------------|--------|------|
| `doaj_sample.csv` | DOAJ raw data | ~1,165 |
| `openapc_sample.csv` | OpenAPC raw data | ~13,407 |
| `scimago_sample.csv` | Scimago raw data | ~1,609 |
| `pci_friendly_sample.csv` | PCI Friendly list | ~106 |
| `apc_dataverse_sample.csv` | APC Dataverse raw data | ~1,830 |
| `daphnee_sample.csv` | Daphnee raw data | ~699 |
| `ISSN_type_sample.csv` | ISSN type lookup | ~53,914 |
| `publisher_type_sample.csv` | Publisher classification (for `populate_manual.py` tests) | 6 |
| `mini_db.yml` | Minimal db for `populate_manual.py` tests | 6 journals |

The full dataset is available under `data/data_raw/` for reference.

## Acknowledgements

SciTLAS builds upon the original [WhereToPublish project](https://github.com/WhereToPublish/WhereToPublish.github.io), retaining and adapting selected components while introducing substantial new developments.

Its main contributions include a configurable multi-source data integration framework, YAML-based resource and column mapping configurations, dedicated data loading and harmonisation workflows, community-driven data contributions, and a reproducible computational environment based on Pixi, automated workflows and tests. The user interface was also extended to support source-aware exploration and filtering.

These developments substantially extend the original project's architecture, data management capabilities and functionality, establishing SciTLAS as a distinct evolution of WhereToPublish.

[cc-by]: https://creativecommons.org/licenses/by/4.0/
[cc-by-shield]: https://img.shields.io/badge/License-CC%20BY-blue.svg

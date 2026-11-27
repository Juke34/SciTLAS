import gzip
import sys
from pathlib import Path

import polars as pl
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from build_dataset import (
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

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

FIXTURES_DIR = Path(__file__).parent / "fixtures"

@pytest.fixture
def config():
    """Minimal column_mapping config that points to 5% sample files from each raw source."""
    return {
        "keep_columns": [
            "journal", "publisher", "country", "institution", "website",
            "apc_euros", "issn_p", "issn_e", "field", "scimago rank",
            "quartile", "h_index", "publisher_type", "business_model",
            "pci_partner",
        ],
        "sources": {
            "doaj": {
                "enabled": True,
                "file": str(FIXTURES_DIR / "doaj_sample.csv"),
                "separator": ",",
                "encoding": "utf-8",
                "columns": {
                    "journal title": {"target": "journal"},
                    "publisher": {"target": "publisher"},
                    "country of publisher": {"target": "country"},
                    "other organisation": {"target": "institution"},
                    "journal url": {"target": "website"},
                    "apc amount": {"target": "apc_euros"},
                    "journal issn (print version)": {"target": "issn_p"},
                    "journal eissn (online version)": {"target": "issn_e"},
                    "subjects": {"target": "field"},
                },
            },
            "openapc": {
                "enabled": True,
                "file": str(FIXTURES_DIR / "openapc_sample.csv"),
                "separator": ",",
                "encoding": "utf-8",
                "columns": {
                    "journal_full_title": {"target": "journal"},
                    "euro": {"target": "apc_euros"},
                    "publisher": {"target": "publisher"},
                    "issn_print": {"target": "issn_p"},
                    "issn_electronic": {"target": "issn_e"},
                    "issn_l": {"target": "issn_l"},
                    "period": {"target": "period"},
                    "is_hybrid": {"target": "is_hybrid"},
                },
            },
            "scimago": {
                "enabled": True,
                "file": str(FIXTURES_DIR / "scimago_sample.csv"),
                "separator": ";",
                "encoding": "utf-8",
                "columns": {
                    "title": {"target": "journal"},
                    "sjr": {"target": "scimago rank"},
                    "sjr best quartile": {"target": "quartile"},
                    "h index": {"target": "h_index"},
                    "country": {"target": "country"},
                    "publisher": {"target": "publisher"},
                    "categories": {"target": "field"},
                    "open access": {"target": "_open_access"},
                    "open access diamond": {"target": "_open_access_diamond"},
                    "issn": {"target": "_issn"},
                },
            },
            "pci_friendly": {
                "enabled": True,
                "file": str(FIXTURES_DIR / "pci_friendly_sample.csv"),
                "separator": ",",
                "encoding": "utf-8",
                "columns": {
                    "journal": {"target": "journal"},
                },
                "static_fields": {"pci_partner": "PCI friendly"},
            },
            "apc_dataverse": {
                "enabled": True,
                "file": str(FIXTURES_DIR / "apc_dataverse_sample.csv"),
                "separator": "\t",
                "encoding": "utf8-lossy",
                "columns": {
                    "journal": {"target": "journal"},
                    "publisher": {"target": "publisher"},
                    "apc_eur": {"target": "apc_euros"},
                    "apc_year": {"target": "apc_year"},
                    "oa_status": {"target": "oa_status"},
                    "apc_provided": {"target": "apc_provided"},
                },
            },
            "daphnee": {
                "enabled": True,
                "file": str(FIXTURES_DIR / "daphnee_sample.csv"),
                "separator": ",",
                "encoding": "utf-8",
                "columns": {
                    "journal": {"target": "journal"},
                    "publisher": {"target": "publisher"},
                    "institution": {"target": "institution"},
                    "website": {"target": "website"},
                    "institution type": {"target": "institution_type"},
                    "field": {"target": "field"},
                    "pci partner": {"target": "pci_partner"},
                    "scimago rank": {"target": "scimago rank"},
                    "publisher type": {"target": "publisher_type"},
                    "business model": {
                        "target": "business_model",
                        "value_replacements": {
                            "diamond_oa": "Diamond OA",
                            "subscribe_to_open": "S2O",
                            "subscription": "Subscription",
                            "oa": "Gold OA",
                            "hybrid": "Hybrid",
                        },
                    },
                    "apc €uros": {"target": "apc_euros"},
                },
            },
        },
    }


# ---------------------------------------------------------------------------
# Module-level cached build_dataset import
# ---------------------------------------------------------------------------

def _import_build():
    """Import build_dataset.py module with the test ISSN_TYPE_FILE set."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "build_dataset",
        Path(__file__).parent.parent / "scripts" / "build_dataset.py",
    )
    mod = importlib.util.module_from_spec(spec)
    # Override ISSN_TYPE_FILE so it doesn't look for the missing file
    mod.ISSN_TYPE_FILE = FIXTURES_DIR / "ISSN_type_sample.csv"
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Tests -- DOAJ
# ---------------------------------------------------------------------------

class TestDOAJ:
    def test_load_doaj_returns_columns(self, config):
        mod = _import_build()
        df = mod.load_doaj(config["sources"]["doaj"])
        assert df is not None
        assert "journal" in df.columns
        assert "publisher" in df.columns
        assert "country" in df.columns
        assert "website" in df.columns
        assert "apc_euros" in df.columns
        assert "issn_p" in df.columns
        assert "issn_e" in df.columns
        assert "field" in df.columns

    def test_load_doaj_row_count(self, config):
        mod = _import_build()
        df = mod.load_doaj(config["sources"]["doaj"])
        # ~5% of 23K raw = ~1165 rows
        assert df.height == 1165

    def test_apc_parsing(self, config):
        mod = _import_build()
        df = mod.load_doaj(config["sources"]["doaj"])
        for v in df["apc_euros"].to_list():
            if v is not None:
                assert isinstance(v, (int, type(None)))

    def test_issn_format(self, config):
        mod = _import_build()
        df = mod.load_doaj(config["sources"]["doaj"])
        for v in df["issn_p"].to_list():
            if v is not None:
                assert len(v) == 9
                assert v[4] == "-"

    def test_url_normalization(self, config):
        mod = _import_build()
        df = mod.load_doaj(config["sources"]["doaj"])
        for v in df["website"].to_list():
            if v is not None:
                assert v.startswith("https://")


# ---------------------------------------------------------------------------
# Tests -- openapc
# ---------------------------------------------------------------------------

class TestOpenAPC:
    def test_load_openapc_returns_columns(self, config):
        mod = _import_build()
        df = mod.load_openapc(config["sources"]["openapc"])
        assert df is not None
        assert "journal" in df.columns
        assert "apc_euros" in df.columns
        assert "publisher" in df.columns
        assert "issn_p" in df.columns
        assert "issn_e" in df.columns
        assert "issn_l" in df.columns

    def test_aggregation_per_journal(self, config):
        mod = _import_build()
        df = mod.load_openapc(config["sources"]["openapc"])
        journals = df["journal"].to_list()
        assert len(journals) == len(set(journals))

    def test_apc_mean_calculation(self, config):
        mod = _import_build()
        df = mod.load_openapc(config["sources"]["openapc"])
        for v in df["apc_euros"].to_list():
            if v is not None:
                assert isinstance(v, (int, type(None)))


# ---------------------------------------------------------------------------
# Tests -- Scimago
# ---------------------------------------------------------------------------

class TestScimago:
    def test_load_scimago_returns_columns(self, config):
        mod = _import_build()
        df = mod.load_scimago(config["sources"]["scimago"])
        assert df is not None
        assert "journal" in df.columns
        assert "scimago rank" in df.columns
        assert "quartile" in df.columns
        assert "h_index" in df.columns
        assert "country" in df.columns
        assert "field" in df.columns
        assert "issn_e" in df.columns
        assert "issn_p" in df.columns
        assert "issn_l" in df.columns

    def test_scimago_rank_format(self, config):
        mod = _import_build()
        df = mod.load_scimago(config["sources"]["scimago"])
        for v in df["scimago rank"].to_list():
            if v is not None:
                assert isinstance(v, float)

    def test_h_index_cast(self, config):
        mod = _import_build()
        df = mod.load_scimago(config["sources"]["scimago"])
        for v in df["h_index"].to_list():
            if v is not None:
                assert isinstance(v, (int, type(None)))

    def test_business_model_from_oa_flags(self, config):
        mod = _import_build()
        df = mod.load_scimago(config["sources"]["scimago"])
        assert "business_model" in df.columns
        values = df["business_model"].drop_nulls().to_list()
        assert len(values) > 0, "scimago should derive business model from OA flags"
        for v in values:
            assert v in ("Gold OA", "Diamond OA")

    def test_open_access_flags_are_selected_by_column_name(self, tmp_path):
        mod = _import_build()
        source_file = tmp_path / "scimago.csv"
        source_file.write_text(
            "Open Access Diamond;Title;Open Access\n"
            "Yes;Diamond Example;No\n"
            "No;Gold Example;Yes\n"
            "No;Closed Example;No\n",
            encoding="utf-8",
        )
        df = mod.load_scimago({
            "file": str(source_file),
            "separator": ";",
            "columns": {
                "title": "journal",
                "open access": "_open_access",
                "open access diamond": "_open_access_diamond",
            },
        })

        assert dict(zip(df["journal"], df["business_model"])) == {
            "Diamond Example": "Diamond OA",
            "Gold Example": "Gold OA",
            "Closed Example": None,
        }


# ---------------------------------------------------------------------------
# Tests -- PCI Friendly
# ---------------------------------------------------------------------------

class TestPCIFriendly:
    def test_load_pci_friendly(self, config):
        mod = _import_build()
        df = mod.load_pci_friendly(config["sources"]["pci_friendly"])
        assert df is not None
        assert "journal" in df.columns
        assert "pci_partner" in df.columns

    def test_pci_partner_value(self, config):
        mod = _import_build()
        df = mod.load_pci_friendly(config["sources"]["pci_friendly"])
        for v in df["pci_partner"].to_list():
            assert v == "PCI friendly"


# ---------------------------------------------------------------------------
# Tests -- APC Dataverse
# ---------------------------------------------------------------------------

class TestAPCDataverse:
    def test_load_apc_dataverse_columns(self, config):
        mod = _import_build()
        df = mod.load_apc_dataverse(config["sources"]["apc_dataverse"])
        assert df is not None
        assert "journal" in df.columns
        assert "publisher" in df.columns
        assert "apc_euros" in df.columns
        assert "business_model" in df.columns

    def test_apc_provided_filter(self, config):
        mod = _import_build()
        df = mod.load_apc_dataverse(config["sources"]["apc_dataverse"])
        assert df.height > 0

    def test_aggregation_per_journal(self, config):
        mod = _import_build()
        df = mod.load_apc_dataverse(config["sources"]["apc_dataverse"])
        journals = df["journal"].to_list()
        assert len(journals) == len(set(journals))

    def test_apc_provided_filter_uses_column_name(self, tmp_path):
        mod = _import_build()
        source_file = tmp_path / "dataverse.tsv"
        source_file.write_text(
            "OA_status\tJournal\tAPC_year\tAPC_provided\tAPC_EUR\tPublisher\n"
            "Gold\tIncluded Journal\t2025\tyes\t1000\tElsevier\n"
            "Gold\tExcluded Journal\t2025\tno\t2000\tElsevier\n",
            encoding="utf-8",
        )
        df = mod.load_apc_dataverse({
            "file": str(source_file),
            "separator": "\t",
            "columns": {
                "oa_status": "oa_status",
                "journal": "journal",
                "apc_year": "apc_year",
                "apc_provided": "apc_provided",
                "apc_eur": "apc_euros",
                "publisher": "publisher",
            },
        })

        assert df["journal"].to_list() == ["Included Journal"]


# ---------------------------------------------------------------------------
# Tests -- Daphnee
# ---------------------------------------------------------------------------

class TestDaphnee:
    def test_load_daphnee_columns(self, config):
        mod = _import_build()
        df = mod.load_daphnee(config["sources"]["daphnee"])
        assert df is not None
        assert "journal" in df.columns
        assert "publisher" in df.columns
        assert "institution" in df.columns
        assert "website" in df.columns
        assert "publisher_type" in df.columns
        assert "business_model" in df.columns
        assert "apc_euros" in df.columns
        assert "scimago rank" in df.columns
        assert "pci_partner" in df.columns

    def test_business_model_replacement(self, config):
        mod = _import_build()
        df = mod.load_daphnee(config["sources"]["daphnee"])
        for v in df["business_model"].to_list():
            if v is not None:
                assert v in ("Diamond OA", "S2O", "Hybrid", "Gold OA", "Subscription", None)

    def test_pci_partner_normalization(self, config):
        mod = _import_build()
        df = mod.load_daphnee(config["sources"]["daphnee"])
        for v in df["pci_partner"].to_list():
            assert v in ("PCI friendly", None)

    def test_url_normalization(self, config):
        mod = _import_build()
        df = mod.load_daphnee(config["sources"]["daphnee"])
        for v in df["website"].to_list():
            if v is not None:
                assert v.startswith("https://")


# ---------------------------------------------------------------------------
# Tests -- Utility functions
# ---------------------------------------------------------------------------

class TestUtilities:
    def test_format_issn_valid(self):
        assert format_issn("12345678") == "1234-5678"
        assert format_issn("1234-5678") == "1234-5678"
        assert format_issn("1234-567X") == "1234-567X"

    def test_format_issn_invalid(self):
        assert format_issn("invalid") is None
        assert format_issn("") is None
        assert format_issn(None) is None

    def test_format_url_http(self):
        assert format_url("example.com") == "https://example.com"
        assert format_url("http://example.com") == "https://example.com"
        assert format_url("https://example.com") == "https://example.com"

    def test_format_apc(self):
        assert format_APC("1000 EUR") == "1000"
        assert format_APC("invalid") == ""

    def test_normalize_publisher(self):
        assert normalize_publisher("Elsevier") == "Elsevier"
        assert normalize_publisher("BioMed Central") == "Springer Nature (BioMed Central)"
        assert normalize_publisher("Springer Nature") == "Springer Nature"

    def test_standardize_country_name(self):
        assert standardize_country_name("United States") == "USA"
        assert standardize_country_name("Germany") == "Germany"
        assert standardize_country_name("UK") == "UK"

    def test_norm_name(self):
        assert norm_name("The Journal of Test") == "journaltest"
        assert norm_name("La Revue Test") == "revuetest"
        assert norm_name("Test & Test") == "testtest"

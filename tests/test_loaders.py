import sys
from pathlib import Path

import polars as pl
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from build_dataset import _apply_sample_mode, load_existing_manual_entries
from libraries import (
    ascii_fallbacks,
    clean_string,
    format_APC,
    format_issn,
    format_url,
    norm_name,
    normalize_key,
    load_config,
    normalize_publisher,
    standardize_country_name,
)
from loaders import SourceConfigError, field_options, load_source, normalize_fields

FIXTURES_DIR = Path(__file__).parent / "fixtures"
OPTIONS = field_options(load_config(Path(__file__).parent.parent / "config" / "column_mapping.yml"))


def test_apply_sample_mode_uses_sample_paths_from_config(tmp_path):
    source_sample = tmp_path / "source_sample.csv"
    issn_sample = tmp_path / "issn_sample.csv"
    source_sample.touch()
    issn_sample.touch()
    sources_cfg = {
        "doaj": {
            "file": "raw/doaj.csv",
            "sample_file": str(source_sample),
        },
        "scimago": {
            "file": "raw/scimago.csv",
            "sample_file": str(source_sample),
            "issn_type_file": "raw/ISSN_type.csv",
            "sample_issn_type_file": str(issn_sample),
        },
        "pci_friendly": {
            "file": "raw/pci_friendly.csv",
        },
    }

    sample_sources = _apply_sample_mode(sources_cfg)

    assert sample_sources["doaj"]["file"] == str(source_sample)
    assert sample_sources["scimago"]["file"] == str(source_sample)
    assert sample_sources["scimago"]["issn_type_file"] == str(issn_sample)
    assert "sample_file" not in sample_sources["doaj"]
    assert "sample_issn_type_file" not in sample_sources["scimago"]
    assert sample_sources["pci_friendly"]["file"] == "raw/pci_friendly.csv"


@pytest.fixture
def config():
    """Minimal column_mapping config that points to 5% sample files from each raw source."""
    return {
        "sources": {
            "doaj": {
                "file": str(FIXTURES_DIR / "doaj_sample.csv"),
                "columns": {
                    "journal title": "journal",
                    "publisher": "publisher",
                    "country of publisher": "country",
                    "other organisation": "institution",
                    "journal url": "website",
                    "apc amount": "apc_euros",
                    "journal issn (print version)": "issn_p",
                    "journal eissn (online version)": "issn_e",
                    "subjects": "field",
                },
            },
            "openapc": {
                "file": str(FIXTURES_DIR / "openapc_sample.csv"),
                "columns": {
                    "journal_full_title": "journal",
                    "euro": "apc_euros",
                    "publisher": "publisher",
                    "issn_print": "issn_p",
                    "issn_electronic": "issn_e",
                    "issn_l": "issn_l",
                    "period": "_period",
                    "is_hybrid": "_is_hybrid",
                },
            },
            "scimago": {
                "file": str(FIXTURES_DIR / "scimago_sample.csv"),
                "separator": ";",
                "issn_type_file": str(FIXTURES_DIR / "ISSN_type_sample.csv"),
                "columns": {
                    "title": "journal",
                    "sjr": "scimago_rank",
                    "sjr best quartile": "quartile",
                    "h index": "h_index",
                    "country": "country",
                    "publisher": "publisher",
                    "categories": "field",
                    "open access": "_open_access",
                    "open access diamond": "_open_access_diamond",
                    "issn": "_issn",
                },
            },
            "pci_friendly": {
                "file": str(FIXTURES_DIR / "pci_friendly_sample.csv"),
                "columns": {"journal": "journal"},
                "static_fields": {"pci_partner": "PCI friendly"},
            },
            "apc_dataverse": {
                "file": str(FIXTURES_DIR / "apc_dataverse_sample.csv"),
                "separator": "\t",
                "encoding": "utf8-lossy",
                "columns": {
                    "journal": "journal",
                    "publisher": "publisher",
                    "apc_eur": "apc_euros",
                    "apc_year": "_apc_year",
                    "oa_status": "_oa_status",
                    "apc_provided": "_apc_provided",
                },
            },
            "daphnee": {
                "file": str(FIXTURES_DIR / "daphnee_sample.csv"),
                "columns": {
                    "journal": "journal",
                    "publisher": "publisher",
                    "institution": "institution",
                    "website": "website",
                    "institution type": "institution_type",
                    "field": "field",
                    "pci partner": "pci_partner",
                    "scimago rank": "scimago_rank",
                    "publisher type": "publisher_type",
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
                    "apc €uros": "apc_euros",
                },
            },
        },
    }


def _load(config, name):
    return load_source(name, config["sources"][name], OPTIONS)


# ---------------------------------------------------------------------------
# Generic loader behaviour
# ---------------------------------------------------------------------------

class TestGenericLoader:
    def test_normalize_key_ignores_case_space_and_underscore(self):
        assert normalize_key("APC €uros") == normalize_key("apc_€uros") == "apcuros"
        assert normalize_key("H index") == normalize_key("h_INDEX") == "hindex"
        assert normalize_key("Scimago Rank") == normalize_key("scimago_rank")
        assert normalize_key(None) == ""

    def test_columns_match_regardless_of_case_space_and_underscore(self, tmp_path):
        source_file = tmp_path / "source.csv"
        source_file.write_text("JOURNAL TITLE,Scimago_Rank\nSome Journal,1.5\n", encoding="utf-8")
        df = load_source("any", {
            "file": str(source_file),
            "columns": {"journal_title": "journal", "scimago rank": "My rank"},
        }, {"My rank": {"type": "float"}})
        assert df.columns == ["journal", "My rank"]
        assert df["My rank"].to_list() == [1.5]

    def test_value_replacements_are_case_insensitive_and_standardized(self, tmp_path):
        source_file = tmp_path / "source.csv"
        source_file.write_text(
            "Journal,Model,Type\nA,SUBSCRIPTION,non-profit\nB,Diamond_OA,\nC,unknown value,x\n",
            encoding="utf-8",
        )
        df = load_source("any", {
            "file": str(source_file),
            "columns": {
                "journal": "journal",
                "model": {
                    "target": "business_model",
                    "value_replacements": {"subscription": "Subscription", "diamond_oa": "Diamond OA"},
                },
                "type": "publisher_type",
            },
        }, OPTIONS)
        assert df["business_model"].to_list() == ["Subscription", "Diamond OA", "Unknown value"]
        assert df["publisher_type"].to_list() == ["Non-profit", None, "X"]

    def test_standardize_categoricals_only_uppercases_first_letter(self):
        df = pl.DataFrame({"business_model": ["gold OA", "  hybrid ", ""], "publisher": ["plos one"] * 3})
        out = normalize_fields(df, OPTIONS, parse=False)
        assert out["business_model"].to_list() == ["Gold OA", "Hybrid", None]
        assert out["publisher"].to_list() == ["plos one"] * 3

    def test_missing_configured_column_warns_without_failing(self, tmp_path, capsys):
        source_file = tmp_path / "source.csv"
        source_file.write_text("Journal\nA\n", encoding="utf-8")
        df = load_source("any", {
            "file": str(source_file),
            "columns": {"journal": "journal", "Renamed Upstream": "publisher"},
        })
        assert df["journal"].to_list() == ["A"]
        assert "Renamed Upstream" in capsys.readouterr().out

    def test_generic_types_and_euro_parser_use_configured_target(self, tmp_path):
        source_file = tmp_path / "source.csv"
        source_file.write_text("Journal,Cost,Number\nA,1000 EUR,42\nB,1500 USD,7\n")
        df = load_source("any", {
            "file": str(source_file),
            "columns": {"Journal": "journal", "Cost": "fee", "Number": "count"},
        }, {"fee": {"type": "integer", "parser": "euros"}, "count": {"type": "integer"}})
        assert df["fee"].to_list() == [1000, None]
        assert df["count"].to_list() == [42, 7]

    def test_country_parser_formats_country_values(self, tmp_path):
        source_file = tmp_path / "source.csv"
        source_file.write_text("Journal,Country\nA,REPUBLIC OF THE CONGO\nB,united states\n")
        df = load_source("any", {
            "file": str(source_file),
            "columns": {"Journal": "journal", "Country": "country"},
        }, OPTIONS)
        assert df["country"].to_list() == ["Republic of The Congo", "USA"]

    def test_ambiguous_headers_are_rejected(self, tmp_path):
        source_file = tmp_path / "source.csv"
        source_file.write_text("Journal,My Field,My_Field\nA,x,y\n")
        with pytest.raises(ValueError, match="Ambiguous CSV columns"):
            load_source("any", {
                "file": str(source_file),
                "columns": {"Journal": "journal", "My Field": "data"},
            })

    def test_required_csv_column_is_reported(self, tmp_path):
        source_file = tmp_path / "source.csv"
        source_file.write_text("Journal\nA\n")
        with pytest.raises(SourceConfigError, match="required column.*_period"):
            load_source("openapc", {
                "file": str(source_file),
                "columns": {"Journal": "journal", "year": "_period",
                            "hybrid": "_is_hybrid", "cost": "apc_euros"},
            }, OPTIONS)

    def test_source_without_journal_column_is_skipped(self, tmp_path):
        source_file = tmp_path / "source.csv"
        source_file.write_text("Publisher\nElsevier\n", encoding="utf-8")
        with pytest.raises(SourceConfigError, match="journal"):
            load_source("any", {"file": str(source_file), "columns": {"publisher": "publisher"}})


# ---------------------------------------------------------------------------
# Tests -- DOAJ
# ---------------------------------------------------------------------------

class TestDOAJ:
    def test_load_doaj_returns_columns(self, config):
        df = _load(config, "doaj")
        assert df is not None
        for column in ("journal", "publisher", "country", "website", "apc_euros", "issn_p", "issn_e", "field"):
            assert column in df.columns

    def test_load_doaj_row_count(self, config):
        # ~5% of 23K raw = ~1165 rows
        assert _load(config, "doaj").height == 1165

    def test_apc_parsing(self, config):
        for v in _load(config, "doaj")["apc_euros"].to_list():
            assert isinstance(v, (int, type(None)))

    def test_issn_format(self, config):
        for v in _load(config, "doaj")["issn_p"].to_list():
            if v is not None:
                assert len(v) == 9
                assert v[4] == "-"

    def test_url_normalization(self, config):
        for v in _load(config, "doaj")["website"].to_list():
            if v is not None:
                assert v.startswith("https://")


# ---------------------------------------------------------------------------
# Tests -- openapc
# ---------------------------------------------------------------------------

class TestOpenAPC:
    def test_load_openapc_returns_columns(self, config):
        df = _load(config, "openapc")
        for column in ("journal", "apc_euros", "publisher", "issn_p", "issn_e", "issn_l"):
            assert column in df.columns

    def test_aggregation_per_journal(self, config):
        journals = _load(config, "openapc")["journal"].to_list()
        assert len(journals) == len(set(journals))

    def test_apc_mean_calculation(self, config):
        for v in _load(config, "openapc")["apc_euros"].to_list():
            assert isinstance(v, (int, type(None)))


# ---------------------------------------------------------------------------
# Tests -- Scimago
# ---------------------------------------------------------------------------

class TestScimago:
    def test_load_scimago_returns_columns(self, config):
        df = _load(config, "scimago")
        for column in (
            "journal", "scimago_rank", "quartile", "h_index", "country", "field",
            "issn_e", "issn_p", "issn_l",
        ):
            assert column in df.columns

    def test_scimago_rank_format(self, config):
        for v in _load(config, "scimago")["scimago_rank"].to_list():
            if v is not None:
                assert isinstance(v, float)

    def test_h_index_cast(self, config):
        for v in _load(config, "scimago")["h_index"].to_list():
            assert isinstance(v, (int, type(None)))

    def test_business_model_from_oa_flags(self, config):
        values = _load(config, "scimago")["business_model"].drop_nulls().to_list()
        assert len(values) > 0, "scimago should derive business model from OA flags"
        for v in values:
            assert v in ("Gold OA", "Diamond OA")

    def test_open_access_flags_are_selected_by_column_name(self, tmp_path):
        source_file = tmp_path / "scimago.csv"
        source_file.write_text(
            "Open Access Diamond;Title;Open Access;Issn\n"
            "Yes;Diamond Example;No;\n"
            "No;Gold Example;YES;\n"
            "No;Closed Example;No;\n",
            encoding="utf-8",
        )
        df = load_source("scimago", {
            "file": str(source_file),
            "separator": ";",
            "columns": {
                "title": "journal",
                "open access": "_open_access",
                "open access diamond": "_open_access_diamond",
                "issn": "_issn",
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
        df = _load(config, "pci_friendly")
        assert "journal" in df.columns
        assert "pci_partner" in df.columns

    def test_pci_partner_value(self, config):
        for v in _load(config, "pci_friendly")["pci_partner"].to_list():
            assert v == "PCI friendly"


# ---------------------------------------------------------------------------
# Tests -- APC Dataverse
# ---------------------------------------------------------------------------

class TestAPCDataverse:
    def test_load_apc_dataverse_columns(self, config):
        df = _load(config, "apc_dataverse")
        for column in ("journal", "publisher", "apc_euros", "business_model"):
            assert column in df.columns

    def test_apc_provided_filter(self, config):
        assert _load(config, "apc_dataverse").height > 0

    def test_aggregation_per_journal(self, config):
        journals = _load(config, "apc_dataverse")["journal"].to_list()
        assert len(journals) == len(set(journals))

    def test_apc_provided_filter_uses_column_name(self, tmp_path):
        source_file = tmp_path / "dataverse.tsv"
        source_file.write_text(
            "OA_status\tJournal\tAPC_year\tAPC_provided\tAPC_EUR\tPublisher\n"
            "gold\tIncluded Journal\t2025\tYES\t1000\tElsevier\n"
            "Gold\tExcluded Journal\t2025\tno\t2000\tElsevier\n",
            encoding="utf-8",
        )
        df = load_source("apc_dataverse", {
            "file": str(source_file),
            "separator": "\t",
            "columns": {
                "oa_status": "_oa_status",
                "journal": "journal",
                "apc_year": "_apc_year",
                "apc_provided": "_apc_provided",
                "apc_eur": "apc_euros",
                "publisher": "publisher",
            },
        }, OPTIONS)

        assert df["journal"].to_list() == ["Included Journal"]
        assert df["business_model"].to_list() == ["Gold OA"]

    def test_only_last_five_years_are_averaged(self, tmp_path):
        source_file = tmp_path / "dataverse.tsv"
        source_file.write_text(
            "Journal\tAPC_year\tAPC_provided\tAPC_EUR\tOA_status\n"
            "J\t2025\tyes\t1000\tGold\n"
            "J\t2024\tyes\t2000\tGold\n"
            "J\t2020\tyes\t9000\tGold\n",
            encoding="utf-8",
        )
        df = load_source("apc_dataverse", {
            "file": str(source_file),
            "separator": "\t",
            "columns": {
                "journal": "journal", "apc_year": "_apc_year",
                "apc_provided": "_apc_provided", "apc_eur": "apc_euros",
                "oa_status": "_oa_status",
            },
        }, OPTIONS)
        assert df["apc_euros"].to_list() == [1500]

    def test_additional_public_column_survives_aggregation(self, tmp_path):
        source_file = tmp_path / "dataverse.tsv"
        source_file.write_text(
            "Journal\tAPC_year\tAPC_provided\tAPC_EUR\tOA_status\tNote\n"
            "J\t2025\tyes\t1000\tGold\tRetained\n"
        )
        df = load_source("apc_dataverse", {
            "file": str(source_file), "separator": "\t",
            "columns": {"Journal": "journal", "APC_year": "_apc_year",
                        "APC_provided": "_apc_provided", "APC_EUR": "apc_euros",
                        "OA_status": "_oa_status", "Note": "custom_note"},
        }, OPTIONS)
        assert df["custom_note"].to_list() == ["Retained"]


# ---------------------------------------------------------------------------
# Tests -- Daphnee
# ---------------------------------------------------------------------------

class TestDaphnee:
    def test_load_daphnee_columns(self, config):
        df = _load(config, "daphnee")
        for column in (
            "journal", "publisher", "institution", "website", "publisher_type",
            "business_model", "apc_euros", "scimago_rank", "pci_partner",
        ):
            assert column in df.columns

    def test_business_model_replacement(self, config):
        for v in _load(config, "daphnee")["business_model"].to_list():
            assert v in ("Diamond OA", "S2O", "Hybrid", "Gold OA", "Subscription", None)

    def test_pci_partner_normalization(self, config):
        for v in _load(config, "daphnee")["pci_partner"].to_list():
            assert v in ("PCI friendly", None)

    def test_url_normalization(self, config):
        for v in _load(config, "daphnee")["website"].to_list():
            if v is not None:
                assert v.startswith("https://")


# ---------------------------------------------------------------------------
# Tests -- Manual overrides
# ---------------------------------------------------------------------------

def test_manual_values_stored_under_old_field_name_are_migrated(tmp_path):
    db = tmp_path / "db.yml"
    db.write_text(
        "journals:\n"
        "- journal: Example\n"
        "  scimago rank:\n"
        "    scimago: 1.2\n"
        "    manual: {value: 3.4, date: '2026-01-01'}\n",
        encoding="utf-8",
    )
    entries = load_existing_manual_entries(db, ["journal", "scimago_rank"])
    assert entries == {"example": {"scimago_rank": {"value": 3.4, "date": "2026-01-01"}}}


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

    @pytest.mark.parametrize(("value", "expected"), [
        ("Springer BMC", "Springer Nature (BioMed Central)"),
        ("Elsevier Academic Press", "Elsevier (Academic Press)"),
        ("Taylor & Francis (PeerJ)", "Taylor & Francis Group (PeerJ)"),
        ("Sage Publishing (Example)", "Sage Publishing (Example)"),
        ("Sage (Elsevier)", "Elsevier"),
        ("Cell", "Elsevier (Cell Press)"),
        ("cell", "cell"),
        ("OUP", "Oxford University Press (OUP)"),
        ("oup", "oup"),
        ("  Unknown Inc.  ", "Unknown Inc."),
        (None, ""),
    ])
    def test_publisher_rule_order_and_special_cases(self, value, expected):
        assert normalize_publisher(value) == expected

    def test_standardize_country_name(self):
        assert standardize_country_name("United States") == "USA"
        assert standardize_country_name("Germany") == "Germany"
        assert standardize_country_name("UK") == "UK"

    @pytest.mark.parametrize(("value", "expected"), [
        ("  cOSTA RICA  ", "Costa Rica"),
        ("REPUBLIC OF THE CONGO", "Republic of The Congo"),
        ("bosnia-HERZEGOVINA", "Bosnia-Herzegovina"),
        ("côte d'ivoire", "Côte D'Ivoire"),
        ("united STATES of america", "USA"),
        ("UK / GERMANY", "Uk / Germany"),
        ("republic of KOREA (south KOREA)", "Republic of Korea (South Korea)"),
        ("DEUTSCHLAND", "Germany"),
        ("", ""),
        (None, ""),
    ])
    def test_country_case_and_aliases(self, value, expected):
        assert standardize_country_name(value) == expected

    def test_norm_name(self):
        assert norm_name("The Journal of Test") == "journaltest"
        assert norm_name("La Revue Test") == "revuetest"
        assert norm_name("Test & Test") == "testtest"

    @pytest.mark.parametrize(("value", "expected"), [
        ("The La Revue of Études (Volume 2) and Art", "revueetudesart"),
        ("A The Journal of Science", "thejournalscience"),
        ("Le l’École of Science", "lecolescience"),
        ("Theology and Art", "theologyart"),
        (None, ""),
    ])
    def test_norm_name_preserves_ordered_replacements(self, value, expected):
        assert norm_name(value) == expected

    def test_clean_string_preserves_encoding_repairs(self):
        assert ascii_fallbacks("√°√± √ß ‚Äô √© Äö – — −") == "an ç ' é  - - -"
        assert clean_string("  Ａ\u00a0 B\u200b—√©  ") == "A B-é"

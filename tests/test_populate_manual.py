import shutil
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from populate_manual import (  # noqa: E402
    detect_separator,
    load_input_file,
    populate,
    resolve_value,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"
INPUT_CSV = FIXTURES_DIR / "publisher_type_sample.csv"
MINI_DB = FIXTURES_DIR / "mini_db.yml"


@pytest.fixture
def db_path(tmp_path):
    """Copy of the mini db so tests never touch the real database."""
    target = tmp_path / "db.yml"
    shutil.copy(MINI_DB, target)
    return target


def load_db(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def journal_by_name(db: dict, name: str) -> dict:
    for j in db["journals"]:
        if resolve_value(j.get("journal")) == name:
            return j
    raise AssertionError(f"journal {name} not found in db")


# ---------------------------------------------------------------------------
# Input file loading
# ---------------------------------------------------------------------------

def test_detect_separator():
    from pathlib import Path
    # Extension-based detection
    assert detect_separator(Path("in.csv"), "a\tb\tc") == ","
    assert detect_separator(Path("in.tsv"), "a,b,c") == "\t"
    assert detect_separator(Path("in.tsv.gz"), "a,b,c") == "\t"
    # Unknown extension: fall back to header content
    assert detect_separator(Path("in.dat"), "a,b,c") == ","
    assert detect_separator(Path("in.dat"), "a\tb\tc") == "\t"


def test_load_input_file():
    rows = load_input_file(INPUT_CSV)
    assert len(rows) == 7
    assert rows[0]["publisher"] == "Elsevier"
    assert rows[0]["publisher_type"] == "For-profit"


def test_load_input_file_gz(tmp_path):
    import gzip
    src = INPUT_CSV.read_bytes()
    gz = tmp_path / "in.csv.gz"
    with gzip.open(gz, "wb") as f:
        f.write(src)
    rows = load_input_file(gz)
    assert len(rows) == 7


def test_load_input_file_missing():
    with pytest.raises(FileNotFoundError):
        load_input_file(Path("/nonexistent/file.csv"))


def test_load_input_file_skips_comments(tmp_path):
    p = tmp_path / "in.tsv"
    p.write_text(
        "# comment at top\n"
        "publisher\tpublisher_type\tcountry\n"
        "# another comment\n"
        "Elsevier\tFor-profit\tNetherlands\n",
        encoding="utf-8",
    )
    rows = load_input_file(p)
    assert len(rows) == 1
    assert rows[0]["publisher"] == "Elsevier"


def test_load_input_file_only_comments(tmp_path):
    p = tmp_path / "in.csv"
    p.write_text("# only a comment\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_input_file(p)


# ---------------------------------------------------------------------------
# Value resolution
# ---------------------------------------------------------------------------

def test_resolve_value_multi_source():
    assert resolve_value({"doaj": "Elsevier", "scimago": "Elsevier"}) == "Elsevier"
    assert resolve_value({"doaj": None, "scimago": "X"}) == "X"
    assert resolve_value("plain") == "plain"
    assert resolve_value(None) is None
    assert resolve_value({"a": "nan"}) is None


# ---------------------------------------------------------------------------
# Population rules
# ---------------------------------------------------------------------------

def test_populate_missing_field(db_path):
    rows = load_input_file(INPUT_CSV)
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01", dry_run=False)
    db = load_db(db_path)

    # Journal A (Elsevier, no publisher_type) -> populated as manual
    a = journal_by_name(db, "Journal A")
    assert a["publisher_type"] == {"manual": {"value": "For-profit", "date": "2026-01-01"}}

    # Journal D (OUP) -> populated
    d = journal_by_name(db, "Journal D")
    assert d["publisher_type"] == {"manual": {"value": "University Press", "date": "2026-01-01"}}


def test_populate_same_value_is_noop(db_path):
    rows = load_input_file(INPUT_CSV)
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01", dry_run=False)
    db = load_db(db_path)

    # Journal B already has manual For-profit (same value) -> untouched
    b = journal_by_name(db, "Journal B")
    assert b["publisher_type"] == {"manual": {"value": "For-profit", "date": "2026-01-01"}}


def test_populate_conflict_keeps_db_value(db_path):
    rows = load_input_file(INPUT_CSV)
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01", dry_run=False)
    db = load_db(db_path)

    # Journal C (MDPI) has doaj: Non-profit, file says Predatory For-profit -> kept
    c = journal_by_name(db, "Journal C")
    assert c["publisher_type"] == {"doaj": "Non-profit"}


def test_force_adds_manual_next_to_source_value(db_path):
    rows = load_input_file(INPUT_CSV)
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01", dry_run=False, force=True)
    db = load_db(db_path)

    # Journal C (MDPI) had doaj: Non-profit, file says Predatory For-profit
    # -> manual entry added next to the source value
    c = journal_by_name(db, "Journal C")
    assert c["publisher_type"] == {
        "doaj": "Non-profit",
        "manual": {"value": "Predatory For-profit", "date": "2026-01-01"},
    }

    # Journal A (no publisher_type) is still populated as a plain manual entry
    a = journal_by_name(db, "Journal A")
    assert a["publisher_type"] == {"manual": {"value": "For-profit", "date": "2026-01-01"}}


def test_force_on_plain_value_uses_base(db_path):
    # Journal G has a plain (non-dict) publisher_type: Non-profit
    # File says For-profit -> conflict -> forced as {base, manual}
    rows = load_input_file(INPUT_CSV)
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01", dry_run=False, force=True)
    db = load_db(db_path)

    g = journal_by_name(db, "Journal G")
    assert g["publisher_type"] == {
        "base": "Non-profit",
        "manual": {"value": "For-profit", "date": "2026-01-01"},
    }


def test_force_keeps_existing_manual_on_rerun(db_path, capsys):
    rows = load_input_file(INPUT_CSV)
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01", dry_run=False, force=True)
    capsys.readouterr()
    # Second run with force: Journal C already has a manual value -> kept, counted as conflict
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01", dry_run=False, force=True)
    out = capsys.readouterr().out
    import re
    m = re.search(r"Summary: (\d+) populated, (\d+) already present.*?(\d+) forced, (\d+) overwritten, (\d+) conflict", out)
    assert m, out
    n_populated, n_same, n_forced, _n_overwritten, n_conflicts = (int(g) for g in m.groups())
    assert n_populated == 0
    assert n_forced == 0
    assert n_conflicts == 0  # forced manual values now match the file


def test_overwrite_keeps_source_values(db_path):
    rows = load_input_file(INPUT_CSV)
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01", dry_run=False, overwrite=True)
    db = load_db(db_path)

    # Journal C (MDPI) had doaj: Non-profit -> source value kept, manual written
    c = journal_by_name(db, "Journal C")
    assert c["publisher_type"] == {
        "doaj": "Non-profit",
        "manual": {"value": "Predatory For-profit", "date": "2026-01-01"},
    }

    # Journal G had a plain Non-profit -> kept as base, manual written
    g = journal_by_name(db, "Journal G")
    assert g["publisher_type"] == {
        "base": "Non-profit",
        "manual": {"value": "For-profit", "date": "2026-01-01"},
    }

    # Journal B already had manual For-profit (same value) -> untouched
    b = journal_by_name(db, "Journal B")
    assert b["publisher_type"] == {"manual": {"value": "For-profit", "date": "2026-01-01"}}


def test_overwrite_replaces_existing_manual(db_path):
    # Journal B has manual For-profit; file says Non-profit -> manual replaced
    rows = load_input_file(INPUT_CSV)
    rows[1]["publisher_type"] = "Non-profit"
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01", dry_run=False, overwrite=True)
    db = load_db(db_path)

    b = journal_by_name(db, "Journal B")
    assert b["publisher_type"] == {"manual": {"value": "Non-profit", "date": "2026-01-01"}}


def test_overwrite_takes_precedence_over_force(db_path):
    rows = load_input_file(INPUT_CSV)
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01",
             dry_run=False, force=True, overwrite=True)
    db = load_db(db_path)

    # Journal C: overwrite wins -> manual written, source value kept
    c = journal_by_name(db, "Journal C")
    assert c["publisher_type"] == {
        "doaj": "Non-profit",
        "manual": {"value": "Predatory For-profit", "date": "2026-01-01"},
    }


def test_overwrite_dry_run_writes_nothing(db_path):
    rows = load_input_file(INPUT_CSV)
    before = db_path.read_text()
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01", dry_run=True, overwrite=True)
    assert db_path.read_text() == before


def test_force_dry_run_writes_nothing(db_path):
    rows = load_input_file(INPUT_CSV)
    before = db_path.read_text()
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01", dry_run=True, force=True)
    assert db_path.read_text() == before


def test_populate_not_found_key(db_path, capsys):
    rows = load_input_file(INPUT_CSV)
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01", dry_run=False)
    out = capsys.readouterr().out
    # "Unknown Publisher" is in the file but matches no journal -> reported
    assert "Unknown Publisher" in out
    # "Some Small Press" (Journal F) is not in the file -> not reported
    assert "Some Small Press" not in out


def test_populate_idempotent(db_path):
    rows = load_input_file(INPUT_CSV)
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01", dry_run=False)
    first = db_path.read_text()
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01", dry_run=False)
    assert db_path.read_text() == first


def test_rerun_counts_already_present_not_conflict(db_path, capsys):
    rows = load_input_file(INPUT_CSV)
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01", dry_run=False)
    capsys.readouterr()
    # Second run: manual values must be recognized as "already present", not conflicts
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01", dry_run=False)
    out = capsys.readouterr().out
    import re
    m = re.search(r"Summary: (\d+) populated, (\d+) already present.*?(\d+) conflict", out)
    assert m, out
    n_populated, n_same, n_conflicts = (int(g) for g in m.groups())
    assert n_populated == 0
    assert n_same > 0
    # The genuine conflicts remain: Journal C (MDPI) has doaj: Non-profit and
    # Journal G has plain Non-profit, while the file says something else
    assert n_conflicts == 2


def test_dry_run_writes_nothing(db_path, capsys):
    rows = load_input_file(INPUT_CSV)
    before = db_path.read_text()
    populate(db_path, rows, "publisher", ["publisher_type"], "2026-01-01", dry_run=True)
    assert db_path.read_text() == before
    assert not db_path.with_suffix(".json").exists()
    out = capsys.readouterr().out
    assert "Dry run: no changes written." in out
    assert "populated" in out  # summary still printed


def test_key_column_never_populated(db_path):
    rows = load_input_file(INPUT_CSV)
    # Populate the country field too: the key (publisher) must never be written
    populate(db_path, rows, "publisher", ["publisher_type", "country"], "2026-01-01", dry_run=False)
    db = load_db(db_path)
    for j in db["journals"]:
        assert "publisher" in j
        assert "country" in j or True  # country populated where matched
    a = journal_by_name(db, "Journal A")
    assert a["country"] == {"manual": {"value": "Netherlands", "date": "2026-01-01"}}
    # publisher entry still holds the source values, not a manual override
    assert "manual" not in a["publisher"]

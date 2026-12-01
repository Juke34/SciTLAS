import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT_DIR = Path(__file__).parent.parent


@pytest.fixture
def build_config(tmp_path):
    config = yaml.safe_load((ROOT_DIR / "config" / "column_mapping.yml").read_text())
    for source in config["sources"].values():
        for key in ("file", "sample_file", "issn_type_file", "sample_issn_type_file"):
            if key in source:
                source[key] = str(ROOT_DIR / source[key])
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path, config


def run_build(cwd, config, limit=10):
    return subprocess.run(
        [sys.executable, str(ROOT_DIR / "scripts" / "build_dataset.py"),
         "--config", str(config), "--sample", "--limit", str(limit)],
        capture_output=True, text=True, cwd=cwd,
    )


def test_sample_build(build_config, tmp_path):
    path, _ = build_config
    result = run_build(tmp_path, path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "frontend fields not defined by any source" not in result.stdout
    assert "source targets not listed in frontend" not in result.stdout
    data = yaml.safe_load((tmp_path / "data" / "db.yml").read_text())
    assert len(data["journals"]) == 10
    assert all(isinstance(entry["journal"], dict) and entry["journal"] for entry in data["journals"])
    assert not any(key.startswith("_") for entry in data["journals"] for key in entry)
    assert {column["field"] for column in data["_frontend_config"]["columns"]} >= {"journal", "scimago_rank"}
    quartile = next(column for column in data["_frontend_config"]["columns"] if column["field"] == "quartile")
    assert quartile["default_visible"] is False


def test_invalid_hook_configuration_does_not_replace_database(build_config, tmp_path):
    path, config = build_config
    config["sources"]["openapc"]["columns"]["period"] = "_renamed"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    output = tmp_path / "data" / "db.yml"
    output.parent.mkdir()
    output.write_text("original data\n")
    result = run_build(tmp_path, path)
    assert result.returncode != 0
    assert "openapc" in result.stdout and "_period" in result.stdout
    assert output.read_text() == "original data\n"


def test_only_frontend_targets_are_merged_with_source_provenance(tmp_path):
    for name in ("first", "second"):
        (tmp_path / f"{name}.csv").write_text(f"Title,Extra,Shared,Private\nExample,{name},{name},secret\n")
    config = {
        "frontend": {"columns": [{"field": "journal"}, {"field": "shared"},
                                 {"field": "missing"}, {"field": "_private"}]},
        "sources": {
            name: {"file": str(tmp_path / f"{name}.csv"),
                   "columns": {"Title": "journal", "Extra": "Custom Value",
                               "Shared": "shared", "Private": "_private"}}
            for name in ("first", "second")
        },
    }
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(config))
    result = run_build(tmp_path, path)
    assert result.returncode == 0, result.stdout + result.stderr
    data = yaml.safe_load((tmp_path / "data" / "db.yml").read_text())
    entry = data["journals"][0]
    assert entry["shared"] == {"first": "first", "second": "second"}
    assert "Custom Value" not in entry
    assert "_private" not in entry
    assert "_private" not in {column["field"] for column in data["_frontend_config"]["columns"]}
    assert "frontend fields not defined by any source: missing" in result.stdout
    assert "source targets not listed in frontend and excluded from output: Custom Value" in result.stdout
    assert "private frontend fields excluded from output: _private" in result.stdout


def test_check_counts_static_fields_and_hook_outputs(capsys):
    sys.path.insert(0, str(ROOT_DIR / "scripts"))
    from build_dataset import _build_field_map

    config = {
        "frontend": {"columns": [{"field": "journal"}, {"field": "business_model"},
                                 {"field": "issn_e"}, {"field": "static_value"},
                                 {"field": "missing"}]},
        "sources": {
            "scimago": {"columns": {"Title": "journal", "Issn": "_issn"},
                        "static_fields": {"static_value": "value"}},
        },
    }
    _build_field_map(config)
    warning = capsys.readouterr().out
    assert "frontend fields not defined by any source: missing" in warning
    assert "frontend fields not defined by any source: business_model" not in warning
    assert "frontend fields not defined by any source: issn_e" not in warning
    assert "frontend fields not defined by any source: static_value" not in warning


def test_manual_override_migrates_and_survives_repeated_builds(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text("Title,Rank\nExample,1.5\n")
    config = {
        "frontend": {"columns": [{"field": "journal"}, {"field": "scimago_rank", "type": "float"}]},
        "sources": {"example": {"file": str(source), "columns": {"Title": "journal", "Rank": "scimago_rank"}}},
    }
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(config))
    output = tmp_path / "data" / "db.yml"
    output.parent.mkdir()
    output.write_text("journals:\n- journal: {example: Example}\n  scimago rank:\n    manual: {value: 3.4, date: '2026-01-01'}\n")
    for _ in range(2):
        result = run_build(tmp_path, path)
        assert result.returncode == 0, result.stdout + result.stderr
        journal = yaml.safe_load(output.read_text())["journals"][0]
        assert journal["journal"] == {"example": "Example"}
        assert journal["scimago_rank"] == {
            "example": 1.5, "manual": {"value": 3.4, "date": "2026-01-01"},
        }


def test_excluded_manual_override_is_reported(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text("Title\nExample\n")
    config = {
        "frontend": {"columns": [{"field": "journal"}]},
        "sources": {"example": {"file": str(source), "columns": {"Title": "journal"}}},
    }
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(config))
    output = tmp_path / "data" / "db.yml"
    output.parent.mkdir()
    output.write_text("journals:\n- journal: Example\n  old_field:\n    manual: {value: x, date: '2026-01-01'}\n")
    result = run_build(tmp_path, path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "manual fields not listed in frontend and excluded from output: old_field" in result.stdout
    assert "old_field" not in yaml.safe_load(output.read_text())["journals"][0]

import shutil
import subprocess
import sys
from pathlib import Path

import yaml

ROOT_DIR = Path(__file__).parent.parent
OUTPUT_YAML = ROOT_DIR / "data" / "db.yml"
OUTPUT_YAML_BACKUP = ROOT_DIR / "data" / "db.yml.bak"


def _build_with_limit(limit: int) -> subprocess.CompletedProcess:
    """Run build_dataset.py with --limit --sample using the real config."""
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT_DIR / "scripts" / "build_dataset.py"),
            "--config", "config/column_mapping.yml",
            "--sample",
            "--limit", str(limit),
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT_DIR),
    )
    return result


def _backup_output():
    """Back up existing output if it exists."""
    if OUTPUT_YAML.exists():
        shutil.copy2(str(OUTPUT_YAML), str(OUTPUT_YAML_BACKUP))


def _restore_backup():
    """Restore backed-up output if it exists."""
    if OUTPUT_YAML_BACKUP.exists():
        shutil.copy2(str(OUTPUT_YAML_BACKUP), str(OUTPUT_YAML))
        OUTPUT_YAML_BACKUP.unlink()


class TestBuildDataset:
    @classmethod
    def setup_class(cls):
        _backup_output()

    @classmethod
    def teardown_class(cls):
        _restore_backup()

    def test_build_with_limit(self):
        """Running --sample --limit 5 should produce exactly 5 journals."""
        result = _build_with_limit(5)
        assert result.returncode == 0, f"build_dataset failed: {result.stderr}"

        assert OUTPUT_YAML.exists()
        with OUTPUT_YAML.open("r") as f:
            data = yaml.safe_load(f)

        assert "journals" in data
        assert len(data["journals"]) == 5

        # Each journal should have a journal name
        for entry in data["journals"]:
            assert "journal" in entry
            assert entry["journal"]

    def test_build_output_structure(self):
        """The output YAML should have the expected top-level keys."""
        result = _build_with_limit(10)
        assert result.returncode == 0, f"build_dataset failed: {result.stderr}"

        assert OUTPUT_YAML.exists()
        with OUTPUT_YAML.open("r") as f:
            data = yaml.safe_load(f)

        assert "generated" in data
        assert "sources" in data
        assert "journals" in data
        assert len(data["journals"]) == 10

        # Check that known fields appear
        journal = data["journals"][0]
        assert "journal" in journal
        # Multi-source fields should be dicts with source names as keys
        for field in ("publisher", "apc_euros", "issn_p", "issn_e", "country"):
            if field in journal:
                val = journal[field]
                if isinstance(val, dict):
                    # Source-based fields have source names as keys
                    assert any(
                        k in ("doaj", "openapc", "scimago", "daphnee", "apc_dataverse")
                        for k in val.keys()
                    )

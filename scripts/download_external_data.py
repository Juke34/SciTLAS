#!/usr/bin/env python3
"""Download external data sources defined in config/data_resources.yml."""

from __future__ import annotations

import argparse
import gzip
import importlib
import urllib.error
import urllib.request
from pathlib import Path


def get_yaml_module():
    try:
        return importlib.import_module("yaml")
    except ModuleNotFoundError as exc:
        raise RuntimeError("Missing dependency PyYAML. Install requirements.txt first.") from exc


def load_config(path: Path) -> dict:
    yaml = get_yaml_module()
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


DEFAULT_HTTP_HEADERS = {
    # Some data providers reject default Python user-agents.
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/csv,application/csv,text/plain,*/*",
    "Accept-Language": "en-US,en;q=0.9",
}


def download_bytes(url: str) -> bytes:
    request = urllib.request.Request(url, headers=DEFAULT_HTTP_HEADERS)
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def save_output(content: bytes, output_path: Path, gzip_output: bool) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if gzip_output:
        with gzip.open(output_path, "wb") as f:
            f.write(content)
    else:
        output_path.write_bytes(content)


def main() -> int:
    parser = argparse.ArgumentParser(description="Download external sources from YAML config")
    parser.add_argument("--config", default="config/data_resources.yml", help="Path to YAML config")
    args = parser.parse_args()

    config_path = Path(args.config)
    if not config_path.exists():
        print(f"ERROR: missing config file {config_path}")
        return 1

    config = load_config(config_path)
    sources = config.get("external_sources", [])
    if not sources:
        print("No external_sources configured.")
        return 0

    failures: list[str] = []

    for src in sources:
        name = src.get("name", "unnamed")
        enabled = bool(src.get("enabled", False))
        url = (src.get("url") or "").strip()
        output = (src.get("output") or "").strip()
        gzip_output = bool(src.get("gzip", False))
        note = (src.get("note") or "").strip()

        if not enabled:
            print(f"[external] {name}: disabled")
            if note:
                print(f"[external] {name}: {note}")
            continue
        if not url:
            print(f"[external] {name}: enabled but no URL configured")
            if note:
                print(f"[external] {name}: {note}")
            continue
        if not output:
            print(f"[external] {name}: missing output path, skipping")
            continue

        out_path = Path(output)
        print(f"[external] {name}: downloading {url}")
        try:
            payload = download_bytes(url)
        except urllib.error.HTTPError as exc:
            print(f"[external] {name}: HTTP error {exc.code} while downloading {url}")
            print(
                f"[external] {name}: If this source blocks automated requests, "
                "download manually and place it at the configured output path."
            )
            failures.append(f"{name} (HTTP {exc.code})")
            continue
        except urllib.error.URLError as exc:
            print(f"[external] {name}: network error while downloading {url}: {exc}")
            failures.append(f"{name} (network error)")
            continue
        save_output(payload, out_path, gzip_output)
        print(f"[external] {name}: wrote {out_path}")

    if failures:
        print("[external] Completed with non-blocking download failures:")
        for entry in failures:
            print(f"[external] - {entry}")
        print("[external] Continuing with available/local files.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

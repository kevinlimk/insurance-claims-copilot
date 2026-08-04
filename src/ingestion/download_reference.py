"""Download ICD-9-CM and HCPCS Level II code reference files into data/raw/.

This project's claims data is 2008-2010 Medicare data, which uses ICD-9-CM
(the US didn't switch to ICD-10 until October 2015) - so the reference
tables here are ICD-9-CM, not ICD-10, despite earlier project framing.
See docs/DECISIONS.md for the full reasoning.

ICD-9-CM: CMS Version 28 (effective October 1, 2010) - the version in
effect at the end of our claims data's date range.

HCPCS Level II: CMS no longer hosts a downloadable master code file from
2010 (their public archive only keeps meeting-decision documents that
far back, not the code table itself) - this pulls the current quarterly
file instead. Most HCPCS Level II codes are stable over long periods, so
this is a reasonable substitute; src/cleaning/clean_reference.py measures
and reports the actual coverage gap against our claims data rather than
assuming it's fine.
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

import requests

RAW_DIR = Path(__file__).resolve().parents[2] / "data" / "raw"
ICD9_DIR = RAW_DIR / "icd9"
HCPCS_DIR = RAW_DIR / "hcpcs"

ICD9_V28_URL = "https://www.cms.gov/medicare/coding/icd9providerdiagnosticcodes/downloads/cmsv28_master_descriptions.zip"
HCPCS_CURRENT_URL = "https://www.cms.gov/files/zip/july-2026-alpha-numeric-hcpcs-file.zip"

HEADERS = {"User-Agent": "Mozilla/5.0 (insurance-claims-copilot data ingestion)"}


def download_and_extract(url: str, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    zip_path = dest_dir / "download.zip"

    if any(dest_dir.iterdir()):
        print(f"[skip] {dest_dir} already has extracted files")
        return

    print(f"[download] {url}")
    with requests.get(url, headers=HEADERS, stream=True, timeout=60) as resp:
        resp.raise_for_status()
        with open(zip_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=1 << 20):
                f.write(chunk)

    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(dest_dir)
        print(f"[extract] -> {zf.namelist()}")

    zip_path.unlink()


def main() -> None:
    download_and_extract(ICD9_V28_URL, ICD9_DIR)
    download_and_extract(HCPCS_CURRENT_URL, HCPCS_DIR)
    print(f"\nDone. Reference files in {ICD9_DIR} and {HCPCS_DIR}")


if __name__ == "__main__":
    sys.exit(main())

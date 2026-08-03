"""Download CMS DE-SynPUF Sample 1 (synthetic Medicare claims) into data/raw/.

Source: CMS 2008-2010 Data Entrepreneurs' Synthetic Public Use File.
https://www.cms.gov/data-research/statistics-trends-and-reports/medicare-claims-synthetic-public-use-files/cms-2008-2010-data-entrepreneurs-synthetic-public-use-file-de-synpuf/de10-sample-1

Each entry below is one physical download. Beneficiary files are split by
year (2008/2009/2010) because chronic-condition and death flags are time
varying.

Carrier Claims (physician/professional line-item claims) are intentionally
excluded: they're ~2.4GB / 4.7M of the ~3.1GB / 11.5M total rows across all
8 files, and they're the claim type least connected to this project's
underwriting/workers'-comp framing. Dropping them keeps every downstream
phase (cleaning, embeddings, SQL store) faster to iterate on without losing
inpatient, outpatient, prescription, or beneficiary data.
"""

from __future__ import annotations

import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path

import requests

RAW_DIR = Path(__file__).resolve().parents[2] / "data" / "raw"

# NOTE: The "2010 Beneficiary Summary" URL below contains "sample_20" in its
# path. That is a cosmetic bug on CMS's own Sample 1 download page (the link
# text and every other file say "Sample 1"). Verified by downloading and
# inspecting the file: the CSV inside is named
# "DE1_0_2010_Beneficiary_Summary_File_Sample_1.csv" with ~112K rows, in line
# with the 2008/2009 Sample 1 files (fewer rows than 2008 because some
# beneficiaries died in the interim). This is the correct, working URL for
# Sample 1 data despite the misleading filename.


@dataclass(frozen=True)
class SynpufFile:
    name: str
    url: str


FILES = [
    SynpufFile(
        "2008_beneficiary_summary",
        "https://www.cms.gov/research-statistics-data-and-systems/downloadable-public-use-files/synpufs/downloads/de1_0_2008_beneficiary_summary_file_sample_1.zip",
    ),
    SynpufFile(
        "2009_beneficiary_summary",
        "https://www.cms.gov/research-statistics-data-and-systems/downloadable-public-use-files/synpufs/downloads/de1_0_2009_beneficiary_summary_file_sample_1.zip",
    ),
    SynpufFile(
        "2010_beneficiary_summary",
        "https://www.cms.gov/research-statistics-data-and-systems/statistics-trends-and-reports/synpufs/downloads/de1_0_2010_beneficiary_summary_file_sample_20.zip",
    ),
    SynpufFile(
        "inpatient_claims",
        "https://www.cms.gov/research-statistics-data-and-systems/downloadable-public-use-files/synpufs/downloads/de1_0_2008_to_2010_inpatient_claims_sample_1.zip",
    ),
    SynpufFile(
        "outpatient_claims",
        "https://www.cms.gov/research-statistics-data-and-systems/downloadable-public-use-files/synpufs/downloads/de1_0_2008_to_2010_outpatient_claims_sample_1.zip",
    ),
    SynpufFile(
        "prescription_drug_events",
        "http://downloads.cms.gov/files/DE1_0_2008_to_2010_Prescription_Drug_Events_Sample_1.zip",
    ),
]

# CMS blocks requests with no User-Agent header.
HEADERS = {"User-Agent": "Mozilla/5.0 (insurance-claims-copilot data ingestion)"}


def download(file: SynpufFile, dest_dir: Path) -> Path:
    zip_path = dest_dir / f"{file.name}.zip"
    if zip_path.exists():
        print(f"[skip] {file.name}.zip already downloaded")
        return zip_path

    print(f"[download] {file.name} <- {file.url}")
    with requests.get(file.url, headers=HEADERS, stream=True, timeout=60) as resp:
        resp.raise_for_status()
        tmp_path = zip_path.with_suffix(".zip.part")
        with open(tmp_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=1 << 20):
                f.write(chunk)
        tmp_path.rename(zip_path)
    return zip_path


def extract(zip_path: Path, dest_dir: Path) -> None:
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(dest_dir)
        print(f"[extract] {zip_path.name} -> {[n for n in zf.namelist()]}")


def main() -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    for file in FILES:
        zip_path = download(file, RAW_DIR)
        extract(zip_path, RAW_DIR)
    print(f"\nDone. Raw CSVs are in {RAW_DIR}")


if __name__ == "__main__":
    sys.exit(main())

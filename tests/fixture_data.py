"""Build a small, fully synthetic stand-in for the real data/processed/
directory, so the test suite (and CI) can exercise the real pipeline
code without the ~776 MB CMS download.

Same table names, column names and types as the real DuckDB file (checked
against it), but only a few hundred made-up beneficiaries. High-cost
status is driven by chronic conditions and prior utilization so the risk
model has a real signal to learn.
"""

from __future__ import annotations

import random
from datetime import datetime
from pathlib import Path

import pandas as pd

CHRONIC = [
    "SP_ALZHDMTA", "SP_CHF", "SP_CHRNKIDN", "SP_CNCR", "SP_COPD", "SP_DEPRESSN",
    "SP_DIABETES", "SP_ISCHMCHT", "SP_OSTEOPRS", "SP_RA_OA", "SP_STRKETIA",
]
N_BENEFICIARIES = 600
SEED = 7

# A known beneficiary tests can rely on.
KNOWN_ID = "00013D2EFD8E45D1"


def _bene_id(rng: random.Random) -> str:
    return "".join(rng.choice("0123456789ABCDEF") for _ in range(16))


def build(processed_dir: Path) -> None:
    rng = random.Random(SEED)
    processed_dir.mkdir(parents=True, exist_ok=True)

    ids = [KNOWN_ID] + [_bene_id(rng) for _ in range(N_BENEFICIARIES - 1)]
    bene_rows, ip_rows, op_rows, rx_rows = [], [], [], []
    claim_no = 0

    for bid in ids:
        birth = datetime(rng.randint(1920, 1944), rng.randint(1, 12), 1)
        sex = rng.choice(["1", "2"])
        flags = {c: rng.random() < 0.25 for c in CHRONIC}
        if bid == KNOWN_ID:
            flags["SP_CHF"] = True
        sickness = sum(flags.values())

        for year in (2008, 2009, 2010):
            bene_rows.append({
                "DESYNPUF_ID": bid, "BENE_BIRTH_DT": birth, "BENE_DEATH_DT": None,
                "BENE_SEX_IDENT_CD": sex, "BENE_RACE_CD": "1", "BENE_ESRD_IND": "0",
                "SP_STATE_CODE": "05", "BENE_COUNTY_CD": "200",
                "BENE_HI_CVRAGE_TOT_MONS": 12, "BENE_SMI_CVRAGE_TOT_MONS": 12,
                "BENE_HMO_CVRAGE_TOT_MONS": 0, "PLAN_CVRG_MOS_NUM": 12,
                **flags,
                "MEDREIMB_IP": 0.0, "BENRES_IP": 0.0, "PPPYMT_IP": 0.0,
                "MEDREIMB_OP": 0.0, "BENRES_OP": 0.0, "PPPYMT_OP": 0.0,
                "MEDREIMB_CAR": 0.0, "BENRES_CAR": 0.0, "PPPYMT_CAR": 0.0,
                "year": year,
            })
            n_ip = sum(rng.random() < 0.08 * sickness for _ in range(2))
            if bid == KNOWN_ID and year < 2010:
                n_ip = 2
            for _ in range(n_ip):
                claim_no += 1
                start = datetime(year, rng.randint(1, 12), rng.randint(1, 28))
                ip_rows.append({
                    "DESYNPUF_ID": bid, "CLM_ID": f"IP{claim_no}", "SEGMENT": "1",
                    "CLM_FROM_DT": start, "CLM_THRU_DT": start, "PRVDR_NUM": "P1",
                    "CLM_PMT_AMT": float(rng.randint(3000, 15000) * (1 + sickness // 3)),
                    "NCH_PRMRY_PYR_CLM_PD_AMT": 0.0, "AT_PHYSN_NPI": "1", "OP_PHYSN_NPI": "1",
                    "OT_PHYSN_NPI": "1", "CLM_ADMSN_DT": start, "ADMTNG_ICD9_DGNS_CD": "4280",
                    "CLM_PASS_THRU_PER_DIEM_AMT": 0.0, "NCH_BENE_IP_DDCTBL_AMT": 0.0,
                    "NCH_BENE_PTA_COINSRNC_LBLTY_AM": 0.0, "NCH_BENE_BLOOD_DDCTBL_LBLTY_AM": 0.0,
                    "CLM_UTLZTN_DAY_CNT": "3", "NCH_BENE_DSCHRG_DT": start, "CLM_DRG_CD": "291",
                    "diagnosis_codes": ["4280", "25000"], "procedure_codes": ["8872"],
                    "hcpcs_codes": [],
                })
            for _ in range(rng.randint(0, 2 + sickness)):
                claim_no += 1
                start = datetime(year, rng.randint(1, 12), rng.randint(1, 28))
                op_rows.append({
                    "DESYNPUF_ID": bid, "CLM_ID": f"OP{claim_no}", "SEGMENT": "1",
                    "CLM_FROM_DT": start, "CLM_THRU_DT": start, "PRVDR_NUM": "P2",
                    "CLM_PMT_AMT": float(rng.randint(50, 600)), "NCH_PRMRY_PYR_CLM_PD_AMT": 0.0,
                    "AT_PHYSN_NPI": "1", "OP_PHYSN_NPI": "1", "OT_PHYSN_NPI": "1",
                    "NCH_BENE_BLOOD_DDCTBL_LBLTY_AM": 0.0, "NCH_BENE_PTB_DDCTBL_AMT": 0.0,
                    "NCH_BENE_PTB_COINSRNC_AMT": 0.0, "ADMTNG_ICD9_DGNS_CD": "25000",
                    "diagnosis_codes": ["25000"], "procedure_codes": [], "hcpcs_codes": ["G0008"],
                })
            for _ in range(rng.randint(0, 3)):
                claim_no += 1
                rx_rows.append({
                    "DESYNPUF_ID": bid, "PDE_ID": f"RX{claim_no}",
                    "SRVC_DT": datetime(year, rng.randint(1, 12), 1), "PROD_SRVC_ID": "000",
                    "QTY_DSPNSD_NUM": 30.0, "DAYS_SUPLY_NUM": 30.0, "PTNT_PAY_AMT": 10.0,
                    "TOT_RX_CST_AMT": float(rng.randint(10, 200)),
                })

    tables = {
        "beneficiary": pd.DataFrame(bene_rows),
        "inpatient": pd.DataFrame(ip_rows),
        "outpatient": pd.DataFrame(op_rows),
        "rx": pd.DataFrame(rx_rows),
        "icd9_diagnosis": pd.DataFrame({"code": ["4280", "25000"],
                                        "description": ["Congestive heart failure, unspecified",
                                                        "Diabetes mellitus without complication"]}),
        "icd9_procedure": pd.DataFrame({"code": ["8872"], "description": ["Diagnostic ultrasound of heart"]}),
        "hcpcs": pd.DataFrame({"code": ["G0008"], "long_description": ["Administration of influenza virus vaccine"],
                               "short_description": ["Admin influenza virus vac"]}),
    }
    tables["claim_notes"] = pd.DataFrame([
        {"claim_id": "IP1", "desynpuf_id": KNOWN_ID, "claim_type": "inpatient", "date_from": "2009-03-02",
         "date_to": "2009-03-05", "age": 80, "sex": "male", "chronic_conditions": ["congestive heart failure"],
         "diagnosis_desc": ["Congestive heart failure, unspecified"], "procedure_desc": [], "hcpcs_desc": [],
         "payment_amt": 9000.0, "prompt": "", "prompt_version": "v1",
         "note_text": "Case manager note: inpatient stay for congestive heart failure; schedule a post-discharge "
                      "follow-up visit and review medication adherence.",
         "generation_method": "fixture"},
        {"claim_id": "OP2", "desynpuf_id": ids[1], "claim_type": "outpatient", "date_from": "2008-06-10",
         "date_to": "2008-06-10", "age": 70, "sex": "female", "chronic_conditions": ["diabetes"],
         "diagnosis_desc": ["Diabetes mellitus without complication"], "procedure_desc": [],
         "hcpcs_desc": ["Administration of influenza virus vaccine"], "payment_amt": 120.0, "prompt": "",
         "prompt_version": "v1",
         "note_text": "Adjuster note: routine outpatient diabetes visit with influenza vaccine administered.",
         "generation_method": "fixture"},
    ])
    tables["inpatient"]["hcpcs_codes"] = tables["inpatient"]["hcpcs_codes"].astype(object)
    for name, df in tables.items():
        df.to_parquet(processed_dir / f"{name}.parquet", index=False)

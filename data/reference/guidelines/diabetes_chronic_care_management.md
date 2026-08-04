---
title: Diabetes Chronic Care Management Guideline
synthetic: true
disclosure: >
  This is illustrative reference content authored for this portfolio
  project, informed by publicly known chronic-disease-management
  concepts (e.g. HEDIS-style comprehensive diabetes care measures). It
  is not real clinical or actuarial guidance.
---

# Diabetes Chronic Care Management Guideline

## Purpose

Diabetes (`SP_DIABETES` in the beneficiary summary data) is one of the
most prevalent chronic conditions in this population and a strong driver
of downstream complications (cardiovascular disease, chronic kidney
disease, retinopathy) if poorly managed. This guideline defines
monitoring expectations and escalation criteria.

## Monitoring Expectations

A beneficiary with a diabetes flag should have evidence of:

- At least one outpatient visit with a diabetes-related diagnosis code
  (ICD-9 250.xx) in each rolling 12-month period.
- No inpatient admission with a primary diagnosis of diabetic
  ketoacidosis (250.1x) or hyperosmolarity (250.2x), both considered
  markers of poor glycemic control severe enough to require
  hospitalization.

## Escalation Criteria

A beneficiary should be flagged for **chronic care management
outreach** if:

- No outpatient diabetes-related visit is recorded in the trailing
  12 months (a monitoring gap), or
- They have any inpatient admission with a diabetes-related complication
  diagnosis (250.1x-250.9x) in the trailing 12 months.

Beneficiaries with **both** a monitoring gap and a co-occurring chronic
condition flag (e.g. `SP_CHF`, `SP_CHRNKIDN`, `SP_ISCHMCHT`) should be
prioritized highest for outreach, given the compounding risk of
uncoordinated care across multiple chronic conditions.

## Rationale

Diabetes complications are disproportionately preventable with
consistent monitoring; a gap in expected outpatient follow-up is a
leading indicator of risk before a costly inpatient event occurs, making
it a more actionable signal than waiting for a complication to appear in
claims data.

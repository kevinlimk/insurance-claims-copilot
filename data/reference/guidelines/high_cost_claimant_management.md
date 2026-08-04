---
title: High-Cost Claimant Identification and Management
synthetic: true
disclosure: >
  This is illustrative reference content authored for this portfolio
  project, informed by publicly known population-health and stop-loss
  industry concepts. It is not a real insurer's proprietary policy.
---

# High-Cost Claimant Identification and Management

## Purpose

Claims cost is typically concentrated in a small share of a covered
population — a pattern this project's own exploratory analysis confirmed
(the top 10% of beneficiaries by total 2008-2010 cost accounted for
44.4% of total spend; see `notebooks/01_eda.ipynb`). This guideline
defines how high-cost claimants are identified and what management
response applies at each tier.

## Risk Tiers

| Tier | Criteria | Recommended Action |
|---|---|---|
| **Low** | Total trailing-12-month cost below the 75th percentile for the population | No intervention |
| **Medium** | Total trailing-12-month cost between the 75th and 90th percentile | Routine care-gap outreach (annual wellness visit reminders, chronic condition monitoring) |
| **High** | Total trailing-12-month cost at or above the 90th percentile | Case management referral; review for underlying chronic condition management gaps |
| **Very High** | Total trailing-12-month cost at or above the 97th percentile, or 3+ inpatient admissions in the trailing 12 months | Immediate case management referral and underwriting review at next renewal |

## Rationale

Because cost concentration is heavily skewed, small improvements in
managing the highest-cost tier's utilization (avoidable readmissions,
uncoordinated specialist care, delayed chronic condition management)
produce outsized impact on total population cost relative to
interventions spread evenly across the population.

## Relationship to the Risk Model

This document sets the *policy* thresholds. The classical risk model
(Phase 10) predicts, for a given beneficiary, the probability of
reaching the High or Very High tier in the next 12 months based on
current chronic condition flags, prior utilization, and demographics —
it does not replace this policy, it operationalizes it predictively
rather than only retrospectively.

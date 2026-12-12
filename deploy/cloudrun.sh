#!/usr/bin/env bash
# Deploy the Streamlit demo to Google Cloud Run (ADR-049).
#
# Prerequisites (one time):
#   1. A Google Cloud project with billing enabled.
#   2. The gcloud CLI installed and logged in:  gcloud auth login
#   3. data/processed/ built locally (README "Setup"), including
#      risk_calibration.json and the claim_notes Chroma collection.
#
# Usage (from the repo root):
#   PROJECT_ID=my-gcp-project ./deploy/cloudrun.sh
#
# Optional environment variables:
#   REGION=us-west1          Cloud Run / Artifact Registry region
#   SERVICE=claims-copilot   Cloud Run service name
#   MAX_INSTANCES=2          hard cap on scale-out, which caps cost
#   SERVER_KEY_SECRET=name   a Secret Manager secret holding an Anthropic API key
#                            for the agent tab. Leave unset for a public demo:
#                            then visitors paste their own key in the sidebar and
#                            nobody can spend your money.

set -euo pipefail

: "${PROJECT_ID:?Set PROJECT_ID to your Google Cloud project ID}"
REGION="${REGION:-us-west1}"
SERVICE="${SERVICE:-claims-copilot}"
REPO="${REPO:-claims-copilot}"
MAX_INSTANCES="${MAX_INSTANCES:-2}"
TAG="$(git rev-parse --short HEAD)$(git diff --quiet || echo -dirty)"
IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/${SERVICE}:${TAG}"

for f in insurance_claims.duckdb risk_model.json risk_calibration.json chroma_db; do
  if [ ! -e "data/processed/$f" ]; then
    echo "Missing data/processed/$f - build the data and model first (see README Setup)." >&2
    exit 1
  fi
done
if [ ! -e "data/processed/risk_cache.parquet" ]; then
  echo "Warning: no data/processed/risk_cache.parquet - risk scores will be computed live (~50-200 ms each)." >&2
  echo "         Build it with: python -m src.model.precompute (ADR-070)" >&2
fi

echo "==> Project ${PROJECT_ID}, region ${REGION}, image ${IMAGE}"
gcloud config set project "${PROJECT_ID}" >/dev/null

echo "==> Enabling APIs (Cloud Run, Artifact Registry, Cloud Build, Secret Manager)"
gcloud services enable run.googleapis.com artifactregistry.googleapis.com \
  cloudbuild.googleapis.com secretmanager.googleapis.com

echo "==> Ensuring Artifact Registry repository '${REPO}' exists"
gcloud artifacts repositories describe "${REPO}" --location "${REGION}" >/dev/null 2>&1 \
  || gcloud artifacts repositories create "${REPO}" --repository-format docker \
       --location "${REGION}" --description "Insurance claims copilot images"

# Cloud Build builds the image on Google's x86 machines, so this works the
# same from an Apple Silicon Mac and needs no local Docker. What it uploads
# is controlled by .gcloudignore (which, unlike .gitignore, keeps
# data/processed/).
echo "==> Building ${IMAGE} with Cloud Build"
gcloud builds submit --tag "${IMAGE}" .

SECRET_FLAGS=()
if [ -n "${SERVER_KEY_SECRET:-}" ]; then
  SECRET_FLAGS=(--set-secrets "ANTHROPIC_API_KEY=${SERVER_KEY_SECRET}:latest")
  echo "==> Agent tab will use the server key from Secret Manager secret '${SERVER_KEY_SECRET}'"
fi

echo "==> Deploying to Cloud Run"
gcloud run deploy "${SERVICE}" \
  --image "${IMAGE}" \
  --region "${REGION}" \
  --allow-unauthenticated \
  --port 8080 \
  --cpu 1 \
  --memory 2Gi \
  --min-instances 0 \
  --max-instances "${MAX_INSTANCES}" \
  --concurrency 20 \
  --timeout 3600 \
  --session-affinity \
  --cpu-boost \
  --set-env-vars "COPILOT_CLAUDE_MODEL=${COPILOT_CLAUDE_MODEL:-claude-sonnet-5-5}" \
  ${SECRET_FLAGS[@]+"${SECRET_FLAGS[@]}"}  # (this form is safe on macOS bash 3.2 when empty)

URL="$(gcloud run services describe "${SERVICE}" --region "${REGION}" --format 'value(status.url)')"
echo
echo "Deployed ${TAG} to ${URL}"
echo "Health check: curl ${URL}/_stcore/health"

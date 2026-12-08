#!/usr/bin/env bash
# Put the latest code on the test website - no questions asked.
# Keeps every setting, secret and the database exactly as they are.
# Use setup_test_site.sh only for first-time setup or to change settings (domains, admins, client secret).
set -euo pipefail
cd "$(dirname "$0")/.."

SERVICE="${1:-addflo-test}"
REGION="${REGION:-africa-south1}"
PROJECT_ID="$(gcloud config get-value project 2>/dev/null)"
[ -n "$PROJECT_ID" ] || { echo "No Google Cloud project selected - run: gcloud config set project addflo-516613"; exit 1; }

echo "==> Fetching the latest code"
git pull --ff-only

# Services newer features need (does nothing if already on)
gcloud services enable tasks.googleapis.com gmail.googleapis.com cloudscheduler.googleapis.com --quiet >/dev/null 2>&1 || true

echo "==> Building and deploying '$SERVICE' in $PROJECT_ID (a few minutes)"
gcloud run deploy "$SERVICE" --source . --region="$REGION" --memory=1Gi --cpu-boost --quiet

URL=$(gcloud run services describe "$SERVICE" --region="$REGION" --format='value(status.url)')

# Email every 5 minutes: send notifications and turn email replies into comments (created once)
SCHED_REGION="${SCHED_REGION:-europe-west1}"
if ! gcloud scheduler jobs describe "${SERVICE}-mail" --location="$SCHED_REGION" >/dev/null 2>&1; then
  echo "==> Adding the 5-minute email job"
  CRON_TOKEN=$(gcloud secrets versions access latest --secret=pace-cron-token)
  gcloud scheduler jobs create http "${SERVICE}-mail" --location="$SCHED_REGION" --schedule="*/5 * * * *" \
    --time-zone="Africa/Johannesburg" --uri="${URL}/cron/mail" --http-method=POST \
    --headers="X-Cron-Token=${CRON_TOKEN}" >/dev/null
  unset CRON_TOKEN
fi

echo
echo "Done: ${URL}"

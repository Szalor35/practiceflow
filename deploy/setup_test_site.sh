#!/usr/bin/env bash
# AddFlo - create (or update) the TEST website on Google Cloud Run.
#
# Run this in Google Cloud Shell (https://shell.cloud.google.com), from the cloned repository:
#   bash deploy/setup_test_site.sh
#
# It creates, in your Google Cloud project (and re-uses them when you run it again):
#   - a PostgreSQL database (Cloud SQL, smallest size)       - a private bucket for uploaded files
#   - secrets in Secret Manager (keys, database password)    - a service account for the app
#   - the Cloud Run service (the website itself)              - a daily job that sends deadline reminders
# Secret values are typed in here (hidden) and stored in Secret Manager - they never leave your project.
set -euo pipefail

say() { printf '\n\033[1;32m==> %s\033[0m\n' "$*"; }
ask() { local var=$1 prompt=$2 def=${3:-}; local v; read -r -p "$prompt${def:+ [$def]}: " v; printf -v "$var" '%s' "${v:-$def}"; }
secret_put() {  # secret_put NAME VALUE  - create the secret or add a new version
  if gcloud secrets describe "$1" >/dev/null 2>&1; then
    printf '%s' "$2" | gcloud secrets versions add "$1" --data-file=- >/dev/null
  else
    printf '%s' "$2" | gcloud secrets create "$1" --replication-policy=automatic --data-file=- >/dev/null
  fi
}

[ -f app.py ] && [ -f Dockerfile ] || { echo "Run this from the root of the practiceflow repository."; exit 1; }

# ask_valid VAR "question" "default" REGEX "hint" [transform]  - asks again until the answer matches
ask_valid() {
  local var=$1 prompt=$2 def=$3 re=$4 hint=$5 v
  while true; do
    read -r -p "$prompt${def:+ [$def]}: " v
    v="${v:-$def}"
    v="$(printf '%s' "$v" | tr -d '[:space:]')"          # no spaces / line breaks
    v="${v#http://}"; v="${v#https://}"; v="${v%/}"       # people often paste a link
    if [[ "$v" =~ $re ]]; then printf -v "$var" '%s' "$v"; return; fi
    echo "  ✗ That doesn't look right: $hint"
  done
}

say "Settings  (press Enter to accept the value in [brackets])"
CURRENT_PROJECT="$(gcloud config get-value project 2>/dev/null || true)"
[[ "$CURRENT_PROJECT" =~ ^[a-z][a-z0-9-]{4,28}[a-z0-9]$ ]] || CURRENT_PROJECT=""
CLIENT_RE='^[0-9]+-[a-z0-9]+\.apps\.googleusercontent\.com$'
CLIENT_ID=""
while true; do
  read -r -p "Google Cloud project ID${CURRENT_PROJECT:+ [$CURRENT_PROJECT]} - just press Enter if it's shown: " v
  v="$(printf '%s' "${v:-$CURRENT_PROJECT}" | tr -d '[:space:]')"; v="${v#http://}"; v="${v#https://}"; v="${v%/}"
  if [[ "$v" =~ $CLIENT_RE ]] && [ -n "$CURRENT_PROJECT" ]; then
    # the OAuth client ID was pasted here - keep it for later and use the current project
    CLIENT_ID="$v"; PROJECT_ID="$CURRENT_PROJECT"
    echo "  ✓ That's the OAuth client ID - I'll use it for that, and project $PROJECT_ID."
    break
  fi
  if [[ "$v" =~ ^[a-z][a-z0-9-]{4,28}[a-z0-9]$ ]]; then PROJECT_ID="$v"; break; fi
  echo "  ✗ That doesn't look right: a project ID looks like addflo-516613 (lower-case letters, digits and dashes)"
done
ask_valid REGION "Region (africa-south1 = Johannesburg)" "africa-south1" '^[a-z]+-[a-z]+[0-9]$' "e.g. africa-south1"
ask_valid SERVICE "Website name" "addflo-test" '^[a-z][a-z0-9-]{2,40}$' "lower-case letters, digits and dashes, e.g. addflo-test"
ask_valid DOMAINS "Google Workspace domain(s) allowed to sign in, comma separated (e.g. yourfirm.co.za)" "" \
  '^[a-z0-9.-]+\.[a-z]{2,}(,[a-z0-9.-]+\.[a-z]{2,})*$' "just the domain, e.g. addfin.co.za"
ask_valid ADMINS "Admin email(s) - become Admin on first sign-in, comma separated" "" \
  '^[^@,]+@[^@,]+\.[a-z]{2,}(,[^@,]+@[^@,]+\.[a-z]{2,})*$' "email addresses separated by commas"
if [ -z "$CLIENT_ID" ]; then
  ask_valid CLIENT_ID "Google OAuth client ID (NOT the secret; ends in .apps.googleusercontent.com)" "" \
    "$CLIENT_RE" "copy the Client ID, e.g. 1234567890-abc123.apps.googleusercontent.com"
fi
DOMAINS="$(printf '%s' "$DOMAINS" | tr '[:upper:]' '[:lower:]')"
ADMINS="$(printf '%s' "$ADMINS" | tr '[:upper:]' '[:lower:]')"

gcloud config set project "$PROJECT_ID" >/dev/null
PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')
SA="${SERVICE}-run@${PROJECT_ID}.iam.gserviceaccount.com"
DB_INSTANCE="${SERVICE}-db"
BUCKET="${PROJECT_ID}-${SERVICE}-uploads"
CONN="${PROJECT_ID}:${REGION}:${DB_INSTANCE}"
SCHED_REGION="europe-west1"   # Cloud Scheduler isn't offered in every region; it only calls the website

say "Enabling the Google Cloud services (first time takes a minute)"
gcloud services enable run.googleapis.com sqladmin.googleapis.com secretmanager.googleapis.com \
  cloudbuild.googleapis.com artifactregistry.googleapis.com storage.googleapis.com \
  cloudscheduler.googleapis.com iam.googleapis.com tasks.googleapis.com gmail.googleapis.com >/dev/null

say "Service account for the website"
gcloud iam service-accounts describe "$SA" >/dev/null 2>&1 || \
  gcloud iam service-accounts create "${SERVICE}-run" --display-name="AddFlo (${SERVICE})" >/dev/null
gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:$SA" --role=roles/cloudsql.client \
  --condition=None >/dev/null
# lets 'gcloud run deploy --source' build the image in new projects
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" --role=roles/run.builder \
  --condition=None >/dev/null 2>&1 || true

say "Database (Cloud SQL PostgreSQL - creating it the first time takes about 10 minutes)"
if ! gcloud sql instances describe "$DB_INSTANCE" >/dev/null 2>&1; then
  gcloud sql instances create "$DB_INSTANCE" --database-version=POSTGRES_16 --edition=ENTERPRISE \
    --tier=db-f1-micro --region="$REGION" --storage-size=10GB --storage-auto-increase \
    --backup-start-time=01:00 >/dev/null
fi
gcloud sql databases describe pace --instance="$DB_INSTANCE" >/dev/null 2>&1 || \
  gcloud sql databases create pace --instance="$DB_INSTANCE" >/dev/null
if ! gcloud secrets describe pace-db-url >/dev/null 2>&1; then
  DB_PASS=$(openssl rand -hex 24)
  gcloud sql users create pace --instance="$DB_INSTANCE" --password="$DB_PASS" >/dev/null 2>&1 || \
    gcloud sql users set-password pace --instance="$DB_INSTANCE" --password="$DB_PASS" >/dev/null
  secret_put pace-db-url "postgresql://pace:${DB_PASS}@/pace?host=/cloudsql/${CONN}"
  unset DB_PASS
fi

say "Private bucket for uploaded files (screenshots, PDFs, logo)"
gcloud storage buckets describe "gs://$BUCKET" >/dev/null 2>&1 || \
  gcloud storage buckets create "gs://$BUCKET" --location="$REGION" --uniform-bucket-level-access \
    --public-access-prevention >/dev/null
gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" --member="serviceAccount:$SA" \
  --role=roles/storage.objectAdmin >/dev/null

say "Secrets"
gcloud secrets describe pace-secret-key >/dev/null 2>&1 || secret_put pace-secret-key "$(openssl rand -hex 32)"
gcloud secrets describe pace-cron-token >/dev/null 2>&1 || secret_put pace-cron-token "$(openssl rand -hex 24)"
ask_client_secret() {
  # Google OAuth client secrets look like GOCSPX-xxxxxxxx (one line, no spaces)
  local v
  while true; do
    read -r -s -p "Google OAuth client secret (hidden - paste ONLY the secret, then press Enter): " v; echo
    v="$(printf '%s' "$v" | tr -d '[:space:]')"
    if [[ "$v" =~ ^GOCSPX-[A-Za-z0-9_-]{10,}$ ]]; then break; fi
    if [ -n "$v" ] && [[ "$v" =~ ^[A-Za-z0-9_-]{16,}$ ]]; then
      read -r -p "That doesn't start with GOCSPX- like most Google client secrets. Use it anyway? [y/N]: " ok
      [[ "$ok" =~ ^[Yy] ]] && break
    else
      echo "That doesn't look like a client secret. Copy just the secret (e.g. GOCSPX-...) and try again."
    fi
  done
  secret_put pace-google-secret "$v"
  echo "Saved the client secret in Secret Manager."
}
if ! gcloud secrets describe pace-google-secret >/dev/null 2>&1; then
  ask_client_secret
else
  read -r -p "Re-enter the Google OAuth client secret? Only needed if it was wrong or changed [y/N]: " again
  [[ "$again" =~ ^[Yy] ]] && ask_client_secret
fi
for s in pace-secret-key pace-cron-token pace-google-secret pace-db-url; do
  gcloud secrets add-iam-policy-binding "$s" --member="serviceAccount:$SA" \
    --role=roles/secretmanager.secretAccessor >/dev/null
done

say "Building and deploying the website (a few minutes)"
gcloud run deploy "$SERVICE" --source . --region="$REGION" --service-account="$SA" \
  --add-cloudsql-instances="$CONN" --allow-unauthenticated \
  --min-instances=0 --max-instances=1 --memory=1Gi --cpu=1 --cpu-boost \
  --set-env-vars="^|^ALLOWED_DOMAINS=${DOMAINS}|ADMIN_EMAILS=${ADMINS}|GOOGLE_CLIENT_ID=${CLIENT_ID}|UPLOAD_BUCKET=${BUCKET}|TIMEZONE=Africa/Johannesburg|DEV_LOGIN=0" \
  --set-secrets="SECRET_KEY=pace-secret-key:latest,DATABASE_URL=pace-db-url:latest,GOOGLE_CLIENT_SECRET=pace-google-secret:latest,CRON_TOKEN=pace-cron-token:latest" \
  --quiet
URL=$(gcloud run services describe "$SERVICE" --region="$REGION" --format='value(status.url)')
gcloud run services update "$SERVICE" --region="$REGION" --update-env-vars="APP_URL=${URL}" --quiet >/dev/null

say "Daily deadline reminders (07:00 Johannesburg time)"
CRON_TOKEN=$(gcloud secrets versions access latest --secret=pace-cron-token)
if gcloud scheduler jobs describe "${SERVICE}-reminders" --location="$SCHED_REGION" >/dev/null 2>&1; then
  gcloud scheduler jobs update http "${SERVICE}-reminders" --location="$SCHED_REGION" --schedule="0 7 * * *" \
    --time-zone="Africa/Johannesburg" --uri="${URL}/cron/reminders" --http-method=POST \
    --update-headers="X-Cron-Token=${CRON_TOKEN}" >/dev/null
else
  gcloud scheduler jobs create http "${SERVICE}-reminders" --location="$SCHED_REGION" --schedule="0 7 * * *" \
    --time-zone="Africa/Johannesburg" --uri="${URL}/cron/reminders" --http-method=POST \
    --headers="X-Cron-Token=${CRON_TOKEN}" >/dev/null
fi
say "Email every 5 minutes (send notifications, turn replies into comments)"
if gcloud scheduler jobs describe "${SERVICE}-mail" --location="$SCHED_REGION" >/dev/null 2>&1; then
  gcloud scheduler jobs update http "${SERVICE}-mail" --location="$SCHED_REGION" --schedule="*/5 * * * *" \
    --time-zone="Africa/Johannesburg" --uri="${URL}/cron/mail" --http-method=POST \
    --update-headers="X-Cron-Token=${CRON_TOKEN}" >/dev/null
else
  gcloud scheduler jobs create http "${SERVICE}-mail" --location="$SCHED_REGION" --schedule="*/5 * * * *" \
    --time-zone="Africa/Johannesburg" --uri="${URL}/cron/mail" --http-method=POST \
    --headers="X-Cron-Token=${CRON_TOKEN}" >/dev/null
fi
unset CRON_TOKEN

say "Done!"
cat <<EOF

  Website:   ${URL}

  LAST STEP - add this to your OAuth client in Google Cloud Console
  (APIs & Services -> Credentials -> your OAuth client -> Authorised redirect URIs):

      ${URL}/auth/callback

  Then open the website and sign in with Google. The admin emails you entered become Admin.
  To publish a new version later: git pull, then run this script again (it skips what already exists).

EOF

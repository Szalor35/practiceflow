# PracticeFlow

A workflow app for an accounting practice. Staff sign in with their **Google Workspace** accounts. It tracks
the recurring monthly work (bookkeeping, payroll, VAT, provisional tax, AFS, CIPC) for every client,
lets staff post status updates, and gives each division and management a live dashboard.

## What's in it

| Area | What it does |
|---|---|
| **Google sign-in** | Only accounts on your Workspace domain(s) can sign in. The account must be verified and its `hd` domain claim is checked. New people join as *Staff*. |
| **Dashboard** | Completion % for the month, overdue work, work due in the next 7 days, items waiting for review or for the client, progress per division, a 6-month on-time trend, team workload and recent activity. You can filter it by division and month. |
| **My work** | Each person's open tasks, as preparer or reviewer. |
| **Tasks** | Filter, search, quick or bulk status changes, bulk reassignment and CSV export. |
| **Task page** | Status update with a note, a checklist, a full history of who changed what and when, and reassignment or due-date changes for managers. |
| **Month-end board** | A grid of clients against the monthly work (Accounting and Payroll), so you can see at a glance what is still outstanding. |
| **Workflows** | Five workflows in the menu. **Accounting** (bookkeeping, bank recs, management accounts, VAT201) and **Payroll** (payroll run, EMP201, EMP501) are monthly. **Annual Financials**, **Taxation** (ITR14/ITR12 and provisional tax) and **Secretarial** (CIPC annual return) are stage pipelines. Each client job moves through stages, for example *Year-end info requested → Info received → TB finalised → AFS drafted → Manager review → Partner review → Sent to client → Signed & issued*, shown as a board with a column for each stage. |
| **Clients** | Tax, VAT and PAYE numbers and the year-end. Tick which recurring services you do for each client and pick the preparer and reviewer. |
| **Recurring tasks** | The firm's compliance calendar. A task can run monthly, in specific months (for example bi-monthly VAT), or N months after each client's year-end (provisional tax, ITR14, AFS). Each one has a due-day rule and a checklist. |
| **Monthly roll-over** | Creates each month's tasks automatically. You can run it again safely because it never makes duplicates. |
| **Controls** | Segregation of duties: if a task needs review, the preparer can't mark it *Completed*. It goes to *In review* and the reviewer or a manager signs it off. *Awaiting client* needs a note. Every change is logged. |

Roles: **Staff**, **Manager** (signs off reviews, manages clients, templates and reassignment) and **Admin** (also manages divisions and staff).

The app comes with five default workflows (Accounting, Payroll, Annual Financials, Taxation and Secretarial) and
South African compliance tasks (VAT201, EMP201, EMP501, IRP6, ITR14/ITR12, AFS and the CIPC annual return).
You edit pipeline stages under *Recurring tasks*, with one stage per line. Add `| client` to a stage that waits on the client
or `| review` to a review stage. The last stage means the job is done. Only the reviewer or a manager can move a job to that final stage.
**Check the due-day rules against the current SARS calendar and adjust them under *Recurring tasks*.**

---

## 1. Create the Google sign-in credentials (about 5 minutes, needs a Workspace admin)

1. Go to <https://console.cloud.google.com/> and create a project, for example "PracticeFlow".
2. Open **APIs & Services → OAuth consent screen**. Choose **Internal**, which limits sign-in to your Workspace users, and fill in the app name and support email.
3. Open **APIs & Services → Credentials → Create credentials → OAuth client ID → Web application**.
4. Under **Authorised redirect URIs**, add:
   - `https://YOUR-APP-ADDRESS/auth/callback` (production)
   - `http://localhost:5001/auth/callback` (for testing on your PC)
5. Copy the **Client ID** and **Client secret**.

## 2. Run it locally

```bash
cp .env.example .env          # then edit .env: SECRET_KEY, GOOGLE_CLIENT_ID/SECRET, ALLOWED_DOMAINS, ADMIN_EMAILS
pip install -r requirements.txt
flask --app app seed          # loads divisions + recurring tasks (add --demo for fake clients/staff)
SESSION_COOKIE_SECURE=0 python app.py   # open http://localhost:5001
```

- `ALLOWED_DOMAINS` is your Workspace domain, for example `yourfirm.co.za`.
- `ADMIN_EMAILS` is the people who become Admin on their first sign-in.
- To try the app without Google, set `DEV_LOGIN=1` and run `flask --app app seed --demo`. The demo users are on `@example.com`. **Never use DEV_LOGIN in production.**

## 3. Put it online

You can host it anywhere that runs Docker or Python. Use **PostgreSQL** in production by setting `DATABASE_URL`.

**Google Cloud Run + Cloud SQL (works well alongside Google Workspace):**
```bash
gcloud run deploy practiceflow --source . --region africa-south1 --allow-unauthenticated \
  --set-env-vars "ALLOWED_DOMAINS=yourfirm.co.za,ADMIN_EMAILS=you@yourfirm.co.za,FIRM_NAME=Your Firm" \
  --set-secrets "SECRET_KEY=pf-secret-key:latest,GOOGLE_CLIENT_SECRET=pf-google-secret:latest,DATABASE_URL=pf-db-url:latest" \
  --set-env-vars "GOOGLE_CLIENT_ID=xxxx.apps.googleusercontent.com"
```
Then run `flask --app app seed` once against the database, and add the Cloud Run URL plus `/auth/callback` to the OAuth client.

**Other options:** Render, Railway, Azure App Service or a small Linux VM with `gunicorn app:app` behind nginx (HTTPS required).

The current month's tasks are created automatically the first time someone opens the app each month. You can also
schedule `flask --app app generate` on the 1st of each month.

## Tests
```bash
pip install pytest && python -m pytest -q
```

## Project layout
```
app.py        routes, Google sign-in, permissions, CLI commands
models.py     database tables (users, divisions, clients, recurring tasks, tasks, updates)
services.py   task generation, permission rules, dashboard maths
seed.py       default SA compliance calendar + demo data
templates/    pages            static/style.css   styling (light & dark mode)
```

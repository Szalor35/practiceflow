# AddFlo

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

## Branding

The app is branded **AddFlo**, using the colours from the Addfin logo: a dark green-charcoal menu (`#1e2a22`) and the logo's green (`#357a38`) for buttons and links.
Admins can change the name, upload a new logo (PNG/SVG) and pick the colours under **Manage → Branding**, with a live preview. No redeployment is needed.
Status colours (green done, red overdue…) are deliberately not themed, so they stay readable.

## Importing your client data

Admins can go to **Manage → Import data** to:
1. **Download the import sheet** (Excel). It has a *Staff*, *Clients* and *Services* tab with drop-down lists, notes on each heading and an example row (row 2 is ignored on import).
2. **Fill it in:**
   - **Staff:** one row per person.
   - **Clients:** one row per client. The client code is unique.
   - **Services:** one row per service per client, with trainee, manager and budget hours. Leave *Job* empty to cover all of the service's jobs, or add a row with a *Job* to give one job a different trainee or budget.
3. **Upload it.** You see a preview with counts and every problem listed with its tab and row number. Nothing is saved until you click **Import now**.

Importing again updates clients by code and staff by email; it never removes services.
Payroll jobs left without a trainee or manager take the client's accounting trainee and manager. This month's jobs are created straight away.

## Clients and services

Only **managers, partners and admins** can add clients, edit client details or change a client's services. Trainees can only view the clients allocated to them.

On each client's page, under **Services**, tick what the firm does for that client. Each service sets up its recurring jobs, and you choose a trainee, a manager and (for monthly work) how often for each job:

| Service | Jobs |
|---|---|
| Accounting | Monthly accounting job (bookkeeping → reviews → client approval → VAT201 in VAT months) |
| VAT submissions only | VAT201 job in the client's VAT months only, due the last business day of the following month |
| Payroll | Payroll run, EMP201, EMP501 interim and annual |
| EMP submissions only | EMP201 job every month (due the 7th) plus the EMP501 reconciliations |
| Audit · Compilation · Independent review · Body corporate | The annual AFS engagements, one per client |
| Attorneys trust | Trust account audit (Legal Practice Council). Can be added next to one of the AFS engagements. |
| Tax | Income tax return (ITR14/ITR12) and provisional tax (IRP6) |
| Secretarial | CIPC annual return |

*Accounting* and *VAT submissions only* can't both be ticked, and neither can *Payroll* and *EMP submissions only*.
The standalone VAT jobs appear as a tab on the Accounting board. The standalone EMP201 jobs have their own board, opened from the Payroll month-end board.
Under *Recurring tasks* you can add your own jobs to a service.

## The Accounting workflow

Each client gets one **Monthly accounting** job per period. You set how often under the client's services: monthly, every 2 months, quarterly, six-monthly or annually.
The job is due on the client's **monthly deadline, the 15th or the 25th**. You choose this when you onboard the client, and you can change it on the client's page.
Changing it moves the due dates of that client's open jobs.

Stages go in order and none can be skipped. Each stage has its own comments, and some have a checklist that must be ticked before the stage can be completed:

1. Documents requested *(client)* → Documents received → Capturing & reconciliations → Management accounts drafted
2. **Manager review**: the manager either **approves** the job or **sends it back** with review notes, one per line. The trainee answers and clears each note, then **resubmits**. This repeats until the manager approves. The trainee can never approve their own work.
3. **Partner review**: the same approve or send-back loop, done by the client's responsible partner.
4. Sent to client for approval *(client)*
5. **VAT201 submitted**, then **VAT follow-up & payment**. These two stages only appear in the client's VAT months, based on their SARS VAT category A–E.
6. Complete

**Who sees what:** trainees see only their own jobs on the workflow boards. Managers, partners and admins see everything, plus an *Outstanding by trainee* summary.
You edit stages and checklists under *Recurring tasks*.

## Annual engagements (Annual Financials)

There are five engagements, each built from the firm's own template: **Audit, Compilation, Independent review, Body corporate and Attorneys trust**.
They all follow the same flow:

1. The **trainee** works through the preparation stages (engagement set-up, client information, fieldwork / working papers, draft AFS).
   Each stage has a checklist that must be ticked before moving on. Items marked *(if applicable)* or *optional* don't block the stage.
2. **Manager review**: the manager approves, or sends the job back with review notes. The trainee clears the notes and resubmits, and this repeats until the manager is happy.
3. **Partner review**: the final review by the client's partner, with the same approve / send-back loop.
4. **Client approval**: finalisation pack sent, approval received, signed AFS received and saved.
5. **Finalisation**: Draftworx backup, TB and journal exports, ProfTax, Sage journals, invoice, Google Form.

Jobs open the month after the client's year-end and are due 6 months after year-end. A client has one AFS engagement.
*Attorneys trust* can be added next to it and is due on the last day of the 6th month.

## The Payroll workflow

Payroll is a service of its own, so a client can have payroll without accounting, or the other way round.
When you tick **Payroll** on a client, you set:
- **Monthly salaries** and the pay day (for example the 25th), and/or
- **Wages**: weekly or bi-weekly, the pay weekday, and for bi-weekly one known pay date.

**Every pay run is its own job, due on its pay date.** A weekly-wage client gets 4–5 wage jobs a month and a salaried client gets 1. The stages are:

1. Monthly changes requested from the client (salaries), or hours / amounts requested (wages) *(client)*
2. Received → Payroll processed
3. **Payroll review**: a manager or partner approves it, or sends it back with review notes (the same loop as Accounting)
4. Sent to client for approval *(client)* → **Pay run created & loaded** → Complete

**EMP201** is one job per client per month covering all that month's pay runs: prepared → submitted on eFiling → loaded / paid. It is due on the **7th of the following month**.
EMP501 interim and annual reconciliations have their own stages, including a manager review.

## Invoice reminders in Gmail (Google Tasks)

When an annual engagement reaches the stage with the **"Invoice client"** tick-box (Finalisation), the client's **partner** gets an invoice reminder:
- **On their AddFlo dashboard**, in the **To invoice** card, with an **Invoiced ✓** button.
- **In Gmail's task list**, if they clicked **Connect Google Tasks** on that card. It's a list called **"AddFlo – to invoice"**, with a link to the job and a due date 3 days out.

It stays in sync both ways:
- Ticking the task in Gmail ticks **Invoice client** on the job. This syncs when the partner opens AddFlo, and daily.
- Ticking **Invoice client** in AddFlo, or clicking **Invoiced ✓**, completes the Google task.

AddFlo only gets permission for Google Tasks, never email. The token is stored encrypted, and a partner can disconnect any time.
The Google Tasks API is enabled by the setup script.

## Screenshots and files on comments

Every stage comment and workflow action (for example *Client responded*, *Approve*, *Send back* or *Clear note*) can have files attached.
To attach a screenshot, click a comment box and paste it (Ctrl/Cmd+V), or choose a file.
Allowed files are images, PDF and email files (.eml/.msg), up to 10 MB each. Files show as thumbnails under the comment and in the job's History.
Only people who can see the job can open its files.

**Storage:** locally, files are saved in `instance/uploads`. On **Cloud Run** the disk is wiped on every deploy, so create a private
Cloud Storage bucket, give the Cloud Run service account *Storage Object Admin* on it, and set `UPLOAD_BUCKET=<bucket name>`.

## Planning (managers and partners)

**Annual planning** has one card per client engagement, including engagements that open in the coming months.
Drag a card into the month it will be done, then allocate the trainee and manager. Planning an upcoming engagement creates the job straight away.

**Whiteboard** is the weekly plan per trainee (week ending Friday), filled in by managers. Each trainee has a block with
**Accounting, Annual, Payroll, Tax and Other / unbillable / leave** sections:
- **Rows appear automatically from the work allocated to the trainee:**
  - Accounting in its due week (or the lead weeks before it, set per trainee), or spread up to the due date
  - Payroll in the week a pay run or EMP201 is due
  - Annual only when it's the trainee's turn, from its planned month (jobs waiting on the client show greyed out)
- **Per row:** budget hours, hours planned in earlier weeks, remaining, a suggestion (guidance only), **planned this week**, remaining after, status, reason and note.
- **Spare rows** in every section for work added during the week. **Leave rows** (annual / study / sick / other) come off capacity.
- **Capacity strip:** planning hours less leave, against what's planned (including standing review and unbillable hours), as **Free / (over)**.
- **Month ahead** shows capacity, plan, suggestion and free hours per trainee for the coming weeks.
- **Reallocate** lists open work with no active trainee.
- **Trainee settings:** who is planned, hours per week, review and unbillable hours, accounting timing and lead weeks.
- **Budget hours** are set per job on the client's Services (accounting per month, payroll per pay run, annual per engagement) and can be changed on each job.

Actual hours from Sage (actual vs plan, reasons summary, suggestions from past cycles) are the next phase.

## Email reminders (2 days before each deadline)

Each trainee gets **one email listing their unfinished jobs**, sent two days before the deadline, or on the Friday before if that day falls on a weekend.
The *Deadline reminders* page (managers) shows what will be sent and keeps a log. A reminder is never sent twice.

1. **Create a sending mailbox** in Google Workspace, for example `practiceflow@yourfirm.co.za`. Turn on 2-step verification for it, then create an **App password** at <https://myaccount.google.com/apppasswords>.
2. Set these environment variables:
   ```
   MAIL_SERVER=smtp.gmail.com
   MAIL_PORT=587
   MAIL_USERNAME=practiceflow@yourfirm.co.za
   MAIL_PASSWORD=<the 16-character app password>
   MAIL_FROM=PracticeFlow <practiceflow@yourfirm.co.za>
   APP_URL=https://your-practiceflow-address        # used for links in the email
   CRON_TOKEN=<any long random string>
   ```
3. **Run it every morning.**
   - On **Cloud Run**, create a *Cloud Scheduler* job: `0 7 * * *` (Africa/Johannesburg), HTTP **POST** to `https://YOUR-APP/cron/reminders` with the header `X-Cron-Token: <CRON_TOKEN>`.
   - On a server, add a cron entry instead: `0 7 * * * cd /path/to/practiceflow && flask --app app send-reminders`.

Without `MAIL_SERVER`, reminders are only logged, which is useful for testing locally.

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

**Test website:** follow **[DEPLOY_TEST_SITE.md](DEPLOY_TEST_SITE.md)**. One script (`deploy/setup_test_site.sh`, run in Google Cloud Shell) creates the database, file bucket, secrets and Cloud Run service in your project, and can be re-run to publish updates.

### Manual set-up (reference)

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

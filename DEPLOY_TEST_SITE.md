# Setting up the AddFlo test website

This takes about **30 minutes**, mostly waiting. You need a **Google Workspace admin** for step 2.
Nothing secret is typed into chat: the script asks for the secret values itself and stores them in your own Google Cloud project.

**Rough cost of the test site:** about **US$10–15 a month (≈ R200–R270)**, mostly the small database.
The website itself is close to free at test volumes. You can delete it all afterwards (see the end).

---

## Step 1 – Google Cloud project with billing (5 min)

1. Go to <https://console.cloud.google.com>, signed in with your **work** Google account.
2. Top bar → project picker → **New project**. Name it, for example, `addflo`. Under *Location* choose your organisation (addfin.co.za). Click **Create**.
3. Go to **Billing** (☰ menu → Billing) and link a billing account to the project (add a card if there isn't one).
4. Note the **Project ID** shown on the dashboard, for example `addflo-123456`.

## Step 2 – Google sign-in credentials (5 min, Workspace admin)

In the same project:

1. ☰ → **APIs & Services → OAuth consent screen** (it may be called **Google Auth Platform → Branding / Audience**).
   - App name: **AddFlo** · User support email: your email.
   - Audience / User type: **Internal**. This means only people with an addfin.co.za Google account can sign in.
   - Save.
2. ☰ → **APIs & Services → Credentials → + Create credentials → OAuth client ID**.
   - Application type: **Web application** · Name: `AddFlo test`.
   - Leave *Authorised redirect URIs* empty for now. You add it in step 4.
   - **Create**, then copy the **Client ID** and the **Client secret** somewhere safe for the next step.

## Step 3 – Run the setup script in Cloud Shell (20 min, mostly waiting)

1. Open **Cloud Shell**: the `>_` icon at the top right of the console. It's a terminal in your browser that's already signed in.
2. Get the code. The GitHub repository is private, so sign in to GitHub first:
   ```bash
   gh auth login        # choose GitHub.com → HTTPS → Login with a web browser, and follow the code
   gh repo clone Szalor35/practiceflow
   cd practiceflow
   ```
3. Run the script:
   ```bash
   bash deploy/setup_test_site.sh
   ```
   It asks for:
   - **Project ID:** from step 1.
   - **Region:** press Enter for `africa-south1` (Johannesburg).
   - **Website name:** press Enter for `addflo-test`.
   - **Allowed domain(s):** `addfin.co.za`
   - **Admin email(s):** your own work email, plus anyone else who should be Admin.
   - **OAuth client ID:** from step 2.
   - **OAuth client secret:** from step 2. The typing is hidden.

   Creating the database takes about 10 minutes, and building the website a few more. At the end the script prints the **website address** and one **redirect URI**.

## Step 4 – Finish Google sign-in (1 min)

Back in **APIs & Services → Credentials → your OAuth client**, add the redirect URI the script printed to *Authorised redirect URIs*, for example:

```
https://addflo-test-xxxxxxxxxx.africa-south1.run.app/auth/callback
```

Click **Save**. It can take a few minutes to take effect.

## Step 5 – Sign in and load your data

1. Open the website address and click **Sign in with Google**. The admin emails from step 3 become **Admin**.
2. Go to **Manage → Import data**, download the import sheet, fill it in and upload it. Check the preview, then click **Import now**.
3. **Manage → Branding:** upload the original Addfin logo file if you like.
4. Ask a few staff to sign in. Everyone joins as **Trainee**. Change roles under **Manage → Staff & access**, or include them on the Staff tab of the import sheet.

The test site starts with an **empty database**: your five workflows and services, but no demo data.

---

## Publishing updates later

When new changes are on GitHub, in Cloud Shell:
```bash
cd ~/practiceflow && bash deploy/update.sh
```
No questions: it fetches the latest code and rebuilds the website, keeping all settings, secrets and data.
Only run `deploy/setup_test_site.sh` again to change settings (allowed domains, admins, Google client secret).

## Good to know for the test phase

- The test site runs on **one server instance** (scale-to-zero when idle). The first visit after a quiet period takes a few seconds to wake up.
- **Deadline reminder emails** are scheduled daily at 07:00 but only *logged* until a sending mailbox is set up (see README → Email reminders).
- **Backups:** the database is backed up daily (Cloud SQL automatic backups).

## Removing the test site

In Cloud Console, delete the Cloud Run service `addflo-test`, the Cloud SQL instance `addflo-test-db`, the bucket `…-addflo-test-uploads` and the Scheduler job. Or simply delete the whole project.

## Email (notifications and replies as comments)

1. In Google Workspace, create a mailbox for AddFlo, e.g. `addflo@yourfirm.co.za`.
2. Run `bash deploy/update.sh` (switches on the Gmail API and adds the 5-minute email job).
3. In AddFlo, as an admin: **Manage → Email → Connect mailbox**, and sign in **as that mailbox**.
4. Click **Send me a test email**.

AddFlo then emails people when a job reaches their step, when they're @mentioned, and when someone comments on
a job they're on. Replying to one of those emails adds the reply as a comment on the job (checked every 5 minutes).

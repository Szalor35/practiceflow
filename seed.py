"""Default divisions and recurring tasks (South African compliance calendar) + optional demo data.

The due dates below are sensible defaults - check them against the current SARS / CIPC
calendar and adjust in the app under "Recurring tasks".
"""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta

from models import (
    Client,
    ClientSubscription,
    Service,
    ClientService,
    Division,
    Task,
    TaskTemplate,
    TaskUpdate,
    User,
    add_months,
    db,
    status_for_stage,
)
from models import ReviewNote
from services import generate_tasks_for_period

REVIEW_NOTE_SAMPLES = [
    "Bank recon for the FNB cheque account doesn't agree to the statement – difference of R1,250.",
    "Please attach supplier statements for the top 5 creditors.",
    "Fuel expenses look high vs last month – check for private use / misallocation.",
    "VAT on the vehicle purchase claimed – input VAT not claimable on a passenger vehicle.",
    "Loan account interest not accrued this month.",
    "Debtors age analysis: follow up 120+ day balances and consider a provision.",
]

PAYRUN_REVIEW_TAIL = (
    "Payroll review | review\n"
    "Sent to client for approval | client\n"
    "Pay run created & loaded\n"
    "  - Payslips issued to employees\n"
    "  - Net pay loaded for payment on the bank\n"
    "Complete")
PAYRUN_SALARIES_STAGES = (
    "Monthly changes requested from client | client\n"
    "  - Email sent asking for new employees, terminations, increases, leave and deductions\n"
    "Changes received\n"
    "Payroll processed\n"
    "  - Changes and leave captured\n"
    "  - Payroll reports printed for review\n" + PAYRUN_REVIEW_TAIL)
PAYRUN_WAGES_STAGES = (
    "Hours / amounts requested from client | client\n"
    "  - Timesheets, hours worked or amounts requested for this pay period\n"
    "Hours / amounts received\n"
    "Payroll processed\n"
    "  - Hours and amounts captured\n"
    "  - Payroll reports printed for review\n" + PAYRUN_REVIEW_TAIL)
EMP201_STAGES = (
    "EMP201 prepared\n"
    "  - All pay runs for the month finalised\n"
    "  - PAYE, UIF and SDL agreed to the payroll reports\n"
    "EMP201 submitted on eFiling\n"
    "  - EMP201 submitted\n"
    "  - PRN and amount sent to the client\n"
    "Payment loaded / paid by the 7th\n"
    "  - Payment made / loaded with the correct PRN\n"
    "  - Payment confirmed on the SARS statement of account\n"
    "Complete")
EMP501_STAGES = (
    "Reconciliation prepared\n"
    "  - IRP5 / IT3(a) certificates reconciled to EMP201s and payments\n"
    "Manager review | review\n"
    "Submitted via e@syFile\n"
    "Certificates issued to employees\n"
    "Complete")

# Annual engagements: trainee prepares -> manager review loop -> partner final review -> client approval
AUDIT_STAGES_V1 = (  # first version (kept to upgrade existing databases)
    "Engagement setup\n"
    "  - Engagement letter on file\n"
    "  - Complete assignment budget\n"
    "  - PI score calculation\n"
    "  - Working papers opened\n"
    "Client information | client\n"
    "  - Request list compiled and sent\n"
    "  - Client information received\n"
    "Fieldwork\n"
    "  - Audit planning completed\n"
    "  - Working papers completed\n"
    "  - Draft AFS completed\n"
    "Manager review | review\n"
    "Partner review | partner\n"
    "Client approval | client\n"
    "  - Finalisation pack sent\n"
    "  - Client approval received\n"
    "  - Signed AFS received\n"
    "  - Signed versions saved\n"
    "Finalisation\n"
    "  - Finalisation section\n"
    "  - Draftworx backup\n"
    "  - Export TB\n"
    "  - Export journals\n"
    "  - Export XBRL (if applicable)\n"
    "  - Transfer to ProfTax\n"
    "  - Sage journals\n"
    "  - Invoice client\n"
    "  - Google Form\n"
    "Complete")

AUDIT_STAGES = (  # exactly as the firm's Audit template
    "Engagement Setup\n"
    "  - Engagement Letter on file\n"
    "  - Complete assignment budget\n"
    "  - PI Score Calculation\n"
    "  - Working papers opened\n"
    "Client information | client\n"
    "  - Request list compiled and sent\n"
    "  - Client information received\n"
    "Fieldwork\n"
    "  - Audit planning completed\n"
    "  - Working papers completed\n"
    "  - Draft AFS completed\n"
    "Manager review | review\n"
    "  - Manager review completed\n"
    "  - Review notes cleared\n"
    "Partner review | partner\n"
    "  - Partner review completed\n"
    "  - Review notes cleared\n"
    "Client Approval | client\n"
    "  - Finalisation pack sent\n"
    "  - Client approval received\n"
    "  - Signed AFS received\n"
    "  - Signed versions saved\n"
    "Finalisation\n"
    "  - Finalisation section\n"
    "  - Draftworx Backup\n"
    "  - Export TB\n"
    "  - Export Journals\n"
    "  - Export XBRL (if applicable)\n"
    "  - Transfer to ProfTax\n"
    "  - Sage Journals\n"
    "  - Invoice Client\n"
    "  - Google Form\n"
    "Complete")

COMPILATION_STAGES = (
    "Engagement setup\n"
    "  - Engagement letter on file\n"
    "  - Complete assignment budget\n"
    "  - PI score calculation\n"
    "  - Working papers saved (copy and save from template)\n"
    "Client information | client\n"
    "  - Capture bank statement (if applicable)\n"
    "  - Request list compiled and sent\n"
    "  - Client information received\n"
    "Fieldwork\n"
    "  - Working papers completed\n"
    "  - Draft AFS completed\n"
    "Manager review | review\n"
    "Partner review | partner\n"
    "Client approval | client\n"
    "  - Finalisation pack sent\n"
    "  - Client approval received\n"
    "  - Signed AFS received\n"
    "  - Signed versions saved\n"
    "Finalisation\n"
    "  - Finalisation section and import working papers\n"
    "  - Draftworx backup\n"
    "  - Export TB\n"
    "  - Export journals\n"
    "  - Transfer to ProfTax\n"
    "  - Sage journals\n"
    "  - Invoice client\n"
    "  - Google Form\n"
    "Complete")

BODY_CORPORATE_STAGES = (
    "In progress\n"
    "  - Engagement letter on file\n"
    "  - Representation letter completed\n"
    "  - Complete assignment budget\n"
    "  - PI score calculation (only for NPC and HOA) | optional\n"
    "  - Working papers completed\n"
    "  - Draft financials\n"
    "  - Request list compiled\n"
    "Manager review | review\n"
    "Queries cleared | client\n"
    "  - Query list cleared\n"
    "  - Queries cleared - sent for final review\n"
    "Partner review | partner\n"
    "Client approval | client\n"
    "  - Finalisation pack sent\n"
    "  - Client approval received\n"
    "  - Signed AFS received\n"
    "  - Signed versions saved\n"
    "  - Google form\n"
    "Finalisation\n"
    "  - Backup Draftworx\n"
    "  - Export TB\n"
    "  - Export journals\n"
    "  - Invoice client\n"
    "Complete")

INDEPENDENT_REVIEW_STAGES = (
    "Engagement setup\n"
    "  - Engagement letter on file\n"
    "  - Complete assignment budget\n"
    "  - PI score calculation\n"
    "  - Working papers opened\n"
    "Client information | client\n"
    "  - Request list compiled and sent\n"
    "  - Client information received\n"
    "Fieldwork\n"
    "  - Working papers completed\n"
    "  - Draft AFS completed\n"
    "Manager review | review\n"
    "Partner review | partner\n"
    "Client approval | client\n"
    "  - Finalisation pack sent\n"
    "  - Client approval received\n"
    "  - Signed AFS received\n"
    "  - Signed versions saved\n"
    "Finalisation\n"
    "  - Complete finalisation section and import working papers\n"
    "  - Draftworx backup\n"
    "  - Export TB\n"
    "  - Export journals\n"
    "  - Sage journals\n"
    "  - Invoice client\n"
    "  - Google Form\n"
    "Complete")

ATTORNEYS_TRUST_STAGES = (
    "Information received | client\n"
    "  - Info received\n"
    "Engagement & working papers\n"
    "  - Engagement letter on file\n"
    "  - Working papers completed\n"
    "Manager review | review\n"
    "Partner review | partner\n"
    "Attorney's report | client\n"
    "  - Attorneys report signed\n"
    "  - Attorneys report appendix\n"
    "Audit report & submission\n"
    "  - Audit report finalised\n"
    "  - Documents submitted\n"
    "  - Invoice client\n"
    "Complete")

# name, description, board type
DIVISIONS = [
    ("Accounting", "Monthly bookkeeping, reconciliations, management accounts and VAT201", "pipeline"),
    ("Payroll", "Salary and wage pay runs, EMP201 and EMP501 reconciliations", "pipeline"),
    ("Annual Financials", "Annual financial statements, from year-end info request to signed AFS", "pipeline"),
    ("Taxation", "Annual income tax returns and provisional tax", "pipeline"),
    ("Secretarial", "CIPC annual returns and beneficial ownership", "pipeline"),
]

# name, workflow, frequency, months, due_day, due_month_offset, review, checklist, stages
# Stages: one per line; "| client" = waiting on the client, "| review" = with the reviewer;
# the last stage means the job is done.
TEMPLATES = [
    # ---- Accounting: one job per client per period, due on the client's 15th / 25th deadline
    ("Monthly accounting", "Accounting", "monthly", "", 25, 1, True, "",
     "Documents requested | client\n"
     "Documents received\n"
     "  - Bank statements received for all accounts\n"
     "  - Invoices and slips received\n"
     "Capturing & reconciliations\n"
     "  - Transactions captured\n"
     "  - All bank accounts reconciled\n"
     "  - Debtors reconciled\n"
     "  - Creditors reconciled\n"
     "  - VAT reconciled to the general ledger | vat\n"
     "Management accounts drafted\n"
     "  - Journals posted\n"
     "  - Trial balance reviewed for obvious errors\n"
     "  - Management pack prepared\n"
     "Manager review | review\n"
     "Partner review | partner\n"
     "Sent to client for approval | client\n"
     "VAT201 submitted | vat\n"
     "  - VAT201 submitted on eFiling\n"
     "  - Submission confirmation saved to the client file\n"
     "VAT follow-up & payment | vat\n"
     "  - Payment / refund confirmed on the SARS statement of account\n"
     "  - Client informed\n"
     "Complete"),
    # ---- Accounting: standalone VAT submissions (client's own books; only in the client's VAT months)
    ("VAT201 submission (VAT only)", "Accounting", "vat", "", 25, 1, True, "",
     "VAT info requested | client\n"
     "Info received\n"
     "VAT201 prepared\n"
     "  - Input and output VAT reconciled to the client's records\n"
     "  - Supporting invoices checked for large / unusual items\n"
     "Manager review | review\n"
     "Client approval | client\n"
     "VAT201 submitted\n"
     "  - VAT201 submitted on eFiling\n"
     "  - Submission confirmation saved to the client file\n"
     "Payment / refund followed up\n"
     "  - Payment / refund confirmed on the SARS statement of account\n"
     "  - Client informed\n"
     "Complete"),
    # ---- Payroll: one job per pay run, due on the pay date
    ("Salaries pay run", "Payroll", "salaries", "", 25, 0, True, "", PAYRUN_SALARIES_STAGES),
    ("Wages pay run", "Payroll", "wages", "", 25, 0, True, "", PAYRUN_WAGES_STAGES),
    # ---- Payroll: one EMP201 per client per month, due the 7th of the following month
    ("EMP201 submission & payment", "Payroll", "monthly", "", 7, 1, False, "", EMP201_STAGES),
    ("EMP501 interim reconciliation", "Payroll", "months", "8", 31, 2, True, "", EMP501_STAGES),
    ("EMP501 annual reconciliation", "Payroll", "months", "2", 31, 3, True, "", EMP501_STAGES),
    # ---- Payroll: standalone EMP201 submissions (client runs their own payroll)
    ("EMP201 submission (EMP only)", "Payroll", "monthly", "", 7, 1, True, "",
     "Payroll info requested | client\n"
     "Info received\n"
     "EMP201 prepared\n"
     "  - Totals agreed to the client's payroll report\n"
     "  - PAYE, UIF and SDL checked\n"
     "Manager review | review\n"
     "EMP201 submitted\n"
     "  - EMP201 submitted on eFiling\n"
     "  - PRN and amount sent to the client\n"
     "Payment confirmed\n"
     "  - Payment confirmed on the SARS statement of account\n"
     "Complete"),
    # ---- Annual Financials: Audit engagement - opens the month after year-end, due 6 months after year-end
    ("Audit", "Annual Financials", "ye_offset", "1", 28, 5, True, "", AUDIT_STAGES),
    ("Compilation", "Annual Financials", "ye_offset", "1", 28, 5, True, "", COMPILATION_STAGES),
    ("Body corporate", "Annual Financials", "ye_offset", "1", 28, 5, True, "", BODY_CORPORATE_STAGES),
    ("Independent review", "Annual Financials", "ye_offset", "1", 28, 5, True, "", INDEPENDENT_REVIEW_STAGES),
    # Legal Practice Council: trust audit due within 6 months of year-end (last day of the 6th month)
    ("Attorneys trust", "Annual Financials", "ye_offset", "1", 31, 5, True, "", ATTORNEYS_TRUST_STAGES),
    # ---- Taxation (pipeline)
    ("Provisional tax (IRP6)", "Taxation", "ye_offset", "5,11", 31, 1, True, "",
     "Info / estimate requested | client\nEstimate prepared\nReviewed | review\nClient approved | client\n"
     "IRP6 submitted\nPayment confirmed"),
    ("Income tax return (ITR14 / ITR12)", "Taxation", "ye_offset", "6", 28, 6, True, "",
     "Info requested | client\nInfo received\nTax computation prepared\nReviewed | review\n"
     "Submitted on eFiling\nAssessment (ITA34) received\nAssessment checked - done"),
    # ---- Secretarial (pipeline) - opens on the registration anniversary, due ~30 business days later
    ("CIPC annual return", "Secretarial", "anniversary", "0", 28, 1, False, "",
     "Client notified\nDetails confirmed by client | client\nBeneficial ownership filed\nAnnual return filed & paid\n"
     "Proof sent to client"),
]


# name, description, exclusive group, recurring jobs included
SERVICES = [
    ("Accounting", "Monthly bookkeeping, reconciliations, management accounts and VAT201", "books",
     ["Monthly accounting"]),
    ("VAT submissions only", "Client keeps their own books – we prepare and submit VAT201 in their VAT months", "books",
     ["VAT201 submission (VAT only)"]),
    ("Payroll", "Salary and/or wage pay runs, EMP201 and EMP501 reconciliations", "payroll",
     ["Salaries pay run", "Wages pay run", "EMP201 submission & payment", "EMP501 interim reconciliation",
      "EMP501 annual reconciliation"]),
    ("EMP submissions only", "Client runs their own payroll – we submit EMP201 monthly and the EMP501 reconciliations",
     "payroll", ["EMP201 submission (EMP only)", "EMP501 interim reconciliation", "EMP501 annual reconciliation"]),
    ("Audit", "Annual audit of the financial statements", "afs", ["Audit"]),
    ("Compilation", "Compilation of the annual financial statements", "afs", ["Compilation"]),
    ("Body corporate", "Annual financial statements for a body corporate / HOA / NPC", "afs", ["Body corporate"]),
    ("Independent review", "Independent review of the annual financial statements", "afs", ["Independent review"]),
    # not exclusive: an attorney's practice usually also needs its own AFS engagement
    ("Attorneys trust", "Audit of an attorney's trust account (Legal Practice Council)", "", ["Attorneys trust"]),
    ("Tax", "Income tax returns and provisional tax", "", ["Income tax return (ITR14 / ITR12)", "Provisional tax (IRP6)"]),
    ("Secretarial", "CIPC annual returns and beneficial ownership", "", ["CIPC annual return"]),
]


# Stage texts that were replaced: (template name, old default text, new text). A template still on the old
# default is upgraded, with its jobs; a template a manager has edited is left alone.
STAGE_UPGRADES = [
    ("Audit", AUDIT_STAGES_V1, AUDIT_STAGES),
]


def upgrade_stage_templates() -> int:
    """Move templates (and their jobs) from an old default stage text to the new one. Stages are matched by
    position (same number of stages), checklist items by name (ignoring capitals); new items are added -
    ticked already on stages the job has passed."""
    from models import ReviewNote, parse_stages
    n = 0
    for name, old_text, new_text in STAGE_UPGRADES:
        tpl = TaskTemplate.query.filter_by(name=name).first()
        if not tpl or (tpl.stages or "").strip() != old_text.strip():
            continue
        old_defs, new_defs = parse_stages(old_text), parse_stages(new_text)
        if len(old_defs) != len(new_defs):
            continue
        rename = {o["name"]: nw["name"] for o, nw in zip(old_defs, new_defs)}
        tpl.stages = new_text
        for t in Task.query.filter_by(template_id=tpl.id).all():
            idx = next((i for i, o in enumerate(old_defs) if o["name"] == t.stage), -1)
            if t.stage:
                t.stage = rename.get(t.stage, t.stage)
            items = t.checklist
            for it in items:
                if it.get("stage") in rename:
                    it["stage"] = rename[it["stage"]]
            have = {(it.get("stage"), it["item"].lower()) for it in items}
            for si, st in enumerate(new_defs):
                for ni in st["items"]:
                    match = next((it for it in items if it.get("stage") == st["name"]
                                  and it["item"].lower() == ni["item"].lower()), None)
                    if match:
                        match["item"] = ni["item"]  # new spelling / capitals
                    elif (st["name"], ni["item"].lower()) not in have:
                        entry = {"item": ni["item"], "done": si < idx or t.status in ("completed", "not_applicable"),
                                 "stage": st["name"]}
                        if ni.get("optional"):
                            entry["optional"] = True
                        items.append(entry)
            order = {st["name"]: k for k, st in enumerate(new_defs)}
            items.sort(key=lambda it: order.get(it.get("stage"), -1))
            t.checklist = items
            for rn in ReviewNote.query.filter_by(task_id=t.id).all():
                rn.stage = rename.get(rn.stage, rn.stage)
            n += 1
    if n:
        db.session.commit()
    return n


def seed_services():
    """Create the services catalogue (idempotent) and link each service to its recurring jobs."""
    for i, (name, desc, group, jobs) in enumerate(SERVICES):
        sv = Service.query.filter_by(name=name).first()
        if not sv:
            sv = Service(name=name, description=desc, exclusive_group=group, sort_order=i)
            db.session.add(sv)
        elif group and not sv.exclusive_group:
            sv.exclusive_group = group  # e.g. annual engagements became one-per-client
        for job in jobs:
            tpl = TaskTemplate.query.filter_by(name=job).first()
            if tpl and tpl not in sv.templates:
                sv.templates.append(tpl)
    db.session.commit()


def backfill_subscriptions():
    """For databases created before services existed: sign clients up for the services they already get."""
    for client in Client.query.all():
        have = {cs.template_id for cs in client.services if cs.active}
        taken_groups = set()
        for sv in Service.query.order_by(Service.sort_order).all():
            ids = {t.id for t in sv.templates}
            if not ids or not ids & have:
                continue
            # only claim the service if its main job is allocated (shared EMP501 jobs alone don't count)
            if not (ids - {t.id for t in sv.templates if len(t.services) > 1}) & have:
                continue
            if sv.exclusive_group and sv.exclusive_group in taken_groups:
                continue
            if not ClientSubscription.query.filter_by(client_id=client.id, service_id=sv.id).first():
                db.session.add(ClientSubscription(client_id=client.id, service_id=sv.id, active=True))
            if sv.exclusive_group:
                taken_groups.add(sv.exclusive_group)
    db.session.commit()


def retire_generic_afs():
    """The placeholder 'Annual financial statements' job is replaced by the five engagements.
    Retire it wherever no client uses it any more (clients still on it keep it until moved)."""
    tpl = TaskTemplate.query.filter_by(name="Annual financial statements", active=True).first()
    if not tpl:
        return
    in_use = ClientService.query.filter_by(template_id=tpl.id, active=True).count()
    if in_use:
        return
    tpl.active = False
    sv = Service.query.filter_by(name="Annual Financials").first()
    if sv and not ClientSubscription.query.filter_by(service_id=sv.id, active=True).count():
        sv.active = False
    db.session.commit()


def upgrade_payroll():
    """Older databases had a single stage-less 'Payroll run'. Move them to salary / wage pay runs."""
    old = TaskTemplate.query.filter_by(name="Payroll run", active=True).first()
    if not old:
        return
    by_name = {t.name: t for t in TaskTemplate.query.all()}
    for name, stages in (("EMP201 submission & payment", EMP201_STAGES), ("EMP501 interim reconciliation", EMP501_STAGES),
                         ("EMP501 annual reconciliation", EMP501_STAGES)):
        t = by_name.get(name)
        if t and not t.stages:
            t.stages, t.checklist = stages, ""
            if name.startswith("EMP201"):
                t.requires_review = False
    div = Division.query.filter_by(name="Payroll").first()
    if div:
        div.board_type = "pipeline"
    for name in ("Salaries pay run", "Wages pay run"):
        if by_name.get(name):
            by_name[name].show_on_board = True
    sal = by_name.get("Salaries pay run")
    for cs in ClientService.query.filter_by(template_id=old.id, active=True).all():
        client = cs.client
        client.pay_salaries = True
        client.salary_pay_day = client.salary_pay_day or 25
        if sal and not ClientService.query.filter_by(client_id=client.id, template_id=sal.id).first():
            db.session.add(ClientService(client_id=client.id, template_id=sal.id, assignee_id=cs.assignee_id,
                                         reviewer_id=cs.reviewer_id))
        cs.active = False
    for sv in Service.query.all():
        if old in sv.templates:
            sv.templates.remove(old)
    old.active = False
    db.session.commit()


def seed_defaults():
    divs = {}
    for i, (name, desc, board) in enumerate(DIVISIONS):
        d = Division.query.filter_by(name=name).first()
        if not d:
            d = Division(name=name, description=desc, sort_order=i, board_type=board)
            db.session.add(d)
        divs[name] = d
    db.session.flush()
    for name, div, freq, months, day, off, review, checklist, stages in TEMPLATES:
        if TaskTemplate.query.filter_by(name=name).first():
            continue
        db.session.add(TaskTemplate(name=name, division_id=divs[div].id, frequency=freq, months=months,
                                    due_day=day, due_month_offset=off, requires_review=review,
                                    checklist=checklist, stages=stages, active=True,
                                    use_client_deadline=(name == "Monthly accounting"),
                                    show_on_board=TaskTemplate.default_show_on_board(freq, months)))
    db.session.commit()
    seed_services()


def _demo_budget(job: str, rnd) -> float:
    """Typical budget hours per job for the demo data."""
    if job == "Monthly accounting":
        return rnd.choice([2, 3, 4, 6, 8, 10.75, 12])
    if job in ("Audit", "Compilation", "Independent review", "Body corporate", "Attorneys trust"):
        return round(rnd.uniform(8, 60) * 4) / 4
    return {"VAT201 submission (VAT only)": 1.5, "Salaries pay run": 1.5, "Wages pay run": 1.0,
            "EMP201 submission & payment": 0.5, "EMP201 submission (EMP only)": 0.75,
            "EMP501 interim reconciliation": 2.0, "EMP501 annual reconciliation": 3.0,
            "Income tax return (ITR14 / ITR12)": 3.0, "Provisional tax (IRP6)": 1.5,
            "CIPC annual return": 0.5}.get(job, 2.0)


def seed_demo(today):
    """Fake staff, clients and 12 months of history so the dashboards have something to show."""
    rnd = random.Random(42)
    divs = {d.name: d for d in Division.query.all()}
    staff_spec = [
        ("Thandi Mokoena", "manager", "Accounting"),
        ("Pieter van Wyk", "staff", "Accounting"),
        ("Aisha Patel", "staff", "Accounting"),
        ("Sipho Dlamini", "manager", "Payroll"),
        ("Lerato Nkosi", "staff", "Payroll"),
        ("Johan Botha", "manager", "Taxation"),
        ("Naledi Khumalo", "staff", "Taxation"),
        ("Megan Smith", "manager", "Annual Financials"),
        ("Kabelo Molefe", "staff", "Annual Financials"),
        ("Zanele Mthembu", "staff", "Secretarial"),
        ("Riaan Venter", "partner", None),
        ("Lindiwe Zulu", "partner", None),
    ]
    staff = {}
    for name, role, div in staff_spec:
        email = name.lower().replace(" ", ".") + "@example.com"
        u = User.query.filter_by(email=email).first() or User(email=email, name=name, role=role)
        u.division_id = divs[div].id if div else None
        db.session.add(u)
        staff[name] = u
    db.session.flush()
    for name, role, div in staff_spec:
        if role == "manager":
            divs[div].head_id = staff[name].id
    # A partner who also runs a department (sees "My clients" by default, can switch to the department)
    divs["Accounting"].head_id = staff["Lindiwe Zulu"].id

    by_div = {}
    partners = [staff[n] for n, r, _ in staff_spec if r == "partner"]
    for name, role, div in staff_spec:
        if not div:
            continue
        by_div.setdefault(div, {"staff": [], "manager": None})
        if role == "manager":
            by_div[div]["manager"] = staff[name]
        else:
            by_div[div]["staff"].append(staff[name])

    client_names = [
        ("Acacia Logistics (Pty) Ltd", 2), ("Baobab Bakeries CC", 2), ("Cape Coastal Properties", 6),
        ("Drakensberg Outdoor Gear", 2), ("Eland Engineering (Pty) Ltd", 9), ("Fynbos Organics", 2),
        ("Gauteng Medical Suppliers", 12), ("Highveld Motors", 2), ("Indaba Consulting", 3),
        ("Jacaranda Interiors", 2), ("Karoo Farm Holdings", 8), ("Lowveld Citrus Exporters", 2),
        ("Mopane Media", 2), ("Ndlovu Construction", 2),
    ]
    DEMO_ENTITY = {2: "Trust", 5: "Sole proprietor", 8: "Individual", 10: "Trust"}
    templates = TaskTemplate.query.all()
    clients = []
    for i, (cname, ye) in enumerate(client_names):
        code = f"C{i + 1:03d}"
        c = Client.query.filter_by(code=code).first()
        if c:
            clients.append(c)
            continue
        c = Client(name=cname, code=code, year_end_month=ye, anniversary_month=rnd.randint(1, 12), entity_type=DEMO_ENTITY.get(i, "Close Corporation" if cname.endswith(" CC") else "Company"),
                   tax_number=f"9{rnd.randint(100000000, 999999999)}",
                   vat_number=f"4{rnd.randint(100000000, 999999999)}", active=True,
                   partner_id=partners[i % len(partners)].id, deadline_day=(15, 25)[i % 2],
                   vat_category=["B", "A", "C", "B", "", "A", "B", "E"][i % 8])
        db.session.add(c)
        db.session.flush()
        books = "VAT submissions only" if i in (3, 11) else "Accounting"
        payroll = None if i % 3 == 2 else ("EMP submissions only" if i in (4, 10) else "Payroll")
        if books == "VAT submissions only" and not c.vat_category:
            c.vat_category = "B"
        if payroll == "Payroll":
            # most pay monthly salaries; some also (or only) pay weekly or bi-weekly wages
            c.pay_salaries = i not in (7,)
            c.salary_pay_day = (25, 25, 28, 25, 20)[i % 5]
            if i in (0, 7, 12):
                c.wages_frequency, c.wages_weekday = "weekly", 4
            elif i in (6, 13):
                c.wages_frequency, c.wages_weekday, c.wages_anchor = "biweekly", 4, date(2026, 1, 9)
        wanted = [books, payroll, ["Audit", "Compilation", "Independent review", "Compilation", "Body corporate"][i % 5], "Tax", "Secretarial"]
        if i == 8:  # a law firm: its own AFS plus the trust account audit
            wanted.append("Attorneys trust")
        added = set()
        acc_trainee = rnd.choice(by_div["Accounting"]["staff"])
        acc_manager = by_div["Accounting"]["manager"]
        # payroll: mostly the same trainee as accounting, some go to the payroll trainee; accounting manager reviews
        pay_trainee = acc_trainee if rnd.random() < 0.7 else rnd.choice(by_div["Payroll"]["staff"])
        for sv in Service.query.filter(Service.name.in_([w for w in wanted if w])).all():
            db.session.add(ClientSubscription(client_id=c.id, service_id=sv.id))
            for tpl in sv.templates:
                if tpl.id in added:
                    continue
                added.add(tpl.id)
                team = by_div[tpl.division.name]
                freq = "monthly"
                assignee, reviewer = rnd.choice(team["staff"]), team["manager"]
                if tpl.division.name == "Accounting":
                    assignee, reviewer = acc_trainee, acc_manager
                elif tpl.division.name == "Payroll":
                    assignee, reviewer = pay_trainee, acc_manager
                db.session.add(ClientService(client_id=c.id, template_id=tpl.id, frequency=freq,
                                             budget_hours=_demo_budget(tpl.name, rnd),
                                             assignee_id=assignee.id,
                                             reviewer_id=reviewer.id if (reviewer and tpl.requires_review) else None))
        clients.append(c)
    db.session.commit()

    # generate the last 12 months + current, then simulate progress
    periods = []
    for back in range(12, -1, -1):
        y, m = add_months(today.year, today.month, -back)
        p = f"{y:04d}-{m:02d}"
        generate_tasks_for_period(p)
        periods.append(p)

    for t in Task.query.filter(Task.period.in_(periods)).all():
        if t.updates:
            continue
        due = t.due_date
        if due and due < today - timedelta(days=45):
            status = "completed"
        elif due and due < today - timedelta(days=3):
            r = rnd.random()
            status = "completed" if r < 0.86 else ("review" if r < 0.92 else "awaiting_client" if r < 0.96 else "in_progress")
        elif t.period == periods[-1]:
            r = rnd.random()
            status = ("completed" if r < 0.3 else "review" if r < 0.42 else "in_progress" if r < 0.62
                      else "awaiting_client" if r < 0.72 else "not_started")
        else:
            r = rnd.random()
            status = "completed" if r < 0.5 else "in_progress" if r < 0.8 else "not_started"
        if status == "not_started":
            continue
        actor = t.assignee
        base = datetime.combine(due or today, datetime.min.time()) - timedelta(days=rnd.randint(2, 12))
        base = min(base, datetime.combine(today, datetime.min.time()) - timedelta(hours=rnd.randint(1, 72)))
        db.session.add(TaskUpdate(task_id=t.id, user_id=actor.id if actor else None, old_status="not_started",
                                  new_status="in_progress", comment="", created_at=base))
        if status == "awaiting_client":
            db.session.add(TaskUpdate(task_id=t.id, user_id=actor.id if actor else None, old_status="in_progress",
                                      new_status="awaiting_client", created_at=base + timedelta(hours=5),
                                      comment=rnd.choice(["Waiting for bank statements",
                                                          "Supplier invoices outstanding",
                                                          "Need payroll changes for the month",
                                                          "Client to approve estimate"])))
        if status in ("review", "completed"):
            db.session.add(TaskUpdate(task_id=t.id, user_id=actor.id if actor else None, old_status="in_progress",
                                      new_status="review", comment="Ready for review",
                                      created_at=min(base + timedelta(days=1), datetime.utcnow() - timedelta(hours=2))))
        if status == "completed":
            late = rnd.random() < 0.12
            done_at = datetime.combine(due, datetime.min.time()) + (timedelta(days=rnd.randint(1, 5)) if late else -timedelta(days=rnd.randint(0, 2))) if due else base
            done_at = min(done_at, datetime.combine(today, datetime.min.time()))
            done_at = max(done_at, base + timedelta(days=1, hours=2))
            done_at = min(done_at, datetime.utcnow() - timedelta(hours=1))
            db.session.add(TaskUpdate(task_id=t.id, user_id=t.reviewer_id, old_status="review",
                                      new_status="completed", comment="Reviewed and signed off",
                                      created_at=done_at))
            t.completed_at, t.completed_by_id = done_at, t.reviewer_id
            t.checklist = [{**i, "done": True} for i in t.checklist]
        t.status = status
        defs = t.stage_defs
        if defs:
            if status == "completed":
                t.stage = defs[-1]["name"]
            else:
                if status == "review":
                    pool = [i for i, d in enumerate(defs[:-1]) if d["kind"] in ("review", "partner")]
                elif status == "awaiting_client":
                    pool = [i for i, d in enumerate(defs[:-1]) if d["kind"] == "client"]
                else:
                    pool = [i for i, d in enumerate(defs[:-1]) if d["kind"] in ("", "vat")]
                pool = [i for i in pool if t.stage_applies(i)]
                idx = rnd.choice(pool or [0])
                t.stage = defs[idx]["name"]
                # tick the checklists of the stages already passed
                passed = {d["name"] for d in defs[:idx]}
                t.checklist = [{**c, "done": c.get("stage") in passed or (c.get("stage") is None and rnd.random() < .5)}
                               for c in t.checklist]
                # some jobs at a review stage were sent back with review notes
                if defs[idx]["kind"] in ("review", "partner") and rnd.random() < 0.45:
                    reviewer = t.reviewer if defs[idx]["kind"] == "review" else t.partner
                    sample = rnd.sample(REVIEW_NOTE_SAMPLES, 2)
                    for k, text in enumerate(sample):
                        n = ReviewNote(task_id=t.id, stage=defs[idx]["name"], round=1, text=text,
                                       raised_by_id=reviewer.id if reviewer else None,
                                       created_at=datetime.utcnow() - timedelta(days=2))
                        if k == 0 and rnd.random() < 0.6:
                            n.response, n.cleared_at, n.cleared_by_id = "Corrected and re-reconciled", datetime.utcnow() - timedelta(days=1), t.assignee_id
                        db.session.add(n)
                    t.returned = True
                t.status = status_for_stage(defs, idx, t.returned)
    # pipeline jobs that were never touched stay 'Not started' (stage None)
    db.session.commit()


def seed_demo_whiteboard(today):
    """Sample data for the planning features: trainee settings, annual planning, a few weeks of whiteboard,
    stage comments with attachments, and a reminder log."""
    rnd = random.Random(7)
    _demo_trainee_settings()
    _demo_annual_planning(today, rnd)
    _demo_whiteboard_weeks(today, rnd)
    _demo_comments_and_files(today, rnd)
    _demo_reminder_log(today, rnd)


def _demo_trainee_settings():
    """Vary the whiteboard settings per trainee, like the firm's Trainees tab."""
    presets = {
        "aisha.patel@example.com": dict(wb_hours_week=43, wb_timing="due", wb_lead_15=1, wb_lead_other=0),
        "pieter.van.wyk@example.com": dict(wb_hours_week=40, wb_timing="spread"),
        "kabelo.molefe@example.com": dict(wb_hours_week=40, wb_review_hours=2.5, wb_lead_15=1, wb_lead_other=1),
        "lerato.nkosi@example.com": dict(wb_hours_week=40, wb_timing="due", wb_lead_15=0),
        "naledi.khumalo@example.com": dict(wb_hours_week=40, wb_unbillable_hours=2),
    }
    for email, vals in presets.items():
        u = User.query.filter_by(email=email).first()
        if u:
            for k, v in vals.items():
                setattr(u, k, v)
    db.session.commit()


def _demo_annual_planning(today, rnd):
    """Plan open and upcoming annual engagements into the coming months; leave some unplanned."""
    from services import planning_items, plan_engagement

    manager = User.query.filter_by(email="megan.smith@example.com").first()
    trainees = User.query.filter(User.email.in_(["kabelo.molefe@example.com", "aisha.patel@example.com",
                                                 "naledi.khumalo@example.com"])).all()
    manager.view_scope = "all"
    items = planning_items(manager, today, months=4)
    for i, it in enumerate(items):
        if i % 2 == 1:
            continue  # leave about half for the planner to drag into a month
        y, m = add_months(today.year, today.month, min(i % 4, 2))
        plan_engagement(manager, task_id=it.task.id if it.task else None,
                        service_id=None if it.task else it.service.id, period=None if it.task else it.period,
                        planned_month=f"{y:04d}-{m:02d}",
                        assignee_id=(it.assignee.id if it.assignee and rnd.random() < 0.6 else rnd.choice(trainees).id),
                        reviewer_id=manager.id)
    db.session.commit()


def _demo_whiteboard_weeks(today, rnd):
    """Fill in the last two weeks (with statuses and reasons), this week, and part of next week."""
    from models import WB_REASONS, WhiteboardEntry, week_ending
    from services import wb_trainee_week, wb_trainees

    this_week = week_ending(today)
    for offset in (-2, -1, 0, 1):
        week = this_week + timedelta(weeks=offset)
        for u in wb_trainees():
            block = wb_trainee_week(u, week)
            for sec in ("accounting", "payroll", "annual"):
                for r in block["sections"][sec]:
                    if r["grey"] or not r["task"]:
                        continue
                    if offset == 1 and rnd.random() < 0.5:
                        continue  # next week only part-planned
                    if not (r["suggested"] or rnd.random() < 0.5):
                        continue
                    hrs = r["suggested"] or rnd.choice([1, 2, 3, 4, 6, 8])
                    status = reason = note = ""
                    if offset < 0:
                        status = rnd.choice(["Done", "Done", "Done", "Carried forward", "Move to next week",
                                             "Client not attended to"])
                        if status != "Done":
                            reason = rnd.choice(WB_REASONS)
                            note = rnd.choice(["Waiting for bank statements", "Review notes took longer",
                                               "Client only sent info on Thursday", "Urgent SARS query came in"])
                    elif offset == 0:
                        status = rnd.choice(["", "", "Done", "Carried forward"])
                    db.session.add(WhiteboardEntry(week_end=week, user_id=u.id, task_id=r["task"].id,
                                                   client_id=r["task"].client_id, section=sec, kind="job",
                                                   planned_hours=round(hrs, 2), status=status, reason=reason, note=note))
            if rnd.random() < 0.35:
                db.session.add(WhiteboardEntry(week_end=week, user_id=u.id, section="other", kind="leave",
                                               label=rnd.choice(["Annual leave", "Study leave", "Sick leave"]),
                                               planned_hours=rnd.choice([4, 8, 16])))
            if offset <= 0 and rnd.random() < 0.4:
                db.session.add(WhiteboardEntry(week_end=week, user_id=u.id, section="payroll", kind="spare",
                                               label="EMP201 submissions", planned_hours=1.5,
                                               status="Done" if offset < 0 else ""))
            db.session.commit()


DEMO_EMAIL = """From: Payroll Contact <payroll@client.example.com>
To: Payroll <payroll@practice.example.com>
Subject: Payroll changes for this month
Date: {date}

Hi,

Please note the following changes for this month's payroll:
- J. Smith: 6 hours overtime at 1.5x
- New employee T. Ndlovu starts on the 15th (contract attached separately)
- M. Daniels: 2 days unpaid leave

Thanks!
"""


def _demo_pdf(lines: list[str]) -> bytes:
    """A small one-page PDF (no extra libraries needed)."""
    text = "BT /F1 12 Tf 50 780 Td 16 TL " + " ".join(
        "(" + ln.replace("\\", "").replace("(", "[").replace(")", "]") + ") '" for ln in lines) + " ET"
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(text)} >>\nstream\n{text}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = "%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out.encode()))
        out += f"{i} 0 obj\n{o}\nendobj\n"
    xref = len(out.encode())
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010d} 00000 n \n" for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    return out.encode()


def _demo_comments_and_files(today, rnd):
    """Stage comments from trainees, managers and partners, with sample attachments."""
    import io
    import os

    from flask import current_app
    from werkzeug.datastructures import FileStorage

    from models import Attachment
    from storage import save as storage_save

    upload_dir = os.path.join(current_app.instance_path, "uploads")
    jobs = (Task.query.filter(Task.status.in_(["in_progress", "awaiting_client", "review"]), Task.stage.isnot(None),
                              Task.assignee_id.isnot(None)).order_by(Task.due_date.desc()).limit(40).all())
    trainee_lines = ["Started on this, waiting for two bank statements.", "Recon done – one difference to follow up.",
                     "Client confirmed the changes telephonically.", "Draft saved, sending for review today."]
    manager_lines = ["Please check the loan account before you send it on.", "Looks good, just add the VAT recon.",
                     "Remember the client's year-end journals from last year."]
    for i, t in enumerate(jobs):
        defs = t.stage_defs
        idx = max(0, t.stage_index)
        stage = defs[idx]["name"] if defs else None
        when = datetime.utcnow() - timedelta(days=rnd.randint(1, 6), hours=rnd.randint(1, 8))
        u = TaskUpdate(task_id=t.id, user_id=t.assignee_id, stage=stage, comment=rnd.choice(trainee_lines),
                       created_at=when)
        db.session.add(u)
        if t.reviewer_id and i % 2 == 0:
            db.session.add(TaskUpdate(task_id=t.id, user_id=t.reviewer_id, stage=stage,
                                      comment=rnd.choice(manager_lines), created_at=when + timedelta(hours=3)))
        db.session.flush()
        # attachments on client stages: the client's email (payroll) or a bank statement (accounting)
        client_stage = next((s["name"] for s in defs if s["kind"] == "client"), None)
        if client_stage and i % 3 == 0:
            if t.division and t.division.name == "Payroll":
                name, data = "Payroll changes from client.eml", DEMO_EMAIL.format(date=when.strftime("%a, %d %b %Y")).encode()
            else:
                name, data = "Bank statement.pdf", _demo_pdf([
                    f"{t.client.name if t.client else 'Client'} - Bank statement (sample)",
                    f"Period: {t.period}", "", "Opening balance      R 125 430.12",
                    "Deposits             R  84 210.00", "Payments             R  97 655.40",
                    "Closing balance      R 111 984.72"])
            cu = TaskUpdate(task_id=t.id, user_id=t.assignee_id, stage=client_stage, created_at=when,
                            comment="Info from the client attached.")
            db.session.add(cu); db.session.flush()
            stored, size, ctype = storage_save(FileStorage(io.BytesIO(data), filename=name), upload_dir)
            db.session.add(Attachment(task_id=t.id, update_id=cu.id, filename=name, stored_name=stored, size=size,
                                      content_type=ctype, uploaded_by_id=t.assignee_id, created_at=when))
    db.session.commit()


def _demo_reminder_log(today, rnd):
    """A few reminders as if the daily job had run (logged only - no email is configured in the demo)."""
    from models import ReminderLog

    jobs = Task.query.filter(Task.assignee_id.isnot(None), Task.due_date >= today - timedelta(days=10),
                             Task.due_date <= today + timedelta(days=2)).limit(12).all()
    for t in jobs:
        db.session.add(ReminderLog(user_id=t.assignee_id, task_id=t.id, due_date=t.due_date, delivered=False,
                                   error="Email not configured (MAIL_SERVER not set) – logged only",
                                   sent_at=datetime.combine(t.due_date - timedelta(days=2), datetime.min.time())))
    db.session.commit()

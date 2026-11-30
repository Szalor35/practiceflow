"""Default divisions and recurring tasks (South African compliance calendar) + optional demo data.

The due dates below are sensible defaults - check them against the current SARS / CIPC
calendar and adjust in the app under "Recurring tasks".
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta

from models import (
    Client,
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
from services import generate_tasks_for_period

# name, description, board type
DIVISIONS = [
    ("Accounting", "Bookkeeping, bank reconciliations, management accounts and VAT201", "monthly"),
    ("Payroll", "Payroll runs, EMP201 and EMP501 reconciliations", "monthly"),
    ("Annual Financials", "Annual financial statements, from year-end info request to signed AFS", "pipeline"),
    ("Taxation", "Annual income tax returns and provisional tax", "pipeline"),
    ("Secretarial", "CIPC annual returns and beneficial ownership", "pipeline"),
]

# name, workflow, frequency, months, due_day, due_month_offset, review, checklist, stages
# Stages: one per line; "| client" = waiting on the client, "| review" = with the reviewer;
# the last stage means the job is done.
TEMPLATES = [
    # ---- Accounting (monthly)
    ("Bank reconciliations", "Accounting", "monthly", "", 10, 1, True,
     "Obtain bank statements\nCapture/import transactions\nReconcile to statement balance\nInvestigate unreconciled items", ""),
    ("Debtors & creditors reconciliation", "Accounting", "monthly", "", 15, 1, True,
     "Age analysis reviewed\nSupplier statements reconciled\nQueries sent to client", ""),
    ("Monthly management accounts", "Accounting", "monthly", "", 20, 1, True,
     "Journals posted\nTrial balance reviewed\nManagement pack prepared\nSent to client", ""),
    ("VAT201 return (bi-monthly)", "Accounting", "months", "2,4,6,8,10,12", 25, 1, True,
     "Input/output VAT reconciled to ledger\nVAT201 prepared\nSubmitted on eFiling\nPayment / refund followed up", ""),
    # ---- Payroll (monthly)
    ("Payroll run", "Payroll", "monthly", "", 25, 0, True,
     "Changes & leave captured\nPayroll reviewed\nPayslips issued\nEFT file / payments released", ""),
    ("EMP201 submission & payment", "Payroll", "monthly", "", 7, 1, True,
     "EMP201 prepared\nSubmitted on eFiling\nPayment made with correct PRN\nProof filed", ""),
    ("EMP501 interim reconciliation", "Payroll", "months", "8", 31, 2, True,
     "IRP5/IT3(a) reconciled\nSubmitted via e@syFile\nDifferences resolved", ""),
    ("EMP501 annual reconciliation", "Payroll", "months", "2", 31, 3, True,
     "IRP5/IT3(a) certificates generated\nSubmitted via e@syFile\nCertificates issued to employees", ""),
    # ---- Annual Financials (pipeline) - opens the month after year-end, due 6 months after year-end
    ("Annual financial statements", "Annual Financials", "ye_offset", "1", 28, 5, True, "",
     "Year-end info requested | client\nInfo received\nTrial balance finalised\nAFS drafted\nManager review | review\n"
     "Partner review | review\nSent to client for approval | client\nSigned & issued"),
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
                                    show_on_board=TaskTemplate.default_show_on_board(freq, months)))
    db.session.commit()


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
    ]
    staff = {}
    for name, role, div in staff_spec:
        email = name.lower().replace(" ", ".") + "@example.com"
        u = User.query.filter_by(email=email).first() or User(email=email, name=name, role=role)
        u.division_id = divs[div].id
        db.session.add(u)
        staff[name] = u
    db.session.flush()
    for name, role, div in staff_spec:
        if role == "manager":
            divs[div].head_id = staff[name].id

    by_div = {}
    for name, role, div in staff_spec:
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
    templates = TaskTemplate.query.all()
    clients = []
    for i, (cname, ye) in enumerate(client_names):
        code = f"C{i + 1:03d}"
        c = Client.query.filter_by(code=code).first()
        if c:
            clients.append(c)
            continue
        c = Client(name=cname, code=code, year_end_month=ye, anniversary_month=rnd.randint(1, 12), entity_type="Company",
                   tax_number=f"9{rnd.randint(100000000, 999999999)}",
                   vat_number=f"4{rnd.randint(100000000, 999999999)}", active=True,
                   partner_id=by_div["Accounting"]["manager"].id)
        db.session.add(c)
        db.session.flush()
        for tpl in templates:
            if tpl.division.name == "Payroll" and i % 3 == 2:
                continue
            if tpl.name.startswith("VAT") and i % 4 == 3:
                continue
            team = by_div[tpl.division.name]
            db.session.add(ClientService(client_id=c.id, template_id=tpl.id,
                                         assignee_id=rnd.choice(team["staff"]).id,
                                         reviewer_id=team["manager"].id if team["manager"] else None))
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
            status = "completed" if rnd.random() < 0.985 else "awaiting_client"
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
                    pool = [i for i, d in enumerate(defs[:-1]) if d["kind"] == "review"]
                elif status == "awaiting_client":
                    pool = [i for i, d in enumerate(defs[:-1]) if d["kind"] == "client"]
                else:
                    pool = [i for i, d in enumerate(defs[:-1]) if not d["kind"]]
                idx = rnd.choice(pool or [0])
                t.stage = defs[idx]["name"]
                t.status = status_for_stage(defs, idx)
    # pipeline jobs that were never touched stay 'Not started' (stage None)
    db.session.commit()

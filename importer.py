"""Reads the filled-in import workbook, validates every row and applies it (staff, clients, services)."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime

from openpyxl import load_workbook

from import_template import CLIENT_COLS, MONTHS, SERVICE_COLS, STAFF_COLS, VAT_CHOICES, WEEKDAY_CHOICES
from models import (
    normalize_entity_type,
    Client,
    ClientService,
    ClientSubscription,
    Division,
    Service,
    TaskTemplate,
    TaskUpdate,
    User,
    db,
)

ROLE_MAP = {"trainee": "staff", "staff": "staff", "manager": "manager", "partner": "partner", "admin": "admin"}
VAT_MAP = {"not registered": "", "monthly": "C", "two-monthly (jan, mar, may...)": "A",
           "two-monthly (feb, apr, jun...)": "B", "six-monthly (feb & aug)": "D", "annually": "E",
           "a": "A", "b": "B", "c": "C", "d": "D", "e": "E", "": ""}


def _s(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def _is_example(v) -> bool:
    return _s(v).lower().startswith("example")


def _yes(v, default=None):
    t = _s(v).lower()
    if t in ("yes", "y", "true", "1"):
        return True
    if t in ("no", "n", "false", "0"):
        return False
    return default


def _month(v):
    t = _s(v)
    if not t:
        return None
    if t.isdigit() and 1 <= int(t) <= 12:
        return int(t)
    for i, m in enumerate(MONTHS, 1):
        if t.lower() in (m.lower(), m[:3].lower()):
            return i
    raise ValueError(f"“{t}” is not a month")


def _num(v, what):
    t = _s(v).replace(",", ".")
    if not t:
        return None
    try:
        return float(t)
    except ValueError:
        raise ValueError(f"{what} “{t}” is not a number")


def _date(v):
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(_s(v)[:10])
    except ValueError:
        raise ValueError(f"“{_s(v)}” is not a date (use yyyy-mm-dd)")


def _rows(ws, cols):
    """Yield (excel row number, {header: value}) for non-empty, non-example rows."""
    heads = [h for h, *_ in cols]
    for r, values in enumerate(ws.iter_rows(min_row=2, max_col=len(cols), values_only=True), 2):
        if not values or all(_s(v) == "" for v in values):
            continue
        if _is_example(values[0]):
            continue
        yield r, dict(zip(heads, values))


class ImportResult:
    def __init__(self):
        self.errors = []    # (tab, row, message)
        self.warnings = []
        self.staff, self.clients, self.services = [], [], []
        self.counts = defaultdict(int)

    def err(self, tab, row, msg):
        self.errors.append((tab, row, msg))

    def warn(self, tab, row, msg):
        self.warnings.append((tab, row, msg))

    @property
    def ok(self):
        return not self.errors


def parse(path, allowed_domains=()) -> ImportResult:
    res = ImportResult()
    try:
        wb = load_workbook(path, data_only=True)
    except Exception:  # noqa: BLE001
        res.err("File", 0, "This isn't an Excel file the importer can read. Download the template and fill that in.")
        return res
    for tab in ("Staff", "Clients", "Services"):
        if tab not in wb.sheetnames:
            res.err("File", 0, f"The “{tab}” tab is missing – use the import template.")
    if res.errors:
        return res

    existing_users = {u.email.lower(): u for u in User.query.all()}
    existing_clients = {c.code: c for c in Client.query.all() if c.code}
    divisions = {d.name.lower(): d for d in Division.query.all()}
    services = {s.name.lower(): s for s in Service.query.filter_by(active=True)}
    templates = {t.name.lower(): t for t in TaskTemplate.query.filter_by(active=True)}

    # ---- Staff
    staff_emails = set()
    for r, row in _rows(wb["Staff"], STAFF_COLS):
        email = _s(row["Email"]).lower()
        if "@" not in email:
            res.err("Staff", r, "Email is missing or not an email address.")
            continue
        if email in staff_emails:
            res.err("Staff", r, f"{email} appears more than once.")
            continue
        if allowed_domains and email.rsplit("@", 1)[-1] not in allowed_domains:
            res.warn("Staff", r, f"{email} is not on an allowed sign-in domain ({', '.join(allowed_domains)}) – they won't be able to sign in.")
        role = ROLE_MAP.get(_s(row["Role"]).lower())
        if not role:
            res.err("Staff", r, f"Role “{_s(row['Role'])}” must be Trainee, Manager, Partner or Admin.")
            continue
        dept = _s(row["Department"])
        if dept and dept.lower() not in divisions:
            res.err("Staff", r, f"Department “{dept}” doesn't exist.")
            continue
        try:
            vals = dict(
                email=email, name=_s(row["Name"]), role=role, division=divisions.get(dept.lower()) if dept else None,
                wb_planned=_yes(row["Planned on whiteboard"]), wb_hours_week=_num(row["Hours per week"], "Hours per week"),
                wb_timing="spread" if "spread" in _s(row["Accounting timing"]).lower() else ("due" if _s(row["Accounting timing"]) else None),
                wb_lead_15=_num(row["Lead weeks - due 15th"], "Lead weeks"), wb_lead_other=_num(row["Lead weeks - other due days"], "Lead weeks"),
                wb_review_hours=_num(row["Standing review hrs / week"], "Review hours"),
                wb_unbillable_hours=_num(row["Unbillable hrs / week"], "Unbillable hours"))
        except ValueError as exc:
            res.err("Staff", r, str(exc))
            continue
        if not vals["name"]:
            res.err("Staff", r, "Name is required.")
            continue
        staff_emails.add(email)
        res.staff.append((r, vals))
        res.counts["staff_new" if email not in existing_users else "staff_updated"] += 1
    known_people = set(existing_users) | staff_emails
    role_of = {e: u.role for e, u in existing_users.items()}
    role_of.update({v["email"]: v["role"] for _, v in res.staff})

    # ---- Clients
    codes = set()
    for r, row in _rows(wb["Clients"], CLIENT_COLS):
        code, name = _s(row["Client code"]), _s(row["Client name"])
        if not code or not name:
            res.err("Clients", r, "Client code and client name are required.")
            continue
        if code in codes:
            res.err("Clients", r, f"Client code {code} appears more than once.")
            continue
        try:
            ye = _month(row["Financial year-end month"])
            anniv = _month(row["CIPC anniversary month"])
            deadline = _num(row["Monthly deadline"], "Monthly deadline")
            salary_day = _num(row["Salary pay day"], "Salary pay day")
            anchor = _date(row["Bi-weekly: one pay date"])
        except ValueError as exc:
            res.err("Clients", r, str(exc))
            continue
        if not ye:
            res.err("Clients", r, "Financial year-end month is required.")
            continue
        if deadline not in (15, 25):
            res.err("Clients", r, "Monthly deadline must be 15 or 25.")
            continue
        vat_text = _s(row["VAT submissions"]).lower()
        if vat_text.replace("…", "...") not in VAT_MAP:
            res.err("Clients", r, f"VAT submissions “{_s(row['VAT submissions'])}” isn't one of: {', '.join(VAT_CHOICES)}.")
            continue
        partner = _s(row["Responsible partner (email)"]).lower()
        if partner and partner not in known_people:
            res.err("Clients", r, f"Partner {partner} isn't on the Staff tab or in AddFlo.")
            continue
        if partner and role_of.get(partner) not in ("partner", "admin"):
            res.warn("Clients", r, f"{partner} isn't a Partner – they can still be set, but only a partner signs off the partner review.")
        wages = _s(row["Payroll: wages"]).lower()
        wages = {"weekly": "weekly", "bi-weekly": "biweekly", "biweekly": "biweekly", "fortnightly": "biweekly"}.get(wages, "")
        wd_text = _s(row["Wages pay day"]).capitalize()
        if wages and wd_text and wd_text not in WEEKDAY_CHOICES:
            res.err("Clients", r, f"Wages pay day “{wd_text}” must be a weekday.")
            continue
        if wages == "biweekly" and not anchor:
            res.err("Clients", r, "Bi-weekly wages need one known pay date.")
            continue
        codes.add(code)
        res.clients.append((r, dict(
            code=code, name=name, entity_type=normalize_entity_type(row["Entity type"]) or "Company",
            registration_number=_s(row["Registration no."]), tax_number=_s(row["Income tax no."]),
            vat_number=_s(row["VAT no."]), paye_number=_s(row["PAYE ref."]), year_end_month=ye,
            anniversary_month=anniv, deadline_day=int(deadline), vat_category=VAT_MAP[vat_text.replace("…", "...")],
            partner_email=partner, contact_name=_s(row["Contact person"]), contact_email=_s(row["Contact email"]),
            pay_salaries=_yes(row["Payroll: monthly salaries"], False), salary_pay_day=int(salary_day) if salary_day else None,
            wages_frequency=wages, wages_weekday=WEEKDAY_CHOICES.index(wd_text) if wages and wd_text else (4 if wages else None),
            wages_anchor=anchor, active=_yes(row["Active"], True), notes=_s(row["Notes"]))))
        res.counts["clients_new" if code not in existing_clients else "clients_updated"] += 1
    known_codes = codes | set(existing_clients)
    client_rows = {v["code"]: v for _, v in res.clients}

    # ---- Services
    per_client = defaultdict(list)
    for r, row in _rows(wb["Services"], SERVICE_COLS):
        code, sname = _s(row["Client code"]), _s(row["Service"])
        if not code or not sname:
            res.err("Services", r, "Client code and service are required.")
            continue
        if code not in known_codes:
            res.err("Services", r, f"Client code {code} isn't on the Clients tab or in AddFlo.")
            continue
        sv = services.get(sname.lower())
        if not sv:
            res.err("Services", r, f"Service “{sname}” doesn't exist (see the Lists tab).")
            continue
        job = _s(row["Job (optional)"])
        tpl = None
        if job:
            tpl = templates.get(job.lower())
            if not tpl or tpl not in sv.templates:
                res.err("Services", r, f"“{job}” isn't a job of the {sv.name} service.")
                continue
        trainee, manager = _s(row["Trainee (email)"]).lower(), _s(row["Manager (email)"]).lower()
        for who, label in ((trainee, "Trainee"), (manager, "Manager")):
            if who and who not in known_people:
                res.err("Services", r, f"{label} {who} isn't on the Staff tab or in AddFlo.")
                break
        else:
            try:
                budget = _num(row["Budget hours"], "Budget hours")
            except ValueError as exc:
                res.err("Services", r, str(exc))
                continue
            per_client[code].append((r, dict(service=sv, template=tpl, trainee=trainee, manager=manager, budget=budget)))
    for code, rows in per_client.items():
        groups = {}
        for r, s in rows:
            g = s["service"].exclusive_group
            if g and g in groups and groups[g] != s["service"].name:
                res.err("Services", r, f"{code}: “{s['service'].name}” and “{groups[g]}” can't both be selected.")
            groups.setdefault(g, s["service"].name) if g else None
        names = {s["service"].name for _, s in rows}
        if any(t.frequency in ("salaries", "wages") for _, s in rows for t in s["service"].templates):
            c = client_rows.get(code)
            if c is not None and not c["pay_salaries"] and not c["wages_frequency"]:
                res.err("Services", rows[0][0], f"{code} has Payroll but no monthly salaries or wages on the Clients tab.")
        res.services.append((code, rows))
        res.counts["clients_with_services"] += 1
        res.counts["service_rows"] += len(rows)
        res.counts["services"] += len(names)
    return res


def apply(res: ImportResult, by_user) -> dict:
    """Write a validated import to the database. Returns counts; the caller commits."""
    users = {u.email.lower(): u for u in User.query.all()}
    for _, v in res.staff:
        u = users.get(v["email"])
        if u is None:
            u = User(email=v["email"], name=v["name"], role=v["role"])
            db.session.add(u)
            users[v["email"]] = u
        u.name, u.role = v["name"], v["role"]
        if v["division"] is not None:
            u.division_id = v["division"].id
        for k in ("wb_planned", "wb_hours_week", "wb_timing", "wb_review_hours", "wb_unbillable_hours"):
            if v[k] is not None:
                setattr(u, k, v[k])
        for k in ("wb_lead_15", "wb_lead_other"):
            if v[k] is not None:
                setattr(u, k, int(v[k]))
    db.session.flush()

    clients = {c.code: c for c in Client.query.all() if c.code}
    for _, v in res.clients:
        c = clients.get(v["code"])
        if c is None:
            c = Client(code=v["code"])
            db.session.add(c)
            clients[v["code"]] = c
        partner = users.get(v["partner_email"]) if v["partner_email"] else None
        for k in ("name", "entity_type", "registration_number", "tax_number", "vat_number", "paye_number",
                  "year_end_month", "anniversary_month", "deadline_day", "vat_category", "contact_name",
                  "contact_email", "pay_salaries", "salary_pay_day", "wages_frequency", "wages_weekday",
                  "wages_anchor", "active", "notes"):
            setattr(c, k, v[k])
        c.partner_id = partner.id if partner else c.partner_id
    db.session.flush()

    touched = []
    for code, rows in res.services:
        c = clients[code]
        subs = {s.service_id: s for s in c.subscriptions}
        existing = {s.template_id: s for s in c.services}
        # whole-service rows first, then job-specific overrides
        plan = {}
        for _, s in sorted(rows, key=lambda x: x[1]["template"] is not None):
            sv = s["service"]
            if sv.id in subs:
                subs[sv.id].active = True
            else:
                subs[sv.id] = ClientSubscription(client_id=c.id, service_id=sv.id, active=True)
                db.session.add(subs[sv.id])
            for t in ([s["template"]] if s["template"] else [t for t in sv.templates if t.active]):
                cur = plan.get(t.id, {})
                plan[t.id] = {"trainee": s["trainee"] or cur.get("trainee"), "manager": s["manager"] or cur.get("manager"),
                              "budget": s["budget"] if s["budget"] is not None else cur.get("budget"), "tpl": t,
                              "group": sv.exclusive_group}
        # payroll defaults to the accounting trainee / manager
        books = next((p for p in plan.values() if p["group"] == "books"), None)
        for p in plan.values():
            if p["group"] == "payroll" and books:
                p["trainee"] = p["trainee"] or books["trainee"]
                p["manager"] = p["manager"] or (books["manager"] if p["tpl"].requires_review else None)
        for tid, p in plan.items():
            s = existing.get(tid)
            if s is None:
                s = ClientService(client_id=c.id, template_id=tid)
                db.session.add(s)
            elif not s.active:
                from services import reopen_jobs_for_service
                reopen_jobs_for_service(s)
            s.active = True
            s.frequency = "monthly"
            if p["trainee"]:
                s.assignee_id = users[p["trainee"]].id
            if p["manager"]:
                s.reviewer_id = users[p["manager"]].id
            if p["budget"] is not None:
                s.budget_hours = p["budget"]
            db.session.flush()
            touched.append(s.id)
    return {"staff": len(res.staff), "clients": len(res.clients), "services": res.counts["services"],
            "service_ids": touched}

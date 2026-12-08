"""Run with:  python -m pytest -q"""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
# set TEST_DATABASE_URL to run the suite against PostgreSQL (an empty database)
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL") or "sqlite:///" + os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["ALLOWED_DOMAINS"] = "example.com"
os.environ["SESSION_COOKIE_SECURE"] = "0"

import pytest
from datetime import date
from app import app as flask_app
from models import db, User, Task, Client, TaskTemplate
from seed import seed_defaults, seed_demo


@pytest.fixture(scope="module")
def app():
    with flask_app.app_context():
        seed_defaults()
        seed_demo(date.today())
    yield flask_app


def login(client, email):
    with flask_app.app_context():
        uid = User.query.filter_by(email=email).first().id
    with client.session_transaction() as s:
        s["uid"] = uid
        s["csrf"] = "tok"


def test_login_required(app):
    assert app.test_client().get("/").status_code == 302


def test_pages_render(app):
    c = app.test_client(); login(c, "thandi.mokoena@example.com")
    for url in ["/", "/tasks", "/board", "/clients", "/clients/1", "/templates", "/tasks/1", "/tasks/export.csv"]:
        assert c.get(url).status_code == 200, url


def test_staff_cannot_admin(app):
    c = app.test_client(); login(c, "pieter.van.wyk@example.com")
    assert c.get("/users").status_code == 403
    assert c.get("/divisions").status_code == 403
    assert c.get("/clients/new").status_code == 403


def test_csrf_required(app):
    c = app.test_client(); login(c, "thandi.mokoena@example.com")
    assert c.post("/tasks/1/status", data={"status": "in_progress"}).status_code == 400


def test_preparer_must_send_for_review(app):
    with app.app_context():
        # a one-off task (no stages) with a reviewer: the preparer can't complete it themselves
        from models import User, Division
        prep = User.query.filter_by(email="pieter.van.wyk@example.com").first()
        rev = User.query.filter_by(email="thandi.mokoena@example.com").first()
        t = Task(title="Ad-hoc SARS query", period="2026-12", division_id=Division.query.first().id,
                 assignee_id=prep.id, reviewer_id=rev.id, status="in_progress")
        db.session.add(t); db.session.commit()
        tid, email = t.id, t.assignee.email
        assert not t.assignee.is_manager
    c = app.test_client(); login(c, email)
    c.post(f"/tasks/{tid}/status", data={"status": "completed", "csrf_token": "tok"})
    with app.app_context():
        assert db.session.get(Task, tid).status == "in_progress"
    c.post(f"/tasks/{tid}/status", data={"status": "review", "comment": "done", "csrf_token": "tok"})
    with app.app_context():
        t = db.session.get(Task, tid); assert t.status == "review"
        reviewer = t.reviewer.email
    c2 = app.test_client(); login(c2, reviewer)
    c2.post(f"/tasks/{tid}/status", data={"status": "completed", "csrf_token": "tok"})
    with app.app_context():
        t = db.session.get(Task, tid); assert t.status == "completed" and t.completed_at


def test_generation_idempotent(app):
    from services import generate_tasks_for_period
    with app.app_context():
        generate_tasks_for_period("2027-02")
        assert generate_tasks_for_period("2027-02") == 0
        feb = Task.query.filter_by(period="2027-02").all()
        titles = {t.title for t in feb}
        assert "Monthly accounting" in titles and "Provisional tax (IRP6)" in titles
        # VAT is now part of the accounting job: Cat B (even months) clients have VAT due in Feb
        acc = [t for t in feb if t.title == "Monthly accounting"]
        assert any(t.vat_due for t in acc) and all(t.vat_due == (t.client.vat_category in ("B", "C")) for t in acc
                                                    if t.client.vat_category != "E")


def test_open_redirect_blocked(app):
    c = app.test_client()
    r = c.get("/login?next=//evil.com")
    with c.session_transaction() as s:
        assert s["next"] == "/"


def test_board_hides_year_end_work(app):
    with app.app_context():
        board_names = {t.name for t in TaskTemplate.query.filter_by(show_on_board=True)}
        hidden_names = {t.name for t in TaskTemplate.query.filter_by(show_on_board=False)}
    assert {"Monthly accounting", "Salaries pay run", "Wages pay run", "EMP201 submission & payment"} <= board_names
    assert {"Audit", "Compilation", "CIPC annual return", "Income tax return (ITR14 / ITR12)",
            "Provisional tax (IRP6)", "EMP501 interim reconciliation"} <= hidden_names
    c = app.test_client(); login(c, "thandi.mokoena@example.com")
    from services import generate_tasks_for_period
    with app.app_context():
        generate_tasks_for_period("2027-02")  # Feb: AFS/CIPC/ITR/IRP6 fall due for some clients
    html = c.get("/board?period=2027-02").get_data(as_text=True)
    assert "Monthly accounting" in html and "CIPC annual return" not in html and "Provisional tax" not in html
    c.post("/view", data={"csrf_token": "tok", "view": "all", "next": "/"})   # whole firm
    html_all = c.get("/board?period=2027-02&all=1").get_data(as_text=True)
    assert "Provisional tax" in html_all


def _post(c, tid, **data):
    data["csrf_token"] = "tok"
    return c.post(f"/tasks/{tid}/action", data=data)


def test_accounting_review_loop(app):
    """Trainee -> manager sends back -> trainee clears notes -> resubmit -> manager -> partner -> client -> done."""
    from models import Client, ClientService, Division, User, ReviewNote
    from services import generate_tasks_for_period
    with app.app_context():
        tpl = TaskTemplate.query.filter_by(name="Monthly accounting").first()
        trainee = User.query.filter_by(email="pieter.van.wyk@example.com").first()
        manager = User.query.filter_by(email="thandi.mokoena@example.com").first()
        partner = User.query.filter_by(email="riaan.venter@example.com").first()
        c = Client(name="Loop Test (Pty) Ltd", code="LOOP1", year_end_month=2, vat_category="C", deadline_day=15,
                   partner_id=partner.id, active=True)
        db.session.add(c); db.session.flush()
        db.session.add(ClientService(client_id=c.id, template_id=tpl.id, assignee_id=trainee.id,
                                     reviewer_id=manager.id, frequency="monthly"))
        db.session.commit()
        generate_tasks_for_period("2027-03")
        t = Task.query.filter_by(client_id=c.id, period="2027-03").one()
        assert t.vat_due and t.due_date.day == 15 and t.partner_id == partner.id
        tid = t.id
        emails = trainee.email, manager.email, partner.email

    cc = app.test_client(); login(cc, emails[0])
    cm = app.test_client(); login(cm, emails[1])
    cp = app.test_client(); login(cp, emails[2])

    def task():
        return db.session.get(Task, tid)

    _post(cc, tid, action="start")
    _post(cc, tid, action="complete", comment="Statements received")         # Documents requested -> received
    _post(cc, tid, action="complete")                                          # blocked: checklist not ticked
    with app.app_context():
        assert task().stage == "Documents received"
        idxs = [str(i) for i, _ in task().stage_checklist("Documents received")]
    cc.post(f"/tasks/{tid}/checklist", data={"csrf_token": "tok", "scope": "Documents received", "done": idxs})
    _post(cc, tid, action="complete")
    with app.app_context():
        assert task().stage == "Capturing & reconciliations"
        for st in ("Capturing & reconciliations", "Management accounts drafted"):
            items = task().checklist
            for c_ in items:
                if c_.get("stage") == st:
                    c_["done"] = True
            task().checklist = items
        db.session.commit()
    _post(cc, tid, action="complete")
    _post(cc, tid, action="complete")
    with app.app_context():
        assert task().stage == "Manager review" and task().status == "review" and task().action_by == "Manager"
    # the trainee can't approve their own work
    _post(cc, tid, action="approve")
    with app.app_context():
        assert task().stage == "Manager review"
    # manager sends back with 2 notes
    _post(cm, tid, action="send_back", notes="Bank recon out by R100\nAttach creditor statements")
    with app.app_context():
        assert task().returned and len(task().open_review_notes) == 2 and task().action_by == "Trainee"
        note_ids = [n.id for n in task().open_review_notes]
    _post(cc, tid, action="resubmit")                                         # blocked: notes still open
    with app.app_context():
        assert task().returned
    for nid in note_ids:
        _post(cc, tid, action="clear_note", note_id=nid, comment="Fixed")
    _post(cc, tid, action="resubmit")
    with app.app_context():
        assert not task().returned and task().stage == "Manager review"
    _post(cm, tid, action="approve")
    with app.app_context():
        assert task().stage == "Partner review" and task().action_by == "Partner"
    _post(cm, tid, action="approve")                                          # manager is not the partner
    with app.app_context():
        assert task().stage == "Partner review"
    _post(cp, tid, action="approve", comment="Happy")
    _post(cc, tid, action="complete", comment="Client approved by email")      # client approval
    with app.app_context():
        assert task().stage == "VAT201 submitted"                              # VAT stages apply (category C)
        items = task().checklist
        for c_ in items:
            c_["done"] = True
        task().checklist = items
        db.session.commit()
    _post(cc, tid, action="complete")
    _post(cc, tid, action="complete")
    with app.app_context():
        t = task()
        assert t.status == "completed" and t.stage == "Complete" and t.completed_at
        comments = [u.comment for u in t.updates if u.stage == "Documents requested"]
        assert "Statements received" in comments


def test_vat_cycle_and_monthly_accounting(app):
    """Accounting is monthly; VAT only in the client's VAT months; changing the cycle updates jobs going forward."""
    from models import Client, ClientService, User, vat_category_from_form
    from services import generate_tasks_for_period, refresh_client_vat
    assert vat_category_from_form("bimonthly", "odd") == "A" and vat_category_from_form("bimonthly", "even") == "B"
    assert vat_category_from_form("monthly", None) == "C" and vat_category_from_form("", None) == ""
    with app.app_context():
        tpl = TaskTemplate.query.filter_by(name="Monthly accounting").first()
        trainee = User.query.filter_by(email="aisha.patel@example.com").first()
        c = Client(name="No VAT Co", code="NOVAT", year_end_month=2, vat_category="B", deadline_day=25, active=True)
        db.session.add(c); db.session.flush()
        db.session.add(ClientService(client_id=c.id, template_id=tpl.id, assignee_id=trainee.id))
        db.session.commit()
        sid = c.services[0].id
        made = {p: generate_tasks_for_period(p, service_ids=[sid]) for p in ("2027-03", "2027-04", "2027-05")}
        assert made == {"2027-03": 1, "2027-04": 1, "2027-05": 1}            # every month
        jobs = {t.period: t for t in Task.query.filter_by(client_id=c.id)}
        assert [jobs[p].vat_due for p in ("2027-03", "2027-04", "2027-05")] == [False, True, False]  # even months
        assert not any(x.get("stage", "").startswith("VAT") for x in jobs["2027-03"].checklist)
        # switch to the Jan/Mar/May cycle from March on: March and May now have VAT, April not
        c.vat_category = "A"
        stats = refresh_client_vat(c, "2027-03")
        db.session.commit()
        assert stats["updated"] == 3
        jobs = {t.period: t for t in Task.query.filter_by(client_id=c.id)}
        assert [jobs[p].vat_due for p in ("2027-03", "2027-04", "2027-05")] == [True, False, True]
        assert jobs["2027-03"].vat_due_date.isoformat() == "2027-04-30"
        assert any(x.get("stage") == "VAT201 submitted" for x in jobs["2027-03"].checklist)
        assert any("VAT category changed" in u.comment for u in jobs["2027-04"].updates)


def test_stage_comment_and_tick_permissions(app):
    with app.app_context():
        from models import User
        t = Task.query.join(TaskTemplate).filter(TaskTemplate.name == "Monthly accounting",
                                                 Task.status != "completed", Task.assignee_id.isnot(None)).first()
        defs = t.stage_defs
        tid, trainee = t.id, t.assignee.email
        mgr_idx = next(i for i, d in enumerate(defs) if d["kind"] == "review")
        partner_idx = next(i for i, d in enumerate(defs) if d["kind"] == "partner")
        tr_idx = next(i for i, d in enumerate(defs) if d["items"] and not d["kind"])
    tc = app.test_client(); login(tc, trainee)
    pc = app.test_client(); login(pc, "riaan.venter@example.com")
    mc = app.test_client(); login(mc, "thandi.mokoena@example.com")
    def comments(stage_idx):
        with app.app_context():
            return [u for u in db.session.get(Task, tid).updates if u.stage == defs[stage_idx]["name"]]
    before = len(comments(partner_idx))
    tc.post(f"/tasks/{tid}/action", data={"csrf_token": "tok", "action": "comment", "target": partner_idx, "comment": "x"})
    tc.post(f"/tasks/{tid}/action", data={"csrf_token": "tok", "action": "comment", "target": mgr_idx, "comment": "x"})
    assert len(comments(partner_idx)) == before and not [u for u in comments(mgr_idx) if u.comment == "x"]
    tc.post(f"/tasks/{tid}/action", data={"csrf_token": "tok", "action": "comment", "target": tr_idx, "comment": "trainee ok"})
    mc.post(f"/tasks/{tid}/action", data={"csrf_token": "tok", "action": "comment", "target": partner_idx, "comment": "manager ok"})
    pc.post(f"/tasks/{tid}/action", data={"csrf_token": "tok", "action": "comment", "target": tr_idx, "comment": "partner ok"})
    assert {"trainee ok", "partner ok"} <= {u.comment for u in comments(tr_idx)}
    assert "manager ok" in {u.comment for u in comments(partner_idx)}
    # ticks are logged with who ticked what
    with app.app_context():
        t = db.session.get(Task, tid)
        idxs = [str(i) for i, _ in t.stage_checklist(defs[tr_idx]["name"])]
        first_item = t.stage_checklist(defs[tr_idx]["name"])[0][1]["item"]
        was = t.stage_checklist(defs[tr_idx]["name"])[0][1]["done"]
    tc.post(f"/tasks/{tid}/checklist", data={"csrf_token": "tok", "scope": defs[tr_idx]["name"],
                                             "done": [] if was else idxs[:1]})
    with app.app_context():
        log = [u for u in db.session.get(Task, tid).updates if u.stage == defs[tr_idx]["name"] and first_item in u.comment]
        assert log and log[0].user.email == trainee


def test_trainee_sees_only_own_jobs(app):
    from models import Division
    with app.app_context():
        acc = Division.query.filter_by(name="Accounting").first().id
    c = app.test_client(); login(c, "aisha.patel@example.com")
    html = c.get(f"/workflows/{acc}").get_data(as_text=True)
    assert "showing your jobs" in html and "Outstanding by trainee" not in html
    m = app.test_client(); login(m, "riaan.venter@example.com")
    html = m.get(f"/workflows/{acc}").get_data(as_text=True)
    assert "Outstanding by trainee" in html


def test_deadline_reminders(app):
    from datetime import date
    from models import ReminderLog
    from services import reminder_date, send_deadline_reminders
    assert reminder_date(date(2027, 3, 15)) == date(2027, 3, 12)   # Mon 15th -> Sat 13th -> Fri 12th
    assert reminder_date(date(2027, 3, 25)) == date(2027, 3, 23)   # Thu 25th -> Tue 23rd
    with app.app_context():
        t = Task.query.filter(Task.status != "completed", Task.assignee_id.isnot(None)).first()
        t.due_date = date(2027, 3, 25)
        db.session.commit()
        stats = send_deadline_reminders(date(2027, 3, 23))
        assert stats["emails"] >= 1 and stats["tasks"] >= 1
        assert ReminderLog.query.filter_by(task_id=t.id).count() == 1
        again = send_deadline_reminders(date(2027, 3, 23))           # never sent twice
        assert ReminderLog.query.filter_by(task_id=t.id).count() == 1
    assert app.test_client().get("/cron/reminders").status_code == 403


def test_workflow_pages(app):
    c = app.test_client(); login(c, "megan.smith@example.com")
    with app.app_context():
        from models import Division
        divs = {d.name: d.id for d in Division.query.all()}
    assert set(divs) == {"Accounting", "Payroll", "Annual Financials", "Taxation", "Secretarial"}
    r = c.get(f"/workflows/{divs['Annual Financials']}")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and all(n in html for n in ("Audit", "Compilation", "Body corporate"))
    r = c.get(f"/workflows/{divs['Taxation']}")
    html = r.get_data(as_text=True)
    assert "Provisional tax (IRP6)" in html and "Income tax return" in html
    assert c.get(f"/workflows/{divs['Secretarial']}").status_code == 200
    assert c.get(f"/workflows/{divs['Accounting']}").status_code == 200
    html = c.get(f"/workflows/{divs['Payroll']}").get_data(as_text=True)      # payroll is now a stage board
    assert "Salaries pay run" in html and "Wages pay run" in html and "EMP201 submission &amp; payment" in html


def test_trainee_sees_only_allocated_work(app):
    from models import Client, User
    c = app.test_client(); login(c, "aisha.patel@example.com")
    with app.app_context():
        me = User.query.filter_by(email="aisha.patel@example.com").first()
        assert me.role_label == "Trainee"
        mine = Task.query.filter_by(assignee_id=me.id).first()
        other = Task.query.filter(Task.assignee_id != me.id, Task.reviewer_id != me.id).first()
        other_title_client = other.client.name if other.client else None
        my_id, other_id = mine.id, other.id
        my_divs = {t.division.name for t in Task.query.filter_by(assignee_id=me.id)}
        foreign_client = Client.query.filter(~Client.id.in_(
            [t.client_id for t in Task.query.filter_by(assignee_id=me.id) if t.client_id])).first()
    # can open own job, not someone else's
    assert c.get(f"/tasks/{my_id}").status_code == 200
    assert c.get(f"/tasks/{other_id}").status_code == 403
    assert c.post(f"/tasks/{other_id}/action", data={"action": "comment", "comment": "x", "csrf_token": "tok"}).status_code == 403
    # task list + CSV only contain own jobs
    html = ""
    for page in range(1, 40):                                   # the list shows 50 per page
        part = c.get(f"/tasks?period=all&page={page}").get_data(as_text=True)
        html += part
        if "Next →" not in part:
            break
    assert f"/tasks/{my_id}?" in html and f"/tasks/{other_id}?" not in html
    csv_text = c.get("/tasks/export.csv?period=all").get_data(as_text=True)
    with app.app_context():
        assert all(line.split(",")[6] in ("Assignee", "Aisha Patel") for line in csv_text.strip().splitlines())
    # clients: only allocated ones
    if foreign_client:
        assert c.get(f"/clients/{foreign_client.id}").status_code == 403
    # menu only shows the workflows with work allocated to them
    dash = c.get("/").get_data(as_text=True)
    assert "the work allocated to you" in dash and "Team workload" not in dash
    for name in ("Payroll", "Secretarial", "Taxation"):
        if name not in my_divs:
            assert f"> {name}</a>" not in dash
    assert "Recurring tasks" not in dash and c.get("/templates").status_code == 403
    assert "Trainee · Sign out" in dash


def test_allocation_appears_and_reallocation_moves_jobs(app):
    from models import Client, ClientService, Division, User
    with app.app_context():
        tpl = TaskTemplate.query.filter_by(name="CIPC annual return").first()
        trainee = User.query.filter_by(email="kabelo.molefe@example.com").first()  # Annual Financials trainee
        newbie = User(email="new.trainee@example.com", name="New Trainee", role="staff")
        db.session.add(newbie)
        cl = Client(name="Alloc Test Co", code="ALLOC", year_end_month=2, anniversary_month=int(__import__("datetime").date.today().month),
                    deadline_day=25, active=True)
        db.session.add(cl); db.session.commit()
        sec_id, cl_id, tpl_id, newbie_id, trainee_id = tpl.division_id, cl.id, tpl.id, newbie.id, trainee.id
        svc_id = tpl.services[0].id  # the Secretarial service
    n = app.test_client(); login(n, "new.trainee@example.com")
    assert "Secretarial</a>" not in n.get("/").get_data(as_text=True)       # nothing allocated yet
    m = app.test_client(); login(m, "thandi.mokoena@example.com")
    m.post(f"/clients/{cl_id}/services", data={"csrf_token": "tok", f"service_{svc_id}": "on",
                                                f"assignee_{svc_id}_{tpl_id}": newbie_id})
    dash = n.get("/").get_data(as_text=True)
    assert "Secretarial</a>" in dash and "Alloc Test Co" in n.get("/clients").get_data(as_text=True)
    with app.app_context():
        job = Task.query.filter_by(client_id=cl_id, template_id=tpl_id).one()
        assert job.assignee_id == newbie_id
        job_id = job.id
    assert n.get(f"/tasks/{job_id}").status_code == 200
    # re-allocate to another trainee: the open job follows, and the first trainee loses access
    m.post(f"/clients/{cl_id}/services", data={"csrf_token": "tok", f"service_{svc_id}": "on",
                                                f"assignee_{svc_id}_{tpl_id}": trainee_id})
    with app.app_context():
        assert db.session.get(Task, job_id).assignee_id == trainee_id
    assert n.get(f"/tasks/{job_id}").status_code == 403


def test_only_managers_and_partners_amend_clients(app):
    from models import Client
    with app.app_context():
        cid = Client.query.first().id
    t = app.test_client(); login(t, "aisha.patel@example.com")
    assert t.get(f"/clients/{cid}/edit").status_code == 403
    assert t.post(f"/clients/{cid}/edit", data={"csrf_token": "tok", "name": "Hacked"}).status_code == 403
    assert t.post(f"/clients/{cid}/services", data={"csrf_token": "tok"}).status_code == 403
    assert t.get("/clients/new").status_code == 403
    for email in ("thandi.mokoena@example.com", "riaan.venter@example.com"):   # manager, partner
        c = app.test_client(); login(c, email)
        assert c.get(f"/clients/{cid}/edit").status_code == 200


def test_services_and_standalone_vat_emp(app):
    from models import Client, ClientService, Service, User
    from services import generate_tasks_for_period
    with app.app_context():
        names = {s.name for s in Service.query}
        assert {"Accounting", "VAT submissions only", "Payroll", "EMP submissions only",
                "Audit", "Compilation", "Independent review", "Body corporate", "Attorneys trust",
                "Tax", "Secretarial"} <= names
        vat_only = Service.query.filter_by(name="VAT submissions only").one()
        emp_only = Service.query.filter_by(name="EMP submissions only").one()
        acc = Service.query.filter_by(name="Accounting").one()
        trainee = User.query.filter_by(email="pieter.van.wyk@example.com").first()
        cl = Client(name="Standalone Co", code="STAND", year_end_month=2, vat_category="A", deadline_day=25, active=True)
        db.session.add(cl); db.session.commit()
        ids = dict(cid=cl.id, vat=vat_only.id, emp=emp_only.id, acc=acc.id, tr=trainee.id,
                   vat_tpl=vat_only.templates[0].id,
                   emp_tpl=[t.id for t in emp_only.templates if "EMP201" in t.name][0])
    m = app.test_client(); login(m, "thandi.mokoena@example.com")
    # Accounting + VAT only together is refused
    m.post(f"/clients/{ids['cid']}/services", data={"csrf_token": "tok", f"service_{ids['acc']}": "on",
                                                     f"service_{ids['vat']}": "on"})
    with app.app_context():
        assert ClientService.query.filter_by(client_id=ids["cid"]).count() == 0
    m.post(f"/clients/{ids['cid']}/services", data={
        "csrf_token": "tok", f"service_{ids['vat']}": "on", f"service_{ids['emp']}": "on",
        f"assignee_{ids['vat']}_{ids['vat_tpl']}": ids["tr"], f"assignee_{ids['emp']}_{ids['emp_tpl']}": ids["tr"]})
    with app.app_context():
        cl = db.session.get(Client, ids["cid"])
        assert {s.name for s in cl.active_services} == {"VAT submissions only", "EMP submissions only"}
        svc_ids = [s.id for s in cl.services if s.active]
        assert len(svc_ids) == 4  # VAT201 only + EMP201 only + EMP501 interim + EMP501 annual
    with app.app_context():
        made = {p: generate_tasks_for_period(p, service_ids=svc_ids) for p in ("2027-03", "2027-04")}
        mar = {t.title: t for t in Task.query.filter_by(client_id=ids["cid"], period="2027-03")}
        apr = {t.title: t for t in Task.query.filter_by(client_id=ids["cid"], period="2027-04")}
        # Category A: VAT periods end in odd months -> March yes, April no
        assert "VAT201 submission (VAT only)" in mar and "VAT201 submission (VAT only)" not in apr
        v = mar["VAT201 submission (VAT only)"]
        assert v.vat_due and v.due_date.isoformat() == "2027-04-30" and v.stage_defs[0]["kind"] == "client"
        e = apr["EMP201 submission (EMP only)"]
        assert e.due_date.isoformat() == "2027-05-07" and e.assignee_id == ids["tr"]
        assert "Monthly accounting" not in mar and not any(k.startswith("Monthly salaries") for k in mar)
    page = m.get(f"/clients/{ids['cid']}").get_data(as_text=True)
    assert "VAT submissions only" in page and "Save services" in page


def test_partner_view_switch(app):
    """Partners see their own clients by default, can switch to their department or the whole firm."""
    from models import Client, Division, User
    with app.app_context():
        lz = User.query.filter_by(email="lindiwe.zulu@example.com").first()
        assert Division.query.filter_by(name="Accounting").first().head_id == lz.id
        own_clients = {c.id for c in Client.query.filter_by(partner_id=lz.id)}
        total = Task.query.count()
        acc_div = Division.query.filter_by(name="Accounting").first().id
    c = app.test_client(); login(c, "lindiwe.zulu@example.com")
    def rows():
        csv_text = c.get("/tasks/export.csv?period=all").get_data(as_text=True)
        return csv_text.strip().splitlines()[1:]
    mine = rows()
    with app.app_context():
        names = {Client.query.get(i).name for i in own_clients}
    assert mine and all(r.split(",")[2] in names or "Lindiwe" in r for r in mine)
    html = c.get("/").get_data(as_text=True)
    assert "Showing" in html and "Accounting department" in html and "Whole firm" in html
    assert html.index("Accounting department") < html.index("Payroll department")   # own department first
    c.post("/view", data={"csrf_token": "tok", "view": f"dept:{acc_div}", "next": "/"})
    dept = rows()
    assert dept and all(r.split(",")[5] == "Accounting" for r in dept) and len(dept) != len(mine)
    c.post("/view", data={"csrf_token": "tok", "view": "all", "next": "/"})
    assert len(rows()) == total
    # trainees can't switch
    t = app.test_client(); login(t, "aisha.patel@example.com")
    before = len(t.get("/tasks/export.csv?period=all").get_data(as_text=True).splitlines())
    t.post("/view", data={"csrf_token": "tok", "view": "all", "next": "/"})
    assert len(t.get("/tasks/export.csv?period=all").get_data(as_text=True).splitlines()) == before



def test_every_manager_can_view_a_department(app):
    """A manager who heads nothing can still switch to see the Accounting department as a whole."""
    from models import Division, User
    with app.app_context():
        acc = Division.query.filter_by(name="Accounting").first().id
        n_acc = Task.query.filter_by(division_id=acc).count()
    c = app.test_client(); login(c, "johan.botha@example.com")   # Taxation manager
    html = c.get("/").get_data(as_text=True)
    assert html.index("Taxation department") < html.index("Accounting department")
    c.post("/view", data={"csrf_token": "tok", "view": f"dept:{acc}", "next": "/"})
    rows = c.get("/tasks/export.csv?period=all").get_data(as_text=True).strip().splitlines()[1:]
    assert len(rows) == n_acc and all(r.split(",")[5] == "Accounting" for r in rows)
    c.post("/view", data={"csrf_token": "tok", "view": "dept:abc", "next": "/"})       # junk is ignored
    assert len(c.get("/tasks/export.csv?period=all").get_data(as_text=True).strip().splitlines()[1:]) == n_acc



def test_pay_runs_per_frequency():
    from datetime import date
    from types import SimpleNamespace as C
    from models import pay_runs
    weekly = C(pay_salaries=False, salary_pay_day=None, wages_frequency="weekly", wages_weekday=4, wages_anchor=None)
    assert [d.day for _, d, _ in pay_runs(weekly, "wages", 2027, 3)] == [5, 12, 19, 26]          # Fridays in Mar 2027
    bi = C(pay_salaries=True, salary_pay_day=25, wages_frequency="biweekly", wages_weekday=4, wages_anchor=date(2027, 1, 8))
    assert [d.day for _, d, _ in pay_runs(bi, "wages", 2027, 3)] == [5, 19]                      # every 2nd Friday
    assert [d for _, d, _ in pay_runs(bi, "salaries", 2027, 3)] == [date(2027, 3, 25)]
    assert pay_runs(weekly, "salaries", 2027, 3) == []


def test_payroll_setup_and_review_loop(app):
    """Set up payroll (salaries + weekly wages) without accounting; pay runs + EMP201 generated; review loop."""
    from models import Client, Service, User
    from services import generate_tasks_for_period
    with app.app_context():
        payroll = Service.query.filter_by(name="Payroll").one()
        tpls = {t.name: t.id for t in payroll.templates}
        lerato = User.query.filter_by(email="lerato.nkosi@example.com").first().id
        sipho = User.query.filter_by(email="sipho.dlamini@example.com").first().id
        cl = Client(name="Wages Co", code="WAGES", year_end_month=2, deadline_day=25, active=True)
        db.session.add(cl); db.session.commit()
        cid, sid = cl.id, payroll.id
    m = app.test_client(); login(m, "sipho.dlamini@example.com")
    base = {"csrf_token": "tok", f"service_{sid}": "on"}
    for name, tid in tpls.items():
        base[f"assignee_{sid}_{tid}"] = lerato
        base[f"reviewer_{sid}_{tid}"] = sipho
    # neither salaries nor wages -> refused
    m.post(f"/clients/{cid}/services", data=dict(base))
    with app.app_context():
        assert not db.session.get(Client, cid).services
    m.post(f"/clients/{cid}/services", data=dict(base, pay_salaries="on", salary_pay_day="25",
                                                 wages_frequency="weekly", wages_weekday="4"))
    with app.app_context():
        cl = db.session.get(Client, cid)
        assert cl.pay_salaries and cl.wages_frequency == "weekly"
        assert {s.name for s in cl.active_services} == {"Payroll"}            # payroll without accounting
        made = generate_tasks_for_period("2027-03", service_ids=[s.id for s in cl.services if s.active])
        jobs = Task.query.filter_by(client_id=cid, period="2027-03").all()
        titles = sorted(t.title for t in jobs)
        assert titles == ["EMP201 submission & payment", "Monthly salaries – pay 25 Mar",
                          "Weekly wages – pay 05 Mar", "Weekly wages – pay 12 Mar",
                          "Weekly wages – pay 19 Mar", "Weekly wages – pay 26 Mar"]
        emp = next(t for t in jobs if t.title.startswith("EMP201"))
        assert emp.due_date.isoformat() == "2027-04-07" and emp.stage_defs[-1]["name"] == "Complete"
        assert generate_tasks_for_period("2027-03", service_ids=[s.id for s in cl.services if s.active]) == 0
        sal = next(t for t in jobs if t.title.startswith("Monthly salaries"))
        assert sal.due_date.isoformat() == "2027-03-25" and sal.stage_defs[0]["kind"] == "client"
        wage = next(t for t in jobs if t.title.endswith("05 Mar"))
        assert wage.stage_defs[0]["name"].startswith("Hours")
        tid = sal.id
    tc = app.test_client(); login(tc, "lerato.nkosi@example.com")
    pc = app.test_client(); login(pc, "riaan.venter@example.com")
    act = lambda c, **d: c.post(f"/tasks/{tid}/action", data=dict(d, csrf_token="tok"))
    act(tc, action="start")
    act(tc, action="complete", comment="x")     # blocked: request e-mail not ticked yet
    with app.app_context():
        assert db.session.get(Task, tid).stage == "Monthly changes requested from client"
        t = db.session.get(Task, tid)
        for c_ in (items := t.checklist):
            c_["done"] = True
        t.checklist = items; db.session.commit()
    act(tc, action="complete", comment="Changes emailed by client")
    act(tc, action="complete")                  # changes received -> processed
    act(tc, action="complete")                  # processed -> review
    with app.app_context():
        assert db.session.get(Task, tid).stage == "Payroll review"
    act(m, action="send_back", notes="Overtime for J. Smith missing")
    with app.app_context():
        nid = db.session.get(Task, tid).open_review_notes[0].id
    act(tc, action="clear_note", note_id=nid, comment="Overtime added")
    act(tc, action="resubmit")
    act(pc, action="approve", comment="Partner approved")       # a partner may also approve the payroll review
    with app.app_context():
        assert db.session.get(Task, tid).stage == "Sent to client for approval"
    act(tc, action="complete", comment="Client approved")
    act(tc, action="complete")
    with app.app_context():
        t = db.session.get(Task, tid)
        assert t.stage == "Complete" and t.status == "completed"


def test_payroll_trainee_defaults_to_accounting_trainee(app):
    from models import Client, ClientService, Service, User
    with app.app_context():
        acc, pay = Service.query.filter_by(name="Accounting").one(), Service.query.filter_by(name="Payroll").one()
        acc_t = acc.templates[0].id
        pay_t = {t.name: t.id for t in pay.templates}
        aisha = User.query.filter_by(email="aisha.patel@example.com").first().id
        lerato = User.query.filter_by(email="lerato.nkosi@example.com").first().id
        cl = Client(name="Same Trainee Co", code="SAMET", year_end_month=2, deadline_day=15, active=True)
        db.session.add(cl); db.session.commit()
        cid, acc_id, pay_id = cl.id, acc.id, pay.id
    m = app.test_client(); login(m, "thandi.mokoena@example.com")
    thandi = None
    with app.app_context():
        thandi = User.query.filter_by(email="thandi.mokoena@example.com").first().id
    data = {"csrf_token": "tok", f"service_{acc_id}": "on", f"assignee_{acc_id}_{acc_t}": aisha,
            f"reviewer_{acc_id}_{acc_t}": thandi,
            f"service_{pay_id}": "on", "pay_salaries": "on", "salary_pay_day": "25",
            "wages_frequency": "weekly", "wages_weekday": "4",
            # wages go to a different trainee; everything else left unallocated
            f"assignee_{pay_id}_{pay_t['Wages pay run']}": lerato}
    m.post(f"/clients/{cid}/services", data=data)
    with app.app_context():
        alloc = {s.template.name: s.assignee_id for s in ClientService.query.filter_by(client_id=cid, active=True)}
        assert alloc["Monthly accounting"] == aisha
        assert alloc["Salaries pay run"] == aisha and alloc["EMP201 submission & payment"] == aisha
        assert alloc["Wages pay run"] == lerato
        mgr = {s.template.name: s.reviewer_id for s in ClientService.query.filter_by(client_id=cid, active=True)}
        assert mgr["Salaries pay run"] == thandi and mgr["Wages pay run"] == thandi   # accounting manager runs payroll
        assert mgr["EMP201 submission & payment"] is None                            # EMP201 has no review stage


PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")


def test_screenshot_uploads(app):
    import io
    from models import Attachment, User
    with app.app_context():
        t = Task.query.join(TaskTemplate).filter(TaskTemplate.name == "Monthly accounting",
                                                 Task.status.in_(["in_progress", "awaiting_client"]),
                                                 Task.assignee_id.isnot(None)).first()
        tid, owner = t.id, t.assignee.email
        tr_idx = next(i for i, d in enumerate(t.stage_defs) if d["kind"] == "client")
        other = User.query.filter(User.role == "staff", User.id != t.assignee_id).first().email
    c = app.test_client(); login(c, owner)
    # comment with a pasted screenshot and no text
    r = c.post(f"/tasks/{tid}/action", content_type="multipart/form-data", data={
        "csrf_token": "tok", "action": "comment", "target": tr_idx, "comment": "",
        "files": (io.BytesIO(PNG), "client-changes.png")})
    assert r.status_code == 302
    with app.app_context():
        a = Attachment.query.filter_by(task_id=tid).order_by(Attachment.id.desc()).first()
        assert a and a.filename == "client-changes.png" and a.is_image and a.update.stage == db.session.get(Task, tid).stage_defs[tr_idx]["name"]
        aid = a.id
    r = c.get(f"/attachments/{aid}")
    assert r.status_code == 200 and r.data == PNG and r.mimetype == "image/png"
    assert f"/attachments/{aid}" in c.get(f"/tasks/{tid}").get_data(as_text=True)   # thumbnail shown
    o = app.test_client(); login(o, other)
    assert o.get(f"/attachments/{aid}").status_code == 403                        # another trainee can't open it
    # disallowed file type is refused and nothing is saved
    with app.app_context():
        before = Attachment.query.count()
    c.post(f"/tasks/{tid}/action", content_type="multipart/form-data", data={
        "csrf_token": "tok", "action": "comment", "target": tr_idx, "comment": "x",
        "files": (io.BytesIO(b"MZ..."), "virus.exe")})
    with app.app_context():
        assert Attachment.query.count() == before


def test_evidence_when_clearing_review_note(app):
    import io
    from models import Attachment, ReviewNote
    with app.app_context():
        n = ReviewNote.query.filter(ReviewNote.cleared_at.is_(None)).first()
        t = n.task
        assert t.returned
        tid, nid, owner = t.id, n.id, t.assignee.email
    c = app.test_client(); login(c, owner)
    c.post(f"/tasks/{tid}/action", content_type="multipart/form-data", data={
        "csrf_token": "tok", "action": "clear_note", "note_id": nid, "comment": "Recon fixed – see screenshot",
        "files": (io.BytesIO(PNG), "recon.png")})
    with app.app_context():
        assert db.session.get(ReviewNote, nid).cleared_at
        a = Attachment.query.filter_by(task_id=tid, filename="recon.png").one()
        assert a.update.comment.startswith("Evidence for review note")


def test_audit_engagement(app):
    """Audit: trainee stages with checklists, manager loop, partner final review, client approval, finalisation."""
    from models import Client, ClientService, Service, User
    from services import generate_tasks_for_period
    with app.app_context():
        audit = Service.query.filter_by(name="Audit").one()
        afs = Service.query.filter_by(name="Compilation").one()
        assert audit.exclusive_group == afs.exclusive_group == "afs"
        tpl = audit.templates[0]
        names = [s["name"] for s in tpl.stage_defs]
        assert names == ["Engagement Setup", "Client information", "Fieldwork", "Manager review", "Partner review",
                         "Client Approval", "Finalisation", "Complete"]
        items = {s["name"]: [i["item"] for i in s["items"]] for s in tpl.stage_defs}
        assert items["Manager review"] == ["Manager review completed", "Review notes cleared"]
        assert items["Partner review"] == ["Partner review completed", "Review notes cleared"]
        assert sum(len(v) for v in items.values()) + 7 == 33   # 33 on the firm's template (7 sections + 26 items)
        kinds = {s["name"]: s["kind"] for s in tpl.stage_defs}
        assert kinds["Manager review"] == "review" and kinds["Partner review"] == "partner"
        fin = next(s for s in tpl.stage_defs if s["name"] == "Finalisation")
        assert len(fin["items"]) == 9 and [i["optional"] for i in fin["items"]].count(True) == 1   # XBRL
        kabelo = User.query.filter_by(email="kabelo.molefe@example.com").first().id
        megan = User.query.filter_by(email="megan.smith@example.com").first().id
        riaan = User.query.filter_by(email="riaan.venter@example.com").first().id
        cl = Client(name="Audit Co", code="AUDCO", year_end_month=2, deadline_day=25, partner_id=riaan, active=True)
        db.session.add(cl); db.session.commit()
        cid, sid, aid, tid_tpl = cl.id, audit.id, afs.id, tpl.id
    m = app.test_client(); login(m, "megan.smith@example.com")
    # can't have Audit and the general AFS engagement on one client
    m.post(f"/clients/{cid}/services", data={"csrf_token": "tok", f"service_{sid}": "on", f"service_{aid}": "on"})
    with app.app_context():
        assert not ClientService.query.filter_by(client_id=cid).count()
    m.post(f"/clients/{cid}/services", data={"csrf_token": "tok", f"service_{sid}": "on",
                                             f"assignee_{sid}_{tid_tpl}": kabelo, f"reviewer_{sid}_{tid_tpl}": megan})
    with app.app_context():
        cs = ClientService.query.filter_by(client_id=cid, active=True).one()
        generate_tasks_for_period("2027-03", service_ids=[cs.id])        # Feb year-end -> opens March
        t = Task.query.filter_by(client_id=cid, period="2027-03").one()
        assert t.title == "Audit" and t.due_date.isoformat() == "2027-08-28" and t.partner_id == riaan
        tid = t.id
    k = app.test_client(); login(k, "kabelo.molefe@example.com")
    p = app.test_client(); login(p, "riaan.venter@example.com")
    act = lambda c, **d: c.post(f"/tasks/{tid}/action", data=dict(d, csrf_token="tok"))
    def tick_all(stage, skip_optional=False):
        with app.app_context():
            t = db.session.get(Task, tid)
            items = t.checklist
            for c_ in items:
                if c_.get("stage") == stage and not (skip_optional and c_.get("optional")):
                    c_["done"] = True
            t.checklist = items; db.session.commit()
    def stage():
        with app.app_context():
            return db.session.get(Task, tid).stage
    act(k, action="start")
    for st in ("Engagement Setup", "Client information", "Fieldwork"):
        tick_all(st); act(k, action="complete")
    assert stage() == "Manager review"
    act(m, action="send_back", notes="Going concern assessment missing")
    with app.app_context():
        nid = db.session.get(Task, tid).open_review_notes[0].id
    act(k, action="clear_note", note_id=nid, comment="Added"); act(k, action="resubmit")
    act(m, action="approve")                       # review checklist not ticked yet
    assert stage() == "Manager review"
    tick_all("Manager review"); act(m, action="approve")
    assert stage() == "Partner review"
    act(m, action="approve")                       # the manager can't do the partner's final review
    assert stage() == "Partner review"
    act(p, action="send_back", notes="Update subsequent events note")
    with app.app_context():
        nid = db.session.get(Task, tid).open_review_notes[0].id
    act(k, action="clear_note", note_id=nid, comment="Done"); act(k, action="resubmit")
    tick_all("Partner review"); act(p, action="approve")
    assert stage() == "Client Approval"
    tick_all("Client Approval"); act(k, action="complete", comment="Signed AFS received")
    tick_all("Finalisation", skip_optional=True)   # XBRL not applicable - doesn't block
    act(k, action="complete")
    with app.app_context():
        t = db.session.get(Task, tid)
        assert t.stage == "Complete" and t.status == "completed"


def test_compilation_engagement():
    from seed import COMPILATION_STAGES
    from models import parse_stages
    st = parse_stages(COMPILATION_STAGES)
    by = {s["name"]: s for s in st}
    assert [s["name"] for s in st] == ["Engagement setup", "Client information", "Fieldwork", "Manager review",
                                       "Partner review", "Client approval", "Finalisation", "Complete"]
    assert [i["optional"] for i in by["Client information"]["items"]] == [True, False, False]  # bank statement
    assert len(by["Fieldwork"]["items"]) == 2 and len(by["Finalisation"]["items"]) == 8
    assert not any("XBRL" in i["item"] for i in by["Finalisation"]["items"])


def test_body_corporate_engagement():
    from seed import BODY_CORPORATE_STAGES
    from models import parse_stages
    st = parse_stages(BODY_CORPORATE_STAGES)
    assert [s["name"] for s in st] == ["In progress", "Manager review", "Queries cleared", "Partner review",
                                       "Client approval", "Finalisation", "Complete"]
    by = {s["name"]: s for s in st}
    assert by["Queries cleared"]["kind"] == "client" and by["Partner review"]["kind"] == "partner"
    pi = next(i for i in by["In progress"]["items"] if i["item"].startswith("PI score"))
    assert pi["optional"] and sum(i["optional"] for i in by["In progress"]["items"]) == 1
    assert len(by["Client approval"]["items"]) == 5 and len(by["Finalisation"]["items"]) == 4


def test_independent_review_engagement():
    from seed import INDEPENDENT_REVIEW_STAGES
    from models import parse_stages
    st = parse_stages(INDEPENDENT_REVIEW_STAGES)
    by = {s["name"]: s for s in st}
    assert [s["name"] for s in st] == ["Engagement setup", "Client information", "Fieldwork", "Manager review",
                                       "Partner review", "Client approval", "Finalisation", "Complete"]
    assert len(by["Engagement setup"]["items"]) == 4 and len(by["Finalisation"]["items"]) == 7
    assert not any("ProfTax" in i["item"] for i in by["Finalisation"]["items"])


def test_attorneys_trust_alongside_afs(app):
    from seed import ATTORNEYS_TRUST_STAGES
    from models import parse_stages, Client, ClientService, Service
    from services import generate_tasks_for_period
    st = parse_stages(ATTORNEYS_TRUST_STAGES)
    items = [i["item"] for s in st for i in s["items"]]
    assert items == ["Info received", "Engagement letter on file", "Working papers completed", "Attorneys report signed",
                     "Attorneys report appendix", "Audit report finalised", "Documents submitted", "Invoice client"]
    assert [s["kind"] for s in st if s["kind"] in ("review", "partner")] == ["review", "partner"]
    with app.app_context():
        trust, comp = Service.query.filter_by(name="Attorneys trust").one(), Service.query.filter_by(name="Compilation").one()
        cl = Client(name="Law Firm Inc", code="LAWINC", year_end_month=2, deadline_day=25, active=True)
        db.session.add(cl); db.session.commit()
        cid, tid_, cid_ = cl.id, trust.id, comp.id
    m = app.test_client(); login(m, "megan.smith@example.com")
    m.post(f"/clients/{cid}/services", data={"csrf_token": "tok", f"service_{tid_}": "on", f"service_{cid_}": "on"})
    with app.app_context():
        cl = db.session.get(Client, cid)
        assert {s.name for s in cl.active_services} == {"Attorneys trust", "Compilation"}   # both allowed
        generate_tasks_for_period("2027-03", service_ids=[s.id for s in cl.services if s.active])
        t = Task.query.filter_by(client_id=cid, title="Attorneys trust").one()
        assert t.due_date.isoformat() == "2027-08-31"


def test_annual_planning(app):
    """Plan an upcoming engagement into a month and allocate a trainee; it then appears in the trainee's work."""
    from models import Client, ClientService, Service, User
    with app.app_context():
        comp = Service.query.filter_by(name="Compilation").one()
        tpl = comp.templates[0]
        kabelo = User.query.filter_by(email="kabelo.molefe@example.com").first()
        from datetime import date
        from models import add_months
        today = date.today()
        # a client whose year-end was last month, so the engagement opens this month (or is upcoming)
        ye = add_months(today.year, today.month, -1)[1]
        cl = Client(name="Plan Me (Pty) Ltd", code="PLANME", year_end_month=ye, deadline_day=25, active=True)
        db.session.add(cl); db.session.flush()
        cs = ClientService(client_id=cl.id, template_id=tpl.id, assignee_id=None, active=True)
        db.session.add(cs); db.session.commit()
        cid, sid, kid = cl.id, cs.id, kabelo.id
        period = f"{today.year:04d}-{today.month:02d}"
        nxt = "%04d-%02d" % add_months(today.year, today.month, 1)
        assert not Task.query.filter_by(client_id=cid).count()
    m = app.test_client(); login(m, "megan.smith@example.com")
    m.post("/view", data={"csrf_token": "tok", "view": "all", "next": "/"})
    html = m.get("/planning").get_data(as_text=True)
    assert "Plan Me (Pty) Ltd" in html and f"s{sid}-{period}" in html             # shown before it exists
    t = app.test_client(); login(t, "kabelo.molefe@example.com")
    assert "Plan Me" not in t.get("/tasks?period=all").get_data(as_text=True)    # not allocated yet
    r = m.post("/planning/plan", data={"csrf_token": "tok", "key": f"s{sid}-{period}", "planned_month": nxt,
                                       "assignee_id": kid}, headers={"X-Requested-With": "fetch"})
    assert r.status_code == 200 and r.json["ok"]
    with app.app_context():
        job = Task.query.filter_by(client_id=cid).one()
        assert job.planned_month == nxt and job.assignee_id == kid and job.stage_defs
        assert any("Annual planning" in u.comment for u in job.updates)
    assert "Plan Me" in t.get("/tasks?period=all").get_data(as_text=True)        # now in the trainee's work
    # trainees can't use the planning board
    assert t.get("/planning").status_code == 403
    assert t.post("/planning/plan", data={"csrf_token": "tok", "key": f"t{job.id if False else 0}"}).status_code == 403


def test_whiteboard_week_and_rows(app):
    """Accounting appears in its due week (week before for the 15th); annual only when it's the trainee's turn;
    planned hours, leave and capacity add up; only managers can use the whiteboard."""
    from datetime import date, timedelta
    from models import Client, ClientService, Service, User, WhiteboardEntry, week_ending
    from services import generate_tasks_for_period, wb_trainee_week
    assert week_ending(date(2027, 3, 15)) == date(2027, 3, 19)      # Mon 15 -> Fri 19
    assert week_ending(date(2027, 3, 14)) == date(2027, 3, 12)      # Sun 14 -> Fri 12 (Mon-Sun week)
    with app.app_context():
        u = User(email="wb.trainee@example.com", name="Wendy Board", role="staff", wb_hours_week=40,
                 wb_lead_15=1, wb_lead_other=0, wb_review_hours=2, wb_unbillable_hours=1)
        db.session.add(u)
        acc = Service.query.filter_by(name="Accounting").one()
        c = Client(name="Board Co", code="BOARD", year_end_month=2, deadline_day=15, active=True)
        db.session.add(c); db.session.flush()
        cs = ClientService(client_id=c.id, template_id=acc.templates[0].id, assignee_id=u.id, budget_hours=6)
        db.session.add(cs); db.session.commit()
        generate_tasks_for_period("2027-03", service_ids=[cs.id])    # due 15 Apr 2027 (Thu)
        t = Task.query.filter_by(client_id=c.id).one()
        assert t.budget_hours == 6 and t.due_date == date(2027, 4, 15)
        due_week = week_ending(t.due_date)                            # Fri 16 Apr
        def rows(week):
            return [r for r in wb_trainee_week(u, week)["sections"]["accounting"] if r["task"] and r["task"].id == t.id]
        assert not rows(due_week - timedelta(weeks=2))                # too early
        r = rows(due_week - timedelta(weeks=1))                       # lead week for a 15th client
        assert r and r[0]["suggested"] == 6
        assert rows(due_week)                                         # still shows in the due week
        uid, tid, wk = u.id, t.id, due_week - timedelta(weeks=1)
    m = app.test_client(); login(m, "thandi.mokoena@example.com")
    r = m.post("/whiteboard/save", data={"csrf_token": "tok", "week": wk.isoformat(), "trainee_id": uid,
                                         f"hours__t{tid}": "5", f"status__t{tid}": "Carried forward",
                                         "label__new-leave-other-0": "Annual leave", "hours__new-leave-other-0": "8",
                                         "label__new-spare-payroll-0": "EMP201 submissions",
                                         "hours__new-spare-payroll-0": "1.5"})
    assert r.status_code == 302
    with app.app_context():
        u = db.session.get(User, uid)
        b = wb_trainee_week(u, wk)
        assert b["leave_hours"] == 8 and b["capacity"] == 32
        assert b["totals"]["accounting"] == 5 and b["totals"]["payroll"] == 1.5
        assert b["plan"] == 5 + 1.5 + 2 + 1 and b["free"] == 32 - 9.5        # review 2 + unbillable 1
        row = next(r for r in b["sections"]["accounting"] if r["task"] and r["task"].id == tid)
        assert row["status"] == "Carried forward" and row["remaining"] == 1
        # next week: 5 hrs planned before, 1 left - suggested in the due week
        nb = wb_trainee_week(u, wk + timedelta(weeks=1))
        row = next(r for r in nb["sections"]["accounting"] if r["task"] and r["task"].id == tid)
        assert row["used"] == 5 and row["suggested"] == 1
    page = m.get(f"/whiteboard?week={wk.isoformat()}&trainee={uid}").get_data(as_text=True)
    assert "Board Co" in page and "EMP201 submissions" in page and "Annual leave" in page
    assert m.get("/whiteboard/month-ahead").status_code == 200 and m.get("/whiteboard/settings").status_code == 200
    # trainees see only their own whiteboard, read-only; managers do the planning
    tr = app.test_client(); login(tr, "wb.trainee@example.com")
    for url in (f"/whiteboard/mine?week={wk.isoformat()}", f"/whiteboard?week={wk.isoformat()}&trainee=999"):
        mine = tr.get(url).get_data(as_text=True)
        assert "My whiteboard" in mine and "Board Co" in mine and "Annual leave" in mine
        assert "Aisha Patel" not in mine                               # no other trainee's block
        assert 'class="wb-hrs"' not in mine and "Save my updates" in mine   # status/note only, no hours
    assert "My week" in tr.get("/").get_data(as_text=True)            # dashboard card
    assert tr.post("/whiteboard/save", data={"csrf_token": "tok", "trainee_id": uid}).status_code == 403
    assert tr.get("/whiteboard/month-ahead").status_code == 403 and tr.get("/whiteboard/settings").status_code == 403


def test_whiteboard_annual_turn(app):
    """An annual engagement is on the trainee's plan only when it's their turn (not while with the reviewer)."""
    from models import Client, ClientService, Service, User, week_ending
    from services import generate_tasks_for_period, stage_action, wb_trainee_week
    from datetime import date
    with app.app_context():
        u = User.query.filter_by(email="kabelo.molefe@example.com").first()
        mgr = User.query.filter_by(email="megan.smith@example.com").first()
        comp = Service.query.filter_by(name="Compilation").one()
        c = Client(name="Turn Co", code="TURN", year_end_month=2, deadline_day=25, active=True)
        db.session.add(c); db.session.flush()
        cs = ClientService(client_id=c.id, template_id=comp.templates[0].id, assignee_id=u.id, reviewer_id=mgr.id)
        db.session.add(cs); db.session.commit()
        generate_tasks_for_period("2027-03", service_ids=[cs.id])
        t = Task.query.filter_by(client_id=c.id).one()
        wk = week_ending(date(2027, 3, 10))
        on = lambda: any(r["task"] and r["task"].id == t.id and not r["grey"]
                         for r in wb_trainee_week(u, wk)["sections"]["annual"])
        t.planned_month = "2027-04"; db.session.commit()
        assert not on()                                   # planned for April - not on the March plan
        t.planned_month = "2027-03"; db.session.commit()
        assert on()                                       # planned this month, trainee's turn
        stage_action(u, t, "start"); db.session.commit()
        # jump to manager review: with the reviewer -> off the trainee's plan
        t.stage = "Manager review"; t.status = "review"; db.session.commit()
        assert not on()
        stage_action(mgr, t, "send_back", notes=["Fix note 3"]); db.session.commit()
        assert on()                                       # review notes to clear -> back on the plan


def test_trainee_updates_own_whiteboard_rows(app):
    """Trainees can set status / reason / note on their own rows, but not planned hours or other people's rows."""
    from datetime import date
    from models import User, WhiteboardEntry, week_ending
    from services import wb_trainee_week
    with app.app_context():
        u = User.query.filter_by(email="aisha.patel@example.com").first()
        wk = week_ending(date.today())
        block = wb_trainee_week(u, wk)
        row = next(r for s in ("accounting", "payroll") for r in block["sections"][s] if r["task"] and not r["grey"])
        tid = row["task"].id
        e = WhiteboardEntry.query.filter_by(user_id=u.id, week_end=wk, task_id=tid).first()
        if e is None:
            e = WhiteboardEntry(user_id=u.id, week_end=wk, task_id=tid, section="accounting", kind="job")
            db.session.add(e)
        e.planned_hours = 3.0; db.session.commit()
        other = Task.query.filter(Task.assignee_id != u.id, Task.status != "completed").first().id
    c = app.test_client(); login(c, "aisha.patel@example.com")
    c.post("/whiteboard/mine/save", data={"csrf_token": "tok", "week": wk.isoformat(),
                                          f"hours__t{tid}": "99", f"status__t{tid}": "Carried forward",
                                          f"reason__t{tid}": "Client info late / queries", f"note__t{tid}": "Waiting for statements",
                                          f"status__t{other}": "Done", "hours__new-leave-other-0": "8",
                                          "label__new-leave-other-0": "Annual leave"})
    with app.app_context():
        e = WhiteboardEntry.query.filter_by(user_id=u.id, week_end=wk, task_id=tid).one()
        assert e.planned_hours == 3.0                                  # hours stay as the manager planned
        assert (e.status, e.reason, e.note) == ("Carried forward", "Client info late / queries", "Waiting for statements")
        assert not WhiteboardEntry.query.filter_by(task_id=other, week_end=wk, status="Done", user_id=u.id).count()
        assert not WhiteboardEntry.query.filter_by(user_id=u.id, week_end=wk, kind="leave", planned_hours=8,
                                                   label="Annual leave").filter(WhiteboardEntry.updated_by_id == u.id).count()


def test_drag_between_stages(app):
    """Dragging on a workflow board follows the same rules as the buttons, and every move is logged."""
    from models import Client, ClientService, Service, User
    from services import generate_tasks_for_period
    with app.app_context():
        comp = Service.query.filter_by(name="Compilation").one()
        kab = User.query.filter_by(email="kabelo.molefe@example.com").first()
        meg = User.query.filter_by(email="megan.smith@example.com").first()
        c = Client(name="Drag Co", code="DRAG", year_end_month=2, deadline_day=25, active=True)
        db.session.add(c); db.session.flush()
        cs = ClientService(client_id=c.id, template_id=comp.templates[0].id, assignee_id=kab.id, reviewer_id=meg.id)
        db.session.add(cs); db.session.commit()
        generate_tasks_for_period("2027-03", service_ids=[cs.id])
        t = Task.query.filter_by(client_id=c.id).one()
        tid, names = t.id, [s["name"] for s in t.stage_defs]
    k = app.test_client(); login(k, "kabelo.molefe@example.com")
    m = app.test_client(); login(m, "megan.smith@example.com")
    move = lambda cl, target, **d: cl.post(f"/tasks/{tid}/move", data=dict(d, csrf_token="tok", target=target))
    stage = lambda: (lambda t: (t.stage, t.status, t.returned))(db.session.get(Task, tid))
    r = move(k, 2)                                                    # skip ahead from Not started
    assert r.status_code == 400 and "can't be skipped" in r.json["error"]
    assert move(k, 0).status_code == 200                              # start -> Engagement setup
    r = move(k, 1)                                                    # checklist not ticked
    assert r.status_code == 400 and "checklist" in r.json["error"]
    with app.app_context():
        t = db.session.get(Task, tid)
        for i in (items := t.checklist):
            i["done"] = True
        t.checklist = items; db.session.commit()
    for target in (1, 2, 3):                                          # through to Manager review
        assert move(k, target, comment="moved on the board").status_code == 200
    with app.app_context():
        assert stage()[0] == "Manager review"
    assert move(k, 4).status_code == 400                              # the trainee can't approve their own work
    r = move(m, 2)                                                    # reviewer drags back without notes
    assert r.status_code == 400
    assert move(m, 2, notes="Fix the fixed asset note").status_code == 200
    with app.app_context():
        assert stage() == ("Manager review", "in_progress", True)     # sent back with review notes
        assert db.session.get(Task, tid).open_review_notes[0].text == "Fix the fixed asset note"
    r = move(m, 0)                                                    # manager moves it back: needs a reason
    assert r.status_code == 400 and "reason" in r.json["error"]
    assert move(m, 0, comment="Start again - wrong year").status_code == 200
    with app.app_context():
        t = db.session.get(Task, tid)
        assert t.stage == "Engagement setup"
        log = [u.comment for u in t.updates]
        assert any("Start again - wrong year" in x for x in log) and "moved on the board" in log
    # managers and partners can put a job on any stage, skipping ahead (logged)
    r = move(m, 4, comment="Already done before AddFlo")
    assert r.status_code == 200, r.json
    with app.app_context():
        t = db.session.get(Task, tid)
        assert t.stage == names[4]
        assert any("Moved from “Engagement setup” to" in (u.comment or "") for u in t.updates)
    r = move(m, -1, comment="Not started yet")                       # ...and back to Not started
    assert r.status_code == 200
    with app.app_context():
        assert db.session.get(Task, tid).stage is None
    r = move(k, 2)                                                    # trainees still can't skip
    assert r.status_code == 400 and "can't be skipped" in r.json["error"]


def _filled_import(template_bytes, staff, clients, services):
    import io
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(template_bytes))
    for tab, rows in (("Staff", staff), ("Clients", clients), ("Services", services)):
        ws = wb[tab]
        for i, row in enumerate(rows):
            for j, v in enumerate(row, 1):
                ws.cell(row=3 + i, column=j, value=v)   # row 2 is the example row (ignored)
    buf = io.BytesIO(); wb.save(buf); buf.seek(0)
    return buf


def test_client_import(app):
    from datetime import date
    from models import Client, ClientService, User
    a = app.test_client(); login(a, "admin@example.com") if False else None
    with app.app_context():
        if not User.query.filter_by(email="admin@example.com").first():
            db.session.add(User(email="admin@example.com", name="Admin", role="admin")); db.session.commit()
    a = app.test_client(); login(a, "admin@example.com")
    r = a.get("/import/template.xlsx")
    assert r.status_code == 200 and r.data[:2] == b"PK"
    tpl = r.data
    from openpyxl import load_workbook
    import io
    wb = load_workbook(io.BytesIO(tpl))
    assert wb.sheetnames == ["Read me", "Staff", "Clients", "Services", "Lists"]
    staff = [["new.trainee@example.com", "New Trainee", "Trainee", "Accounting", "Yes", 43, "In the due week", 1, 0, 0, 1],
             ["new.partner@example.com", "New Partner", "Partner", "", "No"]]
    clients = [["IMP001", "Imported Trading (Pty) Ltd", "Company", "", "9000000001", "4000000001", "7000000001",
                "February", "June", 15, "Two-monthly (Jan, Mar, May...)", "new.partner@example.com", "Sam", "sam@x.co",
                "Yes", 25, "Weekly", "Friday", None, "Yes", ""],
               ["IMP002", "Imported Trust", "Trust", "", "", "", "", 6, "", 25, "Not registered", "", "", "", "", "", "", "", "", "", ""]]
    services = [["IMP001", "Accounting", None, "new.trainee@example.com", "thandi.mokoena@example.com", 6],
                ["IMP001", "Payroll", None, None, None, 1.5],
                ["IMP001", "Payroll", "Wages pay run", "lerato.nkosi@example.com", None, 1],
                ["IMP001", "Audit", None, "kabelo.molefe@example.com", "megan.smith@example.com", 40],
                ["IMP002", "Compilation", None, "kabelo.molefe@example.com", "megan.smith@example.com", 12]]
    r = a.post("/import/preview", content_type="multipart/form-data", data={
        "csrf_token": "tok", "file": (_filled_import(tpl, staff, clients, services), "clients.xlsx")})
    html = r.get_data(as_text=True)
    assert "Ready to import" in html and "Imported Trading" in html, html[html.find("Problem"):][:800]
    with app.test_client() as _:
        pass
    with a.session_transaction() as s:
        token = s["import_token"]
    r = a.post("/import/apply", data={"csrf_token": "tok", "token": token})
    assert r.status_code == 302
    with app.app_context():
        c = Client.query.filter_by(code="IMP001").one()
        assert c.vat_category == "A" and c.deadline_day == 15 and c.year_end_month == 2 and c.anniversary_month == 6
        assert c.partner.email == "new.partner@example.com" and c.pay_salaries and c.wages_frequency == "weekly"
        assert {s.name for s in c.active_services} == {"Accounting", "Payroll", "Audit"}
        alloc = {s.template.name: (s.assignee.email if s.assignee else None, s.reviewer.email if s.reviewer else None, s.budget_hours)
                 for s in ClientService.query.filter_by(client_id=c.id, active=True)}
        assert alloc["Monthly accounting"] == ("new.trainee@example.com", "thandi.mokoena@example.com", 6)
        assert alloc["Salaries pay run"] == ("new.trainee@example.com", "thandi.mokoena@example.com", 1.5)  # payroll follows accounting
        assert alloc["Wages pay run"][0] == "lerato.nkosi@example.com" and alloc["Wages pay run"][2] == 1   # job override
        assert alloc["Audit"] == ("kabelo.molefe@example.com", "megan.smith@example.com", 40)
        u = User.query.filter_by(email="new.trainee@example.com").one()
        assert u.role == "staff" and u.wb_hours_week == 43 and u.division.name == "Accounting"
        assert Client.query.filter_by(code="IMP002").one().vat_category == ""
    # importing again updates instead of duplicating
    clients[1][1] = "Imported Trust (renamed)"
    a.post("/import/preview", content_type="multipart/form-data", data={
        "csrf_token": "tok", "file": (_filled_import(tpl, staff, clients, services), "clients.xlsx")})
    with a.session_transaction() as s:
        token = s["import_token"]
    a.post("/import/apply", data={"csrf_token": "tok", "token": token})
    with app.app_context():
        assert Client.query.filter_by(code="IMP002").count() == 1
        assert Client.query.filter_by(code="IMP002").one().name == "Imported Trust (renamed)"
    # a sheet with mistakes is refused, with row numbers
    bad_clients = [["BAD1", "Bad Co", "Company", "", "", "", "", "Febtober", "", 20, "Weekly", "", "", "", "", "", "", "", "", "", ""]]
    bad_services = [["BAD1", "Accounting"], ["BAD1", "VAT submissions only"], ["NOPE", "Audit"],
                    ["IMP001", "Accounting", None, "nobody@example.com"]]
    r = a.post("/import/preview", content_type="multipart/form-data", data={
        "csrf_token": "tok", "file": (_filled_import(tpl, [], bad_clients, bad_services), "bad.xlsx")})
    html = r.get_data(as_text=True)
    assert "problem(s) to fix" in html and "Import now" not in html
    assert "is not a month" in html and "NOPE" in html and "nobody@example.com" in html
    # only admins can import
    m = app.test_client(); login(m, "thandi.mokoena@example.com")
    assert m.get("/import").status_code == 403


def test_branding(app):
    import io
    from models import Setting, User
    with app.app_context():
        if not User.query.filter_by(email="admin@example.com").first():
            db.session.add(User(email="admin@example.com", name="Admin", role="admin")); db.session.commit()
    anon = app.test_client()
    assert "AddFlo" in anon.get("/login").get_data(as_text=True)           # default name
    assert anon.get("/brand/logo").status_code in (200, 302)                   # logo is public (sign-in page)
    a = app.test_client(); login(a, "admin@example.com")
    r = a.post("/branding", content_type="multipart/form-data", data={
        "csrf_token": "tok", "name": "AddFlo", "primary": "#0A3D62", "accent": "not-a-colour",
        "logo": (io.BytesIO(PNG), "addfin-logo.png")})
    assert r.status_code == 302
    page = a.get("/").get_data(as_text=True)
    assert "--nav-bg: #0a3d62" in page and "AddFlo" in page
    with app.app_context():
        assert db.session.get(Setting, "brand_accent") is None                 # invalid colour ignored
    r = anon.get("/brand/logo")
    assert r.status_code == 200 and r.data == PNG
    t = app.test_client(); login(t, "aisha.patel@example.com")
    assert t.get("/branding").status_code == 403
    a.post("/branding", data={"csrf_token": "tok", "action": "reset"})
    with app.app_context():
        assert not Setting.query.filter(Setting.key.like("brand_%")).count()


def test_oauth_error_messages(app):
    from unittest import mock
    from authlib.integrations.base_client.errors import MismatchingStateError, OAuthError
    c = app.test_client()
    cases = [(MismatchingStateError(), "mismatching_state"),
             (OAuthError(error="invalid_client", description="Unauthorized"), "invalid_client"),
             (OAuthError(error="invalid_grant"), "invalid_grant")]
    for exc, expect in cases:
        with mock.patch("authlib.integrations.flask_client.apps.FlaskOAuth2App.authorize_access_token", side_effect=exc):
            r = c.get("/auth/callback", follow_redirects=True)
        assert expect in r.get_data(as_text=True)


def test_canonical_host_redirect(app, monkeypatch):
    monkeypatch.setenv("APP_URL", "https://addflo-test-123.africa-south1.run.app")
    c = app.test_client()
    r = c.get("/login?next=/tasks", base_url="https://addflo-test-xyz-bq.a.run.app")
    assert r.status_code == 301 and r.headers["Location"] == "https://addflo-test-123.africa-south1.run.app/login?next=/tasks"
    r = c.get("/login", base_url="https://addflo-test-123.africa-south1.run.app")
    assert r.status_code == 200                                  # the official address is served normally
    assert c.post("/cron/reminders", base_url="https://addflo-test-xyz-bq.a.run.app").status_code == 403  # cron not redirected


def test_logo_upload_checks_and_fallback(app, monkeypatch):
    import io
    from models import Setting, User
    with app.app_context():
        if not User.query.filter_by(email="admin@example.com").first():
            db.session.add(User(email="admin@example.com", name="Admin", role="admin")); db.session.commit()
    a = app.test_client(); login(a, "admin@example.com")
    # a file named .png that isn't an image is refused
    r = a.post("/branding", content_type="multipart/form-data", follow_redirects=True, data={
        "csrf_token": "tok", "name": "AddFlo", "logo": (io.BytesIO(b"%PDF-1.4 not an image"), "logo.png")})
    assert "a PNG, JPG, WEBP or SVG image, so it can" in r.get_data(as_text=True)
    # an SVG with an embedded picture is accepted and served as SVG, allowing data: images inside
    svg = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"><image href="data:image/png;base64,AAAA"/></svg>'
    a.post("/branding", content_type="multipart/form-data", data={"csrf_token": "tok", "name": "AddFlo",
                                                                  "logo": (io.BytesIO(svg), "Addfin logo.svg")})
    r = app.test_client().get("/brand/logo")
    assert r.status_code == 200 and r.mimetype == "image/svg+xml" and "img-src data:" in r.headers["Content-Security-Policy"]
    # if storage can't deliver the file, fall back to the built-in logo instead of a broken image
    import app as app_module
    monkeypatch.setattr(app_module, "storage_load", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bucket down")))
    r = app.test_client().get("/brand/logo")
    assert r.status_code == 302 and r.headers["Location"].endswith("/static/brand/logo.svg")
    a.post("/branding", data={"csrf_token": "tok", "action": "reset"})


def test_whiteboard_spare_row_dropdowns(app):
    from datetime import date
    from models import User, WhiteboardEntry, week_ending, Client
    with app.app_context():
        u = User.query.filter_by(email="lerato.nkosi@example.com").first()
        uid, wk = u.id, week_ending(date.today())
        pay_client = next(cs.client for cs in u_services(u) if cs.template.division.name == "Payroll")
        cid, cname = pay_client.id, pay_client.name
    m = app.test_client(); login(m, "sipho.dlamini@example.com")
    page = m.get(f"/whiteboard?week={wk.isoformat()}&trainee={uid}").get_data(as_text=True)
    assert "EMP201 submissions" in page and "Provisional tax (IRP6)" in page and "Other… (type it)" in page
    m.post("/whiteboard/save", data={"csrf_token": "tok", "week": wk.isoformat(), "trainee_id": uid,
                                     "client__new-spare-payroll-0": cid, "label__new-spare-payroll-0": "UIF / COIDA",
                                     "hours__new-spare-payroll-0": "2",
                                     "label__new-spare-other-0": "__other", "labeltext__new-spare-other-0": "Mentoring a new trainee",
                                     "hours__new-spare-other-0": "1"})
    with app.app_context():
        rows = {(e.section, e.label, e.client_id, e.planned_hours) for e in
                WhiteboardEntry.query.filter_by(user_id=uid, week_end=wk, kind="spare")}
        assert ("payroll", "UIF / COIDA", cid, 2.0) in rows and ("other", "Mentoring a new trainee", None, 1.0) in rows


def u_services(u):
    from models import ClientService
    return ClientService.query.filter_by(assignee_id=u.id, active=True).all()


def test_stay_signed_in_30_days(app):
    from datetime import timedelta
    assert app.permanent_session_lifetime == timedelta(days=30)
    c = app.test_client(); login(c, "aisha.patel@example.com")
    with c.session_transaction() as s:
        s.permanent = True
    r = c.get("/")
    cookie = r.headers.get("Set-Cookie", "")
    assert "Expires=" in cookie or "Max-Age=" in cookie            # a lasting cookie, renewed on each visit
    # a deactivated user is signed out straight away, whatever the cookie says
    from models import User
    with app.app_context():
        u = User.query.filter_by(email="aisha.patel@example.com").first(); u.active = False; db.session.commit()
    assert c.get("/").status_code == 302
    with app.app_context():
        u = User.query.filter_by(email="aisha.patel@example.com").first(); u.active = True; db.session.commit()


def test_invoice_reminders_google_tasks(app, monkeypatch):
    """Reaching Finalisation creates the partner's invoice task in Google Tasks; ticking either side closes both."""
    import gtasks
    from models import Client, ClientService, InvoiceReminder, Service, User
    from services import generate_tasks_for_period
    calls = []
    google = {"status": "needsAction"}

    def fake_api(user, method, path, json=None, params=None):
        calls.append((user.email, method, path, json))
        if path == "/users/@me/lists" and method == "GET":
            return {"items": []}
        if path == "/users/@me/lists" and method == "POST":
            return {"id": "LIST1", "title": json["title"]}
        if method == "POST":
            return {"id": "GT1"}
        if method == "GET":
            return dict(google)
        return {}
    monkeypatch.setattr(gtasks, "api", fake_api)
    with app.app_context():
        comp = Service.query.filter_by(name="Compilation").one()
        kab = User.query.filter_by(email="kabelo.molefe@example.com").first()
        meg = User.query.filter_by(email="megan.smith@example.com").first()
        riaan = User.query.filter_by(email="riaan.venter@example.com").first()
        riaan.gtasks_refresh_token = gtasks.encrypt("refresh-abc")      # partner has connected Google Tasks
        c = Client(name="Invoice Me (Pty) Ltd", code="INVME", year_end_month=2, deadline_day=25, partner_id=riaan.id, active=True)
        db.session.add(c); db.session.flush()
        cs = ClientService(client_id=c.id, template_id=comp.templates[0].id, assignee_id=kab.id, reviewer_id=meg.id)
        db.session.add(cs); db.session.commit()
        generate_tasks_for_period("2027-03", service_ids=[cs.id])
        t = Task.query.filter_by(client_id=c.id).one()
        # jump to the stage before Finalisation (Client approval), checklist ticked
        t.stage, t.status = "Client approval", "awaiting_client"
        items = t.checklist
        for i in items:
            if i.get("stage") == "Client approval":
                i["done"] = True
        t.checklist = items; db.session.commit()
        tid, rid, comp_tid, kab_id, meg_id = t.id, riaan.id, comp.templates[0].id, kab.id, meg.id
        assert gtasks.decrypt(riaan.gtasks_refresh_token) == "refresh-abc"      # stored encrypted
        assert "refresh-abc" not in riaan.gtasks_refresh_token
    k = app.test_client(); login(k, "kabelo.molefe@example.com")
    k.post(f"/tasks/{tid}/action", data={"csrf_token": "tok", "action": "complete", "comment": "Signed AFS received"})
    with app.app_context():
        rem = InvoiceReminder.query.filter_by(task_id=tid).one()
        assert rem.partner_id == rid and rem.status == "open" and rem.google_task_id == "GT1"
    created = [c for c in calls if c[1] == "POST" and c[2] == "/lists/LIST1/tasks"]
    assert any(c[0] == "riaan.venter@example.com" and "Invoice Invoice Me (Pty) Ltd" in c[3]["title"] for c in created)
    # the partner sees it on the dashboard
    p = app.test_client(); login(p, "riaan.venter@example.com")
    assert "Invoice Me (Pty) Ltd" in p.get("/").get_data(as_text=True)
    # partner ticks it in Gmail -> AddFlo ticks 'Invoice client' on the job
    google["status"] = "completed"
    with app.app_context():
        assert gtasks.sync_from_google() >= 1
        t = db.session.get(Task, tid)
        inv = next(i for i in t.checklist if i["item"].lower() == "invoice client")
        assert inv["done"] and InvoiceReminder.query.filter_by(task_id=tid).one().status == "done"
    # a partner who hasn't connected still gets the in-app reminder (no Google call)
    with app.app_context():
        lz = User.query.filter_by(email="lindiwe.zulu@example.com").first()
        c2 = Client(name="No Gmail Co", code="NOGM", year_end_month=2, deadline_day=25, partner_id=lz.id, active=True)
        db.session.add(c2); db.session.flush()
        cs2 = ClientService(client_id=c2.id, template_id=comp_tid, assignee_id=kab_id, reviewer_id=meg_id)
        db.session.add(cs2); db.session.commit()
        generate_tasks_for_period("2027-03", service_ids=[cs2.id])
        t2 = Task.query.filter_by(client_id=c2.id).one()
        t2.stage, t2.status = "Client approval", "awaiting_client"
        items = t2.checklist
        for i in items:
            if i.get("stage") == "Client approval":
                i["done"] = True
        t2.checklist = items; db.session.commit()
        t2id = t2.id
    before = len(calls)
    k.post(f"/tasks/{t2id}/move", data={"csrf_token": "tok", "target": 6})    # drag into Finalisation
    with app.app_context():
        rem2 = InvoiceReminder.query.filter_by(task_id=t2id).one()
        assert rem2.status == "open" and rem2.google_task_id is None and len(calls) == before
    # the trainee ticks 'Invoice client' in AddFlo -> the reminder closes
    with app.app_context():
        t2 = db.session.get(Task, t2id)
        idx = next(i for i, it in enumerate(t2.checklist) if it["item"].lower() == "invoice client")
    k.post(f"/tasks/{t2id}/checklist", data={"csrf_token": "tok", "scope": "Finalisation", "done": [str(idx)]})
    with app.app_context():
        assert InvoiceReminder.query.filter_by(task_id=t2id).one().status == "done"


def test_stylesheet_is_versioned_and_long_cached(app):
    import re
    client = app.test_client()
    html = client.get("/login").get_data(as_text=True)
    m = re.search(r'href="(/static/style\.css\?v=[0-9a-f]{12})"', html)
    assert m, "stylesheet link should carry a content hash"
    assert "--css-loaded" in html or "main-css" in html
    r = client.get(m.group(1))
    assert r.status_code == 200
    assert "max-age=31536000" in r.headers["Cache-Control"]
    assert b"--css-loaded: 1" in r.data
    r.close()


def test_clients_filter_by_entity_type(app):
    from models import normalize_entity_type
    assert normalize_entity_type("cc") == "Close Corporation"
    assert normalize_entity_type(" pty ltd ") == "Company"
    assert normalize_entity_type("NPO") == "NPC / NPO"
    assert normalize_entity_type("Some new type") == "Some new type"
    with app.app_context():
        pid = User.query.filter_by(email="thandi.mokoena@example.com").first().id
        db.session.add_all([Client(name="Zz Filter Trust", code="ZZT1", entity_type="Trust", active=True, partner_id=pid),
                            Client(name="Zz Filter CC", code="ZZC1", entity_type="Close Corporation", active=True,
                                   partner_id=pid)])
        db.session.commit()
    c = app.test_client(); login(c, "thandi.mokoena@example.com")
    html = c.get("/clients?type=Trust").get_data(as_text=True)
    assert "Zz Filter Trust" in html and "Zz Filter CC" not in html
    assert "Filter by entity type" in html and ">CC <span" in html
    html = c.get("/clients?type=Close+Corporation&q=Zz").get_data(as_text=True)
    assert "Zz Filter CC" in html and "Zz Filter Trust" not in html
    with app.app_context():
        Client.query.filter(Client.code.in_(["ZZT1", "ZZC1"])).delete(synchronize_session=False)
        db.session.commit()


def test_workflow_figures_open_client_list(app):
    import re
    c = app.test_client(); login(c, "thandi.mokoena@example.com")
    with app.app_context():
        from models import Division
        d = Division.query.filter_by(name="Accounting").first()
        did = d.id
    html = c.get(f"/workflows/{did}", follow_redirects=False)
    if html.status_code == 302:
        html = c.get(html.headers["Location"])
    page = html.get_data(as_text=True)
    links = re.findall(r'href="([^"]*state=not_started[^"]*)"', page)
    assert links, "Not started figures should be links"
    drill = c.get(links[0].replace("&amp;", "&")).get_data(as_text=True)
    assert 'id="jobs"' in drill and "not started" in drill and "Clear filter" in drill
    assert "Not started</td>" in drill


def test_my_work_shows_only_jobs_on_my_plate(app):
    """A job is on exactly one person's plate: trainee while working, manager at review, partner at partner review."""
    from services import my_plate
    with app.app_context():
        t = next(t for t in Task.query.filter(Task.status.in_(["not_started", "in_progress"])).all()
                 if t.stage_defs and any(s["kind"] == "review" for s in t.stage_defs)
                 and any(s["kind"] == "partner" for s in t.stage_defs) and t.assignee_id and t.reviewer_id
                 and (t.partner_id or (t.client and t.client.partner_id)) and not t.returned)
        tid, old_stage, old_status = t.id, t.stage, t.status
        trainee, manager = t.assignee, t.reviewer
        partner = t.partner or t.client.partner
        review = next(s["name"] for s in t.stage_defs if s["kind"] == "review")
        pstage = next(s["name"] for s in t.stage_defs if s["kind"] == "partner")

        def holders():
            job = db.session.get(Task, tid)
            return {u.email for u in (trainee, manager, partner) if job in my_plate(u)[0]}

        first_trainee_stage = next(s["name"] for s in t.stage_defs if s["kind"] in ("", "vat"))
        t.stage, t.status = first_trainee_stage, "in_progress"; db.session.commit()
        assert holders() == {trainee.email}
        t.stage, t.status = review, "review"; db.session.commit()
        assert holders() == {manager.email}
        t.stage = pstage; db.session.commit()
        assert holders() == {partner.email}
        trainee_email, manager_email = trainee.email, manager.email
        t.stage, t.status = old_stage, old_status; db.session.commit()
    # the page: the manager's My work count equals the jobs listed, and the trainee's job isn't there
    c = app.test_client(); login(c, manager_email)
    html = c.get("/tasks?assignee=me&status=open&period=all").get_data(as_text=True)
    assert "waiting for you to action" in html and "Your next step" in html


def test_my_work_page_count_matches_plate(app):
    import re
    from services import my_plate
    with app.app_context():
        u = User.query.filter_by(email="aisha.patel@example.com").first()
        expected, email = len(my_plate(u)[0]), u.email
    assert expected > 0
    c = app.test_client(); login(c, email)
    html = c.get("/tasks?assignee=me&status=open&period=all").get_data(as_text=True)
    assert re.search(r"<b>(\d+)</b> jobs? waiting for you to action", html).group(1) == str(expected)


def test_dashboard_follows_showing_choice_but_my_work_does_not(app):
    """Dashboard figures follow 'Showing' (My clients / department / whole firm); My work is always your own plate."""
    from services import dashboard_data, my_plate
    with app.app_context():
        u = User.query.filter_by(email="thandi.mokoena@example.com").first()
        period = Task.query.order_by(Task.period.desc()).first().period
        u.view_scope = "mine"; mine = dashboard_data(period, date.today(), None, u)
        u.view_scope = "all"; firm = dashboard_data(period, date.today(), None, u)
        plate_mine = [t.id for t in my_plate(u)[0]]
        u.view_scope = "mine"
        assert plate_mine == [t.id for t in my_plate(u)[0]]
    assert mine != firm, "whole-firm view should show more than My clients"


def test_job_with_client_off_my_work_but_on_workflow(app):
    from services import my_plate
    with app.app_context():
        t = next(t for t in Task.query.filter(Task.status.in_(["not_started", "in_progress"])).all()
                 if t.assignee_id and any(s["kind"] == "client" for s in t.stage_defs) and not t.returned)
        tid, old_stage, old_status = t.id, t.stage, t.status
        t.stage = next(s["name"] for s in t.stage_defs if s["kind"] == "client"); t.status = "awaiting_client"
        db.session.commit()
        trainee = t.assignee
        now, waiting = my_plate(trainee)
        assert tid not in [x.id for x in now] and tid in [x.id for x in waiting]
        email, cname = trainee.email, t.client.name
        did, tpl_id = t.division_id, t.template_id
    c = app.test_client(); login(c, email)
    html = c.get("/tasks?assignee=me&status=open&period=all").get_data(as_text=True)
    assert f'href="/tasks/{tid}?' not in html, "a job with the client is not on My work"
    board = c.get(f"/workflows/{did}?t={tpl_id}&period=all").get_data(as_text=True)
    assert f'data-task="{tid}"' in board, "...but it stays on the workflow board"
    with app.app_context():
        t = db.session.get(Task, tid); t.stage, t.status = old_stage, old_status; db.session.commit()


def test_unticking_a_service_removes_its_jobs_and_ticking_restores_them(app):
    """Untick a service on the client: its open jobs leave the workflows. Tick it again: they come back."""
    import re
    from models import ClientService, Service
    with app.app_context():
        svc = next(cs for cs in ClientService.query.filter_by(active=True).all()
                   if Task.query.filter(Task.service_id == cs.id, Task.status.in_(["not_started", "in_progress"])).count()
                   and cs.template and cs.template.stage_defs)
        cid, sid = svc.client_id, svc.id
        open_ids = [t.id for t in Task.query.filter(Task.service_id == sid, Task.status.in_(["not_started", "in_progress",
                                                                                            "awaiting_client", "review"]))]
        did, tpl_id = svc.template.division_id, svc.template_id
    c = app.test_client(); login(c, "thandi.mokoena@example.com")
    page = c.get(f"/clients/{cid}").get_data(as_text=True)
    form = page[page.index('action="/clients/%d/services"' % cid):]
    form = form[:form.index("</form>")]
    data = {"csrf_token": "tok"}
    for name, value in re.findall(r'<input[^>]*type="checkbox"[^>]*name="([^"]+)"[^>]*value="([^"]*)"[^>]*checked', form):
        data[name] = value
    for name in re.findall(r'<input[^>]*type="checkbox"[^>]*name="([^"]+)"[^>]*checked', form):
        data.setdefault(name, "on")
    for m in re.finditer(r'<select[^>]*name="([^"]+)"[^>]*>(.*?)</select>', form, re.S):
        sel = re.search(r'<option[^>]*value="([^"]*)"[^>]*selected', m.group(2))
        data[m.group(1)] = sel.group(1) if sel else ""
    for name, value in re.findall(r'<input[^>]*name="([^"]+)"[^>]*value="([^"]*)"', form):
        if "checkbox" not in name:
            data.setdefault(name, value)
    with app.app_context():
        owning = [sv.id for sv in Service.query.all() if any(t.id == tpl_id for t in sv.templates)]
    off = {k: v for k, v in data.items() if not any(k == f"service_{o}" for o in owning)}
    r = c.post(f"/clients/{cid}/services", data=off, follow_redirects=True)
    assert "removed from the workflows" in r.get_data(as_text=True)
    with app.app_context():
        assert all(db.session.get(Task, i).status == "not_applicable" for i in open_ids)
    board = c.get(f"/workflows/{did}?t={tpl_id}&period=all").get_data(as_text=True)
    assert not any(f'data-task="{i}"' in board for i in open_ids)
    r = c.post(f"/clients/{cid}/services", data=data, follow_redirects=True)
    with app.app_context():
        assert all(db.session.get(Task, i).status != "not_applicable" for i in open_ids)



def test_old_audit_template_and_its_jobs_are_upgraded(app):
    """A database still on the first Audit stages moves to the firm's exact template; jobs keep their place."""
    from models import Service
    from seed import AUDIT_STAGES, AUDIT_STAGES_V1, upgrade_stage_templates
    from services import build_checklist
    with app.app_context():
        tpl = Service.query.filter_by(name="Audit").one().templates[0]
        old_stages = tpl.stages
        tpl.stages = AUDIT_STAGES_V1
        job = Task(title="Audit", period="2099-01", client_id=None, division_id=tpl.division_id, template_id=tpl.id,
                   stage="Client approval", status="awaiting_client")
        job.checklist = build_checklist(tpl, False)
        items = job.checklist
        for it in items:
            if it["stage"] in ("Engagement setup", "Client information", "Fieldwork"):
                it["done"] = True
        job.checklist = items
        db.session.add(job); db.session.commit()
        assert upgrade_stage_templates() >= 1
        db.session.refresh(job); db.session.refresh(tpl)
        assert tpl.stages == AUDIT_STAGES and job.stage == "Client Approval"
        by = {(i["stage"], i["item"]): i["done"] for i in job.checklist}
        assert by[("Engagement Setup", "Engagement Letter on file")] is True
        assert by[("Manager review", "Manager review completed")] is True     # stage already passed
        assert by[("Finalisation", "Invoice Client")] is False
        db.session.delete(job); tpl.stages = old_stages; db.session.commit()


def test_month_ahead_free_counts_suggested_hours(app):
    """Free = capacity - (planned + suggested); typed hours replace the suggestion."""
    from services import wb_trainee_week, wb_trainees
    from models import week_ending
    from datetime import timedelta
    with app.app_context():
        found = None
        for u in wb_trainees():
            for k in range(8):
                b = wb_trainee_week(u, week_ending(date.today()) + timedelta(days=7 * k))
                if b["suggested_open"] > 0:
                    found = b; break
            if found: break
        assert found, "sample data should have suggested hours somewhere"
        b = found
        assert abs(b["free_outlook"] - (b["capacity"] - b["plan"] - b["suggested_open"])) < 1e-9
        assert b["free_outlook"] < b["free"]


def test_admin_can_invite_someone_outside_the_firm(app):
    with app.app_context():
        if not User.query.filter_by(email="admin@example.com").first():
            db.session.add(User(email="admin@example.com", name="Admin", role="admin")); db.session.commit()
    c = app.test_client(); login(c, "admin@example.com")
    r = c.post("/users", data={"csrf_token": "tok", "action": "invite", "email": "helper@otherfirm.co.za", "role": "staff"},
               follow_redirects=True)
    assert "Outside the firm" in r.get_data(as_text=True)          # refused until ticked
    with app.app_context():
        assert not User.query.filter_by(email="helper@otherfirm.co.za").first()
    r = c.post("/users", data={"csrf_token": "tok", "action": "invite", "email": "helper@otherfirm.co.za", "role": "staff",
                               "outside": "on"}, follow_redirects=True)
    assert "helper@otherfirm.co.za added" in r.get_data(as_text=True)
    with app.app_context():
        u = User.query.filter_by(email="helper@otherfirm.co.za").one()
        assert u.active and u.role == "staff"
        db.session.delete(u); db.session.commit()


def test_checklist_autosave_returns_progress(app):
    with app.app_context():
        t = next(t for t in Task.query.filter(Task.status.in_(["in_progress"])).all()
                 if t.current_stage and t.stage_checklist(t.current_stage["name"]) and t.assignee and not t.returned)
        tid, stage, email = t.id, t.current_stage["name"], t.assignee.email
        idxs = [str(i) for i, _ in t.stage_checklist(stage)]
    c = app.test_client(); login(c, email)
    r = c.post(f"/tasks/{tid}/checklist", data={"csrf_token": "tok", "scope": stage, "done": idxs},
               headers={"X-AddFlo-Autosave": "1"})
    assert r.status_code == 200 and r.json["ok"] and r.json["done"] == len(idxs) and r.json["current_open"] == 0
    with app.app_context():
        assert all(i["done"] for i in db.session.get(Task, tid).checklist if i.get("stage") == stage)


def test_notifications_and_mentions(app):
    """Emails go to whoever's turn it is, to @mentioned people and to the people on the job for comments."""
    from models import EmailOutbox, Client, ClientService, Service
    from notify import find_mentions, render_mentions
    from services import generate_tasks_for_period
    with app.app_context():
        assert [u.email for u in find_mentions("@Aisha Patel please check")] == ["aisha.patel@example.com"]
        assert [u.email for u in find_mentions("thanks @kabelo.molefe!")] == ["kabelo.molefe@example.com"]
        assert find_mentions("email me at someone@example.com") == []
        assert 'class="mention">@Aisha Patel</span>' in render_mentions("ask @Aisha Patel <b>now</b>")
        assert "<b>" not in render_mentions("<b>x</b>")                       # comments stay escaped
        comp = Service.query.filter_by(name="Compilation").one()
        kab = User.query.filter_by(email="kabelo.molefe@example.com").first()
        meg = User.query.filter_by(email="megan.smith@example.com").first()
        riaan = User.query.filter_by(email="riaan.venter@example.com").first()
        c = Client(name="Notify Co", code="NOTE1", year_end_month=2, deadline_day=25, active=True, partner_id=riaan.id)
        db.session.add(c); db.session.flush()
        cs = ClientService(client_id=c.id, template_id=comp.templates[0].id, assignee_id=kab.id, reviewer_id=meg.id)
        db.session.add(cs); db.session.commit()
        generate_tasks_for_period("2027-03", service_ids=[cs.id])
        t = Task.query.filter_by(client_id=c.id).one()
        tid, kab_id, meg_id, riaan_id = t.id, kab.id, meg.id, riaan.id
        review_idx = next(i for i, s in enumerate(t.stage_defs) if s["kind"] == "review")
    mails = lambda: {(r.user_id, r.kind) for r in EmailOutbox.query.filter_by(task_id=tid).all()}
    k = app.test_client(); login(k, "kabelo.molefe@example.com")
    m = app.test_client(); login(m, "megan.smith@example.com")
    move = lambda cl, target, **d: cl.post(f"/tasks/{tid}/move", data=dict(d, csrf_token="tok", target=target))
    # manager puts the job on manager review -> nobody else's turn yet? it's the manager's own turn: no self-email
    r = move(m, review_idx, comment="ready"); assert r.status_code == 200, r.get_data(as_text=True)[:300]
    with app.app_context():
        assert (meg_id, "your_turn") not in mails()
        assert not any(u == kab_id for u, _ in mails())  # the trainee isn't next - no email
    # manager sends it back with notes -> trainee gets the review notes
    assert move(m, review_idx - 1, notes="Fix the cash flow").status_code == 200
    with app.app_context():
        assert (kab_id, "review_notes") in mails()
        row = EmailOutbox.query.filter_by(task_id=tid, user_id=kab_id).first()
        assert "Fix the cash flow" in row.body_text and row.status == "logged"   # no mailbox in tests: logged only
    # trainee clears the notes and resubmits -> the manager (next in line) is told
    with app.app_context():
        nid = db.session.get(Task, tid).open_review_notes[0].id
    k.post(f"/tasks/{tid}/action", data={"csrf_token": "tok", "action": "clear_note", "note_id": nid, "comment": "Fixed"})
    k.post(f"/tasks/{tid}/action", data={"csrf_token": "tok", "action": "resubmit"})
    with app.app_context():
        assert (meg_id, "your_turn") in mails()
    # the manager moves it between two trainee stages -> the trainee is still next in line and is told
    with app.app_context():
        EmailOutbox.query.filter_by(task_id=tid).delete(); db.session.commit()
    assert move(m, 0, comment="redo setup").status_code == 200
    with app.app_context():
        nxt = next(i for i, st in enumerate(db.session.get(Task, tid).stage_defs) if i > 0 and st["kind"] == "")
    assert move(m, nxt, comment="setup done").status_code == 200    # to the next *trainee* stage
    with app.app_context():
        assert EmailOutbox.query.filter_by(task_id=tid, user_id=kab_id, kind="your_turn").count() == 2
    # trainee comments and tags the partner -> partner: mention; manager: comment; trainee: nothing
    k.post(f"/tasks/{tid}/action", data={"csrf_token": "tok", "action": "comment", "target": 0,
                                         "comment": "@Riaan Venter can you look at the going concern note?"})
    with app.app_context():
        got = mails()
        assert any(u == riaan_id and "mention" in kind for u, kind in got)      # one email, even if also on the job
        assert (meg_id, "comment") in got
        assert not any(u == kab_id and kind in ("comment", "mention") for u, kind in got)
    assert k.get("/people/mentions.json").json[0]["name"]


def test_email_replies_become_comments(app, monkeypatch):
    import base64
    import addflo_mailbox as mb
    from models import EmailOutbox, TaskUpdate
    # reply addresses carry a signature, so other jobs' addresses can't be guessed
    with app.app_context():
        mb.save_connection("addflo@example.com", "refresh-token"); db.session.commit()
        a = mb.reply_address(42)
        assert a.startswith("addflo+job42.") and a.endswith("@example.com")
        assert mb.task_from_address(a) == 42
        assert mb.task_from_address(a.replace("job42", "job43")) is None
    # only the new text of a reply is kept
    body = "Done, see the updated recon.\n\nThanks\n\nOn Mon, 7 Dec 2026 at 09:00, AddFlo <addflo@example.com> wrote:\n> old text"
    assert mb.clean_reply(body) == "Done, see the updated recon."              # sign-off dropped too
    assert mb.clean_reply("Fine\n-- \nAisha Patel\nTrainee") == "Fine"
    with app.app_context():
        t = next(t for t in Task.query.filter(Task.status.in_(["in_progress"])).all()
                 if t.stage_defs and t.assignee and t.current_stage and t.current_stage["kind"] == "")
        tid, trainee = t.id, t.assignee.email
        addr = mb.reply_address(tid)
        # strangers can't post
        assert mb.apply_reply("someone@outside.com", tid, "hello").startswith("not added")
    # simulate Gmail: one reply in the inbox from the trainee, tagging a manager
    msg = {"id": "m1", "payload": {"headers": [{"name": "From", "value": f"Trainee <{trainee}>"},
                                               {"name": "To", "value": addr}],
                                   "mimeType": "text/plain",
                                   "body": {"data": base64.urlsafe_b64encode(
                                       b"Uploaded the bank statements @Megan Smith\n\nOn Tue wrote:\n> x").decode()}}}
    calls = []
    def fake_api(method, path, token, **kw):
        calls.append((method, path))
        if path == "/labels":
            return {"labels": []} if method == "GET" else {"id": "L1"}
        if path == "/messages":
            return {"messages": [{"id": "m1"}]}
        if path == "/messages/m1":
            return msg
        return {}
    monkeypatch.setattr(mb, "_access_token", lambda: "tok")
    monkeypatch.setattr(mb, "_api", fake_api)
    with app.app_context():
        st = mb.fetch_replies("https://addflo.test", "AddFlo")
        assert st["comments"] == 1
        last = TaskUpdate.query.filter_by(task_id=tid).order_by(TaskUpdate.id.desc()).first()
        assert last.comment.startswith("Uploaded the bank statements @Megan Smith") and "(by email)" in last.comment
        assert "old" not in last.comment and "> x" not in last.comment
        assert ("POST", "/messages/m1/modify") in calls                       # marked read + labelled
        meg = User.query.filter_by(email="megan.smith@example.com").first()
        assert EmailOutbox.query.filter(EmailOutbox.task_id == tid, EmailOutbox.user_id == meg.id,
                                        EmailOutbox.kind.contains("mention")).count()
        mb.disconnect(); db.session.commit()


def test_emails_go_out_from_the_mailbox_with_a_reply_address(app, monkeypatch):
    import base64
    import addflo_mailbox as mb
    import notify
    from models import EmailOutbox
    sent = []
    monkeypatch.setattr(mb, "_access_token", lambda: "tok")
    monkeypatch.setattr(mb, "_api", lambda method, path, token, **kw: sent.append(kw.get("json")) or {})
    with app.app_context():
        mb.save_connection("addflo@example.com", "refresh-token")
        t = Task.query.first()
        db.session.add(EmailOutbox(to_email="aisha.patel@example.com", task_id=t.id, subject="Hi", body_text="x",
                                   body_html="<p>x</p>"))
        db.session.commit()
        st = notify.send_pending(app_name="AddFlo")
        assert st["sent"] >= 1
        raw = next(r for r in (base64.urlsafe_b64decode(m["raw"]).decode() for m in sent if m) if "Subject: Hi" in r)
        assert "Reply-To: AddFlo <addflo+job%d." % t.id in raw and "From: AddFlo <addflo@example.com>" in raw
        mb.disconnect(); db.session.commit()
    with app.app_context():
        if not User.query.filter_by(email="admin@example.com").first():
            db.session.add(User(email="admin@example.com", name="Admin", role="admin")); db.session.commit()
    c = app.test_client(); login(c, "admin@example.com")
    assert "Connect mailbox" in c.get("/email").get_data(as_text=True)



def test_tagged_trainee_reply_lands_on_the_review_stage(app, monkeypatch):
    """A manager tags the trainee in a comment on Manager review; the trainee's email reply (or in-app reply)
    goes into that same Manager review section, though trainees can't otherwise comment there."""
    import base64
    import addflo_mailbox as mb
    from models import InboundReply, TaskUpdate
    with app.app_context():
        t = next(t for t in Task.query.filter(Task.status.in_(["in_progress", "not_started"])).all()
                 if t.assignee and t.reviewer and t.assignee.is_trainee and any(s["kind"] == "review" for s in t.stage_defs))
        ridx = next(i for i, s in enumerate(t.stage_defs) if s["kind"] == "review")
        rname, tid = t.stage_defs[ridx]["name"], t.id
        trainee, manager = t.assignee, t.reviewer
        assert not t.can_comment_on_stage(trainee, ridx)
        db.session.add(TaskUpdate(task_id=tid, user_id=manager.id, stage=rname,
                                  comment=f"@{trainee.display_name} test please review"))
        mb.save_connection("addflo@example.com", "refresh-token"); db.session.commit()
        t = db.session.get(Task, tid)
        assert t.can_comment_on_stage(trainee, ridx)          # tagged there -> may answer there
        addr, temail = mb.reply_address(tid, ridx), trainee.email
        assert mb.parse_reply_address(addr) == (tid, ridx)
    msg = {"id": "r-melanie", "payload": {"headers": [{"name": "From", "value": temail}, {"name": "To", "value": addr}],
                                          "mimeType": "text/plain",
                                          "body": {"data": base64.urlsafe_b64encode(b"Reviewed, all fine").decode()}}}
    def fake_api(method, path, token, **kw):
        if path == "/labels":
            return {"labels": [{"name": mb.LABEL, "id": "L1"}]}
        if path == "/messages":
            return {"messages": [{"id": "r-melanie"}]}
        if path == "/messages/r-melanie":
            return msg
        return {}
    monkeypatch.setattr(mb, "_access_token", lambda: "tok")
    monkeypatch.setattr(mb, "_api", fake_api)
    with app.app_context():
        mb._set("mailbox_label", ""); db.session.commit()
        st = mb.fetch_replies("https://addflo.test")
        assert st["comments"] == 1
        last = TaskUpdate.query.filter_by(task_id=tid).order_by(TaskUpdate.id.desc()).first()
        assert last.stage == rname and last.comment.startswith("Reviewed, all fine")
        log = InboundReply.query.filter_by(gmail_id="r-melanie").one()
        assert log.added and rname in log.result
        assert mb.fetch_replies("https://addflo.test")["comments"] == 0   # never added twice
        mb.disconnect(); db.session.commit()


def test_replies_not_added_are_retried_automatically(app, monkeypatch):
    """A reply that can't be added (here: from an address not on AddFlo yet) is retried every run and flows in
    once the reason is gone. The first run after a deploy looks back over the last 14 days."""
    import base64
    import addflo_mailbox as mb
    from models import InboundReply, TaskUpdate
    with app.app_context():
        t = next(t for t in Task.query.filter(Task.status.in_(["in_progress"])).all() if t.stage_defs and t.current_stage)
        tid, sidx = t.id, t.stage_index
        mb.save_connection("addflo@example.com", "refresh-token"); db.session.commit()
        addr = mb.reply_address(tid, sidx)
    queries = []
    msg = {"id": "retry-1", "payload": {"headers": [{"name": "From", "value": "new.manager@example.com"},
                                                    {"name": "To", "value": addr}],
                                        "mimeType": "text/plain",
                                        "body": {"data": base64.urlsafe_b64encode(b"Answer on the job").decode()}}}
    inbox = [{"id": "retry-1"}]
    def fake_api(method, path, token, **kw):
        if path == "/labels":
            return {"labels": [{"name": mb.LABEL, "id": "L1"}]}
        if path == "/messages":
            queries.append(kw["params"]["q"]); return {"messages": list(inbox)}
        if path == "/messages/retry-1":
            return msg
        return {}
    monkeypatch.setattr(mb, "_access_token", lambda: "tok")
    monkeypatch.setattr(mb, "_api", fake_api)
    with app.app_context():
        assert mb.fetch_replies()["comments"] == 0                       # not an AddFlo user yet -> not added
        assert queries[-1] == "newer_than:14d"                            # first run after deploy looks back
        assert not InboundReply.query.filter_by(gmail_id="retry-1").one().added
        inbox.clear()                                                      # labelled now: no longer "new"
        db.session.add(User(email="new.manager@example.com", name="New Manager", role="manager")); db.session.commit()
        assert mb.fetch_replies()["comments"] == 1                       # retried automatically -> added
        assert "-label" in queries[-1]
        assert InboundReply.query.filter_by(gmail_id="retry-1").one().added
        assert TaskUpdate.query.filter_by(task_id=tid).order_by(TaskUpdate.id.desc()).first().comment.startswith("Answer")
        mb.disconnect(); db.session.commit()


MELANIE = """Will start in 5min

*Please note that our offices will be closed for the festive season
from Friday, 11 December 2026, and will reopen on Tuesday, 5 January 2027. *

*Kind Regards,*


Email disclaimer: The information transmitted is intended only for the
person or entity to which it is addressed and may contain confidential
and/or privileged material."""


def test_email_reply_keeps_only_the_message():
    import addflo_mailbox as mb
    assert mb.clean_reply(MELANIE) == "Will start in 5min"
    assert mb.clean_reply("Thanks, all done.\n\nRegards\nAisha") == "Thanks, all done."
    assert mb.clean_reply("Regards") == "Regards"                       # never cut away the whole reply
    gmail_html = ('<div dir="ltr">Will start in 5min</div><br><div class="gmail_quote"><div class="gmail_attr">'
                  'On Mon wrote:</div><blockquote>old</blockquote></div><div><br></div>-- <br>'
                  '<div dir="ltr" class="gmail_signature" data-smartmail="gmail_signature"><b>Kind Regards,</b>'
                  '<div>Melanie</div><p>Email disclaimer: ...</p></div>')
    assert mb._ReplyHTML(gmail_html).text().strip().startswith("Will start in 5min")
    assert "Kind Regards" not in mb._ReplyHTML(gmail_html).text() and "old" not in mb._ReplyHTML(gmail_html).text()
    outlook = '<div>Looks good, approved.</div><div id="Signature">Megan Smith | Manager</div><hr><div>From: AddFlo</div>'
    assert mb._ReplyHTML(outlook).text() == "Looks good, approved."


def test_old_email_comments_are_tidied_and_moved_under_the_tag(app):
    import addflo_mailbox as mb
    from models import TaskUpdate
    with app.app_context():
        t = next(t for t in Task.query.all() if t.reviewer and t.assignee and len(t.stage_defs) > 2
                 and any(s["kind"] == "review" for s in t.stage_defs) and t.reviewer_id != t.assignee_id)
        rname = next(s["name"] for s in t.stage_defs if s["kind"] == "review")
        first = t.stage_defs[0]["name"]
        db.session.add(TaskUpdate(task_id=t.id, user_id=t.assignee_id, stage=rname,
                                  comment=f"@{t.reviewer.display_name} test please review"))
        db.session.flush()
        reply = TaskUpdate(task_id=t.id, user_id=t.reviewer_id, stage=first, comment=MELANIE + "\n\n(by email)")
        db.session.add(reply); mb._set("email_comments_tidied", ""); db.session.commit()
        assert mb.tidy_email_comments() >= 1
        db.session.refresh(reply)
        assert reply.comment == "Will start in 5min\n\n(by email)" and reply.stage == rname
        assert mb.tidy_email_comments() == 0                         # only once

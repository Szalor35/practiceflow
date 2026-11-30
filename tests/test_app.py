"""Run with:  python -m pytest -q"""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "t.db")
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
        t = Task.query.join(TaskTemplate).filter(TaskTemplate.requires_review.is_(True),
                                                 Task.status == "in_progress").first()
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
        # Feb = VAT month and provisional/ITR month for Feb year-end clients
        titles = {t.title for t in Task.query.filter_by(period="2027-02")}
        assert "VAT201 return (bi-monthly)" in titles
        assert "Provisional tax (IRP6)" in titles


def test_open_redirect_blocked(app):
    c = app.test_client()
    r = c.get("/login?next=//evil.com")
    with c.session_transaction() as s:
        assert s["next"] == "/"


def test_board_hides_year_end_work(app):
    with app.app_context():
        board_names = {t.name for t in TaskTemplate.query.filter_by(show_on_board=True)}
        hidden_names = {t.name for t in TaskTemplate.query.filter_by(show_on_board=False)}
    assert {"Bank reconciliations", "Payroll run", "EMP201 submission & payment", "VAT201 return (bi-monthly)"} <= board_names
    assert {"Annual financial statements", "CIPC annual return", "Income tax return (ITR14 / ITR12)",
            "Provisional tax (IRP6)", "EMP501 interim reconciliation"} <= hidden_names
    c = app.test_client(); login(c, "thandi.mokoena@example.com")
    from services import generate_tasks_for_period
    with app.app_context():
        generate_tasks_for_period("2027-02")  # Feb: AFS/CIPC/ITR/IRP6 fall due for some clients
    html = c.get("/board?period=2027-02").get_data(as_text=True)
    assert "Bank reconciliations" in html and "CIPC annual return" not in html and "Provisional tax" not in html
    html_all = c.get("/board?period=2027-02&all=1").get_data(as_text=True)
    assert "Provisional tax" in html_all


def test_pipeline_stages_and_signoff(app):
    from models import status_for_stage
    with app.app_context():
        tpl = TaskTemplate.query.filter_by(name="Annual financial statements").first()
        defs = tpl.stage_defs
        assert defs[0]["kind"] == "client" and defs[-1]["name"] == "Signed & issued"
        assert status_for_stage(defs, -1) == "not_started"
        assert status_for_stage(defs, 0) == "awaiting_client"
        assert status_for_stage(defs, len(defs) - 1) == "completed"
        t = Task.query.filter(Task.template_id == tpl.id, Task.status != "completed").first()
        assert t is not None, "demo data should contain open AFS jobs"
        tid, prep, rev = t.id, t.assignee.email, t.reviewer.email
        last = len(defs) - 1
    c = app.test_client(); login(c, prep)
    c.post(f"/tasks/{tid}/stage", data={"stage": "3", "csrf_token": "tok"})
    with app.app_context():
        t = db.session.get(Task, tid); assert t.stage == defs[3]["name"] and t.status == "in_progress"
    c.post(f"/tasks/{tid}/stage", data={"stage": str(last), "csrf_token": "tok"})  # preparer can't sign off
    with app.app_context():
        assert db.session.get(Task, tid).status == "in_progress"
    c2 = app.test_client(); login(c2, rev)
    c2.post(f"/tasks/{tid}/stage", data={"stage": str(last), "comment": "Signed", "csrf_token": "tok"})
    with app.app_context():
        t = db.session.get(Task, tid)
        assert t.status == "completed" and t.stage == "Signed & issued" and t.completed_at
        assert t.updates[0].new_stage == "Signed & issued"


def test_workflow_pages(app):
    c = app.test_client(); login(c, "megan.smith@example.com")
    with app.app_context():
        from models import Division
        divs = {d.name: d.id for d in Division.query.all()}
    assert set(divs) == {"Accounting", "Payroll", "Annual Financials", "Taxation", "Secretarial"}
    r = c.get(f"/workflows/{divs['Annual Financials']}")
    assert r.status_code == 200 and "Year-end info requested" in r.get_data(as_text=True)
    r = c.get(f"/workflows/{divs['Taxation']}")
    html = r.get_data(as_text=True)
    assert "Provisional tax (IRP6)" in html and "Income tax return" in html
    assert c.get(f"/workflows/{divs['Secretarial']}").status_code == 200
    assert c.get(f"/workflows/{divs['Accounting']}").status_code == 302  # monthly -> month-end board
    with app.app_context():
        vat = TaskTemplate.query.filter(TaskTemplate.name.like("VAT201%")).first()
        assert vat.division.name == "Accounting"

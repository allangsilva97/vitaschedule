import os
import tempfile

_db = os.path.join(tempfile.mkdtemp(), "t.db")
# SQLite por padrão; TEST_DATABASE_URL roda a suíte em outro banco (ex.: um PostgreSQL descartável).
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{_db}"
os.environ["SEED_DEMO"] = "true"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import validators as v  # noqa: E402
from app.db import Base, engine  # noqa: E402
from app.main import app  # noqa: E402

H = {"X-Requested-With": "vitaschedule"}
PW = "Vita#Demo2026"


@pytest.fixture(scope="module")
def client():
    Base.metadata.create_all(engine)
    with TestClient(app) as c:  # lifespan roda o seed
        yield c


def login(client, email, pw=PW):
    return client.post("/api/auth/login", json={"identifier": email, "password": pw}, headers=H)


def next_date(doc):
    d = v.add_days(v.today().isoformat(), 20)
    while v.weekday_js(d) not in doc["days"]:
        d = v.add_days(d, 1)
    return d


def booking(doc, date, time=None, **kw):
    return {"doctorId": doc["id"], "patientName": "Maria Souza", "cpf": "529.982.247-25", "phone": "(11) 91234-5678",
            "email": "m@x.com", "insurance": "Particular", "date": date, "time": time or doc["slots"][0],
            "consent": True, **kw}


def test_csrf_header_required(client):
    assert client.post("/api/auth/logout").status_code == 403


def test_login_and_me(client):
    assert login(client, "paciente@vitamed.com").status_code == 200
    assert "vs_session" in client.cookies
    me = client.get("/api/auth/me").json()["user"]
    assert me["role"] == "Patient" and "hash" not in str(me)
    client.post("/api/auth/logout", headers=H)
    assert client.get("/api/auth/me").json()["user"] is None


def test_bad_login_generic(client):
    a = login(client, "paciente@vitamed.com", "errada")
    b = login(client, "naoexiste@x.com", "errada")
    assert a.status_code == b.status_code == 401 and a.json() == b.json()


def test_double_booking_and_public_flow(client):
    docs = client.get("/api/doctors").json()
    doc = docs[0]
    d = next_date(doc)
    r = client.post("/api/appointments", json=booking(doc, d), headers=H)
    assert r.status_code == 201, r.text
    assert client.post("/api/appointments", json=booking(doc, d), headers=H).status_code == 409
    proto = r.json()["protocol"]
    ok = client.post("/api/appointments/lookup", json={"protocol": proto, "cpf": "52998224725"}, headers=H)
    assert ok.status_code == 200 and ok.json()["patientName"] == "Maria S."
    bad = client.post("/api/appointments/lookup", json={"protocol": proto, "cpf": "11144477735"}, headers=H)
    assert bad.status_code == 404
    busy = client.get("/api/doctors").json()[0]["busy"]
    assert [d, doc["slots"][0]] in busy


def test_validation(client):
    doc = client.get("/api/doctors").json()[1]
    d = next_date(doc)
    assert client.post("/api/appointments", json=booking(doc, d, cpf="111.111.111-11"), headers=H).status_code == 422
    assert client.post("/api/appointments", json=booking(doc, d, insurance="Amil"), headers=H).status_code == 422
    assert client.post("/api/appointments", json=booking(doc, "2020-01-01"), headers=H).status_code == 422
    assert client.post("/api/appointments", json=booking(doc, d, consent=False), headers=H).status_code == 422
    assert client.post("/api/appointments", json=booking(doc, d, extra="x"), headers=H).status_code == 422


def test_rbac_and_ownership(client):
    client.post("/api/auth/logout", headers=H)
    assert client.get("/api/appointments").status_code == 401
    login(client, "paciente@vitamed.com")
    mine = client.get("/api/appointments").json()
    assert mine and all(a["ownerId"] == mine[0]["ownerId"] for a in mine)
    assert client.get("/api/admin/overview").status_code == 403
    assert client.patch("/api/appointments/VIT-8092/status", json={"status": "Faltou"}, headers=H).status_code == 403
    # cancelar agendamento de terceiro
    assert client.post("/api/appointments/VIT-8091/cancel", headers=H).status_code == 404
    assert client.post("/api/appointments/VIT-8092/cancel", headers=H).status_code == 200
    assert client.post("/api/appointments/VIT-8092/cancel", headers=H).status_code == 409


def test_doctor_scope_and_record(client):
    login(client, "mariana.souza@vitamed.com")
    ids = {a["id"] for a in client.get("/api/appointments").json()}
    assert "VIT-8091" not in ids  # paciente de outro médico
    assert client.get("/api/appointments/VIT-8091/record").status_code == 403
    assert client.get("/api/appointments/VIT-8092/record").json()["found"] is True
    d = v.add_days(v.today().isoformat(), 3)
    assert client.post("/api/blocks", json={"start": d, "end": d, "reason": "Folga"}, headers=H).status_code == 201
    assert client.post("/api/blocks", json={"start": d, "end": "2000-01-01", "reason": "x"}, headers=H).status_code == 422


def test_reception_and_admin(client):
    login(client, "recepcao@vitamed.com")
    assert client.patch("/api/appointments/VIT-8091/status", json={"status": "Em atendimento"}, headers=H).status_code == 200
    assert client.patch("/api/appointments/VIT-8091/status", json={"status": "xx"}, headers=H).status_code == 422
    assert len(client.get("/api/appointments").json()) >= 3
    login(client, "admin@vitamed.com")
    ov = client.get("/api/admin/overview").json()
    assert len(ov["users"]) == 4 and ov["audit"]
    me_id = next(u["id"] for u in ov["users"] if u["role"] == "Admin")
    assert client.delete(f"/api/admin/users/{me_id}", headers=H).status_code == 409


def test_login_throttle(client):
    client.post("/api/auth/logout", headers=H)
    codes = [login(client, "throttle@x.com", "x").status_code for _ in range(6)]
    assert codes[-1] == 429


def _req(xff=None, peer="10.0.0.9"):
    from starlette.requests import Request
    headers = [(b"x-forwarded-for", xff.encode())] if xff else []
    return Request({"type": "http", "headers": headers, "client": (peer, 1234)})


def test_client_ip_ignores_forged_forwarded_for(monkeypatch):
    from app.api import client_ip
    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    assert client_ip(_req("1.2.3.4")) == "10.0.0.9"  # sem proxy confiável: só vale o par TCP
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")
    assert client_ip(_req("6.6.6.6, 203.0.113.7")) == "203.0.113.7"  # entrada forjada à esquerda é ignorada
    assert client_ip(_req()) == "10.0.0.9"  # sem cabeçalho: par TCP
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "2")
    assert client_ip(_req("203.0.113.7")) == "10.0.0.9"  # cadeia menor que o esperado: não confia


def test_lookup_throttle_not_bypassed_by_forged_forwarded_for(client, monkeypatch):
    from app.api import lookup_throttle
    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    lookup_throttle.fails.clear()
    lookup_throttle.locked.clear()
    body = {"protocol": "VIT-ZZZZ9999", "cpf": "52998224725"}
    codes = [client.post("/api/appointments/lookup", json=body, headers={**H, "X-Forwarded-For": f"9.9.9.{i}"}).status_code
             for i in range(6)]
    assert codes[:5] == [404] * 5 and codes[5] == 429


def test_api_copy_of_index_matches_root():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    assert (root / "api" / "index.html").read_bytes() == (root / "index.html").read_bytes(),         "rode `npm run build` na raiz: api/index.html é cópia do index.html"


def test_index_is_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "VitaSchedule" in r.text


def test_patient_reschedules_own_appointment(client):
    from app.api import login_throttle
    login_throttle.locked.clear()  # test_login_throttle locks the test client's address for a minute
    login_throttle.fails.clear()
    assert login(client, "paciente@vitamed.com").status_code == 200
    doc = client.get("/api/doctors").json()[2]
    d1 = next_date(doc)
    first = client.post("/api/appointments", json={"doctorId": doc["id"], "phone": "(11) 91234-5678",
                                                   "email": "paciente@vitamed.com", "insurance": "Particular",
                                                   "date": d1, "time": doc["slots"][0], "consent": True}, headers=H)
    assert first.status_code == 201, first.text
    proto = first.json()["protocol"]

    d2 = v.add_days(d1, 1)
    while v.weekday_js(d2) not in doc["days"]:
        d2 = v.add_days(d2, 1)
    url = f"/api/appointments/{proto}/reschedule"
    assert client.post(url, json={"date": d1, "time": doc["slots"][0]}, headers=H).status_code == 422  # mesmo horário
    assert client.post(url, json={"date": d2, "time": "11:11"}, headers=H).status_code == 422  # fora da grade
    assert client.post("/api/appointments/VIT-0000/reschedule", json={"date": d2, "time": doc["slots"][1]},
                       headers=H).status_code == 404

    moved = client.post(url, json={"date": d2, "time": doc["slots"][1]}, headers=H)
    assert moved.status_code == 200, moved.text
    assert moved.json()["date"] == d2 and moved.json()["time"] == doc["slots"][1]
    assert moved.json()["id"] == proto  # mesmo protocolo
    busy = client.get("/api/doctors").json()
    busy = next(d for d in busy if d["id"] == doc["id"])["busy"]
    assert [d2, doc["slots"][1]] in busy and [d1, doc["slots"][0]] not in busy

    # o horário antigo ficou livre: outro agendamento ocupa ele, e remarcar para lá deve dar 409
    again = client.post("/api/appointments", json={"doctorId": doc["id"], "phone": "(11) 91234-5678",
                                                   "email": "paciente@vitamed.com", "insurance": "Particular",
                                                   "date": d1, "time": doc["slots"][0], "consent": True}, headers=H)
    assert again.status_code == 201, again.text
    assert client.post(url, json={"date": d1, "time": doc["slots"][0]}, headers=H).status_code == 409


def test_index_answers_head_for_health_checks(client):
    # Hosting platforms probe with HEAD; a 405 there looks like an outage.
    assert client.head("/").status_code == 200


def test_platform_without_app_env_refuses_dev_key(monkeypatch):
    from app.security import secret_key
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("VERCEL", "1")
    with pytest.raises(RuntimeError):
        secret_key()
    monkeypatch.delenv("VERCEL")
    assert secret_key()  # local development keeps its default key


def _reset_throttles():
    from app.api import booking_throttle, login_throttle, lookup_throttle
    for t in (login_throttle, lookup_throttle, booking_throttle):
        t.fails.clear()
        t.locked.clear()


def test_login_lockout_follows_the_account_not_the_way_the_cpf_is_typed(client, monkeypatch):
    # The CPF login matches on the 11 digits, so "123.456.789-09", "12345678909" and "x12345678909" are one account:
    # each spelling must not get its own counter, or a single account could be tried with unlimited spellings.
    _reset_throttles()
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")
    spellings = ["12345678909", "123.456.789-09", "x12345678909", "a.123.456.789-09", "12345678909y", "z-12345678909"]
    codes = [client.post("/api/auth/login", json={"identifier": s, "password": "errada"},
                         headers={**H, "X-Forwarded-For": f"203.0.113.{i}"}).status_code  # a new IP each time
             for i, s in enumerate(spellings)]
    assert codes[:5] == [401] * 5 and codes[5] == 429
    _reset_throttles()


def test_audit_timestamps_say_they_are_utc(client):
    _reset_throttles()
    assert login(client, "admin@vitamed.com").status_code == 200
    ts = client.get("/api/admin/overview").json()["audit"][0]["ts"]
    # SQLite hands back naive datetimes; without the offset the browser would read them as local time.
    assert ts.endswith("+00:00") or ts.endswith("Z"), ts


def test_only_ascii_digits_count_as_digits_and_names_are_letters():
    assert v.digits("٥٢٩٩٨٢٢٤٧٢٥ 12") == "12"  # Arabic-Indic digits are not CPF digits
    assert not v.valid_cpf("٥٢٩٩٨٢٢٤٧٢٥")
    assert not v.valid_name("²ab") and not v.valid_name("Ana ② Souza") and not v.valid_name("Maria_Souza")
    assert not v.valid_name("Maria2 Souza") and not v.valid_name("Ma") and not v.valid_name("x" * 101)
    for ok in ("João da Silva", "Joa\u0303o da Silva", "Zoë Ünal", "O’Connor", "Ana-Beatriz D'Ávila", "李雷 王"):
        assert v.valid_name(ok), ok


def test_decomposed_accents_are_stored_composed(client):
    _reset_throttles()
    client.post("/api/auth/logout", headers=H)
    doc = client.get("/api/doctors").json()[3]
    d = next_date(doc)
    r = client.post("/api/appointments", json=booking(doc, d, patientName="Joa\u0303o  Dias", cpf="111.444.777-35"), headers=H)
    assert r.status_code == 201, r.text  # the browser accepts a pasted "a" + "~", so the API must too
    shown = client.post("/api/appointments/lookup", json={"protocol": r.json()["protocol"], "cpf": "11144477735"}, headers=H)
    assert shown.json()["patientName"] == "João D."  # NFC: one code point for "ã"


def test_index_is_revalidated_and_headers_are_sane(client):
    page = client.get("/")
    # no Cache-Control + Last-Modified lets browsers keep a stale page for days after a deploy (no CDN on Render)
    assert page.headers["cache-control"] == "no-cache"
    api = client.get("/api/healthz")
    assert api.headers["cache-control"] == "no-store"
    for r in (page, api):
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
        assert "interest-cohort" not in r.headers["permissions-policy"]  # FLoC is gone: browsers warn about the token


def test_startup_refuses_to_run_without_secret_key_in_production(monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(RuntimeError):
        with TestClient(app):
            pass


def test_ids_beyond_the_database_integer_are_422_not_500(client):
    """INTEGER do PostgreSQL acaba em 2**31-1 e o do SQLite em 2**63-1: acima disso a consulta falhava (erro 500)."""
    _reset_throttles()
    assert login(client, "admin@vitamed.com").status_code == 200
    for uid in (2**31, 10**30):
        assert client.post(f"/api/admin/users/{uid}/reset-password", headers=H).status_code == 422
        assert client.delete(f"/api/admin/users/{uid}", headers=H).status_code == 422
    assert client.delete("/api/admin/users/999999", headers=H).status_code == 404
    client.post("/api/auth/logout", headers=H)
    doc = client.get("/api/doctors").json()[0]
    for did in (2**31, 10**30, 0, -5):
        r = client.post("/api/appointments", json=booking(doc, next_date(doc), doctorId=did), headers=H)
        assert r.status_code == 422

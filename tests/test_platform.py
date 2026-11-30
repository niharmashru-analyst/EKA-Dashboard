"""Unified platform: Access Master (Excel), email-OTP sign-in, Modern Trade under /mt."""
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SECRET_KEY", "test-secret")
import pytest
from openpyxl import Workbook


def _book(path):
    wb = Workbook(); ws = wb.active; ws.title = "Users"
    ws.append([None] * 5 + ["EKA"] + [None] * 3 + ["MT"])
    ws.append(["Email", "Name", "Designation", "Type", "Status", "Stock Entry", "Stock Dashboard", "Stock Reports", "EKA Sales",
               "Tertiary Analysis", "Primary & Dispatch", "Vacancy Dashboard", "Vacancy Management", "Cost Analysis", "Tester Request"])
    ws.append(["boss@x.com", "Boss", "Head", "Admin", "Active"] + ["NA"] * 10)
    ws.append(["store@x.com", "Store One", "Store Team", "User", "Active", "Yes"] + ["NA"] * 9)
    ws.append(["acct@x.com", "Acc Ount", "Accounts – Stock Report Viewer", "User", "Active", "NA", "NA", "Yes"] + ["NA"] * 7)
    ws.append(["mt@x.com", "Mt Person", "Analyst", "User", "Active"] + ["NA"] * 4 + ["View", "NA", "View", "NA", "NA", "NA"])
    ws.append(["gone@x.com", "Gone", "Ex", "User", "Inactive", "Yes"] + ["NA"] * 9)
    ws.append(["none@x.com", "Nothing", "x", "User", "Active"] + ["NA"] * 10)
    ws.append(["both@x.com", "Both", "x", "User", "Active", "Yes"] + ["NA"] * 3 + ["View"] + ["NA"] * 5)
    sm = wb.create_sheet("Shop Mapping"); sm.append(["Email", "Shop Code", "Shop Name", "Status"])
    sm.append(["store@x.com", "C1", "Shop 1", "Active"])
    wb.save(path)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    import app as A, access_master as AM, auth_otp
    f = tmp_path / "Access Master.xlsx"; _book(str(f))
    monkeypatch.setattr(AM, "LOCAL_FILE", str(f)); monkeypatch.delenv("ACCESS_MASTER_URL", raising=False)
    AM._state.update(data=None, loaded_at=0.0, error="", warnings=[])
    monkeypatch.setattr(A, "DATABASE_PATH", str(tmp_path / "t.db")); monkeypatch.setattr(A, "_db_ready", False)
    sent = {}
    monkeypatch.setattr(auth_otp, "send_otp_email", lambda to, name, code: sent.__setitem__(to, code))
    monkeypatch.setattr(auth_otp, "RESEND_GAP", 0)
    A._cache.pop("map_df", None)
    return A, A.app.test_client(), sent


def login(c, sent, email, nxt=""):
    r = c.post("/api/auth/request-otp", json={"email": email}); assert r.status_code == 200, r.get_json()
    return c.post("/api/auth/verify-otp", json={"email": email, "code": sent[email], "next": nxt})


def test_access_master_parse(env):
    import access_master as AM
    d = AM.load(force=True)
    assert d["users"]["boss@x.com"]["is_admin"] and d["users"]["store@x.com"]["eka"] == ["stock_entry"]
    assert d["users"]["acct@x.com"]["eka"] == ["reports"] and d["users"]["mt@x.com"]["mt"]["sales"] == "view"
    assert d["mapping"]["store@x.com"][0]["name"] == "Shop 1" and not d["users"]["gone@x.com"]["active"]


def test_otp_happy_path_and_destinations(env):
    A, c, sent = env
    r = login(c, sent, "store@x.com"); assert r.get_json()["redirect"] == "/entry"
    with c.session_transaction() as s: assert s["access"] == ["stock_entry"] and s["user_email"] == "store@x.com"
    c2 = A.app.test_client(); assert login(c2, sent, "mt@x.com").get_json()["redirect"] == "/mt/"
    c3 = A.app.test_client(); assert login(c3, sent, "boss@x.com").get_json()["redirect"] == "/choose"
    c4 = A.app.test_client(); assert login(c4, sent, "both@x.com").get_json()["redirect"] == "/choose"
    c5 = A.app.test_client(); assert login(c5, sent, "acct@x.com").get_json()["redirect"] == "/reports"


def test_otp_rejections(env):
    A, c, sent = env
    assert c.post("/api/auth/request-otp", json={"email": "nobody@x.com"}).status_code == 404
    assert c.post("/api/auth/request-otp", json={"email": "gone@x.com"}).status_code == 403
    assert c.post("/api/auth/request-otp", json={"email": "none@x.com"}).status_code == 403
    assert c.post("/api/auth/request-otp", json={"email": "store@x.com"}).status_code == 200
    bad = "000000" if sent["store@x.com"] != "000000" else "111111"
    for i in range(4):
        assert c.post("/api/auth/verify-otp", json={"email": "store@x.com", "code": bad}).status_code == 401
    assert c.post("/api/auth/verify-otp", json={"email": "store@x.com", "code": bad}).status_code == 401
    r = c.post("/api/auth/verify-otp", json={"email": "store@x.com", "code": sent["store@x.com"]})
    assert r.status_code == 429                       # 5 wrong tries burn the code, even the right one is refused


def test_otp_single_use_and_expiry(env):
    A, c, sent = env
    assert login(c, sent, "store@x.com").status_code == 200
    assert c.post("/api/auth/verify-otp", json={"email": "store@x.com", "code": sent["store@x.com"]}).status_code == 400   # already used
    import auth_otp, time as t
    c.post("/api/auth/request-otp", json={"email": "store@x.com"})
    with A._db() as con: con.execute("UPDATE otp_codes SET expires_at=?", (t.time() - 1,))
    assert c.post("/api/auth/verify-otp", json={"email": "store@x.com", "code": sent["store@x.com"]}).status_code == 400


def test_resend_gap_and_hourly_limit(env, monkeypatch):
    import auth_otp
    A, c, sent = env
    monkeypatch.setattr(auth_otp, "RESEND_GAP", 30)
    assert c.post("/api/auth/request-otp", json={"email": "store@x.com"}).status_code == 200
    assert c.post("/api/auth/request-otp", json={"email": "store@x.com"}).status_code == 429
    monkeypatch.setattr(auth_otp, "RESEND_GAP", 0)
    for _ in range(4): assert c.post("/api/auth/request-otp", json={"email": "store@x.com"}).status_code == 200
    assert c.post("/api/auth/request-otp", json={"email": "store@x.com"}).status_code == 429     # 5 per hour


def test_next_only_same_site_and_allowed(env):
    A, c, sent = env
    assert login(c, sent, "store@x.com", "https://evil.com/").get_json()["redirect"] == "/entry"
    c2 = A.app.test_client(); assert login(c2, sent, "store@x.com", "//evil.com").get_json()["redirect"] == "/entry"
    c3 = A.app.test_client(); assert login(c3, sent, "store@x.com", "/admin").get_json()["redirect"] == "/entry"     # not allowed to open it
    c4 = A.app.test_client(); assert login(c4, sent, "boss@x.com", "/sales").get_json()["redirect"] == "/sales"


def test_mt_requires_login_and_rights(env):
    A, c, sent = env
    r = c.get("/mt/"); assert r.status_code == 302 and "/login" in r.headers["Location"]
    assert c.get("/mt/api/session").get_json()["user"] is None
    login(c, sent, "mt@x.com")
    assert c.get("/mt/").status_code == 200
    s = c.get("/mt/api/session").get_json()
    assert s["sales_access"] and s["vacancy_access"] and not s["cost_access"] and not s["admin"]
    assert c.get("/mt/api/cost").status_code == 403
    c2 = A.app.test_client(); login(c2, sent, "store@x.com")
    assert c2.get("/mt/").status_code == 403 and c2.get("/mt/api/data").status_code == 403
    c3 = A.app.test_client(); login(c3, sent, "boss@x.com")
    assert c3.get("/mt/api/session").get_json()["admin"] is True


def test_eka_rights_follow_access_master_and_mapping(env):
    A, c, sent = env
    login(c, sent, "store@x.com")
    assert c.get("/sales").status_code == 403 and c.get("/reports").status_code == 403 and c.get("/admin").status_code in (403, 302)
    mp = A.load_mapping(force=True)
    assert set(mp.loc[mp["Email ID"] == "store@x.com", "Store Name"]) == {"Shop 1"}
    c2 = A.app.test_client(); login(c2, sent, "boss@x.com")
    r = c2.post("/api/admin/user/save", json={"email": "z@x.com", "name": "Z"}); assert r.status_code == 409


def test_session_has_no_password_path(env):
    A, c, sent = env
    r = c.post("/login", json={"email": "store@x.com", "password": "x"}); assert r.status_code == 410
    assert c.post("/api/auth/admin-password", json={"email": "boss@x.com", "password": "x"}).status_code == 401


def test_rights_follow_excel_changes_live(env, tmp_path):
    A, c, sent = env
    import access_master as AM
    login(c, sent, "store@x.com")
    assert c.get("/entry").status_code == 200
    wb = __import__("openpyxl").load_workbook(AM.LOCAL_FILE); ws = wb["Users"]
    for row in ws.iter_rows(min_row=3):
        if row[0].value == "store@x.com": row[4].value = "Inactive"
    wb.save(AM.LOCAL_FILE); AM.load(force=True)
    assert c.get("/entry").status_code in (200, 401) and c.get("/api/auth/me").status_code == 401      # session cut off

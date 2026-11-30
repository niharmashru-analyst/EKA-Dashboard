"""CORMATE platform - sign-in by email + one-time code (OTP). No passwords.

Flow:  /login  ->  POST /api/auth/request-otp {email}  ->  6-digit code is e-mailed  ->  POST /api/auth/verify-otp {email, code}

* Who may sign in, and what they can open, comes from the Access Master workbook (access_master.py).
* The e-mail is sent with the Microsoft Graph app that IT approved (application permission Mail.Send),
  from the mailbox in OTP_SENDER. Needs MS_TENANT_ID, MS_CLIENT_ID, MS_CLIENT_SECRET and OTP_SENDER.
* Codes are stored only as a keyed hash, expire after OTP_TTL_MINUTES (10), allow 5 wrong tries, and are single use.
* Limits: 45 s between sends, 5 codes / hour / email, 30 requests / hour / IP.
* ADMIN_EMAIL + ADMIN_PASSWORD (optional) keep a break-glass password sign-in for that ONE admin, for the day
  e-mail delivery is down. Leave ADMIN_PASSWORD unset to switch it off.
* OTP_DEV_MODE=1 prints the code in the server log instead of e-mailing it (local testing only; never on Render).
"""
import hashlib
import hmac
import logging
import os
import secrets
import time
from urllib.parse import urlparse

import requests
from flask import jsonify, redirect, render_template, request, session

log = logging.getLogger("cormate.otp")

OTP_TTL = int(float(os.environ.get("OTP_TTL_MINUTES", "10")) * 60)
RESEND_GAP = int(os.environ.get("OTP_RESEND_SECONDS", "45"))
MAX_TRIES = 5
MAX_SENDS_PER_HOUR = int(os.environ.get("OTP_MAX_SENDS_PER_HOUR", "5"))
MAX_IP_PER_HOUR = int(os.environ.get("OTP_MAX_IP_PER_HOUR", "30"))
SESSION_HOURS = float(os.environ.get("SESSION_HOURS", "24"))
DEV_MODE = os.environ.get("OTP_DEV_MODE", "0").strip().lower() in ("1", "true", "yes", "on")
SENDER = os.environ.get("OTP_SENDER", "").strip()


def _ip():
    return (request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0]).strip() or "?"


def _safe_next(url):
    """Only same-site paths, never an external address."""
    url = str(url or "").strip()
    if not url.startswith("/") or url.startswith("//") or "\\" in url:
        return ""
    p = urlparse(url)
    return url if not p.netloc and not p.scheme else ""


def _hash(secret, email, code):
    return hmac.new(secret.encode(), f"{email}|{code}".encode(), hashlib.sha256).hexdigest()


# ------------------------------------------------------------------ e-mail
def _email_html(name, code):
    mins = OTP_TTL // 60
    return f"""<div style="font-family:Segoe UI,Arial,sans-serif;max-width:480px;margin:auto;border:1px solid #e5e5ea;border-radius:14px;overflow:hidden">
<div style="background:#0b0b0b;padding:22px 26px"><span style="color:#fff;font-size:24px;font-weight:800;letter-spacing:.08em">CORMATE</span><br>
<span style="color:#ff2b8a;font-size:11px;letter-spacing:.18em">ANALYTICS · AUTOMATION · INSIGHTS</span></div>
<div style="padding:26px"><p style="margin:0 0 6px;color:#333">Hi {name},</p>
<p style="margin:0 0 18px;color:#555">Use this code to sign in to CORMATE:</p>
<div style="font-size:36px;font-weight:800;letter-spacing:.35em;color:#111;background:#f6f6f8;border-radius:10px;padding:14px 10px;text-align:center">{code}</div>
<p style="margin:18px 0 0;color:#777;font-size:13px">It is valid for {mins} minutes and works once. If you did not ask for it, ignore this e-mail - nobody can sign in without the code.</p></div></div>"""


def send_otp_email(to_email, name, code):
    """Send via Microsoft Graph (application Mail.Send). Replaced in tests. Raises on failure."""
    if DEV_MODE:
        log.warning("OTP_DEV_MODE: code for %s is %s", to_email, code)
        return
    import mt_app
    sender = os.environ.get("OTP_SENDER", "").strip() or SENDER
    if not sender:
        raise RuntimeError("OTP_SENDER (the mailbox that sends the codes) is not set.")
    token = mt_app.graph_token()
    if not token:
        raise RuntimeError("MS_TENANT_ID / MS_CLIENT_ID / MS_CLIENT_SECRET are not set.")
    body = {"message": {"subject": f"{code} is your CORMATE sign-in code", "body": {"contentType": "HTML", "content": _email_html(name, code)},
                        "toRecipients": [{"emailAddress": {"address": to_email}}]}, "saveToSentItems": False}
    r = requests.post(f"https://graph.microsoft.com/v1.0/users/{sender}/sendMail", json=body, timeout=25,
                      headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    if r.status_code >= 300:
        raise RuntimeError(f"Microsoft Graph refused the mail ({r.status_code}): {r.text[:300]}")


# ------------------------------------------------------------------ storage
def register(A):
    """Attach the sign-in routes to the main Flask app (A = the app module)."""
    import access_master as AM
    flask_app = A.app

    def conn():
        A.db_init()
        c = A._db()
        c.execute("CREATE TABLE IF NOT EXISTS otp_codes(email TEXT PRIMARY KEY, code_hash TEXT NOT NULL, expires_at REAL NOT NULL, tries INTEGER NOT NULL DEFAULT 0, sent_at REAL NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS otp_events(ts REAL NOT NULL, email TEXT, ip TEXT, kind TEXT NOT NULL)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_otp_events ON otp_events(kind, ts)")
        return c

    def count(c, kind, since, email=None, ip=None):
        q, a = "SELECT COUNT(*) FROM otp_events WHERE kind=? AND ts>?", [kind, since]
        if email: q += " AND email=?"; a.append(email)
        if ip: q += " AND ip=?"; a.append(ip)
        return c.execute(q, a).fetchone()[0]

    def log_event(c, kind, email):
        c.execute("INSERT INTO otp_events(ts,email,ip,kind) VALUES(?,?,?,?)", (time.time(), email, _ip(), kind))
        c.execute("DELETE FROM otp_events WHERE ts<?", (time.time() - 86400,))

    def build_session(email, rec, via):
        """Put the signed-in person in the session - both workspaces read from here."""
        acc = list(rec.get("access") or [])
        admin = "admin" in acc
        if admin:
            acc = ["stock_entry", "dashboard", "admin", "sales", "reports"]
        session.clear()
        session.permanent = True
        session["user_email"] = email
        session["user_name"] = str(rec.get("name") or email.split("@")[0])
        session["designation"] = str(rec.get("designation") or "")
        session["is_admin"] = admin
        session["access"] = acc
        session["login_via"] = via
        session["login_at"] = int(time.time())
        # Modern Trade workspace shape
        session["user"] = {"Name": session["user_name"], "Designation": session["designation"],
                           "Type": "Admin" if admin else "User", "Rights": dict(rec.get("mt") or {})}

    def any_access(rec):
        return bool(rec.get("access")) or any((rec.get("mt") or {}).values())

    flask_app.config["PERMANENT_SESSION_LIFETIME"] = int(SESSION_HOURS * 3600)

    @flask_app.before_request
    def keep_rights_current():
        """Rights/status are re-read from the Access Master on every request (cached ~2 min), so a removed or
        changed person is cut off / updated without waiting for their session to expire."""
        if request.path.startswith(("/static/", "/mt/static/", "/healthz")) or session.get("login_via") != "otp":
            return None
        email = session.get("user_email")
        if not email:
            return None
        rec = A._user_record(email)
        if not rec or str(rec.get("status", "Active")).strip().lower() in AM.INACTIVE or not any_access(rec):
            session.clear()
            return None
        keep = {k: session.get(k) for k in ("login_via", "login_at")}
        build_session(email, rec, "otp")
        session["login_at"] = keep["login_at"] or session["login_at"]
        return None

    @flask_app.post("/api/auth/request-otp")
    def request_otp():
        email = str((request.get_json(silent=True) or {}).get("email", "")).strip().lower()
        if not email or "@" not in email or len(email) > 200:
            return jsonify({"ok": False, "error": "Enter your company email address."}), 400
        rec = A._user_record(email)
        if not rec:
            return jsonify({"ok": False, "error": "This email is not registered. Ask the administrator to add you in the Access Master."}), 404
        if str(rec.get("status", "Active")).strip().lower() in AM.INACTIVE:
            return jsonify({"ok": False, "error": "Your account is inactive. Please contact the administrator."}), 403
        if not any_access(rec):
            return jsonify({"ok": False, "error": "Your account has no access assigned yet. Please contact the administrator."}), 403
        now = time.time()
        with conn() as c:
            if count(c, "send", now - 3600, ip=_ip()) >= MAX_IP_PER_HOUR:
                return jsonify({"ok": False, "error": "Too many requests from this network. Please try again in a while."}), 429
            row = c.execute("SELECT sent_at FROM otp_codes WHERE email=?", (email,)).fetchone()
            if row and now - row[0] < RESEND_GAP:
                wait = int(RESEND_GAP - (now - row[0])) + 1
                return jsonify({"ok": False, "error": f"A code was just sent. You can ask for another in {wait} seconds.", "wait": wait}), 429
            if count(c, "send", now - 3600, email=email) >= MAX_SENDS_PER_HOUR:
                return jsonify({"ok": False, "error": "Too many codes requested for this email. Please try again in an hour."}), 429
            code = f"{secrets.randbelow(10**6):06d}"
            try:
                send_otp_email(email, str(rec.get("name") or "there").split(" ")[0], code)
            except Exception as e:  # noqa: BLE001
                log.exception("OTP e-mail failed for %s", email)
                return jsonify({"ok": False, "error": "We could not send the e-mail right now. Please try again, or contact the administrator."}), 502
            c.execute("INSERT OR REPLACE INTO otp_codes(email,code_hash,expires_at,tries,sent_at) VALUES(?,?,?,?,?)",
                      (email, _hash(A.SECRET_KEY, email, code), now + OTP_TTL, 0, now))
            log_event(c, "send", email)
        out = {"ok": True, "message": f"We sent a 6-digit code to {email}.", "ttl_minutes": OTP_TTL // 60, "resend_seconds": RESEND_GAP}
        if DEV_MODE:
            out["dev_code"] = code
        return jsonify(out)

    @flask_app.post("/api/auth/verify-otp")
    def verify_otp():
        d = request.get_json(silent=True) or {}
        email = str(d.get("email", "")).strip().lower()
        code = "".join(ch for ch in str(d.get("code", "")) if ch.isdigit())
        if not email or len(code) != 6:
            return jsonify({"ok": False, "error": "Enter the 6-digit code."}), 400
        now = time.time()
        with conn() as c:
            if count(c, "fail", now - 3600, ip=_ip()) >= 30:
                return jsonify({"ok": False, "error": "Too many wrong attempts from this network. Please try again later."}), 429
            row = c.execute("SELECT code_hash, expires_at, tries FROM otp_codes WHERE email=?", (email,)).fetchone()
            if not row or now > row[1]:
                return jsonify({"ok": False, "error": "This code has expired. Please ask for a new one.", "expired": True}), 400
            if row[2] >= MAX_TRIES:
                c.execute("DELETE FROM otp_codes WHERE email=?", (email,))
                return jsonify({"ok": False, "error": "Too many wrong tries. Please ask for a new code.", "expired": True}), 429
            if not hmac.compare_digest(row[0], _hash(A.SECRET_KEY, email, code)):
                c.execute("UPDATE otp_codes SET tries=tries+1 WHERE email=?", (email,))
                log_event(c, "fail", email)
                left = MAX_TRIES - row[2] - 1
                return jsonify({"ok": False, "error": "That code is not correct." + (f" {left} {'try' if left == 1 else 'tries'} left." if left > 0 else " Please ask for a new code.")}), 401
            c.execute("DELETE FROM otp_codes WHERE email=?", (email,))     # single use
        rec = A._user_record(email)
        if not rec or str(rec.get("status", "Active")).strip().lower() in AM.INACTIVE or not any_access(rec):
            return jsonify({"ok": False, "error": "Your account is no longer active. Please contact the administrator."}), 403
        build_session(email, rec, "otp")
        nxt = _safe_next(d.get("next"))
        return jsonify({"ok": True, "redirect": nxt if nxt and _allowed(nxt) else A._destination_for_access()})

    def _allowed(path):
        """Honour ?next= only when the person may actually open it."""
        if path.startswith("/mt"):
            return bool(session.get("is_admin") or any((session.get("user", {}).get("Rights") or {}).values()))
        need = {"/entry": "stock_entry", "/sales": "sales", "/reports": "reports", "/admin": "admin", "/variance-workflow": "stock_entry"}
        for prefix, right in need.items():
            if path.startswith(prefix):
                return A._has_access(right)
        return A._has_access("dashboard") if path in ("/", "") else True

    @flask_app.post("/api/auth/admin-password")
    def admin_password():
        """Break-glass sign-in for the one ADMIN_EMAIL, only when ADMIN_PASSWORD is configured."""
        d = request.get_json(silent=True) or {}
        email, password = str(d.get("email", "")).strip().lower(), str(d.get("password", ""))
        if not A.ADMIN_PASSWORD or not A._is_admin(email, password):
            now = time.time()
            with conn() as c:
                if count(c, "fail", now - 3600, ip=_ip()) >= 10:
                    return jsonify({"ok": False, "error": "Too many attempts. Try again later."}), 429
                log_event(c, "fail", email)
            return jsonify({"ok": False, "error": "Incorrect email or password."}), 401
        rec = A._user_record(email) or {"name": "Admin"}
        rec = dict(rec, access=["stock_entry", "dashboard", "admin", "sales", "reports"],
                   mt={k: "edit" for k in ("sales", "vacancy", "manage", "cost", "dispatch", "tester")})
        build_session(email, rec, "admin-password")
        return jsonify({"ok": True, "redirect": "/choose"})

    # The old password form posted to /login; answer clearly instead of a 405 for stale cached pages / apps.
    @flask_app.post("/login")
    def old_login():
        return jsonify({"ok": False, "error": "Sign-in now uses an e-mail code. Please reload this page."}), 410

    @flask_app.post("/api/admin/access-master/reload")
    def reload_access_master():
        if not session.get("is_admin"):
            return jsonify({"ok": False, "error": "Admin access required."}), 403
        AM.load(force=True)
        A._cache.pop("map_df", None)           # shop mapping is rebuilt from the new workbook
        st = AM.status()
        return jsonify({"ok": not st["error"], "status": st, "error": st["error"]})

    @flask_app.get("/api/auth/me")
    def me():
        if not session.get("user_email"):
            return jsonify({"ok": False}), 401
        return jsonify({"ok": True, "email": session["user_email"], "name": session.get("user_name"), "designation": session.get("designation"),
                        "access": A._access_destinations()})

    A.otp_login_page_ctx = lambda: {"admin_password": bool(A.ADMIN_PASSWORD), "dev_mode": DEV_MODE}

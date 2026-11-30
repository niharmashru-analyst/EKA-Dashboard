"""CORMATE platform - the single Access Master (Excel).

One workbook decides who can sign in and what they can open, for both workspaces:

  Sheet "Users"         Email | Name | Designation | Type | Status | <EKA rights> | <Modern Trade rights>
  Sheet "Shop Mapping"  Email | Shop Code | Shop Name | Status        (which shops a store user may enter stock for)

Where it is read from (first that exists):
  1. ACCESS_MASTER_URL  - a SharePoint / OneDrive link (read with the Microsoft Graph app) or a file path
  2. data/Access Master.xlsx  - the copy shipped inside the app (used as the fallback)

The workbook is only ever READ. Edit it in Excel / SharePoint; the app picks the change up within
ACCESS_REFRESH_SECONDS (default 2 minutes) or immediately via Admin > Reload Access Master.
"""
import io
import os
import re
import threading
import time

import pandas as pd

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_FILE = os.environ.get("ACCESS_MASTER_FILE", os.path.join(BASE_DIR, "data", "Access Master.xlsx"))
TTL = int(os.environ.get("ACCESS_REFRESH_SECONDS", "120"))

# EKA (stock) rights: Yes / No columns.  Header (lower-case) aliases -> internal right name.
EKA_COLUMNS = {
    "stock_entry": ["stock entry", "physical stock entry", "stock_entry"],
    "dashboard": ["stock dashboard", "dashboard"],
    "reports": ["stock reports", "reports"],
    "sales": ["eka sales", "eka sales dashboard", "sales dashboard (eka)"],
}
YES = {"yes", "y", "true", "1", "x", "view", "edit", "allowed", "✓"}
INACTIVE = {"inactive", "disabled", "blocked", "left", "no", "false", "0", "deactivated"}

_state = {"data": None, "loaded_at": 0.0, "source": "", "error": "", "warnings": []}
_lock = threading.Lock()


def _norm(v):
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return ""
    return re.sub(r"\s+", " ", str(v if v is not None else "").replace("﻿", "").replace("\xa0", " ")).strip()


def _blank(v):
    return v is None or (isinstance(v, float) and pd.isna(v)) or _norm(v).lower() in ("", "nan", "none", "nat")


def _read_bytes():
    url = os.environ.get("ACCESS_MASTER_URL", "").strip()
    if url:
        try:
            if os.path.isfile(url):
                with open(url, "rb") as f:
                    return f.read(), f"File: {url}"
            import mt_app  # reuses the proven SharePoint / Graph downloader
            return mt_app.download_excel(url), "SharePoint (ACCESS_MASTER_URL)"
        except Exception as e:  # noqa: BLE001
            if not os.path.isfile(LOCAL_FILE):
                raise
            _state["warnings"] = [f"Could not read ACCESS_MASTER_URL ({e}); using the bundled copy instead."]
    if not os.path.isfile(LOCAL_FILE):
        raise FileNotFoundError("No Access Master found. Set ACCESS_MASTER_URL or put 'Access Master.xlsx' in the data folder.")
    with open(LOCAL_FILE, "rb") as f:
        return f.read(), "Bundled file (data/Access Master.xlsx)"


def _find_header(raw, must):
    for k in range(min(12, len(raw))):
        cells = {_norm(v).lower() for v in raw.iloc[k].tolist()}
        if all(m in cells for m in must):
            return k
    return None


def _sheet(xls, wanted, fallback_index):
    for n in xls.sheet_names:
        if wanted in n.lower():
            return n
    return xls.sheet_names[fallback_index] if len(xls.sheet_names) > fallback_index else None


def parse(content):
    """bytes -> {'users': {email: rec}, 'mapping': {email: [shop...]}, 'warnings': [...]}"""
    import mt_app
    xls = pd.ExcelFile(io.BytesIO(content))
    warnings = []
    # ---- Users
    name = _sheet(xls, "user", 0)
    raw = pd.read_excel(xls, sheet_name=name, header=None, dtype=object)
    h = _find_header(raw, ("email", "name"))
    if h is None:
        raise ValueError(f"Sheet '{name}' needs a header row with at least 'Email' and 'Name'.")
    cols = [_norm(c) for c in raw.iloc[h].tolist()]
    df = raw.iloc[h + 1:].copy()
    df.columns = cols
    low = {c.lower(): c for c in cols if c}
    users = {}
    for i, r in df.iterrows():
        email = _norm(r.get(low.get("email", low.get("email id", "")), "")).lower()
        if _blank(email):
            continue
        if "@" not in email:
            warnings.append(f"Row {i + 1}: '{email}' is not an email address - skipped.")
            continue
        if email in users:
            warnings.append(f"{email} appears more than once - the first row is used.")
            continue
        g = lambda k: _norm(r.get(low.get(k, ""), "")) if low.get(k) else ""  # noqa: E731
        utype = g("type")
        status = (g("status") or "Active")
        is_admin = utype.lower() == "admin"
        eka = []
        for right, aliases in EKA_COLUMNS.items():
            col = next((low[a] for a in aliases if a in low), None)
            if col is not None and _norm(r.get(col, "")).lower() in YES:
                eka.append(right)
        mt = mt_app.page_rights({c.lower(): _norm(r.get(c, "")) for c in cols if c})
        users[email] = {"name": g("name") or email.split("@")[0], "designation": g("designation"), "type": "Admin" if is_admin else (utype or "User"),
                        "status": status, "active": status.lower() not in INACTIVE, "is_admin": is_admin, "eka": eka, "mt": mt}
    # ---- Shop mapping
    mapping = {}
    mname = _sheet(xls, "mapping", 1)
    if mname and mname != name:
        mraw = pd.read_excel(xls, sheet_name=mname, header=None, dtype=object)
        mh = _find_header(mraw, ("email",))
        if mh is not None:
            mcols = [_norm(c) for c in mraw.iloc[mh].tolist()]
            md = mraw.iloc[mh + 1:].copy()
            md.columns = mcols
            ml = {c.lower(): c for c in mcols if c}
            col = lambda *k: next((ml[x] for x in k if x in ml), None)  # noqa: E731
            ce, cc, cn, cs = col("email", "email id"), col("shop code", "store code", "code"), col("shop name", "store name", "shop"), col("status")
            for _, r in md.iterrows():
                em = _norm(r.get(ce, "")).lower() if ce else ""
                shop = _norm(r.get(cn, "")) if cn else ""
                if _blank(em) or _blank(shop):
                    continue
                st = _norm(r.get(cs, "")) if cs else ""
                mapping.setdefault(em, []).append({"code": _norm(r.get(cc, "")) if cc else "", "name": shop, "status": st or "Active"})
            for em in mapping:
                if em not in users:
                    warnings.append(f"Shop Mapping has {em} but the Users sheet does not - they cannot sign in.")
    if not users:
        raise ValueError("The Users sheet has no rows with an email.")
    return {"users": users, "mapping": mapping, "warnings": warnings}


def load(force=False):
    """Cached read. A failed refresh keeps serving the last good copy and records the error."""
    with _lock:
        if _state["data"] is not None and not force and time.time() - _state["loaded_at"] < TTL:
            return _state["data"]
        _state["warnings"] = []
        try:
            content, source = _read_bytes()
            data = parse(content)
            _state.update(data=data, source=source, error="", loaded_at=time.time())
            _state["warnings"] = (_state["warnings"] or []) + data["warnings"]
        except Exception as e:  # noqa: BLE001
            _state.update(error=str(e), loaded_at=time.time())
            if _state["data"] is None:
                _state["data"] = {"users": {}, "mapping": {}, "warnings": []}
        return _state["data"]


def active():
    """True when an Access Master is available (so it replaces the old users.json / mapping.json)."""
    return bool(os.environ.get("ACCESS_MASTER_URL", "").strip()) or os.path.isfile(LOCAL_FILE)


def user(email):
    d = load()
    rec = d["users"].get(str(email or "").strip().lower())
    return rec


def status():
    d = load()
    return {"active": active(), "source": _state["source"], "error": _state["error"], "warnings": _state["warnings"][:20],
            "loaded_at": _state["loaded_at"], "users": len(d["users"]), "admins": sum(1 for u in d["users"].values() if u["is_admin"]),
            "inactive": sum(1 for u in d["users"].values() if not u["active"]), "mapped_users": len(d["mapping"]),
            "mapped_shops": sum(len(v) for v in d["mapping"].values())}

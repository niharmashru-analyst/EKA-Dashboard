#!/usr/bin/env python3
"""Builds data/Access Master.xlsx from the old users.json + mapping.json + the MT passkey Access Master.
Run once for the migration:  python tools/build_access_master.py"""
import json, os, sys
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "Access Master.xlsx")
users = json.load(open(os.path.join(ROOT, "data", "users.json"), encoding="utf-8-sig"))["users"]
mapping = json.load(open(os.path.join(ROOT, "data", "mapping.json"), encoding="utf-8-sig"))["mappings"]

# MT users from the old passkey workbook (they had no email). name, designation, type, rights...
MT_COLS = ["Tertiary Analysis", "Primary & Dispatch", "Vacancy Dashboard", "Vacancy Management", "Cost Analysis", "Tester Request"]
MT = [
    ("Nihar Mashru", "Sales Analyst", "Admin", "nihar.mashru@reneecosmetics.in", ["Edit"] * 6),
    ("Shivani Parekh", "Visual Merchandiser", "User", "shivani.parekh@reneecosmetics.in", ["View", "NA", "NA", "NA", "NA", "NA"]),
    ("Kshatriya Sundeep Singh", "Head - People & Culture", "User", "sundeep.kshatriya@reneecosmetics.in", ["NA", "NA", "View", "View", "View", "NA"]),
    ("Dhwani Shah", "Sr. Executive - People & Culture", "User", "dhwani.shah@reneecosmetics.in", ["NA", "NA", "Edit", "Edit", "View", "NA"]),
    ("Karan Soni", "Manager - Trade Marketing", "User", "karan.soni@reneecosmetics.in", ["View", "NA", "View", "View", "View", "NA"]),
    ("Manan Sharma", "Manager- People & Culture", "User", "manan.sharma@reneecosmetics.in", ["NA", "NA", "View", "View", "View", "NA"]),
    ("Sonal Mathur", "Sales Analyst", "User", "sonal.mathur@reneecosmetics.in", ["View", "View", "View", "View", "View", "Edit"]),
]
EKA = ["Stock Entry", "Stock Dashboard", "Stock Reports", "EKA Sales"]
rows = {}   # email -> dict
for email, rec in users.items():
    acc = set(rec.get("access", []))
    admin = "admin" in acc
    rows[email] = dict(name=rec.get("name") or email.split("@")[0].replace(".", " ").title(), designation="Admin" if admin else ("Store Team" if acc == {"stock_entry"} else "Manager"),
                       type="Admin" if admin else "User", status=rec.get("status", "Active"),
                       eka=["Yes" if (admin or k in acc) else "NA" for k in ("stock_entry", "dashboard", "reports", "sales")],
                       mt=["NA"] * 6, remark="")
for name, desig, typ, email, rights in MT:
    r = rows.setdefault(email, dict(name=name, designation=desig, type=typ, status="Active", eka=["NA"] * 4, mt=["NA"] * 6, remark=""))
    r.update(name=name if not r["name"] or r["name"] == "Admin" else r["name"], designation=desig, mt=rights)
    if typ == "Admin": r["type"] = "Admin"; r["eka"] = ["Yes"] * 4
    if email not in users: r["remark"] = "Email guessed from the name - please verify (OTP is sent here)"

wb = Workbook()
PINK, DARK, WHITE = "FF2B8A", "111111", "FFFFFF"
thin = Side(style="thin", color="D9D9DE"); border = Border(left=thin, right=thin, top=thin, bottom=thin)
ws = wb.active; ws.title = "Users"
heads = ["Email", "Name", "Designation", "Type", "Status"] + EKA + MT_COLS + ["Remarks"]
groups = [(1, 5, "WHO"), (6, 9, "EKA · STOCK  (Yes / NA)"), (10, 15, "MODERN TRADE  (View / Edit / NA)"), (16, 16, "")]
for a, b, label in groups:
    ws.cell(1, a, label)
    if b > a: ws.merge_cells(start_row=1, start_column=a, end_row=1, end_column=b)
    for c in range(a, b + 1):
        cell = ws.cell(1, c); cell.fill = PatternFill("solid", fgColor={"WHO": "3A3A3F"}.get(label, PINK if label.startswith("EKA") else "2A78D6" if label.startswith("MODERN") else "3A3A3F"))
        cell.font = Font(bold=True, color=WHITE, size=10); cell.alignment = Alignment(horizontal="center")
for i, h in enumerate(heads, 1):
    c = ws.cell(2, i, h); c.font = Font(bold=True, color=WHITE); c.fill = PatternFill("solid", fgColor=DARK)
    c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True); c.border = border
ws.row_dimensions[2].height = 32
order = sorted(rows.items(), key=lambda kv: (kv[1]["type"] != "Admin", "stock_entry" in [] , kv[1]["name"].lower()))
for r, (email, d) in enumerate(order, 3):
    vals = [email, d["name"], d["designation"], d["type"], d["status"]] + d["eka"] + d["mt"] + [d["remark"]]
    for c, v in enumerate(vals, 1):
        cell = ws.cell(r, c, v); cell.border = border
        if c >= 6 and c <= 15: cell.alignment = Alignment(horizontal="center")
        if c in (4,) and v == "Admin": cell.font = Font(bold=True, color=PINK)
for col, w in zip("ABCDEFGHIJKLMNOP", [36, 28, 30, 9, 10, 11, 12, 12, 10, 14, 15, 14, 16, 12, 13, 46]):
    ws.column_dimensions[col].width = w
ws.freeze_panes = "C3"; ws.auto_filter.ref = f"A2:P{max(2, len(order) + 2)}"
last = 500
for rng, opts in (("D3:D%d" % last, '"Admin,User"'), ("E3:E%d" % last, '"Active,Inactive"'), ("F3:I%d" % last, '"Yes,NA"'), ("J3:O%d" % last, '"View,Edit,NA"')):
    dv = DataValidation(type="list", formula1=opts, allow_blank=True, showErrorMessage=True, error="Pick a value from the list"); ws.add_data_validation(dv); dv.add(rng)

sm = wb.create_sheet("Shop Mapping")
for i, h in enumerate(["Email", "Shop Code", "Shop Name", "Status", "Name"], 1):
    c = sm.cell(1, i, h); c.font = Font(bold=True, color=WHITE); c.fill = PatternFill("solid", fgColor=DARK); c.border = border; c.alignment = Alignment(horizontal="center")
r = 2
for email, rec in mapping.items():
    for s in rec["shops"]:
        for c, v in enumerate([email, s.get("code", ""), s.get("name", ""), s.get("status", "Active"), (users.get(email) or {}).get("name", "")], 1):
            sm.cell(r, c, v).border = border
        r += 1
for col, w in zip("ABCDE", [38, 38, 30, 10, 28]): sm.column_dimensions[col].width = w
sm.freeze_panes = "A2"; sm.auto_filter.ref = f"A1:E{r - 1}"
dv = DataValidation(type="list", formula1='"Active,Inactive"', allow_blank=True); sm.add_data_validation(dv); dv.add("D2:D1000")

ins = wb.create_sheet("How to use", 0)
text = [
    ("CORMATE · ACCESS MASTER", True),
    ("One workbook controls sign-in and access for both workspaces (EKA Stock + Modern Trade). Sign-in is by email + one-time code (OTP): there are no passwords.", False),
    ("", False),
    ("ADD A PERSON", True),
    ("1. Users sheet: add a row. Email must be the person's real mailbox - the OTP is sent there.", False),
    ("2. Type = Admin opens everything. Otherwise tick the pages: Yes / NA for EKA columns, View / Edit / NA for Modern Trade columns.", False),
    ("3. Store staff only need  Stock Entry = Yes  and a row on the Shop Mapping sheet (their email -> shop name).", False),
    ("4. Save. The app reads the change within 2 minutes (or Admin > Reload Access Master).", False),
    ("", False),
    ("REMOVE / PAUSE A PERSON", True),
    ("Set Status = Inactive (keeps history). The next sign-in is refused; an open session ends within 12 hours or on reload.", False),
    ("", False),
    ("RIGHTS EXPLAINED", True),
    ("Stock Entry - punch physical stock for the mapped shop(s), download the entry PDF.    Stock Dashboard - EKA stock analytics.", False),
    ("Stock Reports - download punched stock (Accounts team).    EKA Sales - EKA sales dashboard.", False),
    ("Tertiary Analysis, Primary & Dispatch, Tester Request - Modern Trade sales pages.    Vacancy Dashboard / Vacancy Management (Edit only) / Cost Analysis - HR pages.", False),
    ("Suggested designation for the Accounts team:  'Accounts – Stock Report Viewer'  with only  Stock Reports = Yes.", False),
    ("", False),
    ("Keep this file on SharePoint and put its link in ACCESS_MASTER_URL (Render). The app never writes to it.", False),
]
for i, (t, b) in enumerate(text, 1):
    c = ins.cell(i, 1, t); c.font = Font(bold=b, size=14 if i == 1 else 11, color=PINK if i == 1 else "000000"); c.alignment = Alignment(wrap_text=True, vertical="top")
ins.column_dimensions["A"].width = 130
wb.save(OUT); print("saved", OUT, len(order), "users;", r - 2, "mapping rows")

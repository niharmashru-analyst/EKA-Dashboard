# CORMATE platform (v16) – one app, one login, one Access Master

EKA Stock (`/entry`, `/`, `/sales`, `/reports`, `/admin`) and Modern Trade (`/mt/`) now run as **one app** on one Render service.
People sign in once with **email + a 6-digit code sent to that email** (no passwords). What they can open is decided by **one Excel: `Access Master.xlsx`**.

```
            Access Master.xlsx  (SharePoint)  ── Users sheet ──► who can sign in + EKA rights + Modern Trade rights
                     │                          └ Shop Mapping ─► which shop(s) a store user may enter stock for
   email ─► OTP (Microsoft Graph Mail.Send) ─► session ─► /choose ─► EKA Stock   (/entry /  /sales /reports /admin)
                                                                  └► Modern Trade (/mt/)
```

## 1. The Access Master workbook
`data/Access Master.xlsx` (a pre-filled copy is inside the zip; keep the live one on SharePoint).

**Users sheet** (header row = row 2, row 1 is just the group colour band)

| Email | Name | Designation | Type | Status | Stock Entry | Stock Dashboard | Stock Reports | EKA Sales | Tertiary Analysis | Primary & Dispatch | Vacancy Dashboard | Vacancy Management | Cost Analysis | Tester Request |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Admin / User | Active / Inactive | Yes / NA | | | | View / Edit / NA | | | | | | |

* **Type = Admin** → everything, including Admin Panel.
* **Store staff** → `Stock Entry = Yes` + a row on **Shop Mapping**.
* **Accounts team** → designation `Accounts – Stock Report Viewer`, only `Stock Reports = Yes`.
* **Vacancy Management** only works with `Edit`. All other Modern Trade pages work with `View` or `Edit`.
* **Inactive** → cannot sign in any more.
* The workbook is **only read** by the app – edit it in Excel/SharePoint. Changes are picked up within 2 minutes, or tap **Admin → Reload Access Master**.

**Shop Mapping sheet:** `Email | Shop Code | Shop Name | Status` (one row per shop; a user can have many shops).

## 2. One-time Render setup (Environment)
| Variable | Value |
|---|---|
| `SECRET_KEY` | (already set) |
| `ACCESS_MASTER_URL` | SharePoint link of the **Access Master.xlsx** (put it next to the MT Top Sheet) |
| `OTP_SENDER` | mailbox that sends the codes, e.g. `noreply@reneecosmetics.in` (must exist in Microsoft 365) |
| `MS_TENANT_ID`, `MS_CLIENT_ID`, `MS_CLIENT_SECRET` | the Azure app you already have (the screenshot with Files/Mail/Sites permissions) |
| `SHAREPOINT_EXCEL_URL`, `COST_EXCEL_URL`, `DISPATCH_EXCEL_URL`, `DISPATCH_SKU_EXCEL_URL`, `TESTER_DT_EXCEL_URL`, `TESTER_FULFILMENT_EXCEL_URL`, `SKU_MASTER_EXCEL_URL`, `OUTLET_MASTER_EXCEL_URL`, `CHANGE_REQUESTS_EXCEL_URL` | SharePoint links of the Modern Trade files (empty = the copies in `data/mt/` are used) |
| `ADMIN_PASSWORD` | optional break-glass for **only** `ADMIN_EMAIL`; leave empty to switch off |

**Azure permissions used:** `Mail.Send` (OTP e-mail), `Files.ReadWrite.All` / `Sites.ReadWrite.All` (read the Excel links, write the Change Requests workbook).
*Hardening to ask IT:* (a) `Mail.Send` as *application* can send as any mailbox – restrict it to the `OTP_SENDER` mailbox with an Exchange **Application Access Policy**; (b) the app does **not** use `Mail.Read` – it can be removed.

## 3. Test (5 minutes)
1. Open the site → enter your email → **Send code** → mail arrives in 5–10 s (check spam the first time) → enter code.
2. You land on **/choose** (or directly on your one workspace). Admin → *Access Master* card should show the user counts and `Source: SharePoint`.
3. Sign in as a store user → goes straight to **Physical Stock Entry** with only their shop.
4. Edit the Excel (e.g. set a person `Inactive`) → **Reload Access Master** → that person is refused.
If the mail does not arrive: Render logs show `OTP e-mail failed` with Microsoft's reason (wrong `OTP_SENDER`, missing consent, secret expired).

## 4. Rules built into the sign-in
* Code: 6 digits, valid **10 min**, works **once**, only a keyed hash is stored, **5 wrong tries** burn it.
* Limits: 45 s between sends, 5 codes/hour/email, 30 requests/hour/network.
* Session: 24 h (`SESSION_HOURS`). Rights and Active/Inactive are re-checked against the Access Master on every request, so a removed person is cut off (and a changed right applies) within ~2 minutes without signing in again.
* `?next=` only follows same-site links the person is allowed to open.
* Kiosk / shared mailboxes (e.g. `pune.kiosk@…`): the code goes to that mailbox, so whoever can read it can sign in – keep those mailboxes with the shop manager only.

## 5. What moved / changed
* `/mt/` = the old CORMATE Modern Trade app (same pages, same Excel files, same change-request workflow). Its own passkey login is gone.
* `users.json` / `mapping.json` / "Convertion File.xlsm" are no longer needed once the Access Master exists (they remain only as a fallback when no Access Master is configured).
* Admin Panel: users & shop mapping are now read-only (edit the Excel); stock upload, shops, audit unchanged.
* Modern Trade **Tester Request** needs the 4th file `Outlet_Mapping_Final.xlsx` (not in the zip – put its link in `OUTLET_MASTER_EXCEL_URL` or drop it in `data/mt/`).

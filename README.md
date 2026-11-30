# RENEE E.K.A. — field stock, sales & reports

Flask app (`app.py` + `extras.py`), Jinja templates, vanilla JS. Run: `pip install -r requirements.txt && gunicorn app:app` (see `Procfile`). Tests: `pip install -r requirements-dev.txt && pytest tests/`.

## Workspaces (access rights, set per user in Admin → Users)
| Right | Page | What it does |
|---|---|---|
| `stock_entry` | `/entry` | Field stock count: auto-save every 3 min (green chip), drafts, review-before-submit, barcode scan, offline queue |
| `dashboard` | `/` | Analytics dashboard (all outlets) |
| `sales` | `/sales` | Target vs achievement, pending, SKU sales + stock. Outlet logins see only their outlet(s); HO/admin/dashboard see all, with channel + outlet filters and Excel export |
| `reports` | `/reports` | Download punched stock (Excel/CSV): chosen outlets, all, latest per outlet, or one entry no. Flags outlets that have not punched |
| `admin` | `/admin` | Users, shops, uploads, sales link, outlet-name matching |

## Key settings (environment)
`SECRET_KEY`, `ADMIN_PASSWORD`, `EXCEL_URL` (stock/master workbook), `DATABASE_PATH` and `SALES_FILE` (put both on a persistent disk), `SALES_EXCEL_URL` or paste a SharePoint link in Admin, `MASTER_JSON_TOKEN`, `REPORT_TZ`. See `.env.example`.

## Also
* Theme: Dark / Light / Auto button on every page. One typeface (Inter), bundled in `static/fonts` so it works offline and inside the Android app.
* Installable: open the site on a phone → Add to Home Screen (manifest + static-file cache; pages and APIs are never cached).
* `GET /api/master-skus.json` — SKU master feed (login, or `MASTER_JSON_TOKEN`). `GET /healthz` — uptime check.
* More notes in `docs/`.

## v16 – one platform, email-OTP sign-in, Access Master Excel
See **docs/PLATFORM_SETUP.md**. EKA Stock and Modern Trade (`/mt/`) are one app; sign-in is by email + 6-digit code; access comes from `Access Master.xlsx`.

## Stock Variance lock
Stock Variance is blocked for everyone by default. Users can still submit stock and download their entry PDF after submitting. To re-enable, set the env var `VARIANCE_ENABLED=1` on Render.

## Light theme
`static/theme-light.css` is generated: run `python tools/make_light_theme.py` after editing any dark CSS. Manual tweaks go in `tools/light_theme_extra.css`.

## Stock entry quantities (v15)
Each SKU now has five quantities: **Saleable QTY**, **Tester QTY**, **Empty/Damage QTY**, **Near Expiry** and **Expire QTY**. **Total Phy QTY** is calculated automatically as the sum of all five. Saleable is stored in the old `stock` column, so earlier entries stay valid. New SQLite columns (`damage`, `near_expiry`, `expired`) are added automatically on start-up. If you use the Google Apps Script backend, add the columns `Damage`, `Near Expiry` and `Expired` to its sheet and read them from each row.

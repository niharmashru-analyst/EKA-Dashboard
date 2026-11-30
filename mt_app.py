"""CORMATE · Modern Trade (MT Outlet Intelligence).

Flask app that reads the MT Top Sheet (Sales Data + Vacancy sheets) from SharePoint,
gates access with passkeys from the Access Master workbook, and runs an HR vacancy
change-request workflow (HR submits -> Admin approves -> approved values overlay the
Vacancy data). The master Sales Excel is never written to.
"""
import base64
import gc
import hashlib
import importlib.util
import io
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import date, datetime, time as dtime
from functools import wraps
from zoneinfo import ZoneInfo

import openpyxl
import pandas as pd
import requests
from flask import Blueprint, current_app, jsonify, redirect, render_template, request, send_file, session
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

import mt_tester as tst

# CORMATE platform: this module is the Modern Trade workspace. It is mounted by app.py as a Blueprint under /mt
# and shares the platform login (email + OTP) - it has no login of its own any more.
mt_bp = Blueprint('mt', __name__, url_prefix='/mt', static_folder=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'mt_static'),
                  static_url_path='/static')


class _Log:  # the Flask app logger lives on current_app; this keeps the old app.logger.* calls working
    def __getattr__(self, name):
        return getattr(current_app.logger, name)


class app:  # noqa: N801  (shim so the unchanged `@app.get(...)` decorators below register on the blueprint)
    logger = _Log()
    get = staticmethod(lambda *a, **k: mt_bp.get(*a, **k))
    post = staticmethod(lambda *a, **k: mt_bp.post(*a, **k))
    route = staticmethod(lambda *a, **k: mt_bp.route(*a, **k))
    errorhandler = staticmethod(lambda *a, **k: mt_bp.errorhandler(*a, **k))


IST = ZoneInfo('Asia/Kolkata')
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MT_DATA_DIR = os.path.join(BASE_DIR, 'data', 'mt')
SEED_FILE = os.path.join(MT_DATA_DIR, 'MT - TOP SHEET.xlsx')
# Out of the box every master file is read from data/mt/. On Render, set the *_URL variables to SharePoint links to go live.
for _env, _file in {'SHAREPOINT_EXCEL_URL': 'MT - TOP SHEET.xlsx', 'COST_EXCEL_URL': 'CTC_Data.xlsx',
                    'DISPATCH_EXCEL_URL': 'Dispatch_Tracker.xlsx', 'DISPATCH_SKU_EXCEL_URL': 'SKU_wise_Dispatch_Tracker.xlsx',
                    'TESTER_DT_EXCEL_URL': 'Testers_DT.xlsx', 'TESTER_FULFILMENT_EXCEL_URL': 'Testers_Fulfilment_Data.xlsx',
                    'SKU_MASTER_EXCEL_URL': 'SKU_Master.xlsx', 'OUTLET_MASTER_EXCEL_URL': 'Outlet_Mapping_Final.xlsx'}.items():
    if not os.environ.get(_env) and os.path.isfile(os.path.join(MT_DATA_DIR, _file)):
        os.environ[_env] = os.path.join(MT_DATA_DIR, _file)
if not os.environ.get('CHANGE_REQUEST_DB'):
    os.environ['CHANGE_REQUEST_DB'] = os.path.join(os.environ.get('MT_DB_DIR', MT_DATA_DIR), 'change_requests.sqlite3')
DATA_TTL_SECONDS = int(float(os.environ.get('DATA_REFRESH_MINUTES', '15')) * 60)
ACCESS_TTL_SECONDS = 600
CHANGE_WB_TTL_SECONDS = 60
MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August',
          'September', 'October', 'November', 'December']
MONTH_ABBR = {m[:3].lower(): i + 1 for i, m in enumerate(MONTHS)}
MONTH_ABBR['sept'] = 9

VACANCY_NUM_FIELDS = ['approved_ba', 'active_ba', 'on_notice', 'on_leave', 'vacancy', 'offered']
VACANCY_EDIT_FIELDS = VACANCY_NUM_FIELDS + ['vacancy_since', 'closed_on', 'remarks']
FIELD_LABELS = {'approved_ba': 'Approved BA', 'active_ba': 'Active BA', 'on_notice': 'On Notice',
                'on_leave': 'On Leave', 'vacancy': 'Vacancy', 'offered': 'Offered',
                'vacancy_since': 'Vacancy Since', 'closed_on': 'Vacancy Closed On', 'remarks': 'Remarks'}

SALES_ALIASES = {
    'outlet_code': ['Outlet Code', 'OL Code'], 'region': ['Region'], 'state': ['State'], 'city': ['City'],
    'supervisor': ['Supervisor'], 'ba_name': ['BA Name'], 'gt_mt': ['GT/MT'], 'outlet_type': ['Outlet Type'],
    'status': ['Status'], 'manned': ['Manned/Unmanned'], 'prospect': ['Status 2 (Prospect)'],
    'outlet_name': ['Outlet Name'], 'start_date': ['Outlet Start Date'], 'close_date': ['Outlet Close Date'],
    'db_code': ['DB Code/MT Portal Code'], 'distributor': ['Distributor Name/MT Name'],
    'ba_count': ['Approved BA Count'], 'category': ['Outlet Category 1'], 'ctc': ['Approx. CTC per BA'],
}
VACANCY_ALIASES = {
    'outlet_code': ['Outlet Code', 'OL Code'], 'region': ['Region'], 'state': ['State'], 'city': ['City'],
    'outlet_type': ['Outlet Type'], 'status': ['Status'], 'manned': ['Manned/Unmanned'],
    'outlet_name': ['Outlet Name'], 'start_date': ['Outlet Start Date'],
    'approved_ba': ['Approved BA Count', 'Approved BA'], 'active_ba': ['Active BA'],
    'on_notice': ['On notice', 'On Notice'], 'on_leave': ['On Leave'], 'vacancy': ['Vacancy'],
    'offered': ['Offered'], 'vacancy_since': ['Vacancy Since'], 'ageing_days': ['Ageing Days'],
    'closed_on': ['Vacancy Closed On', 'Vacancy Closed Date', 'Closed On', 'Closed Date', 'Closure Date', 'Vacancy Closed'],
    'remarks': ['Outlet Remarks', 'Remarks'],
}

# Fast Excel reader: calamine (Rust) is ~5x faster and lighter than openpyxl; fall back if not installed.
EXCEL_ENGINE = 'calamine' if importlib.util.find_spec('python_calamine') else None


FILE_HASH = {}


def changed(name, content):
    """True if this file's bytes differ from the last successfully read copy (unchanged files aren't re-read)."""
    return FILE_HASH.get(name) != hashlib.sha1(content).hexdigest()


def remember(name, content):
    FILE_HASH[name] = hashlib.sha1(content).hexdigest()


def excel_file(content):
    return pd.ExcelFile(io.BytesIO(content), engine=EXCEL_ENGINE)


DATA_LOCK = threading.Lock()
DATA_CACHE = {'data': None, 'source': '', 'mode': None, 'loaded_at': 0.0, 'updated': None, 'error': None}
ACCESS_CACHE = {'users': None, 'loaded_at': 0.0, 'error': None}
CHANGE_WB_CACHE = {'bytes': None, 'loaded_at': 0.0, 'content_url': None}
LAST_RESTORE = {'at': 0.0}
LOGIN_FAILS = {}


# --------------------------------------------------------------------------- helpers
def now_ist():
    return datetime.now(IST)


def norm_header(h):
    return re.sub(r'\s+', ' ', str(h or '')).strip().lower()


def clean(v):
    if v is None:
        return ''
    try:
        if pd.isna(v):
            return ''
    except (TypeError, ValueError):
        pass
    if isinstance(v, (pd.Timestamp, datetime)):
        return v.strftime('%d-%b-%Y')
    if isinstance(v, date):
        return v.strftime('%d-%b-%Y')
    if isinstance(v, dtime):
        return ''
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    s = str(v).strip()
    return '' if s in ('-', 'nan', 'NaT', 'None') else s


def to_int(v):
    try:
        if v is None or (isinstance(v, float) and pd.isna(v)) or str(v).strip() == '':
            return 0
        return max(0, int(round(float(v))))
    except (TypeError, ValueError):
        return 0


def parse_date(v):
    """Return a date, or None. Time-only Excel cells (00:00:00) are treated as blank."""
    if v is None or isinstance(v, dtime):
        return None
    try:
        if pd.isna(v):  # NaN / NaT (empty Excel cells)
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    if not s or s in ('-', '0') or re.fullmatch(r'\d{1,2}:\d{2}(:\d{2})?', s):
        return None
    try:
        d = pd.to_datetime(s, dayfirst=not re.match(r'\d{4}-', s), errors='coerce')
        return None if pd.isna(d) else d.date()
    except (ValueError, TypeError):
        return None


def fmt_date(d):
    return d.strftime('%d-%b-%Y') if d else ''


def find_col(columns, aliases):
    lookup = {norm_header(c): c for c in columns}
    for a in aliases:
        if norm_header(a) in lookup:
            return lookup[norm_header(a)]
    return None


def month_from_label(label):
    s = str(label).strip().replace('’', "'").replace('`', "'")
    m = re.search(r"([A-Za-z]+)\s*'?\s*-?\s*(\d{2,4})", s)
    if not m:
        return None
    name = m.group(1).lower()
    month = MONTH_ABBR.get(name[:4]) or MONTH_ABBR.get(name[:3])
    if not month:
        return None
    year = int(m.group(2))
    year = year + 2000 if year < 100 else year
    return f'{year:04d}-{month:02d}'


def channel_name(outlet_type):
    """'Modern Trade (MT) _ Shoppers Stop' -> 'Shoppers Stop'."""
    s = re.sub(r'^\s*Modern Trade\s*\(MT\)\s*_?\s*', '', str(outlet_type or ''), flags=re.I).strip(' _-')
    return s or 'Other'


def mannedness(value):
    v = str(value or '').lower()
    if 'unmanned' in v:
        return 'Unmanned'
    if 'manned' in v:
        return 'Manned'
    return ''


# --------------------------------------------------------------------------- Excel parsing
def read_excel_bytes(content):
    xls = excel_file(content)
    sheet = 'Sales Data' if 'Sales Data' in xls.sheet_names else xls.sheet_names[0]
    raw = pd.read_excel(xls, sheet_name=sheet, header=None)

    # Find the header row (the row containing "Outlet Code") instead of hard-coding row 4.
    header_row = None
    for i in range(min(15, len(raw))):
        if any(norm_header(x) in ('outlet code', 'ol code') for x in raw.iloc[i].tolist()):
            header_row = i
            break
    if header_row is None:
        raise ValueError(f'Could not find an "Outlet Code" header row in sheet "{sheet}".')
    headers = [clean(x) for x in raw.iloc[header_row].tolist()]

    # Month columns: "April'24 Target" / "April'24 Achi" labels live in the rows above the header.
    sales_cols = []
    for col in range(raw.shape[1]):
        for r in range(header_row):
            label = clean(raw.iat[r, col])
            low = label.lower()
            kind = 'target' if 'target' in low else ('ach' if ('achi' in low or 'achievement' in low) else None)
            month = month_from_label(label) if kind else None
            if month:
                sales_cols.append((col, month, kind))
                break

    body = raw.iloc[header_row + 1:]
    code_idx = next(i for i, h in enumerate(headers) if norm_header(h) in ('outlet code', 'ol code'))
    alias_idx = {}
    for key, aliases in SALES_ALIASES.items():
        names = {norm_header(a) for a in aliases}
        alias_idx[key] = next((i for i, h in enumerate(headers) if norm_header(h) in names), None)

    months = sorted({m for _, m, _ in sales_cols})
    outlets = []
    for _, row in body.iterrows():
        code = clean(row.iloc[code_idx]).upper()
        if not code:
            continue
        o = {k: (clean(row.iloc[i]) if i is not None else '') for k, i in alias_idx.items()}
        o['outlet_code'] = code
        o['manned_cat'] = mannedness(o.get('manned'))
        sales = {m: {'target': 0.0, 'ach': 0.0} for m in months}
        for idx, month, kind in sales_cols:
            try:
                val = float(row.iloc[idx])
                sales[month][kind] = 0.0 if pd.isna(val) else round(val, 2)
            except (TypeError, ValueError):
                pass
        o['sales'] = sales
        outlets.append(o)

    vacancies = []
    vac_sheet = next((s for s in xls.sheet_names if s.strip().lower() == 'vacancy'), None)
    if vac_sheet:
        vacancies = parse_vacancy(pd.read_excel(xls, sheet_name=vac_sheet), outlets)
    return {'outlets': outlets, 'months': months, 'vacancies': vacancies}


def parse_vacancy(df, outlets):
    df = df.dropna(how='all')
    cols = {k: find_col(df.columns, a) for k, a in VACANCY_ALIASES.items()}
    if not cols['outlet_code']:
        return []
    master = {o['outlet_code']: o for o in outlets}
    rows = []
    for _, r in df.iterrows():
        code = clean(r[cols['outlet_code']]).upper()
        if not code:
            continue
        get = lambda k: r[cols[k]] if cols[k] else None  # noqa: E731
        row = {'outlet_code': code}
        for k in ['region', 'state', 'city', 'outlet_type', 'status', 'manned', 'outlet_name', 'remarks']:
            row[k] = clean(get(k))
        if row['remarks'] == '0':
            row['remarks'] = ''
        for k in VACANCY_NUM_FIELDS:
            row[k] = to_int(get(k))
        row['vacancy_since'] = fmt_date(parse_date(get('vacancy_since')))
        row['closed_on'] = fmt_date(parse_date(get('closed_on')))
        row['sheet_ageing_days'] = to_int(get('ageing_days'))
        # Fill gaps (e.g. State, which the Vacancy sheet doesn't have) from the master outlet row.
        m = master.get(code, {})
        for k in ['outlet_name', 'region', 'state', 'city', 'outlet_type', 'status', 'manned']:
            if not row.get(k) and m.get(k):
                row[k] = m[k]
        rows.append(row)
    return rows


# --------------------------------------------------------------------------- SharePoint download
def sharepoint_download_candidates(url):
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
    url = (url or '').strip()
    if not url:
        return []
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() not in ('web', 'download')]
    direct = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query + [('download', '1')]), parts.fragment))
    original = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
    return list(dict.fromkeys([direct, original, url]))


def download_excel(url):
    """Download an Excel workbook. Uses Microsoft Graph when credentials exist, else the public link."""
    errors = []
    token = None
    try:
        token = graph_token()
    except Exception as e:  # noqa: BLE001
        errors.append(f'Graph token: {e}')
    if token:
        try:
            r = requests.get(graph_item_content_url(url, token), headers={'Authorization': 'Bearer ' + token}, timeout=60)
            r.raise_for_status()
            if r.content[:2] == b'PK':
                return r.content
        except Exception as e:  # noqa: BLE001
            errors.append(f'Graph: {e}')
    headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36',
               'Accept': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,application/octet-stream,*/*'}
    for candidate in sharepoint_download_candidates(url):
        try:
            resp = requests.get(candidate, timeout=45, allow_redirects=True, headers=headers)
            resp.raise_for_status()
            if resp.content[:2] == b'PK' and len(resp.content) > 1000:
                return resp.content
            errors.append(f'HTTP {resp.status_code} returned {resp.headers.get("content-type", "?")}, not an Excel file '
                          '(the link probably needs a sign-in; set sharing to "Anyone with the link")')
        except Exception as e:  # noqa: BLE001
            errors.append(str(e))
    raise ValueError('SharePoint did not return a valid Excel workbook. ' + ' | '.join(errors[-2:]))


# --------------------------------------------------------------------------- Sales data cache
def _set_data(parsed, source, mode, error=None):
    DATA_CACHE.update(data=parsed, source=source, mode=mode, loaded_at=time.time(),
                      updated=now_ist().isoformat(), error=error)


def load_from_env(fallback_to_seed=True):
    url = os.environ.get('SHAREPOINT_EXCEL_URL', '').strip()
    if url:
        try:
            try:
                content = _read_link_or_path(url)
            except Exception as e:  # noqa: BLE001
                raise ValueError(f'Could not download the MT Top Sheet from SHAREPOINT_EXCEL_URL. {e}') from e
            if DATA_CACHE['mode'] == 'env' and not changed('top', content):
                DATA_CACHE.update(loaded_at=time.time(), error=None)  # same file as before: nothing to re-read
                return
            try:
                parsed = read_excel_bytes(content)
            except Exception as e:  # noqa: BLE001
                raise ValueError(f'Downloaded the MT Top Sheet but could not read it: {e}') from e
            if not parsed['outlets']:
                raise ValueError('Downloaded the MT Top Sheet but found no outlet rows in the "Sales Data" sheet.')
            _set_data(parsed, 'SharePoint (MT Top Sheet)', 'env')
            remember('top', content)
            del content
            gc.collect()
            return
        except Exception as e:  # noqa: BLE001
            app.logger.exception('SharePoint load failed')
            if DATA_CACHE['data'] is not None and DATA_CACHE['mode'] == 'env':
                # Keep the last good live data; retry on the next refresh window.
                DATA_CACHE.update(loaded_at=time.time(), error=str(e))
                return
            if not fallback_to_seed:
                raise
            err = str(e)
    else:
        err = 'SHAREPOINT_EXCEL_URL is not set on the server.'
    with open(SEED_FILE, 'rb') as f:
        _set_data(read_excel_bytes(f.read()), 'Bundled sample workbook (SharePoint unavailable)', 'seed', err)


BG_JOBS = {}
BG_LOCK = threading.Lock()


def run_bg(name, fn, lock):
    """Run a loader in a background thread (one at a time per source) so page requests never wait on Excel."""
    with BG_LOCK:
        t = BG_JOBS.get(name)
        if t and t.is_alive():
            return t

        def job():
            try:
                with lock:
                    fn()
            except Exception:  # noqa: BLE001
                app.logger.exception('Background load failed: %s', name)
            finally:
                gc.collect()
        t = threading.Thread(target=job, name=f'load-{name}', daemon=True)
        BG_JOBS[name] = t
        t.start()
        return t


def bg_busy():
    return [n for n, t in BG_JOBS.items() if t.is_alive()]


def get_data():
    if DATA_CACHE['data'] is None:  # very first load: nothing to show yet, so wait for it
        with DATA_LOCK:
            if DATA_CACHE['data'] is None:
                load_from_env()
        return DATA_CACHE['data']
    age = time.time() - DATA_CACHE['loaded_at']
    # When stuck on the sample workbook, retry SharePoint every 2 minutes instead of every refresh window.
    ttl = 120 if DATA_CACHE['mode'] == 'seed' else DATA_TTL_SECONDS
    if age > ttl and DATA_CACHE['mode'] in ('env', 'seed'):
        run_bg('top', load_from_env, DATA_LOCK)  # refresh quietly; keep serving the current data
    return DATA_CACHE['data']


def source_info():
    """Data-source fields for API responses. Only admins see the technical error text."""
    err = DATA_CACHE['error']
    if err and not is_admin():
        err = 'The live Excel could not be loaded, so sample data is shown. Please inform the admin.' \
            if DATA_CACHE['mode'] == 'seed' else None
    return {'source': DATA_CACHE['source'], 'updated': DATA_CACHE['updated'], 'source_error': err,
            'source_mode': DATA_CACHE['mode']}


def completed_months(months):
    now = now_ist()
    current = f'{now.year:04d}-{now.month:02d}'
    return [m for m in sorted(months) if m < current]


def outlet_metrics(outlet, done):
    sales = outlet.get('sales', {})
    ach = lambda arr: [float(sales.get(m, {}).get('ach', 0) or 0) for m in arr]  # noqa: E731
    l3, l6 = done[-3:], done[-6:]
    a3, a6 = ach(l3), ach(l6)
    last = done[-1] if done else None
    return {'l3m_avg': round(sum(a3) / len(a3), 2) if a3 else 0, 'l6m_avg': round(sum(a6) / len(a6), 2) if a6 else 0,
            'last_month_sales': float(sales.get(last, {}).get('ach', 0) or 0) if last else 0, 'latest_month': last}



# --------------------------------------------------------------------------- BA cost (salary + incentive)
COST_CACHE = {'records': None, 'source': '', 'mode': None, 'loaded_at': 0.0, 'updated': None, 'error': None,
              'warnings': [], 'columns': {}}
COST_LOCK = threading.Lock()
COST_ALIASES = {
    'month': ['Month', 'Salary Month', 'Payroll Month', 'Pay Month', 'Period', 'Month-Year', 'Month Year'],
    'outlet_code': ['Outlet Code', 'OL Code', 'CounterCode', 'Counter Code', 'Outlet', 'Store Code'],
    'emp_code': ['Employee Code', 'Emp Code', 'Emp ID', 'Employee ID', 'BA Code', 'BA ID', 'Code'],
    'ba_name': ['BA Name', 'Employee Name', 'Name', 'BA'],
    'salary': ['Sum of Paid CTC', 'Paid CTC', 'Salary', 'CTC', 'Monthly CTC', 'Gross Salary', 'Gross', 'Fixed Salary', 'Fixed',
               'Salary Amount', 'Net Salary'],
    # actual cost prorated for days worked (optional)
    'salary_calc': ['Calculated CTC', 'Calc CTC', 'Prorated CTC', 'Actual CTC', 'Earned CTC'],
    'incentive': ['Incentive', 'Incentive Amount', 'Incentives', 'Variable', 'Variable Pay', 'Incentive Paid'],
}


def parse_month_cell(v):
    if isinstance(v, (datetime, date)):
        return f'{v.year:04d}-{v.month:02d}'
    s = clean(v)
    if not s:
        return None
    m = re.fullmatch(r'(\d{4})[-/](\d{1,2})(?:[-/]\d{1,2})?(?:\s.*)?', s)
    if m:
        return f'{int(m.group(1)):04d}-{int(m.group(2)):02d}'
    m = re.fullmatch(r'(\d{1,2})[-/](\d{4})', s)
    if m:
        return f'{int(m.group(2)):04d}-{int(m.group(1)):02d}'
    return month_from_label(s)


def to_amount(v):
    try:
        if v is None or str(v).strip() in ('', '-'):
            return 0.0
        f = float(str(v).replace(',', '').replace('₹', '').strip())
        return 0.0 if pd.isna(f) else f
    except (TypeError, ValueError):
        return 0.0


def read_cost_bytes(content):
    """Read a payroll workbook: one row per BA per month (Month, Outlet Code, Employee, Salary, Incentive)."""
    xls = excel_file(content)
    sheet, raw, header_row = None, None, None
    for name in xls.sheet_names:  # first sheet that has an Outlet Code header and a Salary-like column
        df = pd.read_excel(xls, sheet_name=name, header=None)
        for i in range(min(15, len(df))):
            heads = {norm_header(x) for x in df.iloc[i].tolist()}
            if heads & {norm_header(a) for a in COST_ALIASES['outlet_code']} and \
                    heads & {norm_header(a) for a in COST_ALIASES['salary'] + COST_ALIASES['incentive']}:
                sheet, raw, header_row = name, df, i
                break
        if sheet:
            break
    if sheet is None:
        raise ValueError('No sheet with an "Outlet Code" column and a "Salary" or "Incentive" column was found.')
    headers = [clean(x) for x in raw.iloc[header_row].tolist()]
    idx = {k: next((i for i, h in enumerate(headers) if norm_header(h) in {norm_header(a) for a in al}), None)
           for k, al in COST_ALIASES.items()}
    if idx['month'] is None:
        raise ValueError(f'Sheet "{sheet}" has no Month column (expected one of: {", ".join(COST_ALIASES["month"])}).')
    records, bad_month = [], 0
    for _, row in raw.iloc[header_row + 1:].iterrows():
        code = clean(row.iloc[idx['outlet_code']]).upper()
        if not code:
            continue
        month = parse_month_cell(row.iloc[idx['month']])
        if not month:
            bad_month += 1
            continue
        get = lambda k: row.iloc[idx[k]] if idx[k] is not None else None  # noqa: E731
        sal, inc = to_amount(get('salary')), to_amount(get('incentive'))
        calc = to_amount(get('salary_calc')) if idx['salary_calc'] is not None else sal
        if not sal and not inc and not calc:
            continue
        records.append({'month': month, 'outlet_code': code, 'emp_code': clean(get('emp_code')),
                        'ba_name': clean(get('ba_name')), 'salary': round(sal, 2), 'salary_calc': round(calc, 2),
                        'incentive': round(inc, 2)})
    warnings = [f'{bad_month} row(s) skipped because the Month could not be read.'] if bad_month else []
    months = sorted({r['month'] for r in records})
    if months:  # point out gaps, e.g. a month missing from the payroll export
        y, m = map(int, months[0].split('-'))
        expected = []
        while f'{y:04d}-{m:02d}' <= months[-1]:
            expected.append(f'{y:04d}-{m:02d}')
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        missing = [x for x in expected if x not in set(months)]
        if missing:
            warnings.append('No CTC rows for: ' + ', '.join(datetime.strptime(x, '%Y-%m').strftime('%b %Y') for x in missing)
                            + '. Those months are left out of every calculation.')
    COST_CACHE['columns'] = {'has_calc': idx['salary_calc'] is not None, 'has_incentive': idx['incentive'] is not None,
                             'has_emp': idx['emp_code'] is not None or idx['ba_name'] is not None}
    return records, warnings, sheet


def load_cost_from_env():
    url = os.environ.get('COST_EXCEL_URL', '').strip()
    if not url:
        COST_CACHE.update(records=[], source='', mode='none', loaded_at=time.time(), updated=None,
                          error='COST_EXCEL_URL is not set on the server.', warnings=[])
        return
    try:
        content = download_excel(url)
        if COST_CACHE['mode'] == 'env' and not changed('cost', content):
            COST_CACHE.update(loaded_at=time.time(), error=None)
            return
        recs, warns, sheet = read_cost_bytes(content)
        remember('cost', content)
        COST_CACHE.update(records=recs, source=f'SharePoint salary file ({sheet})', mode='env', loaded_at=time.time(),
                          updated=now_ist().isoformat(), error=None, warnings=warns)
    except Exception as e:  # noqa: BLE001
        app.logger.exception('Cost file load failed')
        keep = COST_CACHE['records'] if COST_CACHE['mode'] == 'env' else []
        COST_CACHE.update(records=keep, loaded_at=time.time(), error=f'Could not load the salary file: {e}',
                          mode=COST_CACHE['mode'] if keep else 'none')


def get_cost():
    if COST_CACHE['records'] is None:
        with COST_LOCK:
            if COST_CACHE['records'] is None:
                load_cost_from_env()
    elif COST_CACHE['mode'] in ('env', 'none') and time.time() - COST_CACHE['loaded_at'] > DATA_TTL_SECONDS:
        run_bg('cost', load_cost_from_env, COST_LOCK)
    return COST_CACHE['records']



# --------------------------------------------------------------------------- Dispatch tracker (primary = invoice value)
DISP_CACHE = {'rows': None, 'source': '', 'mode': None, 'loaded_at': 0.0, 'updated': None, 'error': None, 'warnings': []}
DISP_LOCK = threading.Lock()
DISP_COLS = {
    'order_date': ['Order Received Date', 'Order Date'], 'zone': ['Zone'], 'channel_raw': ['Channel'],
    'db_code': ['DB Code'], 'customer': ['Customer Name', 'Customer'], 'category': ['Category'],
    'order_id': ['Order Id', 'Order ID', 'SO Number'], 'order_qty': ['Order Qty'], 'order_value': ['Order Value'],
    'invoice_date': ['Invoice Date'], 'invoice_qty': ['Invoice Qty'], 'invoice_value': ['Invoice Value'],
    'invoice_no': ['Invoice Number', 'Invoice No'], 'dispatch_date': ['Dispatch Date'], 'mode': ['Mode'],
    'courier': ['COURIER', 'Courier'], 'awb': ['AWB NUMBER', 'AWB Number', 'AWB'],
    'delivery_date': ['Delivery Date'], 'status_raw': ['Final Remarks', 'Status'], 'ol_code': ['OL Code', 'Outlet Code'],
    'name': ['Name', 'Outlet Type'], 'pin': ['Pin Code', 'Pincode'],
}


def read_dispatch_bytes(content):
    xls = excel_file(content)
    sheet, df = None, None
    for name in xls.sheet_names:
        t = pd.read_excel(xls, sheet_name=name)
        if find_col(t.columns, ['Invoice Value']) and find_col(t.columns, ['Order Value']):
            sheet, df = name, t
            break
    if df is None:
        raise ValueError('No sheet with "Order Value" and "Invoice Value" columns was found.')
    cols = {k: find_col(df.columns, a) for k, a in DISP_COLS.items()}
    rows = []
    for _, r in df.iterrows():
        get = lambda k: r[cols[k]] if cols[k] else None  # noqa: E731
        oid, cust = clean(get('order_id')), clean(get('customer'))
        if not oid and not cust:
            continue
        inv = to_amount(get('invoice_value'))
        od, idt = parse_date(get('order_date')), parse_date(get('invoice_date'))
        dd, dl = parse_date(get('dispatch_date')), parse_date(get('delivery_date'))
        status = clean(get('status_raw'))
        if not status:
            status = 'Done' if dl else 'Pending Delivery' if dd else 'Pending Dispatch' if (idt or inv) else 'Pending Billing'
        cat = clean(get('category')).upper()
        cat = 'TESTER' if cat.startswith('TESTER') else (cat or 'FG')
        mode = clean(get('mode')).upper().replace('SURAFCE', 'SURFACE')
        days = lambda a, b: (b - a).days if (a and b and b >= a) else None  # noqa: E731
        rows.append({
            'order_id': oid, 'customer': cust, 'zone': clean(get('zone')), 'channel': channel_name(get('name')) if clean(get('name')) else clean(get('channel_raw')),
            'db_code': clean(get('db_code')), 'ol_code': clean(get('ol_code')).upper(), 'category': cat,
            'order_date': od.isoformat() if od else '', 'invoice_date': idt.isoformat() if idt else '',
            'dispatch_date': dd.isoformat() if dd else '', 'delivery_date': dl.isoformat() if dl else '',
            'order_qty': to_amount(get('order_qty')), 'order_value': round(to_amount(get('order_value')), 2),
            'invoice_qty': to_amount(get('invoice_qty')), 'invoice_value': round(inv, 2),
            'invoice_no': clean(get('invoice_no')), 'mode': mode, 'courier': clean(get('courier')), 'awb': clean(get('awb')),
            'status': status, 'pin': clean(get('pin')),
            'order_to_invoice': days(od, idt), 'invoice_to_dispatch': days(idt, dd), 'dispatch_to_delivery': days(dd, dl),
        })
    return rows, sheet


def link_dispatch(rows, outlets):
    """Attach outlet_code: the OL Code column if filled, else a unique match on the master's DB Code/MT Portal Code."""
    codes = {o['outlet_code'] for o in outlets}
    by_db = {}
    for o in outlets:
        k = str(o.get('db_code') or '').strip().upper()
        if k:
            by_db.setdefault(k, []).append(o['outlet_code'])
    for r in rows:
        code = r['ol_code'] if r['ol_code'] in codes else ''
        how = 'OL Code' if code else ''
        if not code:
            hits = by_db.get(r['db_code'].upper(), [])
            if len(hits) == 1:
                code, how = hits[0], 'DB Code'
            elif len(hits) > 1:
                how = 'DB Code matches several outlets: ' + ', '.join(hits)
        r['outlet_code'], r['link'] = code, how
    return rows


def load_dispatch_from_env():
    url = os.environ.get('DISPATCH_EXCEL_URL', '').strip()
    if not url:
        DISP_CACHE.update(rows=[], source='', mode='none', loaded_at=time.time(), updated=None,
                          error='DISPATCH_EXCEL_URL is not set on the server.')
        return
    try:
        content = download_excel(url)
        if DISP_CACHE['mode'] == 'env' and not changed('dispatch', content):
            DISP_CACHE.update(loaded_at=time.time(), error=None)
            return
        rows, sheet = read_dispatch_bytes(content)
        remember('dispatch', content)
        DISP_CACHE.update(rows=rows, source=f'SharePoint dispatch tracker ({sheet})', mode='env', loaded_at=time.time(),
                          updated=now_ist().isoformat(), error=None)
    except Exception as e:  # noqa: BLE001
        app.logger.exception('Dispatch tracker load failed')
        keep = DISP_CACHE['rows'] if DISP_CACHE['mode'] == 'env' else []
        DISP_CACHE.update(rows=keep, loaded_at=time.time(), error=f'Could not load the dispatch tracker: {e}',
                          mode=DISP_CACHE['mode'] if keep else 'none')


def get_dispatch():
    if DISP_CACHE['rows'] is None:
        with DISP_LOCK:
            if DISP_CACHE['rows'] is None:
                load_dispatch_from_env()
    elif DISP_CACHE['mode'] in ('env', 'none') and time.time() - DISP_CACHE['loaded_at'] > DATA_TTL_SECONDS:
        run_bg('dispatch', load_dispatch_from_env, DISP_LOCK)
    return DISP_CACHE['rows']



SKU_CACHE = {'lines': None, 'names': {}, 'source': '', 'mode': None, 'loaded_at': 0.0, 'updated': None, 'error': None}
SKU_COLS = {'doc': ['Document No.', 'Document No', 'Order Id', 'Order ID'], 'sku': ['No.', 'Item No.', 'SKU', 'Item Code', 'GTIN', 'EAN', 'Barcode'],
            'desc': ['Description', 'Item Description', 'SKU Name'], 'oq': ['Order Qty'], 'oa': ['Order Amt. Exc. GST', 'Order Amount'],
            'iq': ['Invoice Qty'], 'ia': ['Invoice Amt. Exc. GST', 'Invoice Amount']}


def read_sku_bytes(content):
    """SKU-wise tracker: one line per order x SKU. Values are ex-GST."""
    xls = excel_file(content)
    head = pd.read_excel(xls, sheet_name=0, nrows=0)
    cols = {k: find_col(head.columns, a) for k, a in SKU_COLS.items()}
    missing = [k for k in ('doc', 'sku', 'oq', 'iq') if not cols[k]]
    if missing:
        raise ValueError('SKU file is missing column(s): ' + ' / '.join(SKU_COLS[k][0] for k in missing)
                         + ('  (for the SKU code, "No." or "GTIN" both work)' if 'sku' in missing else ''))
    order = ['doc', 'sku', 'desc', 'oq', 'oa', 'iq', 'ia']
    use = [cols[k] for k in order if cols[k]]
    df = pd.read_excel(xls, sheet_name=0, usecols=use)  # read only the needed columns
    get = {k: (df[cols[k]].tolist() if cols[k] else None) for k in order}
    del df
    lines, names = [], {}
    for i in range(len(get['doc'])):
        doc, sku = clean(get['doc'][i]), clean(get['sku'][i])
        if not doc or not sku:
            continue
        if get['desc'] is not None and sku not in names:
            names[sku] = clean(get['desc'][i])
        amt = lambda k: round(to_amount(get[k][i]), 2) if get[k] is not None else 0  # noqa: E731
        lines.append([doc, sku, amt('oq'), amt('oa'), amt('iq'), amt('ia')])
    return lines, names


def load_sku_from_env():
    url = os.environ.get('DISPATCH_SKU_EXCEL_URL', '').strip()
    if not url:
        SKU_CACHE.update(lines=[], names={}, source='', mode='none', loaded_at=time.time(), error=None)
        return
    try:
        content = download_excel(url)
        if SKU_CACHE['mode'] == 'env' and not changed('sku', content):
            SKU_CACHE.update(loaded_at=time.time(), error=None)
            return
        lines, names = read_sku_bytes(content)
        remember('sku', content)
        del content
        gc.collect()
        SKU_CACHE.update(lines=lines, names=names, source='SharePoint SKU-wise tracker', mode='env', loaded_at=time.time(),
                         updated=now_ist().isoformat(), error=None)
    except Exception as e:  # noqa: BLE001
        app.logger.exception('SKU tracker load failed')
        keep = SKU_CACHE['lines'] if SKU_CACHE['mode'] == 'env' else []
        SKU_CACHE.update(lines=keep, loaded_at=time.time(), error=f'Could not load the SKU-wise tracker: {e}',
                         mode=SKU_CACHE['mode'] if keep else 'none')


SKU_LOCK = threading.Lock()


def get_sku():
    if SKU_CACHE['lines'] is None:
        with SKU_LOCK:
            if SKU_CACHE['lines'] is None:
                load_sku_from_env()
    elif SKU_CACHE['mode'] in ('env', 'none') and time.time() - SKU_CACHE['loaded_at'] > DATA_TTL_SECONDS:
        run_bg('sku', load_sku_from_env, SKU_LOCK)
    return SKU_CACHE['lines']


# --------------------------------------------------------------------------- Tester Request masters
TESTER_FILES = {  # kind: (Render env variable, file label, reader)
    'dt': ('TESTER_DT_EXCEL_URL', 'Testers - DT', tst.read_dt),
    'ful': ('TESTER_FULFILMENT_EXCEL_URL', 'Testers_Fulfilment_Data', tst.read_fulfilment),
    'sku': ('SKU_MASTER_EXCEL_URL', 'SKU_Master', tst.read_sku_master),
    'outlets': ('OUTLET_MASTER_EXCEL_URL', 'Outlet_Mapping_Final', tst.read_outlets),
}
TESTER_CACHE = {'files': {k: {'data': None, 'source': '', 'mode': None, 'updated': None, 'error': None} for k in TESTER_FILES},
                'index': None, 'loaded_at': 0.0, 'first_done': False}
TESTER_LOCK = threading.Lock()
TESTER_UPLOADS = {}   # token -> {'bytes', 'name', 'user', 'at'}  (PO / tester sheets the user uploaded)
TESTER_RESULTS = {}   # token -> {'rows', 'chain', 'user', 'at'}     (generated requests, for download)


def _read_link_or_path(value):
    """SharePoint link (Graph or public) or, for local testing, a file path on the server."""
    if os.path.isfile(value):
        with open(value, 'rb') as f:
            return f.read()
    return download_excel(value)


def load_tester_from_env():
    """(Re)load the four Tester Request master files. Unchanged files are skipped; an upload by the admin is kept."""
    changed_any = False
    for kind, (env, label, reader) in TESTER_FILES.items():
        f = TESTER_CACHE['files'][kind]
        if f['mode'] == 'manual':
            continue
        url = os.environ.get(env, '').strip()
        if not url:
            f.update(data=None, source='', mode='none', error=f'{env} is not set on the server ({label}).')
            continue
        try:
            content = _read_link_or_path(url)
            if f['mode'] == 'env' and f['data'] is not None and not changed('tester-' + kind, content):
                f['error'] = None
                continue
            data = reader(content)
            remember('tester-' + kind, content)
            del content
            f.update(data=data, source=f'SharePoint ({label})', mode='env', updated=now_ist().isoformat(), error=None)
            changed_any = True
        except Exception as e:  # noqa: BLE001
            app.logger.exception('Tester file load failed: %s', label)
            f['error'] = f'Could not load {label} ({env}): {e}'
            if f['data'] is None:
                f['mode'] = 'none'
    if changed_any or TESTER_CACHE['index'] is None:
        rebuild_tester_index()
    TESTER_CACHE.update(loaded_at=time.time(), first_done=True)
    gc.collect()


def rebuild_tester_index():
    fs = TESTER_CACHE['files']
    if all(fs[k]['data'] is not None for k in ('dt', 'ful', 'outlets')):
        try:
            TESTER_CACHE['index'] = tst.build_index(fs['dt']['data'], fs['ful']['data'], fs['outlets']['data'])
        except Exception as e:  # noqa: BLE001
            app.logger.exception('Tester index failed')
            TESTER_CACHE['index'] = None
            fs['dt']['error'] = f'Could not join the tester files: {e}'
    else:
        TESTER_CACHE['index'] = None


def get_tester():
    if not TESTER_CACHE['first_done']:
        with TESTER_LOCK:
            if not TESTER_CACHE['first_done']:
                load_tester_from_env()
    elif time.time() - TESTER_CACHE['loaded_at'] > DATA_TTL_SECONDS:
        run_bg('tester', load_tester_from_env, TESTER_LOCK)
    return TESTER_CACHE


def tester_status():
    fs = TESTER_CACHE['files']
    out = []
    for kind, (env, label, _r) in TESTER_FILES.items():
        f = fs[kind]
        d = f['data']
        count = (len(d['orders']) if kind == 'dt' else d['unique_lines'] if kind == 'ful' else
                 len(d['skus']) if kind == 'sku' else len(d['stores'])) if d else 0
        unit = {'dt': 'orders', 'ful': 'order x EAN lines', 'sku': 'EANs', 'outlets': 'stores'}[kind]
        out.append({'kind': kind, 'label': label, 'env': env, 'loaded': d is not None, 'count': count, 'unit': unit,
                    'source': f['source'], 'updated': f['updated'], 'error': f['error'], 'mode': f['mode']})
    return out


def _prune_tester_store():
    cutoff = time.time() - 3 * 3600
    for store in (TESTER_UPLOADS, TESTER_RESULTS):
        for k in [k for k, v in store.items() if v['at'] < cutoff]:
            store.pop(k, None)
        while len(store) > 60:  # keep memory small on the free plan
            store.pop(min(store, key=lambda k: store[k]['at']), None)


# --------------------------------------------------------------------------- Access / auth
def access_users(force=False):
    if ACCESS_CACHE['users'] is not None and not force and time.time() - ACCESS_CACHE['loaded_at'] < ACCESS_TTL_SECONDS:
        return ACCESS_CACHE['users']
    url = os.environ.get('ACCESS_MASTER_URL', '').strip()
    if not url:
        ACCESS_CACHE.update(users=[], loaded_at=time.time(), error='ACCESS_MASTER_URL is not set on the server.')
        return []
    try:
        raw = pd.read_excel(excel_file(download_excel(url)), sheet_name=0, header=None)
        # The header row is the first row containing both "Name" and "Password" (a group row above it is fine).
        norm = lambda v: str(v).replace('\ufeff', '').strip()  # noqa: E731
        hdr = next((k for k in range(min(10, len(raw)))
                    if {'name', 'password'} <= {norm(v).lower() for v in raw.iloc[k].tolist()}), 0)
        df = raw.iloc[hdr + 1:].copy()
        df.columns = [norm(c) for c in raw.iloc[hdr].tolist()]
        colmap = {c.lower(): c for c in df.columns}
        missing = [c for c in ('name', 'password') if c not in colmap]
        if missing:
            raise ValueError('Access Master is missing column(s): ' + ', '.join(m.title() for m in missing))
        users = []
        for _, r in df.iterrows():
            rec = {k: clean(r.get(colmap.get(k.lower(), k), '')) for k in
                   ['Name', 'Designation', 'Type', 'Password', 'Email']}
            rec['Rights'] = page_rights({c.lower(): clean(r.get(c, '')) for c in df.columns})
            if rec['Name'] and rec['Password']:
                users.append(rec)
        ACCESS_CACHE.update(users=users, loaded_at=time.time(), error=None)
        return users
    except Exception as e:  # noqa: BLE001
        app.logger.exception('Access Master load failed')
        ACCESS_CACHE.update(users=ACCESS_CACHE['users'] or [], loaded_at=time.time(), error=str(e))
        return ACCESS_CACHE['users']


def normalize_passkey(value):
    value = str(value or '').replace(' ', ' ').replace('​', '').replace('﻿', '').strip()
    try:
        n = float(value)
        if n.is_integer():
            value = str(int(n))
    except ValueError:
        pass
    return value


# One Access Master column per page. The first header that EXISTS in the sheet is used, so once you add a
# page column it alone decides (even if it says NA); until then the older Sales / HR / Dispatch Tracker
# columns keep working. Values: View or Edit = access, anything else (NA, blank) = no access.
PAGE_COLUMNS = {
    'sales': ['Tertiary Analysis', 'Sales Dashboard', 'Sales'],
    'vacancy': ['Vacancy Dashboard', 'HR'],
    'manage': ['Vacancy Management', 'HR'],      # needs Edit: submitting vacancy changes
    'cost': ['Cost Analysis', 'HR'],
    'dispatch': ['Primary & Dispatch', 'Primary', 'Dispatch Tracker', 'Dispatch'],
    'tester': ['Tester Request', 'Tester Requests', 'Testers'],
}


def page_rights(row):
    """row = {lower-case header: value} -> {'sales': 'view'|'edit'|'' , ...}"""
    out = {}
    for page, headers in PAGE_COLUMNS.items():
        val = ''
        for h in headers:
            if h.lower() in row:
                val = str(row[h.lower()] or '').strip().lower()
                break
        out[page] = val if val in ('view', 'edit') else ''
    if out['manage'] != 'edit':  # Vacancy Management is for submitting changes, so only Edit counts
        out['manage'] = ''
    return out


def current_user():
    """The signed-in platform user, in the shape this module expects (set by the OTP login in auth_otp.py)."""
    return session.get('user')


def perm(user, page):
    rights = (user or {}).get('Rights')
    if rights is None:  # session from an older version: derive from the old columns
        rights = page_rights({k.lower(): v for k, v in (user or {}).items() if isinstance(v, str)})
    return rights.get(page, '')


def is_admin(u=None):
    u = u or current_user()
    return bool(u and str(u.get('Type', '')).strip().lower() == 'admin')


def _has(page, need_edit=False):
    def check(u=None):
        u = u or current_user()
        if not u:
            return False
        if is_admin(u):
            return True
        p = perm(u, page)
        return p == 'edit' if need_edit else bool(p)
    return check


can_view_sales = _has('sales')
can_view_vacancy_dashboard = _has('vacancy')
can_edit_hr = _has('manage', need_edit=True)      # Vacancy Management (submit changes)
can_view_cost = _has('cost')
can_view_dispatch = _has('dispatch')
can_view_tester = _has('tester')


def can_view_hr(u=None):
    """Vacancy data: needed by the Vacancy Dashboard, Vacancy Management and My Requests."""
    return can_view_vacancy_dashboard(u) or can_edit_hr(u)


def session_payload():
    u = current_user()
    rights = {p: ('edit' if is_admin(u) else perm(u, p)) for p in PAGE_COLUMNS} if u else {}
    return {'user': {k: u.get(k, '') for k in ['Name', 'Designation', 'Type']} if u else None, 'rights': rights,
            'sales_access': can_view_sales(), 'vacancy_access': can_view_vacancy_dashboard(),
            'hr_access': can_view_hr(), 'hr_edit': can_edit_hr(), 'cost_access': can_view_cost(),
            'dispatch_access': can_view_dispatch(), 'tester_access': can_view_tester(), 'admin': is_admin()}


def require(check=None, message='Access denied'):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            if not current_user():
                return jsonify({'error': 'Login required. Please sign in again.'}), 401
            if check and not check():
                return jsonify({'error': message}), 403
            return fn(*a, **kw)
        return wrapper
    return deco


# --------------------------------------------------------------------------- Microsoft Graph (Changes workbook)
def graph_token():
    tenant = os.environ.get('MS_TENANT_ID', '').strip()
    client = os.environ.get('MS_CLIENT_ID', '').strip()
    secret = os.environ.get('MS_CLIENT_SECRET', '').strip()
    if not (tenant and client and secret):
        return None
    cached = getattr(graph_token, '_cache', None)
    if cached and cached[1] > time.time() + 60:
        return cached[0]
    r = requests.post(f'https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token',
                      data={'client_id': client, 'client_secret': secret,
                            'scope': 'https://graph.microsoft.com/.default', 'grant_type': 'client_credentials'},
                      timeout=30)
    r.raise_for_status()
    body = r.json()
    graph_token._cache = (body['access_token'], time.time() + int(body.get('expires_in', 3000)))
    return body['access_token']


def graph_item_content_url(url, token):
    share = 'u!' + base64.urlsafe_b64encode(url.encode()).decode().rstrip('=')
    meta = requests.get(f'https://graph.microsoft.com/v1.0/shares/{share}/driveItem',
                        headers={'Authorization': 'Bearer ' + token}, timeout=30)
    meta.raise_for_status()
    item = meta.json()
    drive_id = item.get('parentReference', {}).get('driveId')
    if not drive_id or not item.get('id'):
        raise ValueError('Microsoft Graph could not resolve the Changes Excel link to a file.')
    return f'https://graph.microsoft.com/v1.0/drives/{drive_id}/items/{item["id"]}/content'


def excel_sync_configured():
    return bool(os.environ.get('CHANGE_REQUESTS_EXCEL_URL', '').strip() and os.environ.get('MS_TENANT_ID', '').strip()
                and os.environ.get('MS_CLIENT_ID', '').strip() and os.environ.get('MS_CLIENT_SECRET', '').strip())


REQ_HEADERS = ['Request ID', 'Requested By', 'User Role', 'Outlet Code', 'Outlet Name', 'City', 'Region', 'State',
               'Outlet Type', 'Manned Status', 'Request Type', 'Request Date', 'Status', 'Reviewed By',
               'Review Date', 'Review Remarks']
DETAIL_HEADERS = ['Request ID', 'Outlet Code', 'Outlet Name', 'Field', 'Old Value', 'New Value', 'Change Reason', 'Status']
AUDIT_HEADERS = ['Log ID', 'Request ID', 'Action', 'Performed By', 'User Role', 'Timestamp', 'Remarks']


def change_wb(fresh=False):
    """Download (or reuse a <60s old copy of) the Changes workbook."""
    token = graph_token()
    if not CHANGE_WB_CACHE['content_url']:
        CHANGE_WB_CACHE['content_url'] = graph_item_content_url(os.environ['CHANGE_REQUESTS_EXCEL_URL'].strip(), token)
    if fresh or CHANGE_WB_CACHE['bytes'] is None or time.time() - CHANGE_WB_CACHE['loaded_at'] > CHANGE_WB_TTL_SECONDS:
        r = requests.get(CHANGE_WB_CACHE['content_url'], headers={'Authorization': 'Bearer ' + token}, timeout=60)
        r.raise_for_status()
        CHANGE_WB_CACHE.update(bytes=r.content, loaded_at=time.time())
    return openpyxl.load_workbook(io.BytesIO(CHANGE_WB_CACHE['bytes']))


def save_change_wb(wb):
    token = graph_token()
    out = io.BytesIO()
    wb.save(out)
    r = requests.put(CHANGE_WB_CACHE['content_url'], data=out.getvalue(), timeout=90,
                     headers={'Authorization': 'Bearer ' + token,
                              'Content-Type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'})
    r.raise_for_status()
    CHANGE_WB_CACHE.update(bytes=out.getvalue(), loaded_at=time.time())


def ensure_sheet(wb, name, headers):
    ws = wb[name] if name in wb.sheetnames else wb.create_sheet(name)
    if all(ws.cell(1, c).value in (None, '') for c in range(1, len(headers) + 1)):
        for i, h in enumerate(headers, 1):
            ws.cell(1, i).value = h
    existing = {str(ws.cell(1, c).value or '').strip(): c for c in range(1, ws.max_column + 1)}
    for h in headers:
        if h not in existing:
            col = ws.max_column + 1
            ws.cell(1, col).value = h
            existing[h] = col
    return ws, existing


def append_dict(ws, hmap, values):
    row = ws.max_row + 1
    for h, v in values.items():
        if h in hmap:
            ws.cell(row, hmap[h]).value = v


def write_request_to_wb(wb, rec, payload):
    ws, h = ensure_sheet(wb, 'Change_Requests', REQ_HEADERS)
    append_dict(ws, h, {'Request ID': rec['request_id'], 'Requested By': rec['requested_by'], 'User Role': rec['user_role'],
                        'Outlet Code': rec['outlet_code'], 'Outlet Name': rec['outlet_name'], 'City': payload.get('city', ''),
                        'Region': payload.get('region', ''), 'State': payload.get('state', ''),
                        'Outlet Type': payload.get('outlet_type', ''), 'Manned Status': payload.get('manned', ''),
                        'Request Type': rec['request_type'], 'Request Date': rec['created_at'], 'Status': rec['status'],
                        'Reviewed By': rec.get('reviewed_by') or '', 'Review Date': rec.get('reviewed_at') or '',
                        'Review Remarks': rec.get('review_remarks') or ''})
    ds, dh = ensure_sheet(wb, 'Change_Details', DETAIL_HEADERS)
    for f in payload.get('changed_fields') or VACANCY_EDIT_FIELDS:
        append_dict(ds, dh, {'Request ID': rec['request_id'], 'Outlet Code': rec['outlet_code'],
                             'Outlet Name': rec['outlet_name'], 'Field': f,
                             'Old Value': payload.get('old_values', {}).get(f, ''), 'New Value': payload.get(f, ''),
                             'Change Reason': payload.get('remarks', ''), 'Status': rec['status']})


def write_audit_to_wb(wb, log):
    ws, h = ensure_sheet(wb, 'Audit_Log', AUDIT_HEADERS)
    append_dict(ws, h, {'Log ID': log[0], 'Request ID': log[1], 'Action': log[2], 'Performed By': log[3],
                        'User Role': log[4], 'Timestamp': log[5], 'Remarks': log[6]})


def sync_new_request(rec, payload, log):
    if not excel_sync_configured():
        return False, 'Saved in the app. SharePoint Excel sync is not configured yet.'
    wb = change_wb(fresh=True)
    write_request_to_wb(wb, rec, payload)
    write_audit_to_wb(wb, log)
    save_change_wb(wb)
    return True, 'Saved to the SharePoint Changes Excel.'


def sync_review(rec, payload, log):
    if not excel_sync_configured():
        return False, 'SharePoint Excel sync is not configured.'
    wb = change_wb(fresh=True)
    ws, h = ensure_sheet(wb, 'Change_Requests', REQ_HEADERS)
    target = None
    for r in range(2, ws.max_row + 1):
        if str(ws.cell(r, h['Request ID']).value or '').strip() == rec['request_id']:
            target = r
            break
    if target is None:  # request was created before sync was configured — add it now
        write_request_to_wb(wb, rec, payload)
    else:
        for key in ['Status', 'Reviewed By', 'Review Date', 'Review Remarks']:
            ws.cell(target, h[key]).value = {'Status': rec['status'], 'Reviewed By': rec['reviewed_by'],
                                             'Review Date': rec['reviewed_at'], 'Review Remarks': rec['review_remarks']}[key]
        ds, dh = ensure_sheet(wb, 'Change_Details', DETAIL_HEADERS)
        for r in range(2, ds.max_row + 1):
            if str(ds.cell(r, dh['Request ID']).value or '').strip() == rec['request_id']:
                ds.cell(r, dh['Status']).value = rec['status']
    write_audit_to_wb(wb, log)
    save_change_wb(wb)
    return True, 'Review saved to the SharePoint Changes Excel.'


# --------------------------------------------------------------------------- Request store (SQLite)
def db():
    conn = sqlite3.connect(os.environ.get('CHANGE_REQUEST_DB', os.path.join(BASE_DIR, 'change_requests.sqlite3')))
    conn.row_factory = sqlite3.Row
    conn.execute('CREATE TABLE IF NOT EXISTS vacancy_requests (request_id TEXT PRIMARY KEY, requested_by TEXT, '
                 'outlet_code TEXT, outlet_name TEXT, city TEXT, request_type TEXT, payload TEXT, status TEXT, '
                 'created_at TEXT, reviewed_by TEXT, reviewed_at TEXT, review_remarks TEXT, user_role TEXT, '
                 'excel_synced INTEGER DEFAULT 0)')
    conn.execute('CREATE TABLE IF NOT EXISTS audit_log (log_id TEXT PRIMARY KEY, request_id TEXT, action TEXT, '
                 'performed_by TEXT, user_role TEXT, timestamp TEXT, remarks TEXT)')
    cols = {r[1] for r in conn.execute('PRAGMA table_info(vacancy_requests)')}
    for col, typ in [('reviewed_by', 'TEXT'), ('reviewed_at', 'TEXT'), ('review_remarks', 'TEXT'),
                     ('user_role', 'TEXT'), ('excel_synced', 'INTEGER DEFAULT 0')]:
        if col not in cols:
            conn.execute(f'ALTER TABLE vacancy_requests ADD COLUMN {col} {typ}')
    return conn


def new_log(request_id, action, user, remarks=''):
    return (uuid.uuid4().hex[:12], request_id, action, user.get('Name', ''), user.get('Type', ''),
            now_ist().isoformat(timespec='seconds'), remarks)


def restore_from_excel(force=False):
    """Pull requests created/reviewed in the Changes Excel into SQLite (survives Render redeploys).

    Runs at most once a minute. Excel is treated as the source of truth for review status.
    """
    if not excel_sync_configured() or (not force and time.time() - LAST_RESTORE['at'] < CHANGE_WB_TTL_SECONDS):
        return
    LAST_RESTORE['at'] = time.time()
    try:
        wb = change_wb()
    except Exception as e:  # noqa: BLE001
        app.logger.warning('Changes Excel read failed: %s', e)
        return
    if 'Change_Requests' not in wb.sheetnames:
        return
    ws = wb['Change_Requests']
    h = {str(ws.cell(1, c).value or '').strip(): c for c in range(1, ws.max_column + 1)}
    cell = lambda r, name: clean(ws.cell(r, h[name]).value) if name in h else ''  # noqa: E731
    details = {}
    if 'Change_Details' in wb.sheetnames:
        ds = wb['Change_Details']
        dh = {str(ds.cell(1, c).value or '').strip(): c for c in range(1, ds.max_column + 1)}
        for r in range(2, ds.max_row + 1):
            rid = clean(ds.cell(r, dh.get('Request ID', 1)).value)
            field = clean(ds.cell(r, dh.get('Field', 4)).value)
            if rid and field:
                details.setdefault(rid, []).append((field, clean(ds.cell(r, dh.get('Old Value', 5)).value),
                                                    clean(ds.cell(r, dh.get('New Value', 6)).value)))
    conn = db()
    for r in range(2, ws.max_row + 1):
        rid = cell(r, 'Request ID')
        if not rid:
            continue
        status = cell(r, 'Status').title() or 'Pending'
        existing = conn.execute('SELECT status FROM vacancy_requests WHERE request_id=?', (rid,)).fetchone()
        if existing:
            if existing['status'] != status and status in ('Pending', 'Approved', 'Rejected'):
                conn.execute('UPDATE vacancy_requests SET status=?, reviewed_by=?, reviewed_at=?, review_remarks=?, '
                             'excel_synced=1 WHERE request_id=?', (status, cell(r, 'Reviewed By'),
                                                                   cell(r, 'Review Date'), cell(r, 'Review Remarks'), rid))
            continue
        payload = {k: cell(r, n) for k, n in [('city', 'City'), ('region', 'Region'), ('state', 'State'),
                                              ('outlet_type', 'Outlet Type'), ('manned', 'Manned Status')]}
        payload.update(outlet_code=cell(r, 'Outlet Code').upper(), outlet_name=cell(r, 'Outlet Name'),
                       request_type=cell(r, 'Request Type') or 'update', old_values={}, changed_fields=[])
        for field, old, new in details.get(rid, []):
            payload['old_values'][field] = old
            payload[field] = to_int(new) if field in VACANCY_NUM_FIELDS else new
            payload['changed_fields'].append(field)
        conn.execute('INSERT OR IGNORE INTO vacancy_requests (request_id, requested_by, outlet_code, outlet_name, city, '
                     'request_type, payload, status, created_at, reviewed_by, reviewed_at, review_remarks, user_role, '
                     'excel_synced) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1)',
                     (rid, cell(r, 'Requested By'), payload['outlet_code'], payload['outlet_name'], payload['city'],
                      payload['request_type'], json.dumps(payload), status, cell(r, 'Request Date'),
                      cell(r, 'Reviewed By'), cell(r, 'Review Date'), cell(r, 'Review Remarks'), cell(r, 'User Role')))
    if 'Audit_Log' in wb.sheetnames:
        aws = wb['Audit_Log']
        ah = {str(aws.cell(1, c).value or '').strip(): c for c in range(1, aws.max_column + 1)}
        for r in range(2, aws.max_row + 1):
            vals = [clean(aws.cell(r, ah[n]).value) if n in ah else '' for n in AUDIT_HEADERS]
            if vals[0] and vals[1]:
                conn.execute('INSERT OR IGNORE INTO audit_log VALUES (?,?,?,?,?,?,?)', vals)
    conn.commit()
    conn.close()


# --------------------------------------------------------------------------- Vacancy data with approved overlay
def vacancy_rows():
    """Vacancy sheet rows + approved HR changes, enriched with master details and sales context."""
    data = get_data()
    restore_from_excel()
    master = {o['outlet_code']: o for o in data['outlets']}
    base = {r['outlet_code']: {**r, 'on_sheet': True} for r in data.get('vacancies', [])}
    # The Vacancy sheet lists only outlets with a staffing issue. Every other active outlet with an
    # approved BA count is treated as fully staffed, so network totals (and the vacancy rate) are correct.
    for o in data['outlets']:
        ba = to_int(o.get('ba_count'))
        if o['outlet_code'] not in base and ba > 0 and str(o.get('status', '')).lower() == 'active':
            base[o['outlet_code']] = {'outlet_code': o['outlet_code'], 'approved_ba': ba, 'active_ba': ba,
                                      'on_notice': 0, 'on_leave': 0, 'vacancy': 0, 'offered': 0,
                                      'vacancy_since': '', 'closed_on': '', 'remarks': '', 'sheet_ageing_days': 0,
                                      'on_sheet': False}
    conn = db()
    approved = conn.execute("SELECT payload FROM vacancy_requests WHERE status='Approved' "
                            "ORDER BY reviewed_at, created_at").fetchall()
    conn.close()
    for rec in approved:
        try:
            p = json.loads(rec['payload'])
        except (TypeError, ValueError):
            continue
        code = str(p.get('outlet_code', '')).upper()
        if not code:
            continue
        row = base.setdefault(code, {'outlet_code': code, **{k: 0 for k in VACANCY_NUM_FIELDS},
                                     'vacancy_since': '', 'closed_on': '', 'remarks': '', 'sheet_ageing_days': 0})
        for k in (p.get('changed_fields') or VACANCY_EDIT_FIELDS):
            if k in p:
                row[k] = to_int(p[k]) if k in VACANCY_NUM_FIELDS else str(p[k] or '')
        row['has_approved_change'] = True
        row['on_sheet'] = True
    done = completed_months(data['months'])
    today = now_ist().date()
    out = []
    for code, row in base.items():
        m = master.get(code, {})
        for k in ['outlet_name', 'region', 'state', 'city', 'outlet_type', 'status', 'manned']:
            if not row.get(k):
                row[k] = m.get(k, '')
        row['manned_cat'] = mannedness(row.get('manned'))
        row['channel'] = channel_name(row.get('outlet_type'))
        row['category'] = m.get('category', '')
        since = parse_date(row.get('vacancy_since'))
        row['vacancy_since'] = fmt_date(since)
        # No usable Vacancy Since date -> age unknown (None), so it isn't counted as "0 days"
        row['ageing_days'] = max(0, (today - since).days) if since else (row.get('sheet_ageing_days') or None)
        row['since_in_future'] = bool(since and since > today)
        closed = parse_date(row.get('closed_on'))
        row['closed_on'] = fmt_date(closed)
        row['closed_on_iso'] = closed.isoformat() if closed else ''
        row['closed_days_ago'] = (today - closed).days if closed else None
        row['days_to_fill'] = (closed - since).days if (closed and since and closed >= since) else None
        met = outlet_metrics(m, done) if m else {'l3m_avg': 0, 'last_month_sales': 0, 'latest_month': None}
        row.update(l3m_avg=met['l3m_avg'], last_month_sales=met['last_month_sales'],
                   last_completed_month=met['latest_month'], in_master=bool(m))
        out.append(row)
    return out


# --------------------------------------------------------------------------- routes: pages & auth
@app.route('/')
def home():
    if not current_user():
        return redirect('/login?next=/mt/')
    if not any(session_payload()[k] for k in ('admin', 'sales_access', 'vacancy_access', 'hr_edit', 'cost_access', 'dispatch_access', 'tester_access')):
        return render_template('access_denied.html', page='Modern Trade'), 403
    return render_template('mt.html', v=int(os.path.getmtime(os.path.join(BASE_DIR, 'mt_static', 'app.js'))))


@app.get('/api/session')
def api_session():
    return jsonify(session_payload())


@app.post('/api/logout')
def api_logout():
    session.clear()
    return jsonify({'success': True})


# --------------------------------------------------------------------------- routes: sales
@app.get('/api/data')
@require(can_view_sales, 'Sales access required.')
def api_data():
    d = get_data()
    done = completed_months(d['months'])
    outlets = []
    for o in d['outlets']:
        item = dict(o)
        item.update(outlet_metrics(o, done))
        outlets.append(item)
    return jsonify({'outlets': outlets, 'months': d['months'], 'completed_months': done,
                    'l3m_period': done[-3:], 'l6m_period': done[-6:],
                    **source_info()})


# --------------------------------------------------------------------------- routes: vacancy
@app.get('/api/vacancy')
@require(can_view_vacancy_dashboard, 'Vacancy Dashboard access required.')
def api_vacancy():
    rows = vacancy_rows()
    data = get_data()
    done = completed_months(data['months'])
    # Pending (not yet approved) requests: shown in the table for information only.
    # They do NOT change any counts until the admin approves them.
    conn = db()
    pend = conn.execute("SELECT * FROM vacancy_requests WHERE status='Pending' ORDER BY created_at").fetchall()
    conn.close()
    pending = {}
    for r in pend:
        d = request_dict(r)
        pending.setdefault(d['outlet_code'], []).append(
            {'request_id': d['request_id'], 'requested_by': d['requested_by'], 'created_at': d['created_at'],
             'request_type': d['request_type'], 'changes': d['changes']})
    have = {r['outlet_code'] for r in rows}
    master = {o['outlet_code']: o for o in data['outlets']}
    pending_new_rows = []
    for code in pending:
        if code in have or code not in master:
            continue
        m = master[code]
        met = outlet_metrics(m, done)
        pending_new_rows.append({'outlet_code': code, **{k: m.get(k, '') for k in
                                 ['outlet_name', 'region', 'state', 'city', 'outlet_type', 'status', 'manned']},
                                 'manned_cat': mannedness(m.get('manned')), 'channel': channel_name(m.get('outlet_type')),
                                 **{k: 0 for k in VACANCY_NUM_FIELDS},
                                 'vacancy_since': '', 'ageing_days': 0, 'remarks': '', 'pending_only': True,
                                 'l3m_avg': met['l3m_avg'], 'last_month_sales': met['last_month_sales']})
    return jsonify({'vacancies': rows, 'pending': pending, 'pending_new_rows': pending_new_rows,
                    'last_completed_month': done[-1] if done else None, 'l3m_period': done[-3:], **source_info()})


@app.get('/api/hr-outlet-list')
@require(can_view_hr, 'HR access required.')
def api_hr_outlet_list():
    vac = {r['outlet_code']: r for r in vacancy_rows()}
    rows = []
    for o in get_data()['outlets']:
        v = vac.get(o['outlet_code'])
        rows.append({'outlet_code': o['outlet_code'], 'outlet_name': o['outlet_name'], 'city': o['city'],
                     'state': o['state'], 'status': o['status'], 'has_vacancy_record': bool(v and v.get('on_sheet'))})
    return jsonify({'outlets': rows})


@app.get('/api/outlet-lookup')
@require(can_view_hr, 'HR access required.')
def api_outlet_lookup():
    code = request.args.get('code', '').strip().upper()
    if not code:
        return jsonify({'error': 'Enter an Outlet Code.'}), 400
    d = get_data()
    o = next((x for x in d['outlets'] if x['outlet_code'] == code), None)
    if not o:
        return jsonify({'error': f'{code} is not in the master Excel. New outlets must be added to the master first.'}), 404
    v = next((x for x in vacancy_rows() if x['outlet_code'] == code), None)
    met = outlet_metrics(o, completed_months(d['months']))
    conn = db()
    pending = conn.execute("SELECT request_id, requested_by, created_at FROM vacancy_requests "
                           "WHERE outlet_code=? AND status='Pending'", (code,)).fetchall()
    conn.close()
    outlet = {k: o.get(k, '') for k in ['outlet_code', 'outlet_name', 'city', 'state', 'region', 'outlet_type',
                                        'manned', 'status', 'ba_count', 'distributor', 'supervisor']}
    outlet.update(l3m_avg=met['l3m_avg'], last_month_sales=met['last_month_sales'], latest_month=met['latest_month'])
    current = {k: (v or {}).get(k, 0 if k in VACANCY_NUM_FIELDS else '') for k in VACANCY_EDIT_FIELDS}
    if not v:
        current['approved_ba'] = to_int(o.get('ba_count'))
    return jsonify({'outlet': outlet, 'vacancy': current, 'has_vacancy_record': bool(v and v.get('on_sheet')),
                    'pending_requests': [dict(p) for p in pending]})


@app.post('/api/vacancy-request')
@require(can_edit_hr, 'HR Edit permission required.')
def api_vacancy_request():
    body = request.get_json(silent=True) or {}
    code = str(body.get('outlet_code', '')).strip().upper()
    d = get_data()
    outlet = next((o for o in d['outlets'] if o['outlet_code'] == code), None)
    if not outlet:
        return jsonify({'error': 'Outlet Code must exist in the master Excel.'}), 400
    reason = str(body.get('remarks', '')).strip()
    if not reason:
        return jsonify({'error': 'Please add remarks explaining the change.'}), 400
    current_row = next((v for v in vacancy_rows() if v['outlet_code'] == code), None)
    old = {k: (current_row or {}).get(k, 0 if k in VACANCY_NUM_FIELDS else '') for k in VACANCY_EDIT_FIELDS}
    if not current_row:
        old['approved_ba'] = to_int(outlet.get('ba_count'))
    new = {}
    for f in VACANCY_NUM_FIELDS:
        try:
            val = float(body.get(f, 0) or 0)
        except (TypeError, ValueError):
            return jsonify({'error': f'{FIELD_LABELS[f]} must be a number.'}), 400
        if val < 0 or not val.is_integer():
            return jsonify({'error': f'{FIELD_LABELS[f]} must be a whole number, 0 or more.'}), 400
        new[f] = int(val)
    since = parse_date(body.get('vacancy_since'))
    if since and since > now_ist().date():
        return jsonify({'error': 'Vacancy Since cannot be a future date.'}), 400
    new['vacancy_since'] = fmt_date(since)
    closed = parse_date(body.get('closed_on'))
    if closed and closed > now_ist().date():
        return jsonify({'error': 'Vacancy Closed On cannot be a future date.'}), 400
    if closed and since and closed < since:
        return jsonify({'error': 'Vacancy Closed On cannot be before Vacancy Since.'}), 400
    if not closed and new['vacancy'] < to_int(old.get('vacancy')):
        closed = now_ist().date()  # vacancy went down: record today as the close date
    new['closed_on'] = fmt_date(closed)
    new['remarks'] = reason
    changed = [f for f in VACANCY_EDIT_FIELDS if str(new[f]) != str(old.get(f, ''))]
    if not current_row and 'remarks' not in changed:
        changed.append('remarks')
    if not changed:
        return jsonify({'error': 'Nothing changed. Edit a vacancy field or the remarks before submitting.'}), 400

    user = current_user()
    req_id = 'REQ-' + now_ist().strftime('%Y%m%d') + '-' + uuid.uuid4().hex[:6].upper()
    payload = {**new, 'request_type': 'update' if (current_row and current_row.get('on_sheet')) else 'new', 'outlet_code': code,
               'outlet_name': outlet['outlet_name'], 'city': outlet['city'], 'region': outlet['region'],
               'state': outlet['state'], 'outlet_type': outlet['outlet_type'], 'manned': outlet['manned'],
               'old_values': old, 'changed_fields': changed}
    rec = {'request_id': req_id, 'requested_by': user['Name'], 'user_role': user.get('Type', ''), 'outlet_code': code,
           'outlet_name': outlet['outlet_name'], 'request_type': payload['request_type'], 'status': 'Pending',
           'created_at': now_ist().isoformat(timespec='seconds')}
    log = new_log(req_id, 'Request Created', user, reason)
    conn = db()
    conn.execute('INSERT INTO vacancy_requests (request_id, requested_by, outlet_code, outlet_name, city, request_type, '
                 'payload, status, created_at, user_role, excel_synced) VALUES (?,?,?,?,?,?,?,?,?,?,0)',
                 (req_id, rec['requested_by'], code, rec['outlet_name'], outlet['city'], rec['request_type'],
                  json.dumps(payload), 'Pending', rec['created_at'], rec['user_role']))
    conn.execute('INSERT INTO audit_log VALUES (?,?,?,?,?,?,?)', log)
    conn.commit()
    try:
        synced, msg = sync_new_request(rec, payload, log)
    except Exception as e:  # noqa: BLE001
        app.logger.exception('Changes Excel append failed')
        synced, msg = False, f'Saved in the app, but writing to the SharePoint Changes Excel failed: {e}'
    if synced:
        conn.execute('UPDATE vacancy_requests SET excel_synced=1 WHERE request_id=?', (req_id,))
        conn.commit()
    conn.close()
    return jsonify({'success': True, 'request_id': req_id, 'changed_fields': changed,
                    'excel_synced': synced, 'excel_message': msg})


def request_dict(r):
    d = dict(r)
    try:
        p = json.loads(d.pop('payload') or '{}')
    except (TypeError, ValueError):
        p = {}
    fields = p.get('changed_fields') or VACANCY_EDIT_FIELDS
    d['changes'] = [{'field': f, 'label': FIELD_LABELS.get(f, f), 'old': p.get('old_values', {}).get(f, ''),
                     'new': p.get(f, '')} for f in fields]
    d['region'], d['state'] = p.get('region', ''), p.get('state', '')
    return d


@app.get('/api/my-vacancy-requests')
@require(can_view_hr, 'HR access required.')
def api_my_requests():
    restore_from_excel()
    conn = db()
    rows = conn.execute('SELECT * FROM vacancy_requests WHERE requested_by=? ORDER BY created_at DESC',
                        (current_user()['Name'],)).fetchall()
    conn.close()
    return jsonify({'requests': [request_dict(r) for r in rows]})


# --------------------------------------------------------------------------- routes: admin
@app.get('/api/admin-vacancy-requests')
@require(is_admin, 'Admin access required.')
def api_admin_requests():
    restore_from_excel()
    conn = db()
    rows = conn.execute("SELECT * FROM vacancy_requests ORDER BY CASE status WHEN 'Pending' THEN 0 ELSE 1 END, "
                        "created_at DESC").fetchall()
    conn.close()
    return jsonify({'requests': [request_dict(r) for r in rows], 'excel_sync_configured': excel_sync_configured()})


@app.get('/api/admin-audit-log')
@require(is_admin, 'Admin access required.')
def api_admin_audit():
    restore_from_excel()
    conn = db()
    rows = conn.execute('SELECT * FROM audit_log ORDER BY timestamp DESC LIMIT 1000').fetchall()
    conn.close()
    return jsonify({'logs': [dict(r) for r in rows]})


@app.post('/api/vacancy-request/<request_id>/review')
@require(is_admin, 'Admin access required.')
def api_review(request_id):
    body = request.get_json(silent=True) or {}
    action = str(body.get('action', '')).strip().title()
    if action not in ('Approved', 'Rejected'):
        return jsonify({'error': 'Action must be Approved or Rejected.'}), 400
    remarks = str(body.get('remarks', '')).strip()
    if action == 'Rejected' and not remarks:
        return jsonify({'error': 'Add a remark so HR knows why the request was rejected.'}), 400
    user = current_user()
    conn = db()
    row = conn.execute('SELECT * FROM vacancy_requests WHERE request_id=?', (request_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({'error': 'Request not found.'}), 404
    if row['status'] != 'Pending':
        conn.close()
        return jsonify({'error': f'This request is already {row["status"]}.'}), 409
    rec = dict(row)
    rec.update(status=action, reviewed_by=user['Name'], reviewed_at=now_ist().isoformat(timespec='seconds'),
               review_remarks=remarks)
    payload = json.loads(rec.get('payload') or '{}')
    log = new_log(request_id, 'Request ' + action, user, remarks)
    synced, msg = False, ''
    if excel_sync_configured():
        try:
            synced, msg = sync_review(rec, payload, log)
        except Exception as e:  # noqa: BLE001
            app.logger.exception('Changes Excel review sync failed')
            fail = new_log(request_id, 'Review Sync Failed', user, str(e))
            conn.execute('INSERT INTO audit_log VALUES (?,?,?,?,?,?,?)', fail)
            conn.commit()
            conn.close()
            return jsonify({'error': 'Not saved: the SharePoint Changes Excel could not be updated, so the request is '
                                     f'still Pending. Try again in a minute. ({e})'}), 503
    else:
        msg = 'Saved in the app only — SharePoint Excel sync is not configured.'
    conn.execute('UPDATE vacancy_requests SET status=?, reviewed_by=?, reviewed_at=?, review_remarks=?, '
                 'excel_synced=? WHERE request_id=?',
                 (action, rec['reviewed_by'], rec['reviewed_at'], remarks, 1 if synced else row['excel_synced'],
                  request_id))
    conn.execute('INSERT INTO audit_log VALUES (?,?,?,?,?,?,?)', log)
    conn.commit()
    conn.close()
    return jsonify({'success': True, 'status': action, 'excel_synced': synced, 'excel_message': msg})


@app.get('/api/change-requests-export')
@require(is_admin, 'Admin access required.')
def api_export():
    conn = db()
    rows = [dict(r) for r in conn.execute('SELECT * FROM vacancy_requests ORDER BY created_at DESC').fetchall()]
    audit = [dict(r) for r in conn.execute('SELECT * FROM audit_log ORDER BY timestamp').fetchall()]
    conn.close()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Change_Requests'
    ws.append(REQ_HEADERS)
    det = wb.create_sheet('Change_Details')
    det.append(DETAIL_HEADERS)
    for r in rows:
        p = json.loads(r.get('payload') or '{}')
        ws.append([r['request_id'], r['requested_by'], r.get('user_role'), r['outlet_code'], r['outlet_name'],
                   r.get('city'), p.get('region'), p.get('state'), p.get('outlet_type'), p.get('manned'),
                   r['request_type'], r['created_at'], r['status'], r.get('reviewed_by'), r.get('reviewed_at'),
                   r.get('review_remarks')])
        for f in p.get('changed_fields') or VACANCY_EDIT_FIELDS:
            det.append([r['request_id'], r['outlet_code'], r['outlet_name'], f, p.get('old_values', {}).get(f, ''),
                        p.get(f, ''), p.get('remarks', ''), r['status']])
    log = wb.create_sheet('Audit_Log')
    log.append(AUDIT_HEADERS)
    for a in audit:
        log.append([a['log_id'], a['request_id'], a['action'], a['performed_by'], a['user_role'], a['timestamp'],
                    a['remarks']])
    for sh in wb.worksheets:
        sh.freeze_panes = 'A2'
        sh.auto_filter.ref = sh.dimensions
        for c in sh[1]:
            c.font = Font(bold=True, color='FFFFFF')
            c.fill = PatternFill('solid', fgColor='1F2937')
        for col in sh.columns:
            width = max(len(str(c.value or '')) for c in col) + 2
            sh.column_dimensions[get_column_letter(col[0].column)].width = min(40, max(12, width))
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                     download_name=f'MT_Change_Requests_{now_ist():%Y%m%d}.xlsx')


@app.get('/api/admin/status')
@require(is_admin, 'Admin access required.')
def api_admin_status():
    get_data()
    return jsonify({'source': DATA_CACHE['source'], 'mode': DATA_CACHE['mode'], 'updated': DATA_CACHE['updated'],
                    'error': DATA_CACHE['error'], 'refresh_minutes': DATA_TTL_SECONDS // 60,
                    'outlets': len(DATA_CACHE['data']['outlets']), 'vacancies': len(DATA_CACHE['data']['vacancies']),
                    'excel_sync_configured': excel_sync_configured(),
                    'sharepoint_url_set': bool(os.environ.get('SHAREPOINT_EXCEL_URL', '').strip()),
                    'cost_source': (get_cost() is not None) and (COST_CACHE['source'] or 'Not connected'),
                    'cost_rows': len(COST_CACHE['records'] or []), 'cost_error': COST_CACHE['error'],
                    'dispatch_source': (get_dispatch() is not None) and (DISP_CACHE['source'] or 'Not connected'),
                    'dispatch_rows': len(DISP_CACHE['rows'] or []), 'dispatch_error': DISP_CACHE['error'],
                    'sku_source': (get_sku() is not None) and (SKU_CACHE['source'] or 'Not connected'),
                    'sku_lines': len(SKU_CACHE['lines'] or []),
                    'tester_files': tester_status() if get_tester() else [],
                    'access_users': len(ACCESS_CACHE['users'] or [])})


LAST_USER_REFRESH = {'at': 0.0}


@app.post('/api/refresh')
@require()
def api_user_refresh():
    """Refresh button for every logged-in user: re-download the MT Top Sheet and re-sync requests.

    Throttled to once a minute across all users so repeated clicks don't hammer SharePoint.
    """
    throttled = time.time() - LAST_USER_REFRESH['at'] < 60
    if not throttled:
        LAST_USER_REFRESH['at'] = time.time()
        start_refresh(dispatch=can_view_dispatch(), cost=can_view_cost(), tester=can_view_tester())
        wait_refresh(20)
        restore_from_excel(force=True)
    return jsonify({'success': True, 'throttled': throttled, 'pending': bg_busy(), **source_info()})


def start_refresh(dispatch=True, cost=True, tester=True):
    """Kick off background reloads (an admin's uploaded override is kept)."""
    jobs = []
    if tester:
        jobs.append(run_bg('tester', load_tester_from_env, TESTER_LOCK))
    if DATA_CACHE['mode'] != 'manual':
        jobs.append(run_bg('top', load_from_env, DATA_LOCK))
    if dispatch:
        if DISP_CACHE['mode'] != 'manual':
            jobs.append(run_bg('dispatch', load_dispatch_from_env, DISP_LOCK))
        if SKU_CACHE['mode'] != 'manual':
            jobs.append(run_bg('sku', load_sku_from_env, SKU_LOCK))
    if cost and COST_CACHE['mode'] != 'manual':
        jobs.append(run_bg('cost', load_cost_from_env, COST_LOCK))
    return jobs


def wait_refresh(seconds):
    end = time.time() + seconds
    for t in list(BG_JOBS.values()):
        t.join(max(0, end - time.time()))


@app.get('/api/refresh-status')
@require()
def api_refresh_status():
    return jsonify({'pending': bg_busy(), **source_info()})


@app.post('/api/admin/refresh-data')
@require(is_admin, 'Admin access required.')
def api_refresh():
    FILE_HASH.clear()  # admin refresh: re-read everything, even unchanged files
    for c in (COST_CACHE, DISP_CACHE, SKU_CACHE):
        if c['mode'] == 'manual':
            c['mode'] = 'env'  # drop temporary uploads; go back to the SharePoint links
    if DATA_CACHE['mode'] == 'manual':
        DATA_CACHE['mode'] = 'env'
    for f in TESTER_CACHE['files'].values():
        if f['mode'] == 'manual':
            f['mode'] = 'env'
    start_refresh()
    access_users(force=True)
    wait_refresh(25)
    restore_from_excel(force=True)
    return jsonify({'success': True, 'pending': bg_busy(), 'source': DATA_CACHE['source'],
                    'outlets': len(DATA_CACHE['data']['outlets']), 'error': DATA_CACHE['error']})


@app.post('/api/load-link')
@require(is_admin, 'Admin access required.')
def api_load_link():
    url = (request.get_json(silent=True) or {}).get('url', '').strip()
    if not url:
        return jsonify({'error': 'Paste a SharePoint/OneDrive link.'}), 400
    try:
        parsed = read_excel_bytes(download_excel(url))
    except Exception as e:  # noqa: BLE001
        return jsonify({'error': str(e)}), 400
    with DATA_LOCK:
        _set_data(parsed, 'SharePoint link (set by admin)', 'manual')
    return jsonify({'success': True, 'outlets': len(parsed['outlets']), 'vacancies': len(parsed['vacancies'])})


@app.get('/api/cost')
@require(can_view_cost, 'Cost Analysis access required.')
def api_cost():
    recs = get_cost()
    data = get_data()
    master = {o['outlet_code']: o for o in data['outlets']}
    codes = sorted({r['outlet_code'] for r in recs})
    outlets, unmatched = {}, []
    for c in codes:
        o = master.get(c)
        if not o:
            unmatched.append(c)
            continue
        outlets[c] = {'outlet_name': o['outlet_name'], 'channel': channel_name(o['outlet_type']), 'city': o['city'],
                      'state': o['state'], 'region': o['region'], 'status': o['status'], 'manned': o['manned'],
                      'category': o.get('category', ''), 'ba_count': to_int(o.get('ba_count')),
                      'sales': {m: v.get('ach', 0) for m, v in o['sales'].items()},
                      'target': {m: v.get('target', 0) for m, v in o['sales'].items()}}
    warnings = list(COST_CACHE['warnings'])
    if unmatched:
        warnings.append(f'{len(unmatched)} outlet code(s) in the salary file are not in the master: '
                        + ', '.join(unmatched[:10]) + ('…' if len(unmatched) > 10 else ''))
    return jsonify({'records': [r for r in recs if r['outlet_code'] in outlets], 'outlets': outlets,
                    'completed_months': completed_months(data['months']),
                    'source': COST_CACHE['source'], 'updated': COST_CACHE['updated'],
                    'error': COST_CACHE['error'], 'warnings': warnings, 'configured': COST_CACHE['mode'] in ('env', 'manual'),
                    'columns': COST_CACHE.get('columns') or {}})


@app.post('/api/admin/upload-cost')
@require(is_admin, 'Admin access required.')
def api_upload_cost():
    file = request.files.get('file')
    if not file:
        return jsonify({'error': 'Choose an Excel file.'}), 400
    try:
        recs, warns, sheet = read_cost_bytes(file.read())
    except Exception as e:  # noqa: BLE001
        return jsonify({'error': f'Could not read the salary file: {e}'}), 400
    with COST_LOCK:
        COST_CACHE.update(records=recs, source=f'Uploaded salary file: {file.filename}', mode='manual',
                          loaded_at=time.time(), updated=now_ist().isoformat(), error=None, warnings=warns)
    return jsonify({'success': True, 'rows': len(recs), 'warnings': warns,
                    'months': sorted({r['month'] for r in recs})})


@app.get('/api/dispatch')
@require(can_view_dispatch, 'Dispatch Tracker access required.')
def api_dispatch():
    rows = [dict(r) for r in get_dispatch()]
    data = get_data()
    link_dispatch(rows, data['outlets'])
    done = completed_months(data['months'])
    master = {o['outlet_code']: o for o in data['outlets']}
    outlets = {}
    for c in {r['outlet_code'] for r in rows if r['outlet_code']}:
        o = master[c]
        met = outlet_metrics(o, done)
        outlets[c] = {'outlet_name': o['outlet_name'], 'city': o['city'], 'state': o['state'], 'region': o['region'],
                      'channel': channel_name(o['outlet_type']), 'status': o['status'], 'l3m_avg': met['l3m_avg'],
                      'last_month_sales': met['last_month_sales']}
    order_ids = {r['order_id'] for r in rows}
    sku_lines = [ln for ln in (get_sku() or []) if ln[0] in order_ids]  # only MT orders that are in the tracker
    used = {ln[1] for ln in sku_lines}
    return jsonify({'rows': rows, 'outlets': outlets, 'l3m_period': done[-3:], 'today': now_ist().date().isoformat(),
                    'sku_lines': sku_lines, 'sku_names': {k: v for k, v in SKU_CACHE['names'].items() if k in used},
                    'sku_source': SKU_CACHE['source'], 'sku_error': SKU_CACHE['error'],
                    'source': DISP_CACHE['source'], 'updated': DISP_CACHE['updated'], 'error': DISP_CACHE['error'],
                    'configured': DISP_CACHE['mode'] in ('env', 'manual')})


@app.post('/api/admin/upload-sku')
@require(is_admin, 'Admin access required.')
def api_upload_sku():
    file = request.files.get('file')
    if not file:
        return jsonify({'error': 'Choose an Excel file.'}), 400
    try:
        lines, names = read_sku_bytes(file.read())
    except Exception as e:  # noqa: BLE001
        return jsonify({'error': f'Could not read the SKU-wise tracker: {e}'}), 400
    with SKU_LOCK:
        SKU_CACHE.update(lines=lines, names=names, source=f'Uploaded SKU tracker: {file.filename}', mode='manual',
                         loaded_at=time.time(), updated=now_ist().isoformat(), error=None)
    ids = {r['order_id'] for r in (DISP_CACHE['rows'] or [])}
    return jsonify({'success': True, 'lines': len(lines), 'skus': len(names),
                    'matched_lines': sum(1 for ln in lines if ln[0] in ids)})


@app.post('/api/admin/upload-dispatch')
@require(is_admin, 'Admin access required.')
def api_upload_dispatch():
    file = request.files.get('file')
    if not file:
        return jsonify({'error': 'Choose an Excel file.'}), 400
    try:
        rows, sheet = read_dispatch_bytes(file.read())
    except Exception as e:  # noqa: BLE001
        return jsonify({'error': f'Could not read the dispatch tracker: {e}'}), 400
    with DISP_LOCK:
        DISP_CACHE.update(rows=rows, source=f'Uploaded dispatch tracker: {file.filename}', mode='manual',
                          loaded_at=time.time(), updated=now_ist().isoformat(), error=None)
    return jsonify({'success': True, 'rows': len(rows),
                    'invoiced': sum(1 for r in rows if r['invoice_value']),
                    'invoice_value': round(sum(r['invoice_value'] for r in rows), 2)})


@app.post('/api/upload')
@require(is_admin, 'Admin access required.')
def api_upload():
    file = request.files.get('file')
    if not file:
        return jsonify({'error': 'Choose an Excel file.'}), 400
    try:
        parsed = read_excel_bytes(file.read())
    except Exception as e:  # noqa: BLE001
        return jsonify({'error': f'Could not read workbook: {e}'}), 400
    with DATA_LOCK:
        _set_data(parsed, f'Uploaded file: {file.filename}', 'manual')
    return jsonify({'success': True, 'outlets': len(parsed['outlets']), 'vacancies': len(parsed['vacancies'])})


# --------------------------------------------------------------------------- Tester Request
def _tester_ready():
    t = get_tester()
    fs = t['files']
    missing = [f"{TESTER_FILES[k][1]}: {fs[k]['error'] or 'not loaded'}" for k in TESTER_FILES if fs[k]['data'] is None]
    return t, missing


@app.get('/api/tester/meta')
@require(can_view_tester, 'Tester Request access required.')
def api_tester_meta():
    t, missing = _tester_ready()
    outlets = t['files']['outlets']['data']
    stores = outlets['stores'] if outlets else []
    chains = sorted({s['chain'] for s in stores})
    today = now_ist().date()
    return jsonify({'chains': [{'name': c, 'stores': sum(1 for s in stores if s['chain'] == c)} for c in chains],
                    'stores': [{'id': s['id'], 'chain': s['chain'], 'code': s['code'], 'codes': s['codes'],
                                'name': s['name'], 'location': s['location']} for s in stores],
                    'files': tester_status(), 'missing': missing, 'today': today.isoformat(),
                    'l3m_from': tst.months_back(today, 3).isoformat(),
                    'fields': {k: [{'key': f, 'label': lbl, 'required': req} for f, lbl, req, _ in v]
                               for k, v in tst.FIELD_SPECS.items()}})


@app.post('/api/tester/upload')
@require(can_view_tester, 'Tester Request access required.')
def api_tester_upload():
    file = request.files.get('file')
    kind = request.form.get('kind', 'po')
    if kind not in tst.FIELD_SPECS:
        return jsonify({'error': 'Unknown upload type.'}), 400
    if not file or not file.filename:
        return jsonify({'error': 'Choose an Excel or CSV file.'}), 400
    if not file.filename.lower().endswith(('.xlsx', '.xlsm', '.xls', '.csv')):
        return jsonify({'error': 'Upload an Excel (.xlsx / .xls) or CSV file.'}), 400
    content = file.read()
    try:
        payload = tst.preview_payload(content, file.filename, kind=kind)
    except Exception as e:  # noqa: BLE001
        return jsonify({'error': f'Could not read {file.filename}: {e}'}), 400
    _prune_tester_store()
    token = uuid.uuid4().hex
    TESTER_UPLOADS[token] = {'bytes': content, 'name': file.filename, 'user': current_user().get('Name'), 'at': time.time()}
    return jsonify({'token': token, 'filename': file.filename, **payload})


@app.post('/api/tester/preview')
@require(can_view_tester, 'Tester Request access required.')
def api_tester_preview():
    body = request.get_json(silent=True) or {}
    up = TESTER_UPLOADS.get(body.get('token', ''))
    if not up:
        return jsonify({'error': 'The uploaded file has expired. Please upload it again.'}), 400
    try:
        hr = int(body.get('header_row') or 0) or None
        return jsonify(tst.preview_payload(up['bytes'], up['name'], body.get('sheet'), hr, body.get('kind', 'po')))
    except Exception as e:  # noqa: BLE001
        return jsonify({'error': f'Could not read {up["name"]}: {e}'}), 400


def _mapped_rows(spec, kind):
    up = TESTER_UPLOADS.get((spec or {}).get('token', ''))
    if not up:
        raise ValueError(f'Upload the {"PO" if kind == "po" else "tester requirement"} file again (it has expired).')
    return tst.read_mapped(up['bytes'], up['name'], spec.get('sheet'), int(spec.get('header_row') or 1),
                           spec.get('mapping') or {}, kind)


@app.post('/api/tester/generate')
@require(can_view_tester, 'Tester Request access required.')
def api_tester_generate():
    body = request.get_json(silent=True) or {}
    t, missing = _tester_ready()
    if missing or t['index'] is None:
        return jsonify({'error': 'Tester master files are not available: ' + ' | '.join(missing or ['could not join the files'])}), 400
    chain = (body.get('chain') or '').strip()
    store_ids = body.get('stores') or []
    if not chain:
        return jsonify({'error': 'Choose a chain.'}), 400
    try:
        tester_rows = _mapped_rows(body.get('tester'), 'tester')
        po_rows = _mapped_rows(body.get('po'), 'po') if (body.get('po') or {}).get('token') else []
        masters = {k: t['files'][k]['data'] for k in TESTER_FILES}
        rows, summary = tst.build_request(chain, store_ids, tester_rows, po_rows, masters, t['index'], now_ist().date())
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    _prune_tester_store()
    token = uuid.uuid4().hex
    TESTER_RESULTS[token] = {'rows': rows, 'chain': chain, 'user': current_user().get('Name'), 'at': time.time()}
    preview = [{c: tst.fmt_cell(c, r.get(c)) for c in tst.OUTPUT_COLUMNS} for r in rows[:500]]
    return jsonify({'token': token, 'summary': summary, 'columns': tst.OUTPUT_COLUMNS, 'rows': preview,
                    'total': len(rows), 'blue': sorted(tst.BLUE_HEADERS)})


@app.get('/api/tester/download/<token>')
@require(can_view_tester, 'Tester Request access required.')
def api_tester_download(token):
    res = TESTER_RESULTS.get(token)
    if not res:
        return jsonify({'error': 'This result has expired. Click Generate again.'}), 404
    fmt = request.args.get('fmt', 'xlsx')
    base = f"Tester_Request_{re.sub(r'[^A-Za-z0-9]+', '_', res['chain']).strip('_')}_{now_ist().strftime('%d-%m-%y')}"
    if fmt == 'csv':
        return send_file(io.BytesIO(tst.to_csv(res['rows'])), mimetype='text/csv', as_attachment=True, download_name=base + '.csv')
    return send_file(io.BytesIO(tst.to_xlsx(res['rows'])), as_attachment=True, download_name=base + '.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@app.post('/api/admin/upload-tester')
@require(is_admin, 'Admin access required.')
def api_upload_tester():
    kind = request.form.get('kind', '')
    file = request.files.get('file')
    if kind not in TESTER_FILES:
        return jsonify({'error': 'Unknown tester file type.'}), 400
    if not file:
        return jsonify({'error': 'Choose an Excel file.'}), 400
    env, label, reader = TESTER_FILES[kind]
    try:
        data = reader(file.read())
    except Exception as e:  # noqa: BLE001
        return jsonify({'error': f'Could not read {label}: {e}'}), 400
    with TESTER_LOCK:
        TESTER_CACHE['files'][kind].update(data=data, source=f'Uploaded {label}: {file.filename}', mode='manual',
                                           updated=now_ist().isoformat(), error=None)
        rebuild_tester_index()
    return jsonify({'success': True, 'files': tester_status()})


@app.errorhandler(Exception)
def handle_error(e):
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException):
        if request.path.startswith('/api/'):
            return jsonify({'error': e.description}), e.code
        return e
    app.logger.exception('Unhandled error')
    if request.path.startswith('/api/'):
        return jsonify({'error': f'Server error: {e}'}), 500
    raise e

"""CORMATE · Tester Request engine.

Pure functions (no Flask): read the four master files, read the user's PO / tester-requirement uploads,
build the tester request rows and export them. app.py handles downloading, caching, rights and routes.

Master files
  Testers - DT              one tab per month, row 1 totals, row 2 headers  -> tester ORDERS (one row per order)
  Testers_Fulfilment_Data   "Testers Data", one line per order x EAN        -> which EANs each order had / got
  SKU_Master                EANCode, SKU Name, MRP, Type (grade), Duration  -> product, MRP, grade, days
  Outlet_Mapping_Final      Chain, Site Code, DB Code / MT Portal Code ...  -> chains, stores and their codes
"""
import csv
import difflib
import io
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

import pandas as pd

ENGINE = None
try:  # same fast reader the rest of the app uses
    import python_calamine  # noqa: F401
    ENGINE = 'calamine'
except ImportError:  # pragma: no cover
    pass

OUTPUT_COLUMNS = ['Customer Name', 'PO Date', 'PO_NO', 'Location', 'Store Code', 'STORE_NAME', 'EAN', 'Product Name',
                  'PO Qty', 'MRP', 'PO Amount', 'Tester Qty', 'Tester Amount', 'Grade', 'Days',
                  'Last Tester Order Date', 'Demand in L3M', 'Finance Approved Count', 'Provided', 'Commericial Remarks']
BLUE_HEADERS = {'MRP', 'Tester Amount', 'Grade', 'Days'}
NOT_PROVIDED = 'Not Provided in L3M'
GRADE_DAYS = {'1': 31, '2': 62, '3': 93}


# --------------------------------------------------------------------------- small helpers
def is_blank(v):
    if v is None:
        return True
    try:
        if pd.isna(v):
            return True
    except (TypeError, ValueError):
        pass
    return str(v).strip() in ('', '-', 'nan', 'NaN', 'NaT', 'None')


def squash(v):
    """Lower-case letters and digits only: 'Life Style' == 'Lifestyle' == 'LIFE-STYLE'."""
    return re.sub(r'[^a-z0-9]', '', str(v or '').lower())


def norm_code(v):
    """DB / Site codes: 74, 74.0, ' t0sm ' -> '74', 'T0SM'."""
    if is_blank(v):
        return ''
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = re.sub(r'\s+', ' ', str(v)).strip().upper()
    s = re.sub(r'^(\d+)\.0+$', r'\1', s)
    if s in ('-', 'NA', 'N/A', '#N/A', '0') or re.fullmatch(r'\(?\s*NO\s*CODE\s*\)?', s):
        return ''
    return s


def norm_ean(v):
    """EAN as text with no '.0' and no spaces. 8.904473105755e12 (number) -> '8904473105755'."""
    if is_blank(v):
        return ''
    if isinstance(v, float):
        if v.is_integer():
            return str(int(v))
        return str(v)
    if isinstance(v, int):
        return str(v)
    s = str(v).strip().replace(' ', '').replace(' ', '')
    s = re.sub(r'^(\d+)\.0+$', r'\1', s)
    if re.fullmatch(r'\d+(\.\d+)?[eE]\+?\d+', s):  # '8.904473105755E+12' typed as text
        try:
            f = float(s)
            if f.is_integer() and len(str(int(f))) >= 8:
                return str(int(f))
        except ValueError:
            pass
    return s.lstrip("'")


def natural(v):
    """Sort key that puts store 98 before 105 and keeps codes like T0SM after numbers."""
    return [(0, int(t), '') if t.isdigit() else (1, 0, t) for t in re.findall(r'\d+|\D+', str(v or ''))]


def to_num(v):
    if is_blank(v):
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r'[^0-9.\-]', '', str(v))
    try:
        return float(s) if s not in ('', '-', '.') else 0.0
    except ValueError:
        return 0.0


def to_date(v):
    """Excel dates in any of the usual forms -> date (or None)."""
    if is_blank(v):
        return None
    if isinstance(v, pd.Timestamp):
        return v.date()
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, (int, float)):
        if 20000 < v < 80000:  # Excel serial number
            return (datetime(1899, 12, 30) + timedelta(days=float(v))).date()
        return None
    s = str(v).strip()
    first = s.split(' ')[0].split('T')[0]
    for fmt in ('%d-%m-%Y', '%d/%m/%Y', '%d-%m-%y', '%d/%m/%y', '%Y-%m-%d', '%d-%b-%Y', '%d-%b-%y', '%d.%m.%Y',
                '%d-%B-%Y', '%Y/%m/%d'):
        for t in (s, first):
            try:
                return datetime.strptime(t, fmt).date()
            except ValueError:
                continue
    try:
        return pd.to_datetime(s, dayfirst=True).date()
    except (ValueError, TypeError):
        return None


def months_back(d, n):
    """Same day n calendar months earlier (clamped to month end): 27-Nov-26, 3 -> 27-Aug-26."""
    y, m = d.year, d.month - n
    while m <= 0:
        m += 12
        y -= 1
    for day in range(d.day, 0, -1):
        try:
            return date(y, m, day)
        except ValueError:
            continue
    return date(y, m, 1)


def find_col(columns, aliases):
    """First column whose squashed header equals one of the aliases."""
    sq = {squash(c): c for c in columns}
    for a in aliases:
        if squash(a) in sq:
            return sq[squash(a)]
    return None


def need_cols(columns, spec, what):
    """spec = {key: [aliases]} -> {key: column}; raise a clear error listing missing ones."""
    out, missing = {}, []
    for k, aliases in spec.items():
        c = find_col(columns, aliases)
        if c is None and not k.startswith('_'):
            missing.append(aliases[0])
        out[k.lstrip('_')] = c
    if missing:
        raise ValueError(f'{what}: column(s) not found: ' + ', '.join(missing)
                         + '. Headers seen: ' + ', '.join(str(c) for c in list(columns)[:30]))
    return out


def excel(content):
    return pd.ExcelFile(io.BytesIO(content), engine=ENGINE)


# --------------------------------------------------------------------------- master files
DT_COLS = {'received': ['Order Received Date', 'Order Date'], 'db': ['DB Code'], 'order': ['Order Id', 'Order ID'],
           '_customer': ['Customer Name'], '_inv_date': ['Invoice Date'], '_inv_qty': ['Invoice Qty'],
           '_inv_val': ['Invoice Value'], '_inv_no': ['Invoice Number', 'InvoiceNumber', 'Invoice No'],
           '_zone': ['Zone'], '_name': ['Name', 'Chain']}


def read_dt(content):
    """Testers - DT: every month tab combined -> {(order_id, db_code): {...}}.

    Order Ids are not unique on their own: the same id is occasionally reused a month later for another store
    (e.g. SO/HG/TT/06646 = store 74 in May and 20039 in June), so an order is identified by Order Id + DB Code.
    The same id + code twice (split invoice / month carry-over) is one order.
    """
    xls = excel(content)
    orders, tabs, skipped = {}, [], []
    for sheet in xls.sheet_names:
        raw = pd.read_excel(xls, sheet_name=sheet, header=None, nrows=8)
        hdr = next((i for i in range(len(raw))
                    if {'orderid', 'dbcode'} <= {squash(v) for v in raw.iloc[i].tolist()}), None)
        if hdr is None:
            skipped.append(sheet)
            continue
        df = pd.read_excel(xls, sheet_name=sheet, header=hdr)
        cols = need_cols(df.columns, DT_COLS, f'Testers - DT, tab "{sheet}"')
        tabs.append(sheet)
        get = {k: (df[c].tolist() if c is not None else [None] * len(df)) for k, c in cols.items()}
        for i in range(len(df)):
            oid = str(get['order'][i] or '').strip()
            if is_blank(oid):
                continue
            rec = {'oid': oid, 'db': norm_code(get['db'][i]), 'received': to_date(get['received'][i]),
                   'invoice': to_date(get['inv_date'][i]), 'inv_qty': to_num(get['inv_qty'][i]),
                   'inv_no': '' if is_blank(get['inv_no'][i]) else str(get['inv_no'][i]).strip(),
                   'customer': '' if is_blank(get['customer'][i]) else str(get['customer'][i]).strip(),
                   'name': '' if is_blank(get['name'][i]) else str(get['name'][i]).strip(),
                   'zone': '' if is_blank(get['zone'][i]) else str(get['zone'][i]).strip(), 'tab': sheet}
            key = (oid, rec['db'])
            old = orders.get(key)
            if old is None:
                orders[key] = rec
            else:  # same order in two month tabs (carry-over): keep the filled / latest values
                for k, v in rec.items():
                    if k == 'invoice':
                        if v and (not old[k] or v > old[k]):
                            old[k] = v
                    elif not old.get(k) and v:
                        old[k] = v
    if not orders:
        raise ValueError('Testers - DT: no order rows found (expected headers "Order Id" and "DB Code" in row 2 of each month tab).')
    return {'orders': orders, 'tabs': tabs, 'skipped_tabs': skipped}


FUL_COLS = {'doc': ['Document No.', 'Document No', 'Order Id'], 'gtin': ['GTIN', 'EAN', 'EANCode', 'Barcode'],
            '_customer': ['Customer Name'], 'iq': ['Invoice Qty'], '_oq': ['Order Qty'], '_month': ['Month']}


def read_fulfilment(content):
    """Testers_Fulfilment_Data -> unique (order, EAN) lines with the best invoice qty, + order -> customer name."""
    xls = excel(content)
    sheet = next((s for s in xls.sheet_names if squash(s) == 'testersdata'), xls.sheet_names[0])
    head = pd.read_excel(xls, sheet_name=sheet, nrows=0)
    cols = need_cols(head.columns, FUL_COLS, f'Testers_Fulfilment_Data, sheet "{sheet}"')
    df = pd.read_excel(xls, sheet_name=sheet, usecols=[c for c in cols.values() if c is not None])
    get = {k: (df[c].tolist() if c is not None else [None] * len(df)) for k, c in cols.items()}
    lines, by_month, customer, raw = {}, defaultdict(dict), {}, 0
    for i in range(len(df)):
        doc = str(get['doc'][i] or '').strip()
        ean = norm_ean(get['gtin'][i])
        if is_blank(doc) or not ean:
            continue
        raw += 1
        key = (doc, ean)
        iq = to_num(get['iq'][i])
        lines[key] = max(lines.get(key, 0.0), iq)  # a line repeated across two Month values counts once
        mk = month_key(get['month'][i])
        if mk:
            d = by_month[(doc, mk)]
            d[ean] = max(d.get(ean, 0.0), iq)
        if doc not in customer and not is_blank(get['customer'][i]):
            customer[doc] = str(get['customer'][i]).strip()
    by_order = defaultdict(dict)
    for (doc, ean), iq in lines.items():
        by_order[doc][ean] = iq
    return {'by_order': dict(by_order), 'by_month': dict(by_month), 'customer': customer, 'raw_lines': raw,
            'unique_lines': len(lines), 'sheet': sheet}


MONTHS = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec']


def month_key(v):
    """'April 26' / 'Apr-2026' / a date -> (2026, 4)."""
    if is_blank(v):
        return None
    d = to_date(v) if not isinstance(v, str) else None
    if d:
        return (d.year, d.month)
    m = re.match(r'\s*([A-Za-z]{3})[A-Za-z]*[\s\-\'/]*(\d{2,4})', str(v))
    if not m or m.group(1).lower() not in MONTHS:
        return None
    y = int(m.group(2))
    return (2000 + y if y < 100 else y, MONTHS.index(m.group(1).lower()) + 1)


SKU_MASTER_COLS = {'ean': ['EANCode', 'EAN Code', 'EAN', 'GTIN'], 'name': ['SKU Name', 'Product Name', 'Description'],
                   'mrp': ['MRP'], 'grade': ['Type', 'Grade'], 'duration': ['Duration', 'Days']}


def duration_days(v):
    s = str(v or '').strip().lower()
    if not s or s in ('-', 'no tester', 'na'):
        return None
    m = re.match(r'(\d+)\s*month', s)
    if m:
        return int(m.group(1)) * 31
    m = re.match(r'(\d+)\s*day', s)
    if m:
        return int(m.group(1))
    if re.fullmatch(r'\d+', s):
        return int(s)
    return None


def read_sku_master(content):
    """SKU_Master -> {EAN: {name, mrp, grade, days}}; one row per EAN, preferring a real grade (A/B/C/D) over '-'."""
    xls = excel(content)
    df = pd.read_excel(xls, sheet_name=0)
    cols = need_cols(df.columns, SKU_MASTER_COLS, 'SKU_Master')
    out, dups = {}, 0
    for r in df[[cols[k] for k in SKU_MASTER_COLS]].itertuples(index=False):
        ean = norm_ean(r[0])
        if not ean:
            continue
        grade = str(r[3] or '').strip().upper()
        grade = grade if grade in ('A', 'B', 'C', 'D') else '-'
        rec = {'name': '' if is_blank(r[1]) else str(r[1]).strip(), 'mrp': round(to_num(r[2]), 2),
               'grade': grade, 'days': duration_days(r[4]), 'duration': '' if is_blank(r[4]) else str(r[4]).strip()}
        if ean in out:
            dups += 1
            if out[ean]['grade'] == '-' and grade != '-':
                out[ean] = rec
            continue
        out[ean] = rec
    return {'skus': out, 'duplicates': dups}


OUTLET_COLS = {'chain': ['Chain'], 'site': ['Site Code'], 'db': ['DB Code / MT Portal Code', 'DB Code', 'MT Portal Code'],
               '_file_name': ['Chain Name in File'], '_name': ['Outlet Name in Chain Data (Sales/SOH)', 'Outlet Name'],
               '_other': ['Other Names in Chain Data'], '_list_name': ['Outlet Name in Outlet Code List'],
               '_dist': ['Distributor / MT Name'], '_city': ['City'], '_region': ['Region'], '_state': ['State'],
               '_status': ['Status']}


def read_outlets(content):
    """Outlet_Mapping_Final -> chains and stores. Rows of the same chain that share a code are merged into one store."""
    xls = excel(content)
    df = pd.read_excel(xls, sheet_name=0)
    cols = need_cols(df.columns, OUTLET_COLS, 'Outlet_Mapping_Final')
    get = {k: (df[c].tolist() if c is not None else [None] * len(df)) for k, c in cols.items()}
    txt = lambda k, i: '' if is_blank(get[k][i]) else str(get[k][i]).strip()  # noqa: E731
    rows = []
    aliases = defaultdict(set)
    for i in range(len(df)):
        chain = txt('chain', i)
        if not chain:
            continue
        site = norm_code(get['site'][i])
        dbs = [norm_code(c) for c in re.split(r'[,/]', '' if is_blank(get['db'][i]) else str(get['db'][i]))]
        dbs = [c for c in dbs if c]
        name = txt('name', i) or txt('dist', i) or txt('list_name', i) or txt('other', i)
        names = {n for n in (txt('name', i), txt('other', i), txt('list_name', i), txt('dist', i)) if n}
        loc = txt('city', i) or txt('region', i) or txt('state', i)
        rows.append({'chain': chain, 'site': site, 'dbs': dbs, 'name': name, 'names': names, 'location': loc})
        aliases[chain].add(squash(chain))
        if txt('file_name', i):
            aliases[chain].add(squash(txt('file_name', i)))
    # merge rows of the same chain that share any code (e.g. Site Code 1021 and ST1021 for the same Purplle store)
    stores = []
    for chain in sorted({r['chain'] for r in rows}):
        group = [r for r in rows if r['chain'] == chain]
        parent = list(range(len(group)))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        owner = {}
        for idx, r in enumerate(group):
            for c in set(r['dbs']) | ({r['site']} if r['site'] else set()):
                if c in owner:
                    parent[find(idx)] = find(owner[c])
                else:
                    owner[c] = idx
        merged = defaultdict(list)
        for idx in range(len(group)):
            merged[find(idx)].append(group[idx])
        for members in merged.values():
            dbs, sites, names = [], [], set()
            for m in members:
                dbs += [c for c in m['dbs'] if c not in dbs]
                if m['site'] and m['site'] not in sites:
                    sites.append(m['site'])
                names |= m['names']
            code = dbs[0] if dbs else (sites[0] if sites else '')
            first = next((m for m in members if m['name']), members[0])
            if not code and not first['name']:
                continue
            loc = next((m['location'] for m in members if m['location']), '')
            sid = f'{chain}|{code}' if code else f'{chain}|name:{first["name"]}'
            stores.append({'id': sid, 'chain': chain, 'code': code, 'name': first['name'] or code,
                           'codes': sorted(set(dbs) | set(sites)), 'names': sorted(names), 'location': loc})
    stores.sort(key=lambda s: (s['chain'], s['name'].lower()))
    return {'stores': stores, 'aliases': {k: sorted(v) for k, v in aliases.items()}, 'rows': len(rows)}


# --------------------------------------------------------------------------- index (master files joined)
def build_index(dt, ful, outlets):
    """Join DT orders to their Fulfilment lines, decide each order's chain and index orders by (chain, code).

    Chain of an order, in order of preference: the DT "Name" column, the Fulfilment customer name, the Order Id
    prefix (both learned from orders whose Name already matched), and finally the code itself when that code
    exists in only one chain. Codes are then matched only within that chain, so a code like 1015 that exists in
    B&N, Purple and Dabur never mixes chains.
    """
    alias_to_chain = {}
    for chain, al in outlets['aliases'].items():
        for a in al:
            if a:
                alias_to_chain.setdefault(a, chain)
    code_chains = defaultdict(set)
    for st in outlets['stores']:
        for c in st['codes']:
            code_chains[c].add(st['chain'])
    orders = dt['orders']
    prefix = lambda oid: (re.match(r'^[A-Z]+/([A-Z0-9]+)/', oid.upper()) or [None, ''])[1]  # noqa: E731

    # EAN lines of each order. An Order Id used for two stores gets the lines of its own month(s).
    per_oid = defaultdict(list)
    for key in orders:
        per_oid[key[0]].append(key)
    eans = {}
    for oid, keys in per_oid.items():
        if len(keys) == 1:
            eans[keys[0]] = ful['by_order'].get(oid, {})
            continue
        months = {k: {(d.year, d.month) for d in (orders[k]['received'], orders[k]['invoice']) if d} for k in keys}
        for k in keys:
            eans[k] = {}
        for (doc, mk), lines in ful['by_month'].items():
            if doc != oid:
                continue
            owner = next((k for k in keys if mk in months[k]), None)
            if owner is None:  # carry-over month: the order whose dates are closest
                owner = min(keys, key=lambda k: min((abs((mk[0] - y) * 12 + mk[1] - m) for y, m in months[k]), default=99))
            for e, q in lines.items():
                eans[owner][e] = max(eans[owner].get(e, 0.0), q)

    by_name = {}
    cust_votes, pfx_votes = defaultdict(Counter), defaultdict(Counter)
    for key, o in orders.items():
        ch = alias_to_chain.get(squash(o['name'])) if o['name'] else None
        if ch:
            by_name[key] = ch
            if ful['customer'].get(key[0]):
                cust_votes[squash(ful['customer'][key[0]])][ch] += 1
            if prefix(key[0]):
                pfx_votes[prefix(key[0])][ch] += 1

    def learned(votes):
        out = {}
        for k, c in votes.items():
            ch, n = c.most_common(1)[0]
            if n >= 3 and n / sum(c.values()) >= 0.9:  # generic prefixes (GWP, MILK, 06...) are mixed and get no vote
                out[k] = ch
        return out
    cust_map, pfx_map = learned(cust_votes), learned(pfx_votes)

    chain_of, how = {}, Counter()
    for key, o in orders.items():
        ch, src = by_name.get(key), 'name'
        if not ch and ful['customer'].get(key[0]):
            ch, src = cust_map.get(squash(ful['customer'][key[0]])), 'customer'
        if not ch and prefix(key[0]):
            ch, src = pfx_map.get(prefix(key[0])), 'prefix'
        if not ch and len(code_chains.get(o['db'], ())) == 1:
            ch, src = next(iter(code_chains[o['db']])), 'code'
        if ch:
            chain_of[key] = ch
            how[src] += 1
        else:
            how['unknown'] += 1
    by_chain_code = defaultdict(list)
    for key, o in orders.items():
        ch = chain_of.get(key)
        if ch and o['db']:
            by_chain_code[(ch, o['db'])].append(key)
    dt_codes = {o['db'] for o in orders.values() if o['db']}
    all_codes = {c for st in outlets['stores'] for c in st['codes']}
    return {'chain_of': chain_of, 'by_chain_code': dict(by_chain_code), 'eans': eans, 'how': dict(how),
            'dt_codes': len(dt_codes), 'matched_codes': len(dt_codes & all_codes),
            'orders_with_lines': sum(1 for v in eans.values() if v)}


# --------------------------------------------------------------------------- user uploads (PO / tester sheet)
FIELD_SPECS = {
    'po': [('ean', 'EAN', True, ['ean', 'ean code', 'eancode', 'ean no', 'barcode', 'gtin', 'article ean', 'upc', 'ean/upc']),
           ('po_no', 'PO No', False, ['po no', 'po number', 'po_no', 'po num', 'purchase order', 'purchase order no', 'po#', 'po', 'order no', 'order number']),
           ('po_date', 'PO Date', False, ['po date', 'purchase order date', 'order date', 'date', 'po_date', 'document date']),
           ('po_qty', 'PO Qty', False, ['po qty', 'qty', 'quantity', 'order qty', 'ordered qty', 'po quantity', 'total qty']),
           ('po_amount', 'PO Amount', False, ['po amount', 'amount', 'po value', 'value', 'total amount', 'net amount', 'total value', 'gross amount', 'line amount']),
           ('store', 'Store code / name', False, ['store code', 'site code', 'store', 'site', 'store name', 'site name', 'location code', 'outlet code', 'store id', 'ship to', 'delivery location', 'location'])],
    'tester': [('ean', 'EAN', True, ['ean', 'ean code', 'eancode', 'barcode', 'gtin', 'article ean', 'upc']),
               ('qty', 'Tester Qty', False, ['tester qty', 'tester quantity', 'testers', 'qty', 'quantity', 'req qty', 'required qty', 'tester']),
               ('store', 'Store (used when no store is picked above)', False, ['store code', 'store_code', 'site code', 'store', 'store name', 'site', 'outlet code', 'outlet', 'db code', 'location code'])],
}


def read_upload_grid(content, filename, sheet=None, nrows=None):
    """Raw grid (no header) of an uploaded .xlsx/.xls/.csv -> (sheet names, chosen sheet, DataFrame)."""
    name = (filename or '').lower()
    if name.endswith('.csv'):
        text = content.decode('utf-8-sig', errors='replace')
        try:
            dialect = csv.Sniffer().sniff(text[:4000], delimiters=',;\t|')
        except csv.Error:
            dialect = csv.excel
        rows = list(csv.reader(io.StringIO(text), dialect))
        if nrows:
            rows = rows[:nrows]
        width = max((len(r) for r in rows), default=0)
        df = pd.DataFrame([r + [''] * (width - len(r)) for r in rows], dtype=object)  # ragged rows (title lines) are fine
        return ['CSV'], 'CSV', df
    xls = pd.ExcelFile(io.BytesIO(content), engine=ENGINE if not name.endswith('.xls') else None)
    sheets = xls.sheet_names
    sheet = sheet if sheet in sheets else sheets[0]
    df = pd.read_excel(xls, sheet_name=sheet, header=None, nrows=nrows, dtype=object)
    return sheets, sheet, df


def cell_text(v):
    if is_blank(v):
        return ''
    if isinstance(v, (pd.Timestamp, datetime)):
        return v.strftime('%d-%m-%Y')
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def headers_at(df, header_row):
    """Header names for the chosen header row (1-based). Blank / repeated names get a column letter."""
    from openpyxl.utils import get_column_letter
    row = df.iloc[header_row - 1].tolist() if 0 < header_row <= len(df) else []
    out, seen = [], Counter()
    for i in range(df.shape[1]):
        h = cell_text(row[i]) if i < len(row) else ''
        h = h or f'Column {get_column_letter(i + 1)}'
        seen[h] += 1
        out.append(h if seen[h] == 1 else f'{h} ({seen[h]})')
    return out


def guess_header_row(df):
    """Row (1-based) among the first 15 that looks most like a header: many text cells and an EAN-like name."""
    best, best_row = -1, 1
    for i in range(min(15, len(df))):
        vals = [cell_text(v) for v in df.iloc[i].tolist()]
        texty = sum(1 for v in vals if v and not re.fullmatch(r'[\d.,/\-: ]+', v))
        bonus = 5 if any(re.search(r'ean|barcode|gtin', v, re.I) for v in vals) else 0
        score = texty + bonus
        if score > best:
            best, best_row = score, i + 1
    return best_row


def suggest_mapping(headers, kind):
    """Fuzzy header matching -> {field: header or ''}. Each header is used once, best scores first."""
    cand = []
    for field, _label, _req, aliases in FIELD_SPECS[kind]:
        for h in headers:
            sh = squash(h)
            if not sh or sh.startswith('column'):
                continue
            score = 0.0
            for a in aliases:
                sa = squash(a)
                if sh == sa:
                    score = max(score, 1.0)
                elif len(sa) >= 3 and (sa in sh):
                    score = max(score, 0.8 + 0.1 * len(sa) / max(len(sh), 1))
                else:
                    score = max(score, difflib.SequenceMatcher(None, sh, sa).ratio() * 0.85)
            if score >= 0.6:
                cand.append((score, field, h))
    cand.sort(key=lambda x: -x[0])
    out, used = {f[0]: '' for f in FIELD_SPECS[kind]}, set()
    for score, field, h in cand:
        if not out[field] and h not in used:
            out[field] = h
            used.add(h)
    return out


def preview_payload(content, filename, sheet=None, header_row=None, kind='po'):
    sheets, sheet, df = read_upload_grid(content, filename, sheet, nrows=200)
    hr = header_row or guess_header_row(df)
    heads = headers_at(df, hr)
    grid = [[cell_text(v) for v in r] for r in df.head(15).itertuples(index=False)]
    return {'sheets': sheets, 'sheet': sheet, 'header_row': hr, 'rows': grid, 'headers': heads,
            'mapping': suggest_mapping(heads, kind),
            'fields': [{'key': f, 'label': lbl, 'required': req} for f, lbl, req, _ in FIELD_SPECS[kind]]}


def read_mapped(content, filename, sheet, header_row, mapping, kind):
    """All data rows below the header row as [{field: value}] using the user's mapping."""
    _sheets, _sheet, df = read_upload_grid(content, filename, sheet)
    heads = headers_at(df, header_row)
    idx = {h: i for i, h in enumerate(heads)}
    for field, label, req, _ in FIELD_SPECS[kind]:
        h = (mapping or {}).get(field) or ''
        if req and not h:
            raise ValueError(f'Map the {label} column of the {"PO" if kind == "po" else "tester"} file.')
        if h and h not in idx:
            raise ValueError(f'Column "{h}" is not in row {header_row} of the {"PO" if kind == "po" else "tester"} file.')
    out = []
    for r in df.iloc[header_row:].itertuples(index=False):
        rec = {f: (r[idx[mapping[f]]] if mapping.get(f) else None) for f, *_ in FIELD_SPECS[kind]}
        if all(is_blank(v) for v in rec.values()):
            continue
        out.append(rec)
    return out


# --------------------------------------------------------------------------- build the request
def build_request(chain, store_ids, tester_rows, po_rows, masters, index, today):
    """-> (rows, summary). rows are dicts keyed by OUTPUT_COLUMNS (+ private keys starting with '_').

    Stores: when stores are picked in the page they decide (every tester EAN x every picked store; a store column in
    the tester sheet is ignored). When none are picked, each tester row goes to the store in its own store column.
    """
    stores = {s['id']: s for s in masters['outlets']['stores'] if s['chain'] == chain}
    skus = masters['sku']['skus']
    dt_orders = masters['dt']['orders']
    ful = index['eans']
    l3m_start = months_back(today, 3)

    def resolver(candidates):
        code_to_store = {}
        for st in candidates:
            for c in st['codes']:
                code_to_store.setdefault(c, st['id'])

        def store_for(value):
            if is_blank(value):
                return None
            code = norm_code(value)
            if code in code_to_store:
                return code_to_store[code]
            for d in re.findall(r'[A-Z]*\d+[A-Z0-9]*', code):  # "298 - HG-NANGANALLUR" / "Site 298"
                if d in code_to_store:
                    return code_to_store[d]
            sv = squash(value)
            if len(sv) >= 4:
                for st in candidates:
                    for n in [st['name']] + st['names']:
                        sn = squash(n)
                        if sn and (sv == sn or (len(sv) >= 6 and (sv in sn or sn in sv))):
                            return st['id']
            return None
        return store_for

    picked = [stores[i] for i in store_ids if i in stores]
    from_file = not picked
    bad_ean, dup_pairs, store_missing, missing_codes = 0, 0, 0, Counter()
    pairs = {}  # (store id, EAN) -> tester qty; first row wins, repeats counted
    if from_file:
        if not any(not is_blank(r.get('store')) for r in tester_rows):
            raise ValueError('Pick at least one store, or map the store column of the tester sheet.')
        find = resolver(list(stores.values()))
    for r in tester_rows:
        ean = norm_ean(r.get('ean'))
        if not ean:
            bad_ean += 1
            continue
        if from_file:
            sid = find(r.get('store'))
            if sid is None:
                store_missing += 1
                missing_codes[cell_text(r.get('store')) or '(blank)'] += 1
                continue
            targets = [sid]
        else:
            targets = [st['id'] for st in picked]
        for sid in targets:
            if (sid, ean) in pairs:
                dup_pairs += 1
                continue
            pairs[(sid, ean)] = to_num(r.get('qty'))
    used_ids = list(dict.fromkeys(sid for sid, _ in pairs))
    picked = [stores[i] for i in used_ids] if from_file else picked
    if not pairs:
        raise ValueError('No tester row could be matched to a store of ' + chain + '.' + (
            ' Store values not found: ' + ', '.join(list(missing_codes)[:10]) if missing_codes else ''))

    # PO lines matched to one of the request's stores by code or name (+ EAN)
    po_index, po_unmatched_store, po_store_mapped = {}, 0, any(not is_blank(r.get('store')) for r in po_rows)
    store_for = resolver(picked)
    for r in po_rows:
        ean = norm_ean(r.get('ean'))
        if not ean:
            continue
        sid = store_for(r.get('store')) if po_store_mapped else '*'
        if sid is None:
            po_unmatched_store += 1
            continue
        key = (sid, ean)
        rec = po_index.get(key)
        if rec is None:
            po_index[key] = {'po_no': '' if is_blank(r.get('po_no')) else cell_text(r.get('po_no')),
                             'po_date': to_date(r.get('po_date')), 'po_qty': to_num(r.get('po_qty')),
                             'po_amount': to_num(r.get('po_amount'))}
        else:  # same EAN twice for the store: add the quantities
            rec['po_qty'] += to_num(r.get('po_qty'))
            rec['po_amount'] += to_num(r.get('po_amount'))

    stats = Counter()
    rows = []
    for s in sorted(picked, key=lambda x: (natural(x['code']), x['name'])):
        oids = []
        for c in s['codes']:
            oids += index['by_chain_code'].get((chain, c), [])
        oids = list(dict.fromkeys(oids))
        for ean, qty in sorted((e, q) for (sid, e), q in pairs.items() if sid == s['id']):
            stats['candidates'] += 1
            sku = skus.get(ean)
            if not sku:
                stats['no_sku'] += 1
                continue
            if sku['grade'] in ('D', '-'):
                stats['grade'] += 1
                continue
            hits = [o for o in oids if ean in ful.get(o, {})]
            l3m = [o for o in hits if dt_orders[o]['received'] and l3m_start <= dt_orders[o]['received'] <= today]
            demand = len({o[0] for o in l3m})  # unique Order Ids
            provided = len({o[0] for o in l3m if ful[o][ean] > 0})
            dates = [dt_orders[o]['invoice'] or dt_orders[o]['received'] for o in hits]
            dates = [d for d in dates if d]
            last = max(dates) if dates else None
            days = sku['days']
            if last and days and (today - last).days < days:
                stats['days'] += 1
                continue
            po = po_index.get((s['id'], ean)) or po_index.get(('*', ean)) or {}
            mrp = sku['mrp']
            rows.append({
                'Customer Name': chain, 'PO Date': (po.get('po_date') or '-') if po else '-',
                'PO_NO': (po.get('po_no') or '-') if po else '-',
                'Location': s['location'], 'Store Code': s['code'], 'STORE_NAME': s['name'], 'EAN': ean,
                'Product Name': sku['name'], 'PO Qty': po['po_qty'] if po else '-', 'MRP': mrp,
                'PO Amount': round(po['po_amount'], 2) if po else '-', 'Tester Qty': qty,
                'Tester Amount': round(qty * mrp, 2), 'Grade': sku['grade'], 'Days': sku['duration'] or days,
                'Last Tester Order Date': last if last else NOT_PROVIDED, 'Demand in L3M': demand,
                'Finance Approved Count': demand, 'Provided': provided, 'Commericial Remarks': '',
                '_gap': (today - last).days if last else None, '_po': bool(po)})
    rows.sort(key=lambda r: (natural(r['Store Code']), r['STORE_NAME'], r['EAN']))
    summary = {'tester_eans': len({e for _, e in pairs}), 'stores': len(picked), 'store_source': 'file' if from_file else 'picker',
               'store_not_found': store_missing, 'store_not_found_values': list(missing_codes)[:15], 'candidates': stats['candidates'],
               'removed_no_sku': stats['no_sku'], 'removed_grade': stats['grade'], 'removed_days': stats['days'],
               'output_rows': len(rows), 'duplicate_eans': dup_pairs, 'blank_eans': bad_ean,
               'po_lines': len(po_rows), 'po_matched': sum(1 for r in rows if r['_po']),
               'po_unmatched_store': po_unmatched_store, 'po_store_mapped': po_store_mapped,
               'l3m_from': l3m_start.isoformat(), 'today': today.isoformat(),
               'with_history': sum(1 for r in rows if r['Last Tester Order Date'] != NOT_PROVIDED)}
    return rows, summary


# --------------------------------------------------------------------------- export
def fmt_cell(col, v):
    if isinstance(v, date):
        return v.strftime('%d-%m-%y')
    if v is None:
        return ''
    if isinstance(v, float):
        return f'{v:.2f}' if col in ('MRP', 'PO Amount', 'Tester Amount') else (str(int(v)) if v.is_integer() else str(v))
    return str(v)


def to_csv(rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(OUTPUT_COLUMNS)
    for r in rows:
        w.writerow([fmt_cell(c, r.get(c)) for c in OUTPUT_COLUMNS])
    return ('﻿' + buf.getvalue()).encode('utf-8')


def to_xlsx(rows, title='Tester Request'):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    thin = Side(style='thin', color='808080')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    blue = PatternFill('solid', fgColor='BDD7EE')
    head_font = Font(name='Calibri', size=11, bold=True, underline='single')
    ws.append(OUTPUT_COLUMNS)
    for i, c in enumerate(OUTPUT_COLUMNS, 1):
        cell = ws.cell(1, i)
        cell.font = head_font
        cell.border = border
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        if c in BLUE_HEADERS:
            cell.fill = blue
    ws.row_dimensions[1].height = 32
    fmt = {'PO Date': 'DD-MM-YY', 'Last Tester Order Date': 'DD-MM-YY', 'MRP': '0.00', 'PO Amount': '0.00',
           'Tester Amount': '0.00', 'EAN': '@', 'Store Code': '@', 'PO_NO': '@'}
    for r in rows:
        vals = []
        for c in OUTPUT_COLUMNS:
            v = r.get(c)
            if c in ('EAN', 'Store Code', 'PO_NO') and v is not None:
                v = str(v)
            if isinstance(v, float) and v.is_integer() and c in ('PO Qty', 'Tester Qty'):
                v = int(v)
            vals.append('' if v is None else v)
        ws.append(vals)
    for col_i, c in enumerate(OUTPUT_COLUMNS, 1):
        f = fmt.get(c)
        for row_i in range(2, len(rows) + 2):
            cell = ws.cell(row_i, col_i)
            cell.border = border
            if f:
                cell.number_format = f
    widths = {'Customer Name': 16, 'PO Date': 10, 'PO_NO': 16, 'Location': 14, 'Store Code': 11, 'STORE_NAME': 32,
              'EAN': 15, 'Product Name': 42, 'PO Qty': 8, 'MRP': 9, 'PO Amount': 11, 'Tester Qty': 9,
              'Tester Amount': 12, 'Grade': 7, 'Days': 10, 'Last Tester Order Date': 19, 'Demand in L3M': 11,
              'Finance Approved Count': 12, 'Provided': 9, 'Commericial Remarks': 22}
    for i, c in enumerate(OUTPUT_COLUMNS, 1):
        ws.column_dimensions[get_column_letter(i)].width = widths.get(c, 12)
    ws.freeze_panes = 'A2'
    ws.page_setup.orientation = 'landscape'
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = '1:1'
    ws.auto_filter.ref = f'A1:{get_column_letter(len(OUTPUT_COLUMNS))}{max(1, len(rows) + 1)}'
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()

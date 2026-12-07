"""Forest Coffee — Weekly Sales + Cartera Report Generator (Slack version).

v2.1 changes vs v2.0 (AR accuracy fixes):
  - fix #1 COBROS LAG: pagos file lags sales file by a few days. Current-week
    cobros are capped at the pagos sync cutoff and compared like-for-like vs the
    SAME number of days in the prior week; labeled "(parcial, datos hasta ...)".
    Removes false -85%/-93% collapse alerts. Sparkline current bar marked (parcial).
  - fix #2 DSO: now OVERDUE-AR (Days Overdue>=0) / trailing-90d sales run-rate,
    by region/rep/global. Target reset to <15d (was <20d on total AR / YTD-avg).
  - fix #4 INTERCOMPANY: customers matching INTERNAL_ENTITIES (e.g. Forest Coffee SL)
    excluded from cartera; excluded amount surfaced as a note.
  - STALE WATCHLIST: invoices >180d overdue are KEPT in all totals (per Elias) and
    surfaced as a "Watchlist incobrable" block in the thread + a one-line main note.
  - --cartera and --pagos args remain optional (skips block if absent).
"""
from __future__ import annotations
import pandas as pd
import numpy as np
import calendar
from datetime import datetime, timedelta, date
from pathlib import Path

# =====================================================================
# TARGETS (2026)
# =====================================================================
TARGETS = {
    ("AU","Samuel"): [134919,126203,108772,106478,111011,155836,182506,148689,169781,193166,188808,116964],
    ("EU","Diego"): [116538,124141,124999,127577,159056,154853,168555,154644,167117,155402,146014,134374],
    ("EU","Isis"): [72924,77681,78218,79831,99555,96900,105474,96769,104574,97244,91369,84085],
    ("EU","Luis"): [64714,68936,69412,70844,88325,85991,93600,85875,92801,86296,81082,74618],
    ("EU","Michal"): [103719,110485,111249,113543,141560,137819,150014,137633,148734,138308,129952,119592],
    ("MENA","Ricardo"): [103928,85032,101145,118100,125973,124398,177937,110226,138570,209833,159444,120077],
    ("USA","Juan David"): [94735,85158,107006,104943,111655,89598,130602,172889,190962,168722,163886,148877],
    ("USA","Pablo"): [213063,191522,240660,236020,251116,201509,293727,118473,0,0,0,0],
    ("USA","Sebastian"): [67061,60281,75747,74287,79038,63425,92450,84381,99885,80814,76675,63803],
    ("USA","Santiago"): [240331,216034,271460,266227,283255,227299,331320,296373,356617,282519,266449,216439],
    ("USA","New US Person"): [0,0,0,0,0,0,0,0,118473,118473,0,0],
    ("USA","Maria Isabel"): [0,0,0,0,0,0,0,0,0,0,118473,118473],
}
REGION_TARGETS = {}
for (region, rep), months in TARGETS.items():
    REGION_TARGETS.setdefault(region, [0.0]*12)
    REGION_TARGETS[region] = [a+b for a,b in zip(REGION_TARGETS[region], months)]
REP_TARGETS = {rep: months for (_, rep), months in TARGETS.items()}
SHEET_NAME = "Consolidated"

PACE_ALERT_RATIO = 0.80
WOW_DROP_THRESHOLD = -15.0
YTD_OVER_THRESHOLD = 105.0
MIN_DAY_FOR_PACE_ALERT = 5
MARGIN_VALID_MIN = -50.0
MARGIN_VALID_MAX = 100.0
USD_MIN = 1.0
MAX_FLAG_DETAIL_ROWS = 20
# --- AR / cartera config (v2.1) ---
DSO_RUNRATE_DAYS = 90
DSO_TARGET_DAYS = 15          # realistic target for an overdue-based DSO (was <20 on total AR)
INTERNAL_ENTITIES = ['forest coffee']   # substring match (lower); excluded from cartera (fix #4)
STALE_DAYS = 180              # >this = watchlist "dudoso" (kept in totals per request, just surfaced)
CRITICAL_CLIENT_BALANCE = 50000
CRITICAL_CLIENT_DAYS = 60
COLLECTION_TRAILING_WEEKS = 6

def to_num(x):
    if pd.isna(x): return np.nan
    s = str(x).replace('$','').replace(',','').replace('%','').strip()
    if s in ('','-','nan','#DIV/0!','#REF!','#VALUE!','#N/A','#NAME?','#NULL!'): return np.nan
    try: return float(s)
    except: return np.nan
def fmt_money(v, d=0):
    if pd.isna(v) or v is None: return "—"
    return f"{'-' if v<0 else ''}${abs(v):,.{d}f}"
def fmt_money_compact(v):
    if pd.isna(v) or v is None: return "—"
    av = abs(v); sign = "-" if v<0 else ""
    if av >= 1_000_000: return f"{sign}${av/1_000_000:.2f}M"
    if av >= 1_000:     return f"{sign}${av/1_000:.0f}K"
    return f"{sign}${av:.0f}"
def fmt_kg(v):
    if pd.isna(v) or v is None: return "—"
    return f"{v:,.0f} kg"
def fmt_kg_compact(v):
    if pd.isna(v) or v is None: return "—"
    if v >= 1000: return f"{v/1000:.1f}t"
    return f"{v:.0f}kg"
def fmt_pct(v, d=1):
    if pd.isna(v) or v is None: return "—"
    return f"{v:.{d}f}%"
def fmt_days(v, d=0):
    if pd.isna(v) or v is None: return "—"
    return f"{v:.{d}f}d"
def pct_delta(c, p):
    if p is None or pd.isna(p) or p==0: return None
    return (c-p)/p*100
def fmt_delta_text(d, suf="%"):
    if d is None or pd.isna(d): return "—"
    a = "↑" if d>0 else ("↓" if d<0 else "·")
    return f"{a}{abs(d):.1f}{suf}"
def slack_emoji(p):
    if p is None or pd.isna(p): return "⚪"
    if p >= 100: return "🟢"
    if p >= 80:  return "🟡"
    return "🔴"
def dso_emoji(dso):
    if dso is None or pd.isna(dso): return "⚪"
    if dso <= DSO_TARGET_DAYS: return "🟢"
    if dso <= DSO_TARGET_DAYS * 2.0: return "🟡"
    return "🔴"

# ===================== HANDOVER DE PABLO (traspaso de clientes USA) =====================
import os as _os, re as _re, unicodedata as _ud, json as _json
def _norm_cli(s):
    t = _ud.normalize('NFD', str(s if s is not None else ''))
    t = ''.join(ch for ch in t if _ud.category(ch) != 'Mn').upper()
    t = _re.sub(r'\\([^)]*\\)', '', t)
    t = _re.sub(r'[^A-Z0-9]+', '', t)
    return _re.sub(r'(LLC|LTD|LIMITED|INC|CORP|CORPORATION|SAS|SRL|GMBH|BV|PTY|PTE|SPZOO|CO)$', '', t)
_HANDOVER = {}
def _load_handover(path):
    try:
        with open(path) as _f:
            data = _json.load(_f)
        for _k, _v in data.items():
            _kk = _norm_cli(_k)
            if _kk: _HANDOVER[_kk] = str(_v).strip()
        print('HANDOVER cargado:', len(_HANDOVER), 'clientes desde', path)
        return True
    except Exception:
        return False
_here = _os.path.dirname(_os.path.abspath(__file__))
for _hp in [_os.environ.get('HANDOVER_JSON', ''),
            _os.path.join(_here, '..', 'handover-pablo.json'),
            _os.path.join(_here, 'handover-pablo.json'),
            '/tmp/rf/handover-pablo.json', 'handover-pablo.json']:
    if _hp and _load_handover(_hp):
        break
else:
    print('WARN handover-pablo.json no encontrado (uso rep crudo, NO se aplica el traspaso)')
def handover_owner(customer, raw_rep, ym):
    """Solo reasigna clientes de Pablo (mapa definitivo), por fecha de la venta/corte.
    Ene-Jul 2026 -> Pablo ; cohorte 'Maria Isabel' = New US Person ago-oct y Maria Isabel nov+ ;
    distribuidos (Juan David/Santiago/Sebastian/Shady) -> su dueno desde agosto. Resto: sin cambios."""
    fin = _HANDOVER.get(_norm_cli(customer))
    if not fin:
        return raw_rep
    if ym < 202608:
        return 'Pablo'
    if fin == 'Maria Isabel':
        return 'Maria Isabel' if ym >= 202611 else 'New US Person'
    return fin
# =======================================================================================

def load_data(path):
    p = str(path).lower()
    if p.endswith('.xlsx') or p.endswith('.xls'):
        raw = pd.read_excel(path, sheet_name=SHEET_NAME)
    else:
        raw = pd.read_csv(path)
    for c in ['USD','COST USD','Final GMC $$','KG']:
        if c in raw.columns:
            raw[c] = raw[c].apply(to_num)
    if 'Final Margin' in raw.columns:
        raw['Final Margin'] = raw['Final Margin'].apply(to_num)
    raw['Transaction Date'] = pd.to_datetime(raw['Transaction Date'], errors='coerce')
    n0 = len(raw)
    flags = []
    flag_details = {}
    silent_drop = raw['USD'].isna() | (raw['USD'] < USD_MIN)
    silent_count = int(silent_drop.sum())
    df = raw.loc[~silent_drop].copy()
    reason = pd.Series([''] * len(df), index=df.index)
    def fail(mask, label):
        m = mask & (reason == '')
        reason.loc[m] = label
    fail(df['Transaction Date'].isna(), 'Missing/invalid Transaction Date')
    fail(df['Region'].isna() | (df['Region'].astype(str).str.strip()==''), 'Missing Region')
    if 'KG' in df.columns:
        fail(df['KG'].fillna(0) <= 0, 'KG=0 or missing on a real sale')
    bad_mask = (reason != '')
    if bad_mask.any():
        for r, c in reason[bad_mask].value_counts().items():
            flags.append((r, int(c)))
            sub = df.loc[(reason == r)]
            flag_details[r] = _capture_rows(sub)
    df = df.loc[~bad_mask].copy()
    if 'Final Margin' in df.columns:
        margin_missing = df['Final Margin'].isna()
        margin_oob = (~margin_missing) & ((df['Final Margin'] < MARGIN_VALID_MIN) | (df['Final Margin'] > MARGIN_VALID_MAX))
        if margin_missing.any():
            label = 'Missing margin (revenue kept, margin excluded)'
            flags.append((label, int(margin_missing.sum())))
            flag_details[label] = _capture_rows(df.loc[margin_missing])
        if margin_oob.any():
            label = f'Margin outside [{MARGIN_VALID_MIN:g}%,{MARGIN_VALID_MAX:g}%] (revenue kept, margin excluded)'
            flags.append((label, int(margin_oob.sum())))
            flag_details[label] = _capture_rows(df.loc[margin_oob], extra_col='Final Margin')
        df.loc[margin_missing | margin_oob, 'Final GMC $$'] = 0
        df['margin_valid'] = ~(margin_missing | margin_oob)
    else:
        df['margin_valid'] = True
    df['Sales Rep'] = df['Sales Rep'].fillna('Sin Asignar').replace({'Not Assigned': 'Sin Asignar', '': 'Sin Asignar'})
    # Handover de Pablo: reasigna por FECHA de la venta (solo clientes de Pablo)
    _ymv = df['Transaction Date'].dt.year * 100 + df['Transaction Date'].dt.month
    df['Sales Rep'] = [handover_owner(_c, _rp, int(_y)) if pd.notna(_y) else _rp
                       for _c, _rp, _y in zip(df['Customer'], df['Sales Rep'], _ymv)]
    df['CATEGORY']  = df['CATEGORY'].fillna('Uncategorized')
    df['Final GMC $$'] = df.get('Final GMC $$', pd.Series([0]*len(df))).fillna(0)
    df['date'] = df['Transaction Date'].dt.date
    return df, {'total_rows': n0, 'kept_rows': len(df), 'silent_drops': silent_count,
                'flags': flags, 'flag_details': flag_details}

def _capture_rows(sub, extra_col=None):
    rows = []
    for _, r in sub.iterrows():
        item = {
            'Num': str(r.get('Num', '')) if pd.notna(r.get('Num')) else '?',
            'Customer': str(r.get('Customer', '')) if pd.notna(r.get('Customer')) else '?',
            'Rep': str(r.get('Sales Rep', '')) if pd.notna(r.get('Sales Rep')) else 'Sin Asignar',
            'Region': str(r.get('Region', '')) if pd.notna(r.get('Region')) else '?',
            'USD': r.get('USD', np.nan),
        }
        if extra_col and extra_col in r:
            item['extra'] = r.get(extra_col)
            item['extra_label'] = extra_col
        rows.append(item)
    return rows

def load_cartera(path):
    df = pd.read_csv(path)
    for c in ['USD Amount','USD Balance','Days Overdue']:
        if c in df.columns:
            df[c] = df[c].apply(to_num)
    df['Sales Rep'] = (df['Sales Rep'].fillna('Sin Asignar')
                       .replace({'': 'Sin Asignar', '#N/A': 'Sin Asignar',
                                 'N/A': 'Sin Asignar', 'Not Assigned': 'Sin Asignar'}))
    df['Region'] = df['Region'].fillna('?')
    df['Customer'] = df['Customer'].fillna('?')
    # Handover de Pablo: dueno ACTUAL del cliente (fecha de corte = hoy)
    _ymc = date.today().year * 100 + date.today().month
    df['Sales Rep'] = [handover_owner(_c, _rp, _ymc) for _c, _rp in zip(df['Customer'], df['Sales Rep'])]
    df = df[df['USD Balance'].fillna(0) > 0.01].copy()
    # fix #4: exclude internal/intercompany entities (e.g., Forest Coffee SL)
    if INTERNAL_ENTITIES:
        pat = '|'.join(INTERNAL_ENTITIES)
        internal_mask = df['Customer'].str.lower().str.contains(pat, na=False)
        excl = df[internal_mask]
        df = df[~internal_mask].copy()
        df.attrs['excluded_internal_n'] = int(len(excl))
        df.attrs['excluded_internal_usd'] = float(excl['USD Balance'].sum())
    else:
        df.attrs['excluded_internal_n'] = 0
        df.attrs['excluded_internal_usd'] = 0.0
    return df

def load_pagos(path):
    df = pd.read_csv(path)
    df['USD Amount'] = df['USD Amount'].apply(to_num)
    df['Date'] = pd.to_datetime(df['Date'], errors='coerce')
    df = df.dropna(subset=['Date']).copy()
    df['Customer'] = df['Customer'].fillna('?')
    df['Region'] = df['Region'].fillna('?')
    return df

def build_customer_rep_map(cartera_df, sales_df):
    m = {}
    if sales_df is not None:
        for _, r in sales_df.iterrows():
            cust = str(r.get('Customer','')).strip()
            rep = str(r.get('Sales Rep','')).strip() or 'Sin Asignar'
            if cust and cust not in m:
                m[cust] = rep
    if cartera_df is not None:
        for _, r in cartera_df.iterrows():
            cust = str(r.get('Customer','')).strip()
            rep = str(r.get('Sales Rep','')).strip() or 'Sin Asignar'
            if cust:
                m[cust] = rep
    return m

def reporting_periods(rd):
    wd = rd.weekday()
    cw_s = rd - timedelta(days=wd)
    cw_e = cw_s + timedelta(days=4)
    if cw_e > rd: cw_e = rd
    pw_e = cw_s - timedelta(days=1); pw_s = pw_e - timedelta(days=6)
    cm_s = rd.replace(day=1)
    if cm_s.month==1: pm_s = cm_s.replace(year=cm_s.year-1, month=12)
    else: pm_s = cm_s.replace(month=cm_s.month-1)
    pm_e = cm_s - timedelta(days=1)
    days_in_m = calendar.monthrange(rd.year, rd.month)[1]
    expected_pace = (rd.day / days_in_m) * 100
    return {"report_date":rd,"current_week":(cw_s,cw_e),"prior_week":(pw_s,pw_e),
            "current_month":(cm_s,rd),"prior_month":(pm_s,pm_e),
            "ytd":(rd.replace(month=1,day=1),rd),"month_idx":rd.month-1,
            "days_in_month":days_in_m,"expected_pace_pct":expected_pace,
            "ytd_days":(rd - rd.replace(month=1,day=1)).days + 1}

def slc(df,s,e): return df[(df['date']>=s)&(df['date']<=e)]

def agg(df, by):
    if df.empty: return pd.DataFrame(columns=by+['rev','kg','gmc','rev_for_margin','margin_pct'])
    if 'margin_valid' not in df.columns:
        df = df.assign(margin_valid=True)
    df = df.copy()
    df['_rev_for_margin'] = np.where(df['margin_valid'], df['USD'], 0.0)
    g = df.groupby(by, dropna=False).agg(
        rev=('USD','sum'),
        kg=('KG','sum'),
        gmc=('Final GMC $$','sum'),
        rev_for_margin=('_rev_for_margin','sum'),
    ).reset_index()
    g['margin_pct'] = np.where(g['rev_for_margin']>0, g['gmc']/g['rev_for_margin']*100, np.nan)
    return g

def target_ytd(td, key, midx, rd):
    months = td.get(key, [0]*12)
    full = sum(months[:midx])
    pr = months[midx] * (rd.day / calendar.monthrange(rd.year, rd.month)[1])
    return full + pr
def target_month(td, key, midx): return td.get(key, [0]*12)[midx]
def pace_ratio(mtd_att, expected_pace_pct):
    if mtd_att is None or pd.isna(mtd_att) or expected_pace_pct <= 0: return None
    return mtd_att / expected_pace_pct

def build_region(df, p):
    cw=agg(slc(df,*p['current_week']),['Region']); pw=agg(slc(df,*p['prior_week']),['Region'])
    mtd=agg(slc(df,*p['current_month']),['Region']); pm=agg(slc(df,*p['prior_month']),['Region'])
    ytd=agg(slc(df,*p['ytd']),['Region'])
    rows=[]
    for r in sorted(set(REGION_TARGETS.keys()) | set(ytd['Region'].dropna().unique())):
        cwr=cw.loc[cw['Region']==r,'rev'].sum(); pwr=pw.loc[pw['Region']==r,'rev'].sum()
        mtdr=mtd.loc[mtd['Region']==r,'rev'].sum(); pmr=pm.loc[pm['Region']==r,'rev'].sum()
        ytdr=ytd.loc[ytd['Region']==r,'rev'].sum(); ytdk=ytd.loc[ytd['Region']==r,'kg'].sum()
        ytdg=ytd.loc[ytd['Region']==r,'gmc'].sum()
        ytdrm=ytd.loc[ytd['Region']==r,'rev_for_margin'].sum()
        ytdm=(ytdg/ytdrm*100) if ytdrm>0 else np.nan
        tm=target_month(REGION_TARGETS,r,p['month_idx']); ty=target_ytd(REGION_TARGETS,r,p['month_idx'],p['report_date'])
        mtd_att = (mtdr/tm*100) if tm>0 else np.nan
        rows.append({'Region':r,'cw_rev':cwr,'wow_pct':pct_delta(cwr,pwr),'mtd_rev':mtdr,'mom_pct':pct_delta(mtdr,pmr),
                     'tgt_month':tm,'mtd_attainment':mtd_att,
                     'pace_ratio':pace_ratio(mtd_att, p['expected_pace_pct']),
                     'ytd_rev':ytdr,'ytd_kg':ytdk,'ytd_margin':ytdm,'tgt_ytd':ty,
                     'ytd_attainment':(ytdr/ty*100) if ty>0 else np.nan})
    return rows

def build_rep(df, p):
    cw=agg(slc(df,*p['current_week']),['Sales Rep']); pw=agg(slc(df,*p['prior_week']),['Sales Rep'])
    mtd=agg(slc(df,*p['current_month']),['Sales Rep']); pm=agg(slc(df,*p['prior_month']),['Sales Rep'])
    ytd=agg(slc(df,*p['ytd']),['Sales Rep'])
    rows=[]
    for rep in sorted(set(REP_TARGETS.keys()) | set(ytd['Sales Rep'].dropna().unique())):
        if rep in ('Not Assigned','Sin Asignar') and rep not in REP_TARGETS:
            if rep not in ytd['Sales Rep'].values: continue
        cwr=cw.loc[cw['Sales Rep']==rep,'rev'].sum(); pwr=pw.loc[pw['Sales Rep']==rep,'rev'].sum()
        mtdr=mtd.loc[mtd['Sales Rep']==rep,'rev'].sum(); pmr=pm.loc[pm['Sales Rep']==rep,'rev'].sum()
        ytdr=ytd.loc[ytd['Sales Rep']==rep,'rev'].sum(); ytdk=ytd.loc[ytd['Sales Rep']==rep,'kg'].sum()
        ytdg=ytd.loc[ytd['Sales Rep']==rep,'gmc'].sum()
        ytdrm=ytd.loc[ytd['Sales Rep']==rep,'rev_for_margin'].sum()
        ytdm=(ytdg/ytdrm*100) if ytdrm>0 else np.nan
        tm=target_month(REP_TARGETS,rep,p['month_idx']); ty=target_ytd(REP_TARGETS,rep,p['month_idx'],p['report_date'])
        mtd_att = (mtdr/tm*100) if tm>0 else np.nan
        rows.append({'Rep':rep,'cw_rev':cwr,'wow_pct':pct_delta(cwr,pwr),'mtd_rev':mtdr,'mom_pct':pct_delta(mtdr,pmr),
                     'tgt_month':tm,'mtd_attainment':mtd_att,
                     'pace_ratio':pace_ratio(mtd_att, p['expected_pace_pct']),
                     'ytd_rev':ytdr,'ytd_kg':ytdk,'ytd_margin':ytdm,'tgt_ytd':ty,
                     'ytd_attainment':(ytdr/ty*100) if ty>0 else np.nan})
    rows.sort(key=lambda r:-r['ytd_rev'])
    return rows

def build_cat(df, p):
    cw=agg(slc(df,*p['current_week']),['CATEGORY']); pw=agg(slc(df,*p['prior_week']),['CATEGORY'])
    mtd=agg(slc(df,*p['current_month']),['CATEGORY']); pm=agg(slc(df,*p['prior_month']),['CATEGORY'])
    ytd=agg(slc(df,*p['ytd']),['CATEGORY'])
    rows=[]
    cats = sorted(ytd['CATEGORY'].dropna().unique(), key=lambda c:-ytd.loc[ytd['CATEGORY']==c,'rev'].sum())
    tot = ytd['rev'].sum()
    for c in cats:
        cwr=cw.loc[cw['CATEGORY']==c,'rev'].sum(); pwr=pw.loc[pw['CATEGORY']==c,'rev'].sum()
        mtdr=mtd.loc[mtd['CATEGORY']==c,'rev'].sum(); pmr=pm.loc[pm['CATEGORY']==c,'rev'].sum()
        ytdr=ytd.loc[ytd['CATEGORY']==c,'rev'].sum(); ytdk=ytd.loc[ytd['CATEGORY']==c,'kg'].sum()
        ytdg=ytd.loc[ytd['CATEGORY']==c,'gmc'].sum()
        ytdrm=ytd.loc[ytd['CATEGORY']==c,'rev_for_margin'].sum()
        ytdm=(ytdg/ytdrm*100) if ytdrm>0 else np.nan
        rows.append({'Category':c,'cw_rev':cwr,'wow_pct':pct_delta(cwr,pwr),'mtd_rev':mtdr,'mom_pct':pct_delta(mtdr,pmr),
                     'ytd_rev':ytdr,'ytd_kg':ytdk,'ytd_margin':ytdm,'mix_pct':(ytdr/tot*100) if tot>0 else 0})
    return rows

def build_alerts(rep_rows, region_rows, p):
    a = []
    if p['report_date'].day >= MIN_DAY_FOR_PACE_ALERT:
        under = [r for r in rep_rows
                 if r['tgt_month']>0 and r['pace_ratio'] is not None
                 and r['pace_ratio'] < PACE_ALERT_RATIO]
        for r in sorted(under, key=lambda x:x['pace_ratio'])[:5]:
            a.append({'type':'rep_under',
                      'msg':f"{r['Rep']} pacing at {r['pace_ratio']*100:.0f}% of expected "
                            f"(MTD att {r['mtd_attainment']:.0f}% vs {p['expected_pace_pct']:.0f}% calendar pace, "
                            f"{fmt_money(r['mtd_rev'])} / {fmt_money(r['tgt_month'])})"})
    for r in sorted([x for x in region_rows
                     if x['wow_pct'] is not None and x['wow_pct'] < WOW_DROP_THRESHOLD],
                    key=lambda x:x['wow_pct']):
        a.append({'type':'region_drop',
                  'msg':f"Region {r['Region']} WoW revenue down {r['wow_pct']:.1f}% ({fmt_money(r['cw_rev'])} this week)"})
    for r in [x for x in region_rows
              if x['ytd_attainment'] is not None and x['ytd_attainment'] > YTD_OVER_THRESHOLD]:
        a.append({'type':'region_over',
                  'msg':f"Region {r['Region']} ahead of pace at {r['ytd_attainment']:.0f}% YTD attainment"})
    return a

AGING_BUCKETS = [
    ('Vigente', lambda d: d <= 0),
    ('1-30',    lambda d: 0 <  d <= 30),
    ('31-60',   lambda d: 30 < d <= 60),
    ('61-90',   lambda d: 60 < d <= 90),
    ('>90',     lambda d: d  > 90),
]

def aging_split(df):
    out = {b[0]: 0.0 for b in AGING_BUCKETS}
    if df.empty: return out
    for name, fn in AGING_BUCKETS:
        mask = df['Days Overdue'].fillna(0).apply(fn)
        out[name] = float(df.loc[mask, 'USD Balance'].sum())
    return out

def vencido_total(aging):
    return aging['1-30'] + aging['31-60'] + aging['61-90'] + aging['>90']

def calc_dso(ar_balance, revenue_period, days_in_period):
    if revenue_period is None or revenue_period <= 0 or days_in_period <= 0:
        return np.nan
    return (ar_balance / revenue_period) * days_in_period

# fix #2: overdue-AR DSO on a trailing-90d sales run-rate
def trailing_sales(sales_df, end, days=DSO_RUNRATE_DAYS, col=None, val=None):
    start = end - timedelta(days=days)
    sub = sales_df[(sales_df['date'] > start) & (sales_df['date'] <= end)]
    if col is not None:
        sub = sub[sub[col] == val]
    return float(sub['USD'].sum())

def overdue_ar(sub):
    return float(sub.loc[sub['Days Overdue'].fillna(0) >= 0, 'USD Balance'].sum())

def dso_runrate(overdue_bal, trailing90):
    if trailing90 is None or trailing90 <= 0: return np.nan
    return overdue_bal / trailing90 * DSO_RUNRATE_DAYS

def pagos_cutoff_date(pagos_df):
    if pagos_df is None or pagos_df.empty: return None
    return pagos_df['Date'].max().date()

def cobros_in_range(pagos_df, start, end):
    if pagos_df is None or pagos_df.empty: return 0.0
    m = (pagos_df['Date'].dt.date >= start) & (pagos_df['Date'].dt.date <= end)
    return float(pagos_df.loc[m, 'USD Amount'].sum())

def cobros_by_dim(pagos_df, dim, start, end):
    if pagos_df is None or pagos_df.empty: return {}
    m = (pagos_df['Date'].dt.date >= start) & (pagos_df['Date'].dt.date <= end)
    sub = pagos_df.loc[m]
    return sub.groupby(dim)['USD Amount'].sum().to_dict()

def build_cartera_region(cartera_df, sales_df, pagos_df, p):
    rows = []
    regions = sorted(set(cartera_df['Region'].dropna().unique()) |
                     set(REGION_TARGETS.keys()))
    cw_s, cw_e = p['current_week']
    pw_s, pw_e = p['prior_week']
    # fix #1: cap cobros at the pagos sync cutoff and align the prior-week window
    cutoff = pagos_cutoff_date(pagos_df) or cw_e
    eff_end = min(cw_e, cutoff)
    n_off = (eff_end - cw_s).days
    pw_aligned_end = pw_s + timedelta(days=n_off)
    for region in regions:
        sub = cartera_df[cartera_df['Region'] == region]
        ar_total = float(sub['USD Balance'].sum())
        aging = aging_split(sub)
        venc_total = vencido_total(aging)
        ytd_rev = float(sales_df.loc[sales_df['Region']==region, 'USD'].sum())
        # fix #2: overdue-AR / trailing-90d run-rate
        dso = dso_runrate(overdue_ar(sub),
                          trailing_sales(sales_df, p['report_date'], col='Region', val=region))
        sub_pagos_cw = cobros_by_dim(pagos_df[pagos_df['Region']==region] if pagos_df is not None else None,
                                      'Region', cw_s, eff_end)
        sub_pagos_pw = cobros_by_dim(pagos_df[pagos_df['Region']==region] if pagos_df is not None else None,
                                      'Region', pw_s, pw_aligned_end)
        cob_cw = sub_pagos_cw.get(region, 0.0)
        cob_pw = sub_pagos_pw.get(region, 0.0)
        rows.append({
            'Region': region, 'AR Total': ar_total, 'Vigente': aging['Vigente'],
            '1-30': aging['1-30'], '31-60': aging['31-60'], '61-90': aging['61-90'],
            '>90': aging['>90'], 'Vencido Total': venc_total,
            'Vencido Pct': (venc_total/ar_total*100) if ar_total>0 else 0,
            'DSO': dso, 'Cob Sem': cob_cw, 'Cob WoW': pct_delta(cob_cw, cob_pw),
            'YTD Rev': ytd_rev,
        })
    rows.sort(key=lambda r: -r['AR Total'])
    return rows

def build_cartera_rep(cartera_df, sales_df, pagos_df, customer_rep_map, p):
    cw_s, cw_e = p['current_week']
    cutoff = pagos_cutoff_date(pagos_df) or cw_e          # fix #1
    eff_end = min(cw_e, cutoff)
    cob_per_rep = {}
    if pagos_df is not None and not pagos_df.empty:
        m = (pagos_df['Date'].dt.date >= cw_s) & (pagos_df['Date'].dt.date <= eff_end)
        sub = pagos_df.loc[m].copy()
        sub['Rep'] = sub['Customer'].map(lambda c: customer_rep_map.get(str(c).strip(), 'Sin Asignar'))
        cob_per_rep = sub.groupby('Rep')['USD Amount'].sum().to_dict()
    rows = []
    reps = sorted(set(cartera_df['Sales Rep'].dropna().unique()))
    for rep in reps:
        sub = cartera_df[cartera_df['Sales Rep'] == rep]
        ar_total = float(sub['USD Balance'].sum())
        if ar_total < 0.01: continue
        aging = aging_split(sub)
        venc_total = vencido_total(aging)
        ytd_rev = float(sales_df.loc[sales_df['Sales Rep']==rep, 'USD'].sum())
        # fix #2: overdue-AR / trailing-90d run-rate by rep
        dso = dso_runrate(overdue_ar(sub),
                          trailing_sales(sales_df, p['report_date'], col='Sales Rep', val=rep))
        rows.append({
            'Rep': rep, 'Clients': int(sub['Customer'].nunique()), 'AR Total': ar_total,
            'Vencido': venc_total, 'Vencido Pct': (venc_total/ar_total*100) if ar_total>0 else 0,
            'DSO': dso, 'Cob Sem': cob_per_rep.get(rep, 0.0),
        })
    rows.sort(key=lambda r: -r['AR Total'])
    return rows

def build_critical_clients(cartera_df, top_n=5):
    sub = cartera_df[
        (cartera_df['USD Balance'] >= CRITICAL_CLIENT_BALANCE) &
        (cartera_df['Days Overdue'].fillna(0) > CRITICAL_CLIENT_DAYS)
    ].copy()
    if sub.empty: return []
    g = sub.groupby(['Customer','Region','Sales Rep']).agg(
        balance=('USD Balance','sum'),
        max_days=('Days Overdue','max'),
        invoices=('Doc Number','count'),
    ).reset_index().sort_values('balance', ascending=False).head(top_n)
    return g.to_dict('records')

def build_cobros_sparkline(pagos_df, p, weeks=COLLECTION_TRAILING_WEEKS):
    if pagos_df is None or pagos_df.empty: return []
    rd = p['report_date']
    cutoff = pagos_cutoff_date(pagos_df) or rd          # fix #1: cap current week at sync cutoff
    out = []
    for i in range(weeks-1, -1, -1):
        wk_end = rd - timedelta(days=i*7)
        wk_start = wk_end - timedelta(days=wk_end.weekday())
        wk_real_end = wk_start + timedelta(days=6)
        partial = False
        if i == 0:
            if cutoff < wk_real_end:
                wk_real_end = cutoff
                partial = True
        m = (pagos_df['Date'].dt.date >= wk_start) & (pagos_df['Date'].dt.date <= wk_real_end)
        amt = float(pagos_df.loc[m, 'USD Amount'].sum())
        out.append({'week_start': wk_start, 'amount': amt, 'iso': wk_start.isocalendar()[1],
                    'partial': partial})
    return out

def build_cartera_alerts(region_rows, rep_rows, critical_clients):
    alerts = []
    for r in region_rows:
        if r['DSO'] is not None and not pd.isna(r['DSO']) and r['DSO'] > DSO_TARGET_DAYS and r['AR Total'] > 1000:
            alerts.append(f"Región {r['Region']} DSO {r['DSO']:.0f}d (>target {DSO_TARGET_DAYS}d) · AR {fmt_money_compact(r['AR Total'])}")
    for r in rep_rows:
        if r['Vencido Pct'] > 30 and r['AR Total'] > 5000:
            alerts.append(f"{r['Rep']} con {r['Vencido Pct']:.0f}% cartera vencida ({fmt_money_compact(r['Vencido'])} de {fmt_money_compact(r['AR Total'])})")
    return alerts

def render_cartera_main(cartera_df, sales_df, pagos_df, p):
    if cartera_df is None or cartera_df.empty:
        return ""
    region_rows = build_cartera_region(cartera_df, sales_df, pagos_df, p)
    customer_rep_map = build_customer_rep_map(cartera_df, sales_df)
    rep_rows = build_cartera_rep(cartera_df, sales_df, pagos_df, customer_rep_map, p)
    critical = build_critical_clients(cartera_df)
    alerts = build_cartera_alerts(region_rows, rep_rows, critical)
    ar_total = float(cartera_df['USD Balance'].sum())
    aging_total = aging_split(cartera_df)
    venc_total = vencido_total(aging_total)
    venc_pct = (venc_total / ar_total * 100) if ar_total > 0 else 0
    # fix #2: global overdue-AR DSO on trailing-90d run-rate
    dso_global = dso_runrate(overdue_ar(cartera_df),
                             trailing_sales(sales_df, p['report_date']))
    # fix #1: partial-cobros aware windows
    cw_s, cw_e = p['current_week']
    pw_s, pw_e = p['prior_week']
    cutoff = pagos_cutoff_date(pagos_df) or cw_e
    is_partial = cutoff < cw_e
    eff_end = min(cw_e, cutoff)
    n_off = (eff_end - cw_s).days
    pw_aligned_end = pw_s + timedelta(days=n_off)
    cob_cw = cobros_in_range(pagos_df, cw_s, eff_end)
    cob_pw = cobros_in_range(pagos_df, pw_s, pw_aligned_end)   # like-for-like (same # of days)
    sparkline = build_cobros_sparkline(pagos_df, p)
    sin_asignar = cartera_df[cartera_df['Sales Rep'] == 'Sin Asignar']
    sin_clients = int(sin_asignar['Customer'].nunique())
    sin_amount = float(sin_asignar['USD Balance'].sum())
    excl_n = cartera_df.attrs.get('excluded_internal_n', 0)
    excl_usd = cartera_df.attrs.get('excluded_internal_usd', 0.0)
    stale_sub = cartera_df[cartera_df['Days Overdue'].fillna(0) > STALE_DAYS]
    stale_usd = float(stale_sub['USD Balance'].sum())
    out = []
    out.append("")
    out.append("*💵 Cartera & Cobros*")
    out.append(f"AR Total: {fmt_money(ar_total)} · Vencido: {fmt_money_compact(venc_total)} ({venc_pct:.0f}%) · "
               f"DSO venc. {dso_emoji(dso_global)} {fmt_days(dso_global)} (target <{DSO_TARGET_DAYS}d, run-rate 90d)")
    if is_partial:
        out.append(f"Cobros sem (parcial, datos hasta {eff_end.strftime('%b %d')}): {fmt_money(cob_cw)} "
                   f"({fmt_delta_text(pct_delta(cob_cw, cob_pw))} vs mismos días sem. previa)")
    else:
        out.append(f"Cobros sem: {fmt_money(cob_cw)} ({fmt_delta_text(pct_delta(cob_cw, cob_pw))} vs sem. previa)")
    if sin_clients > 0:
        out.append(f"_⚠ Sin Asignar: {sin_clients} clientes · {fmt_money(sin_amount)}_")
    if excl_n > 0:
        out.append(f"_🏢 Intercompany excluido: {excl_n} factura(s) · {fmt_money(excl_usd)}_")
    if stale_usd > 0:
        out.append(f"_🕰 Watchlist >{STALE_DAYS}d (incluido en totales): {len(stale_sub)} fact · {fmt_money(stale_usd)}_")
    out.append("")
    if alerts:
        out.append("*⚑ Alertas Cartera*")
        for a in alerts[:6]:
            out.append(f"🔴 {a}")
        out.append("")
    out.append("*Cartera por Región*")
    out.append("| Región | AR | Vigente | 1-30 | 31-60 | 61-90 | >90 | DSO | Cob Sem | WoW |")
    out.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r in region_rows:
        out.append(f"| {r['Region']} | {fmt_money_compact(r['AR Total'])} | "
                   f"{fmt_money_compact(r['Vigente'])} | {fmt_money_compact(r['1-30'])} | "
                   f"{fmt_money_compact(r['31-60'])} | {fmt_money_compact(r['61-90'])} | "
                   f"{fmt_money_compact(r['>90'])} | {dso_emoji(r['DSO'])} {fmt_days(r['DSO'])} | "
                   f"{fmt_money_compact(r['Cob Sem'])} | {fmt_delta_text(r['Cob WoW'])} |")
    out.append("")
    return "\n".join(out)

def render_cartera_detail(cartera_df, sales_df, pagos_df, p):
    if cartera_df is None or cartera_df.empty:
        return ""
    customer_rep_map = build_customer_rep_map(cartera_df, sales_df)
    rep_rows = build_cartera_rep(cartera_df, sales_df, pagos_df, customer_rep_map, p)
    critical = build_critical_clients(cartera_df, top_n=10)
    sparkline = build_cobros_sparkline(pagos_df, p)
    out = []
    out.append("*💵 Cartera — Detalle*")
    out.append("")
    out.append("*Cartera por Rep*")
    out.append("| Rep | Clientes | AR | Vencido | %Venc | DSO | Cob Sem |")
    out.append("|---|---:|---:|---:|---:|---:|---:|")
    for r in rep_rows:
        out.append(f"| {r['Rep']} | {r['Clients']} | {fmt_money_compact(r['AR Total'])} | "
                   f"{fmt_money_compact(r['Vencido'])} | {r['Vencido Pct']:.0f}% | "
                   f"{dso_emoji(r['DSO'])} {fmt_days(r['DSO'])} | {fmt_money_compact(r['Cob Sem'])} |")
    out.append("")
    if critical:
        out.append(f"*Top {len(critical)} Clientes Críticos* (saldo>${CRITICAL_CLIENT_BALANCE/1000:.0f}K + >{CRITICAL_CLIENT_DAYS}d)")
        for c in critical:
            out.append(f"• {c['Customer']} · {fmt_money_compact(c['balance'])} · "
                       f"{int(c['max_days'])}d · {c['Region']} · {c['Sales Rep']} · {int(c['invoices'])} fact")
        out.append("")
    if sparkline:
        out.append(f"*Cobros últimas {len(sparkline)} semanas*")
        max_amt = max((s['amount'] for s in sparkline), default=1) or 1
        for s in sparkline:
            bar = '█' * int((s['amount'] / max_amt) * 14)
            tag = " _(parcial)_" if s.get('partial') else ""
            out.append(f"`W{s['iso']:02d}` {bar:<14} {fmt_money_compact(s['amount'])}{tag}")
        out.append("")
    # keep stale invoices visible (NOT excluded from totals, per request)
    stale = cartera_df[cartera_df['Days Overdue'].fillna(0) > STALE_DAYS].copy()
    if not stale.empty:
        stale = stale.sort_values('Days Overdue', ascending=False)
        tot = float(stale['USD Balance'].sum())
        out.append(f"*🕰 Watchlist incobrable >{STALE_DAYS}d* ({len(stale)} fact · {fmt_money(tot)} · incluido en totales)")
        for _, r in stale.head(12).iterrows():
            out.append(f"• {r['Customer']} · {fmt_money_compact(r['USD Balance'])} · "
                       f"{int(r['Days Overdue'])}d · {r['Region']} · {r['Sales Rep']}")
        if len(stale) > 12:
            out.append(f"_…y {len(stale)-12} más_")
        out.append("")
    return "\n".join(out)

def render_flag_detail(dq):
    if not dq.get('flag_details'): return ""
    out = []
    out.append("*🔎 Detalle filas a revisar en Q TRACKING*")
    for reason, count in dq['flags']:
        rows = dq['flag_details'].get(reason, [])
        if not rows: continue
        out.append(f"_{reason} ({count})_")
        shown = rows[:MAX_FLAG_DETAIL_ROWS]
        for r in shown:
            extra = ""
            if 'extra' in r and r.get('extra') is not None and not pd.isna(r['extra']):
                extra = f" · {r['extra_label']}={r['extra']:.1f}%"
            usd = f" · {fmt_money_compact(r['USD'])}" if not pd.isna(r['USD']) else ""
            out.append(f"• #{r['Num']} · {r['Customer']} · {r['Region']} · {r['Rep']}{usd}{extra}")
        if len(rows) > MAX_FLAG_DETAIL_ROWS:
            out.append(f"_…y {len(rows)-MAX_FLAG_DETAIL_ROWS} más_")
        out.append("")
    return "\n".join(out)

def render_slack_main(df, p, dq, cartera_df=None, pagos_df=None):
    rgn = build_region(df, p); rep = build_rep(df, p); cat = build_cat(df, p)
    alerts = build_alerts(rep, rgn, p)
    cw = slc(df,*p['current_week']); pw = slc(df,*p['prior_week']); ytd = slc(df,*p['ytd'])
    cw_rev = cw['USD'].sum(); ytd_rev = ytd['USD'].sum(); ytd_kg = ytd['KG'].sum()
    ytd_valid = ytd[ytd.get('margin_valid', True) == True] if 'margin_valid' in ytd.columns else ytd
    ytd_gmc = ytd_valid['Final GMC $$'].sum()
    ytd_rev_for_margin = ytd_valid['USD'].sum()
    ytd_marg = (ytd_gmc/ytd_rev_for_margin*100) if ytd_rev_for_margin>0 else 0
    wow = pct_delta(cw_rev, pw['USD'].sum())
    tot_ty = sum(target_ytd(REGION_TARGETS,r,p['month_idx'],p['report_date']) for r in REGION_TARGETS)
    yatt = (ytd_rev/tot_ty*100) if tot_ty>0 else 0
    g_mtd = slc(df,*p['current_month'])['USD'].sum()
    g_tgt = sum(target_month(REGION_TARGETS,r,p['month_idx']) for r in REGION_TARGETS)
    g_att = (g_mtd/g_tgt*100) if g_tgt>0 else np.nan
    g_pace = pace_ratio(g_att, p['expected_pace_pct'])
    cw_s, cw_e = p['current_week']
    out = []
    out.append(f"*Forest Coffee — Weekly Sales Report*")
    out.append(f"_Week of {cw_s.strftime('%b %d')}–{cw_e.strftime('%b %d, %Y')}_")
    out.append("")
    out.append(f"📈 *Revenue Week:* {fmt_money(cw_rev)} ({fmt_delta_text(wow)} WoW)")
    out.append(f"💰 *Revenue YTD:* {fmt_money(ytd_rev)} ({yatt:.0f}% of YTD target)")
    out.append(f"📦 *Volume YTD:* {fmt_kg(ytd_kg)}")
    out.append(f"📊 *Margin YTD:* {fmt_pct(ytd_marg)} ({fmt_money(ytd_gmc)} GMC)")
    out.append("")
    pace_note = f" · pace {g_pace:.2f}x" if g_pace is not None else ""
    out.append(f"*📊 MTD Attainment vs Monthly Target* (calendar pace: {p['expected_pace_pct']:.0f}%{pace_note})")
    parts = [f"{slack_emoji(g_att)} *Global* {fmt_pct(g_att,0)}"]
    for r in rgn:
        parts.append(f"{slack_emoji(r['mtd_attainment'])} *{r['Region']}* {fmt_pct(r['mtd_attainment'],0)}")
    out.append(" · ".join(parts))
    out.append(f"_{fmt_money_compact(g_mtd)} / {fmt_money_compact(g_tgt)} this month_")
    out.append("")
    if dq['flags']:
        total_flagged = sum(c for _, c in dq['flags'])
        out.append(f"*🔎 Data Quality* — {dq['kept_rows']:,} sale rows used · {total_flagged} need review")
        for reason, count in dq['flags']:
            out.append(f"⚑ {count} × {reason}")
        out.append("")
    if alerts:
        out.append("*⚑ Alerts*")
        for a in alerts:
            icon = "🔴" if a['type'] in ('rep_under','region_drop') else "✅"
            out.append(f"{icon} {a['msg']}")
        out.append("")
    out.append("*Revenue by Region*")
    out.append("| Region | Week Rev | WoW | MTD Rev | MoM | Mes Tgt | MTD Att | Pace | YTD Rev | YTD Att | Margin |")
    out.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r in rgn:
        pace_str = f"{r['pace_ratio']:.2f}x" if r['pace_ratio'] is not None else "—"
        out.append(f"| {r['Region']} | {fmt_money_compact(r['cw_rev'])} | {fmt_delta_text(r['wow_pct'])} | "
                   f"{fmt_money_compact(r['mtd_rev'])} | {fmt_delta_text(r['mom_pct'])} | "
                   f"{fmt_money_compact(r['tgt_month'])} | {slack_emoji(r['mtd_attainment'])} {fmt_pct(r['mtd_attainment'],0)} | {pace_str} | "
                   f"{fmt_money_compact(r['ytd_rev'])} | {slack_emoji(r['ytd_attainment'])} {fmt_pct(r['ytd_attainment'],0)} | "
                   f"{fmt_pct(r['ytd_margin'])} |")
    out.append("")
    out.append("*Sales by Rep*")
    out.append("| Rep | Week | WoW | MTD | MoM | Tgt | MTD Att | Pace | YTD | YTD Att | Margin |")
    out.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r in rep:
        pace_str = f"{r['pace_ratio']:.2f}x" if r['pace_ratio'] is not None else "—"
        out.append(f"| {r['Rep']} | {fmt_money_compact(r['cw_rev'])} | {fmt_delta_text(r['wow_pct'])} | "
                   f"{fmt_money_compact(r['mtd_rev'])} | {fmt_delta_text(r['mom_pct'])} | "
                   f"{fmt_money_compact(r['tgt_month'])} | {slack_emoji(r['mtd_attainment'])} {fmt_pct(r['mtd_attainment'],0)} | {pace_str} | "
                   f"{fmt_money_compact(r['ytd_rev'])} | {slack_emoji(r['ytd_attainment'])} {fmt_pct(r['ytd_attainment'],0)} | "
                   f"{fmt_pct(r['ytd_margin'])} |")
    out.append("")
    out.append("*Sales by Category*")
    out.append("| Category | Week | WoW | MTD | MoM | YTD | YTD KG | Mix% | Margin |")
    out.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r in cat:
        out.append(f"| {r['Category']} | {fmt_money_compact(r['cw_rev'])} | {fmt_delta_text(r['wow_pct'])} | "
                   f"{fmt_money_compact(r['mtd_rev'])} | {fmt_delta_text(r['mom_pct'])} | "
                   f"{fmt_money_compact(r['ytd_rev'])} | {fmt_kg_compact(r['ytd_kg'])} | "
                   f"{fmt_pct(r['mix_pct'],1)} | {fmt_pct(r['ytd_margin'])} |")
    out.append("")
    if cartera_df is not None and not cartera_df.empty:
        out.append(render_cartera_main(cartera_df, df, pagos_df, p))
    out.append(f"_Q TRACKING 2026 + CCO Tracker · DSO venc. target <{DSO_TARGET_DAYS}d (run-rate 90d) · "
               f"Detalle en thread ↓_")
    return "\n".join(out)

def render_slack_detail(df, p, dq, cartera_df=None, pagos_df=None):
    out = []
    out.append("*📋 Detalle Adicional*")
    out.append("")
    if cartera_df is not None and not cartera_df.empty:
        out.append(render_cartera_detail(cartera_df, df, pagos_df, p))
    detail = render_flag_detail(dq)
    if detail:
        out.append(detail)
    return "\n".join(out) if len(out) > 2 else ""

if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--input', required=True)
    ap.add_argument('--cartera', default=None)
    ap.add_argument('--pagos',   default=None)
    ap.add_argument('--output-dir', default='/tmp')
    ap.add_argument('--report-date', default=None)
    args = ap.parse_args()
    rd = date.fromisoformat(args.report_date) if args.report_date else date.today()
    df, dq = load_data(args.input)
    cartera_df = None
    pagos_df = None
    if args.cartera and Path(args.cartera).exists():
        cartera_df = load_cartera(args.cartera)
    if args.pagos and Path(args.pagos).exists():
        pagos_df = load_pagos(args.pagos)
    p = reporting_periods(rd)
    main_msg = render_slack_main(df, p, dq, cartera_df=cartera_df, pagos_df=pagos_df)
    detail_msg = render_slack_detail(df, p, dq, cartera_df=cartera_df, pagos_df=pagos_df)
    out = Path(args.output_dir); out.mkdir(parents=True, exist_ok=True)
    main_path = out / f"forest_weekly_{rd.isoformat()}.slack.md"
    detail_path = out / f"forest_weekly_{rd.isoformat()}.slack.detail.md"
    main_path.write_text(main_msg, encoding='utf-8')
    if detail_msg:
        detail_path.write_text(detail_msg, encoding='utf-8')
    print(f"MAIN_MSG_PATH:   {main_path}  ({len(main_msg)} chars)")
    if detail_msg:
        print(f"DETAIL_MSG_PATH: {detail_path}  ({len(detail_msg)} chars)")
    else:
        print("DETAIL_MSG_PATH: (none — no detail to send)")
    print(f"DQ: kept={dq['kept_rows']}/{dq['total_rows']}, flags={dq['flags']}")
    print(f"CARTERA: {'loaded ('+str(len(cartera_df))+' open invoices)' if cartera_df is not None else 'not provided'}")
    print(f"PAGOS:   {'loaded ('+str(len(pagos_df))+' payments)' if pagos_df is not None else 'not provided'}")
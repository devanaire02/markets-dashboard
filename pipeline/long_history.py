#!/usr/bin/env python3
"""
Long history for the Risk & return tab: monthly total returns for the four
building blocks of the mixes, from July 1926 until the daily feed takes over
(2007). Writes long_history.json, which build.py puts inside the page.

These months are finished history, so this runs by hand, not on the daily
schedule:  python3 pipeline/long_history.py

Sources (all free, no key):
  U.S. stocks   CRSP value-weighted U.S. market (NYSE, AMEX, Nasdaq), Mkt-RF + RF,
                Kenneth R. French Data Library
  Short-term    1-month U.S. Treasury bills (Ibbotson Associates), same file
  Foreign       U.S. stocks before 1975 (no monthly foreign index before then);
                from Jan 1975 the EAFE-weighted index of developed markets outside
                the U.S. (Kenneth R. French Data Library, International Research
                Returns: MSCI data to 2006, Bloomberg after)
  Bonds         a 5-year U.S. Treasury note held for one month, priced from yields:
                FRED GS5 from Apr 1953; NBER Macrohistory m13057 (3-5 year issues)
                Jan 1945 to Mar 1953; before 1945, when no intermediate yields were
                published, NBER m13033 long-term Treasury yields. When the yield
                source changes, that month earns the coupon only, so the switch
                itself never shows up as a gain or loss.

Checked 2026-12-13 against a published 1926-2025 asset-mix table built from
S&P 500 / intermediate government / aggregate bond indexes: the same eight mixes
land within about 0.3-0.4 points a year on average return, with similar best
and worst 1-, 5- and 10-year periods.
"""

import csv
import datetime as dt
import io
import json
import re
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'long_history.json'
START, END = '1926-07', '2007-12'     # the feed's monthly history starts in 2007; the page prefers it where both exist
USER_AGENT = 'aai-markets-feed (github.com/devanaire02/markets-dashboard)'
KF = 'https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/'
FRED = 'https://fred.stlouisfed.org/graph/fredgraph.csv?id='


def get(url):
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=90) as r:
        return r.read()


def unzip_text(blob, name_pattern):
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        name = next(n for n in z.namelist() if re.search(name_pattern, n, re.I))
        return z.read(name).decode('latin-1')


def fred(series_id):
    out = {}
    for row in csv.reader(io.StringIO(get(FRED + series_id).decode('utf-8'))):
        if len(row) == 2 and row[0][:2] in ('19', '20') and row[1] not in ('', '.'):
            out[row[0][:7]] = float(row[1])
    if not out:
        raise SystemExit(f'FRED {series_id}: no data')
    return out


def months(a, b):
    y, m = int(a[:4]), int(a[5:])
    out = []
    while f'{y:04d}-{m:02d}' <= b:
        out.append(f'{y:04d}-{m:02d}')
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def prev(ym):
    y, m = int(ym[:4]), int(ym[5:])
    return f'{y - 1:04d}-12' if m == 1 else f'{y:04d}-{m - 1:02d}'


def ken_french_us():
    """Monthly U.S. market and 1-month T-bill returns (decimals)."""
    text = unzip_text(get(KF + 'F-F_Research_Data_Factors_CSV.zip'), r'\.csv$')
    us, rf = {}, {}
    for line in text.splitlines():
        if 'Annual' in line:
            break
        p = [x.strip() for x in line.split(',')]
        if len(p) == 5 and re.fullmatch(r'\d{6}', p[0]):
            ym = p[0][:4] + '-' + p[0][4:]
            us[ym] = round(float(p[1]) + float(p[4]), 2) / 100
            rf[ym] = float(p[4]) / 100
    return us, rf


def ken_french_eafe():
    """Monthly EAFE-weighted developed-markets return in dollars, dividends in (first table of Ind_all)."""
    text = unzip_text(get(KF + 'F-F_International_Indices.zip'), r'Ind_all')
    out = {}
    for line in text.splitlines():
        p = line.split()
        if len(p) >= 2 and re.fullmatch(r'\d{6}', p[0]):
            ym = p[0][:4] + '-' + p[0][4:]
            if ym in out:
                break                       # the next table (equal-weighted) starts again at 1975
            out[ym] = float(p[1]) / 100
    return out


def bond_return(y0, y1, maturity=5.0):
    """A par note bought at yield y0 (coupon y0, semiannual), held one month, sold at yield y1."""
    c, y, n = y0 / 100, y1 / 100, 2 * (maturity - 1 / 12)
    v = (1 + y / 2) ** (-n)
    price = (c / y) * (1 - v) + v if y > 1e-9 else 1 + c / 2 * n
    return price - 1 + c / 12


def five_year_yields():
    gs5, y35 = fred('GS5'), fred('M13057USM193NNBR')
    long_ = {**fred('M1333BUSM156NNBR'), **fred('M1333AUSM156NNBR')}   # A where it exists (to Feb 1944), then B
    out, src = {}, {}
    for ym in months('1926-01', END):
        if ym in gs5:
            out[ym], src[ym] = gs5[ym], 'GS5'
        elif ym in y35:
            out[ym], src[ym] = y35[ym], 'm13057'
        elif ym in long_:
            out[ym], src[ym] = long_[ym], 'm13033'
    return out, src


def main():
    us, rf = ken_french_us()
    eafe = ken_french_eafe()
    y5, ysrc = five_year_yields()
    rows = {'us': [], 'intl': [], 'bond': [], 'cash': []}
    for ym in months(START, END):
        p = prev(ym)
        bond = bond_return(y5[p] if ysrc[p] == ysrc[ym] else y5[ym], y5[ym])
        rows['us'].append(round(us[ym] * 100, 2))
        rows['intl'].append(round((eafe[ym] if ym >= '1975-01' else us[ym]) * 100, 2))
        rows['bond'].append(round(bond * 100, 3))
        rows['cash'].append(round(rf[ym] * 100, 2))
    out = {
        'v': 1,
        'built': dt.date.today().isoformat(),
        'start': START,
        'end': END,
        'unit': 'monthly total return, percent',
        **rows,
        'sources': {
            'us': 'U.S. stocks: CRSP value-weighted U.S. market (NYSE, AMEX and Nasdaq), Kenneth R. French Data Library',
            'intl': 'Foreign stocks: U.S. stocks before 1975; from 1975 an EAFE-weighted index of developed markets outside the U.S., Kenneth R. French Data Library (MSCI data to 2006, Bloomberg after)',
            'bond': 'Bonds: a 5-year U.S. Treasury note priced from yields: FRED GS5 from Apr 1953, NBER Macrohistory 3-5 year issues 1945-Mar 1953, NBER long-term Treasury yields before 1945',
            'cash': 'Short-term: 1-month U.S. Treasury bills (Ibbotson Associates), Kenneth R. French Data Library',
        },
    }
    OUT.write_text(json.dumps(out, separators=(',', ':')) + '\n', encoding='utf-8')
    n = len(rows['us'])
    print(f'{OUT.name}: {START} to {END}, {n} months, {OUT.stat().st_size / 1024:.0f} KB')


if __name__ == '__main__':
    sys.exit(main())

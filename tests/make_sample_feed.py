"""Build a SAMPLE feed (synthetic prices) in the real data.json format, for working on the page
before live data exists. It runs through the real pipeline code, so the format matches exactly.

    python3 tests/make_sample_feed.py [out.json]      (default: tests/sample_data.json)

The feed is marked "sample": true and the page says so in its status line. Never publish it.
"""

import datetime as dt
import json
import math
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'pipeline'))
import build  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
END = dt.date(2026, 12, 11)

# ticker: (annual drift, annual vol, yearly distribution yield, distributions per year, first date)
PROFILE = {
    'equity': (0.09, 0.17, 0.014, 4, '2006-12-01'), 'growth': (0.12, 0.21, 0.006, 4, '2006-12-01'),
    'small': (0.07, 0.22, 0.012, 4, '2006-12-01'), 'sector': (0.08, 0.20, 0.018, 4, '2006-12-01'),
    'intl': (0.05, 0.17, 0.028, 2, '2006-12-01'), 'em': (0.04, 0.22, 0.022, 2, '2006-12-01'),
    'bond': (0.03, 0.05, 0.036, 12, '2006-12-01'), 'long': (0.03, 0.14, 0.040, 12, '2006-12-01'),
    'cash': (0.015, 0.004, 0.015, 12, '2006-12-01'), 'hy': (0.05, 0.08, 0.058, 12, '2007-04-11'),
    'reit': (0.06, 0.22, 0.038, 4, '2006-12-01'), 'gold': (0.08, 0.16, 0.0, 1, '2006-12-01'),
    'silver': (0.05, 0.30, 0.0, 1, '2006-12-01'), 'oil': (-0.04, 0.35, 0.0, 1, '2006-12-01'),
    'btc': (0.30, 0.60, 0.0, 1, '2024-01-11'), 'vix': (-0.45, 0.70, 0.0, 1, '2011-01-04'),
    'usd': (0.01, 0.07, 0.03, 1, '2007-03-01'),
}
KIND = {
    'SPY': 'equity', 'QQQ': 'growth', 'DIA': 'equity', 'IJH': 'small', 'IWM': 'small', 'RSP': 'equity',
    'IWF': 'growth', 'IWD': 'equity', 'VTI': 'equity', 'FSKAX': 'equity', 'ONEQ': 'growth',
    'XLK': 'growth', 'XLC': 'sector', 'XLY': 'sector', 'XLF': 'sector', 'XLV': 'sector', 'XLI': 'sector',
    'XLP': 'sector', 'XLE': 'sector', 'XLU': 'sector', 'XLRE': 'reit', 'XLB': 'sector',
    'EFA': 'intl', 'ACWX': 'intl', 'FSGGX': 'intl', 'EEM': 'em',
    'AGG': 'bond', 'FXNAX': 'bond', 'TIP': 'bond', 'MUB': 'bond', 'SHY': 'cash', 'IEI': 'bond', 'IEF': 'bond',
    'TLT': 'long', 'SGOV': 'cash', 'BIL': 'cash', 'HYG': 'hy',
    'VNQ': 'reit', 'GLD': 'gold', 'SLV': 'silver', 'USO': 'oil', 'BNO': 'oil', 'IBIT': 'btc', 'VIXY': 'vix', 'UUP': 'usd',
}
FIRST = {'XLRE': '2015-10-08', 'XLC': '2018-06-19', 'SGOV': '2020-05-26', 'BNO': '2010-06-02', 'ACWX': '2008-03-28',
         'FSKAX': '2011-09-08', 'FSGGX': '2011-11-10', 'FXNAX': '2011-05-04', 'IJH': '2006-12-01'}
START_PX = {'SPY': 140, 'QQQ': 44, 'DIA': 123, 'GLD': 62, 'IBIT': 26, 'VIXY': 9000, 'UUP': 25, 'BIL': 45.8, 'SGOV': 100}


def trading_days(start, end):
    d, out = dt.date.fromisoformat(start), []
    while d <= end:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


def market_shocks(days, seed=7):
    """Shared daily market factor, with a few stress episodes so drawdowns look real."""
    rnd = random.Random(seed)
    stress = [('2008-09-01', '2009-03-09', -0.0035), ('2020-02-20', '2020-03-23', -0.012), ('2022-01-03', '2022-10-12', -0.0011),
              ('2026-02-18', '2026-04-08', -0.0028)]
    out = {}
    for d in days:
        x = rnd.gauss(0, 1)
        for a, b, drift in stress:
            if a <= d <= b:
                x += drift / 0.0107
        out[d] = x
    return out


def make_rows(sym, days, shock):
    drift, vol, yld, freq, first = PROFILE[KIND[sym]]
    first = FIRST.get(sym, first)
    rnd = random.Random(sum(map(ord, sym)) * 131)
    beta = {'equity': 1, 'growth': 1.2, 'small': 1.15, 'sector': 0.9, 'intl': 0.85, 'em': 0.95, 'reit': 0.9,
            'hy': 0.35, 'bond': -0.05, 'long': -0.15, 'cash': 0, 'gold': 0.05, 'silver': 0.2, 'oil': 0.5,
            'btc': 0.8, 'vix': -3.5, 'usd': -0.15}[KIND[sym]]
    sd = vol / math.sqrt(252)
    idio = math.sqrt(max(1e-12, sd ** 2 - (beta * 0.0107) ** 2))
    px, rows, nxt, gap = START_PX.get(sym, 50.0), [], None, 252 // max(1, freq)
    cash_due = []
    for k, d in enumerate([x for x in days if x >= first]):
        r = drift / 252 - 0.5 * sd ** 2 + beta * 0.0107 * shock[d] + idio * rnd.gauss(0, 1)
        if KIND[sym] == 'cash':
            r = drift / 252 + 0.00015 * rnd.gauss(0, 1)
        px *= math.exp(r)
        div = 0.0
        if yld and k and k % gap == 0:
            div = px * yld / freq
            px -= div                      # price drops by the distribution on the ex-date
        rows.append([d, round(px, 2), div])
    # Adjusted closes, CRSP style, from the distributions
    closes = [r[1] for r in rows]
    adj = build.rebuild_adjusted(closes, [(i, r[2]) for i, r in enumerate(rows) if r[2] and i])
    return [(r[0], r[1], a, 1.0) for r, a in zip(rows, adj)]


def main():
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'tests' / 'sample_data.json'
    universe = json.loads((ROOT / 'universe.json').read_text())
    watch = json.loads((ROOT / 'watchlist.json').read_text())
    days = trading_days(build.LONG_FROM, END)
    shock = market_shocks(days)
    recs = {}
    for t in build.ticker_list(universe, watch):
        sym = t['ticker']
        if t['crypto'] or sym not in KIND:
            continue
        rows = make_rows(sym, days, shock)
        recs[sym] = build.record_from_rows(sym, rows, 'daily', t['name'] or sym, 'Sample', '2026-12-11T23:21:00+00:00')
    feed = build.encode_feed(recs, universe, watch, END + dt.timedelta(days=1), '2026-12-11T23:21:00+00:00', 'Sample (synthetic)')
    feed['sample'] = True
    out.write_text(json.dumps(feed, separators=(',', ':')))
    print(f'wrote {out} ({out.stat().st_size / 1024:.0f} KB, {len(recs)} tickers, session {feed["session"]})')


if __name__ == '__main__':
    main()

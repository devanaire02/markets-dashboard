#!/usr/bin/env python3
"""
Daily markets feed for the A.A.I. Research Intelligence Markets tools.

Pulls daily closes and distributions for every ticker in universe.json and
watchlist.json, then writes:

  data.json       everything the Markets Dashboard needs (both tabs)
  drawdowns.json  a small rolling window for the drawdowns and down-days tracker
  index.html      the dashboard page with the day's data inside it
                  (only once src/dashboard.html exists), plus long_history.json
                  (monthly index history since 1926, built by pipeline/long_history.py)

Run by .github/workflows/refresh.yml after each close and again the next
morning. Prices come from Tiingo's official API (free key in TIINGO_API_KEY).
Treasury yields come from FRED's public download, which needs no key.

If a ticker can't be refreshed, its last good data from the previous run is
kept and marked "stale", so nothing ever goes blank.

  python pipeline/build.py                 full refresh
  python pipeline/build.py --only SPY,AGG  quick test on a few tickers
  python pipeline/build.py --page-only     rebuild index.html from data.json
"""

import argparse
import csv
import datetime as dt
import gzip
import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
ET = ZoneInfo('America/New_York')
FEED_VERSION = 1
LONG_FROM = '2006-12-01'        # monthly history (range of outcomes) starts here
SESSION_FINAL_HOUR_ET = 18      # same rule as the pages: a close is final after 6 pm ET
PAGE_MARKER = '/*@FEED@*/null'  # where build_page() drops the data into src/dashboard.html
FONTS_MARKER = '/*@FONTS@*/'     # where it drops the embedded fonts (src/fonts.css)
LONG_MARKER = '/*@LONG@*/null'   # where it drops long_history.json (Risk & return, since 1926)
USER_AGENT = 'aai-markets-feed (github.com/devanaire02/markets-dashboard)'


def log(*parts):
    print(*parts, flush=True)


def warn(msg):
    print(f'::warning::{msg}', flush=True)   # GitHub shows these on the run page


def daily_from(today):
    """Daily bars kept in data.json: five full years plus a cushion (5-year stats)."""
    return f'{today.year - 6}-12-01'


DRAWDOWNS_FROM = '2024-12-01'   # the Dec 1 before the first year the tracker doesn't have built in


def drawdowns_from(today):
    """drawdowns.json window start. Fixed, not rolling: the drawdowns tracker builds every finished year
    after its built-in history from these bars, so a year must never drop out. Adds about 80 KB a year."""
    return DRAWDOWNS_FROM


def sig6(x):
    return float(f'{x:.6g}')


# ── Data sources ─────────────────────────────────────────────────────────────

class NotFound(Exception):
    pass


class SourceError(Exception):
    pass


def http_text(url, headers=None, timeout=90):
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT, 'Accept-Encoding': 'gzip', **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
        if r.headers.get('Content-Encoding') == 'gzip':
            body = gzip.decompress(body)
    return body.decode('utf-8', 'replace')


class Tiingo:
    """Tiingo end-of-day API. Free plan: 50 requests an hour, 1,000 a day."""
    label = 'Tiingo'
    root = 'https://api.tiingo.com/tiingo/'

    def __init__(self, token, per_hour=47):
        self.token = token
        self.per_hour = per_hour
        self.stamps = []
        self.waited = False

    def _pace(self):
        now = time.time()
        self.stamps = [t for t in self.stamps if now - t < 3600]
        if len(self.stamps) >= self.per_hour:
            wait = 3600 - (now - self.stamps[0]) + 5
            log(f'  waiting {wait / 60:.0f} min for the hourly request limit')
            time.sleep(wait)
        self.stamps.append(time.time())

    def _wait_out_limit(self):
        # Hit the hourly cap anyway (another run in the same hour): wait once, then give up
        if self.waited:
            raise SourceError('hourly request limit')
        self.waited = True
        log('  hourly limit reached; waiting 61 min')
        time.sleep(61 * 60)
        self.stamps = []

    def _get(self, path, params):
        url = self.root + path + ('?' + urllib.parse.urlencode(params) if params else '')
        err = 'no answer'
        for attempt in range(3):
            self._pace()
            try:
                text = http_text(url, {'Authorization': 'Token ' + self.token})
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    raise NotFound(path)
                if e.code in (401, 403):
                    raise SourceError(f'HTTP {e.code}: check the TIINGO_API_KEY secret')
                err = f'HTTP {e.code}'
                if e.code == 429:
                    self._wait_out_limit()
                else:
                    time.sleep(20 * (attempt + 1))
                continue
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                err = str(e)
                time.sleep(20 * (attempt + 1))
                continue
            head = text[:300].lower()
            if 'not found' in head or 'does not exist' in head:
                raise NotFound(path)
            if 'allocation' in head or 'rate limit' in head:
                self._wait_out_limit()
                continue
            if text.lstrip().startswith('{"detail"'):
                raise SourceError(text.strip()[:200])
            return text
        raise SourceError(err)

    def daily(self, sym, start):
        """[(date, close, adjusted close, split factor)], oldest first."""
        text = self._get(f'daily/{tiingo_symbol(sym)}/prices', {
            'startDate': start, 'format': 'csv', 'columns': 'date,close,adjClose,splitFactor'})
        return parse_daily(text)

    def crypto(self, sym, start):
        """One bar per UTC day, weekends included. Crypto has no distributions."""
        pair = sym.replace('-', '').lower()
        data = json.loads(self._get('crypto/prices', {'tickers': pair, 'startDate': start, 'resampleFreq': '1day'}))
        bars = data[0].get('priceData', []) if data else []
        rows = [(b['date'][:10], float(b['close']), float(b['close']), 1.0) for b in bars if b.get('close')]
        if not rows:
            raise NotFound(sym)
        return sorted(rows)

    def name(self, sym):
        j = json.loads(self._get(f'daily/{tiingo_symbol(sym)}', None))
        return (j.get('name') or '').strip()


def tiingo_symbol(sym):
    return sym.lower().replace('.', '-')


def parse_daily(text):
    s = text.lstrip()
    if s.startswith('['):   # JSON, if the CSV option is ever ignored
        recs = [{'date': r.get('date', ''), 'close': r.get('close'), 'adjClose': r.get('adjClose'),
                 'splitFactor': r.get('splitFactor')} for r in json.loads(s)]
    else:
        recs = list(csv.DictReader(io.StringIO(s)))
    rows = []
    for r in recs:
        try:
            d = str(r['date'])[:10]
            c = float(r['close'])
            a = float(r['adjClose'])
            f = float(r.get('splitFactor') or 1) or 1.0
        except (KeyError, TypeError, ValueError):
            continue
        if c > 0 and a > 0 and len(d) == 10:
            rows.append((d, c, a, f))
    if not rows:
        raise SourceError('no usable bars in the response')
    return sorted(rows)


def fred_series(series_id, start):
    """FRED's public CSV download (no key). Holidays come through blank and are skipped."""
    url = 'https://fred.stlouisfed.org/graph/fredgraph.csv?' + urllib.parse.urlencode({'id': series_id, 'cosd': start})
    out = []
    for r in csv.reader(io.StringIO(http_text(url))):
        if len(r) < 2 or not r[0][:4].isdigit():
            continue
        try:
            out.append((r[0], float(r[1])))
        except ValueError:
            pass
    if not out:
        raise SourceError(f'FRED {series_id}: no observations')
    return out


# ── Series math (the pages use the same conventions) ─────────────────────────

def split_adjust(rows):
    """Closes adjusted for later splits: the headline price, as quote sites show it."""
    out, f = [0.0] * len(rows), 1.0
    for i in range(len(rows) - 1, -1, -1):
        out[i] = rows[i][1] / f
        f *= rows[i][3] or 1.0
    return out


def distributions(closes, adj):
    """Cash distributions per share, recovered from the adjusted/unadjusted ratio.

    Adjusted closes follow the CRSP convention: on an ex-date, all history before
    it is scaled by m = 1 - D / close(prior day), so D = close(prior day) * (1 - m).
    Using the source's own adjusted closes catches every kind of distribution
    (dividends, interest, capital gains) without relying on how it labels them.
    """
    ratio = [a / c for a, c in zip(adj, closes)]
    steps = [ratio[i - 1] / ratio[i] - 1 for i in range(1, len(ratio))]
    if not steps:
        return []
    noise = sorted(abs(x) for x in steps)[len(steps) // 2] / 0.6745
    thr = max(1e-6, 8 * noise)
    return [(i, closes[i - 1] * -x) for i, x in enumerate(steps, 1) if -0.5 < x < -thr]


def rebuild_adjusted(closes, dist):
    """Total-return closes from closes + distributions. Ends equal to the last close."""
    at = dict(dist)
    out, f = [0.0] * len(closes), 1.0
    for i in range(len(closes) - 1, -1, -1):
        out[i] = closes[i] * f
        if i in at:
            f *= 1 - at[i] / closes[i - 1]
    return out


def month_ends(dates, adj):
    """[(YYYY-MM, total-return value at the month's last bar)], no gaps."""
    last = {}
    for d, a in zip(dates, adj):
        last[d[:7]] = a
    if not last:
        return []
    months = sorted(last)
    out, ym, prev = [], months[0], None
    while ym <= months[-1]:
        prev = last.get(ym, prev)
        out.append((ym, prev))
        y, m = int(ym[:4]), int(ym[5:])
        ym = f'{y + (m == 12)}-{1 if m == 12 else m + 1:02d}'
    return out


def record_from_rows(sym, rows, kind, name, source, fetched):
    dates = [r[0] for r in rows]
    closes = split_adjust(rows)
    adj = [r[2] for r in rows]
    dist_i = distributions(closes, adj) if kind == 'daily' else []
    rebuilt = rebuild_adjusted(closes, dist_i)
    fit = max(abs((rebuilt[i] / rebuilt[-1]) / (adj[i] / adj[-1]) - 1) for i in range(len(adj)))
    if fit > 5e-4:
        warn(f'{sym}: rebuilt total-return series is off by {fit:.2e}; check the source data')
    return {
        'kind': kind, 'name': name, 'dates': dates, 'c': closes,
        'dist': [(dates[i], amt) for i, amt in dist_i],
        'months': month_ends(dates, adj) if kind == 'daily' else [],
        'status': 'ok', 'source': source, 'fetched': fetched, 'note': '',
    }


# ── Feed files ───────────────────────────────────────────────────────────────

def ticker_list(universe, watch, only=None):
    """Every ticker to pull, core first, each once."""
    out, seen = [], set()

    def add(t, name, crypto=False):
        t = (t or '').strip().upper()
        if not t or t in seen or (only and t not in only):
            return
        seen.add(t)
        out.append({'ticker': t, 'name': name or '', 'crypto': crypto})

    for b in universe.get('building_blocks', []):
        add(b['ticker'], b.get('name'))
    for b in universe.get('benchmarks', []):
        add(b['ticker'], b.get('name'))
    for b in universe.get('drawdowns', {}).get('tickers', []):
        add(b['ticker'], b.get('name'), bool(b.get('crypto')))
    for b in watch.get('tickers', []):
        if isinstance(b, str):
            b = {'ticker': b}
        add(b.get('ticker'), b.get('name'))
    return out


def decode_feed(feed):
    """Previous data.json → per-ticker records, so failed tickers keep their last good data."""
    recs = {}
    if not feed or feed.get('v') != FEED_VERSION:
        return recs
    master = feed.get('dates', [])
    for sym, s in feed.get('series', {}).items():
        dates, closes = [], []
        for k, v in enumerate(s.get('c', [])):
            if v is not None:
                dates.append(master[s['i0'] + k])
                closes.append(v)
        months = []
        if s.get('m0') and s.get('mi'):
            y, m = int(s['m0'][:4]), int(s['m0'][5:])
            for v in s['mi']:
                months.append((f'{y}-{m:02d}', v))
                y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        recs[sym] = {
            'kind': 'daily', 'name': s.get('name', ''), 'dates': dates, 'c': closes,
            'dist': [(master[i], a) for i, a in s.get('dist', [])], 'months': months,
            'status': s.get('status', 'ok'), 'source': s.get('source', ''),
            'fetched': s.get('fetched', ''), 'note': s.get('note', ''),
        }
    return recs


def decode_drawdowns(dd):
    """Previous drawdowns.json → records for tickers that live only there (crypto)."""
    recs = {}
    for sym, t in (dd or {}).get('tickers', {}).items():
        bars = t.get('bars', [])
        recs[sym] = {'kind': 'crypto' if t.get('crypto') else 'daily', 'name': t.get('name', ''),
                     'dates': [b[0] for b in bars], 'c': [b[1] for b in bars], 'dist': [], 'months': [],
                     'status': t.get('status', 'ok'), 'source': t.get('source', ''),
                     'fetched': t.get('fetched', ''), 'note': t.get('note', '')}
    return recs


def close_stamp(session):
    if not session:
        return None
    y, m, d = map(int, session.split('-'))
    return dt.datetime(y, m, d, 16, 0, tzinfo=ET).isoformat()


def encode_feed(recs, universe, watch, today, generated, provider):
    start = daily_from(today)
    spy = recs.get('SPY')
    if spy and spy['dates']:
        master = [d for d in spy['dates'] if d >= start]
    else:
        master = sorted({d for r in recs.values() if r['kind'] == 'daily' for d in r['dates'] if d >= start})
    pos = {d: i for i, d in enumerate(master)}
    series = {}
    for sym, r in recs.items():
        if r['kind'] != 'daily':
            continue
        out = {'name': r['name'], 'status': r['status'], 'source': r['source'], 'fetched': r['fetched']}
        if r.get('note'):
            out['note'] = r['note']
        idx = [(pos[d], c) for d, c in zip(r['dates'], r['c']) if d in pos]
        if idx:
            i0, i1 = idx[0][0], idx[-1][0]
            arr = [None] * (i1 - i0 + 1)
            for i, c in idx:
                arr[i - i0] = round(c, 4)
            out.update(i0=i0, last=master[i1], c=arr,
                       dist=[[pos[d], round(a, 6)] for d, a in r['dist'] if d in pos])
        months = [(ym, v) for ym, v in r['months'] if v]
        if months:
            base = months[0][1]
            out.update(m0=months[0][0], mi=[sig6(v / base) for _, v in months])
        series[sym] = out
    session = series.get('SPY', {}).get('last') or (master[-1] if master else None)
    groups = universe.get('groups', [])
    return {
        'v': FEED_VERSION,
        'generated': generated,
        'session': session,
        'asOf': close_stamp(session),
        'provider': provider,
        'notes': 'c = split-adjusted daily close lined up with dates from index i0; dist = [date index, '
                 'cash distribution per share]; c and dist rebuild total-return closes (CRSP convention). '
                 'mi = month-end total-return index from m0.',
        'dates': master,
        'series': series,
        'universe': {
            'groups': groups,
            'benchmarks': universe.get('benchmarks', []),
            'building_blocks': universe.get('building_blocks', []),
            'watchlist': [{'ticker': (t if isinstance(t, str) else t.get('ticker', '')).upper(),
                           'name': '' if isinstance(t, str) else t.get('name', '')}
                          for t in watch.get('tickers', [])],
        },
    }


def encode_drawdowns(recs, universe, today, generated, session, fred, prev_dd):
    start = drawdowns_from(today)
    spec = universe.get('drawdowns', {})
    tickers = {}
    for t in spec.get('tickers', []):
        sym = t['ticker'].upper()
        r = recs.get(sym)
        if not r or not r['dates']:
            continue
        pos = {d: i for i, d in enumerate(r['dates'])}
        adj = rebuild_adjusted(r['c'], [(pos[d], a) for d, a in r['dist'] if d in pos])
        bars = [[d, round(c, 4), round(a, 6)] for d, c, a in zip(r['dates'], r['c'], adj) if d >= start]
        tickers[sym] = {'name': t.get('name') or r['name'], 'crypto': bool(t.get('crypto')),
                        'status': r['status'], 'source': r['source'], 'fetched': r['fetched'],
                        'last': bars[-1][0] if bars else None, 'bars': bars}
        if r.get('note'):
            tickers[sym]['note'] = r['note']
    return {
        'v': 1,
        'generated': generated,
        'session': session,
        'asOf': close_stamp(session),
        'from': start,
        'notes': 'bars = [date (exchange-local), close (split-adjusted), adjclose (total return, '
                 'equal to close on the last bar)]. Completed sessions only. Crypto bars are UTC days.',
        'tickers': tickers,
        'fred': fred if fred else (prev_dd or {}).get('fred', {}),
    }


def build_page(feed, out=None):
    """src/dashboard.html + fonts + the day's data → one self-contained page (index.html by default)."""
    src = ROOT / 'src' / 'dashboard.html'
    if not src.exists() or not feed:
        return
    html = src.read_text(encoding='utf-8')
    if PAGE_MARKER not in html:
        warn('src/dashboard.html has no feed marker; page not rebuilt')
        return
    fonts = ROOT / 'src' / 'fonts.css'
    if FONTS_MARKER in html and fonts.exists():
        html = html.replace(FONTS_MARKER, fonts.read_text(encoding='utf-8').strip(), 1)
    long_hist = load_json(ROOT / 'long_history.json')   # finished history, built by hand with pipeline/long_history.py
    if LONG_MARKER in html and long_hist:
        html = html.replace(LONG_MARKER, json.dumps(long_hist, separators=(',', ':')).replace('</', '<\\/'), 1)
    blob = json.dumps(feed, separators=(',', ':')).replace('</', '<\\/')
    target = Path(out) if out else ROOT / 'index.html'
    target.write_text(html.replace(PAGE_MARKER, blob, 1), encoding='utf-8')
    log(f'  {target.name} rebuilt ({target.stat().st_size / 1024:.0f} KB)')


def load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def write_json(path, obj):
    Path(path).write_text(json.dumps(obj, separators=(',', ':')), encoding='utf-8')


# ── Run ──────────────────────────────────────────────────────────────────────

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--only', help='comma-separated tickers to pull (others keep their saved data)')
    ap.add_argument('--page-only', action='store_true', help='rebuild index.html from data.json and stop')
    ap.add_argument('--feed', help='with --page-only: build from this feed file instead of data.json (e.g. the sample)')
    ap.add_argument('--out', help='with --page-only: write the page here instead of index.html')
    args = ap.parse_args(argv)

    universe = load_json(ROOT / 'universe.json')
    watch = load_json(ROOT / 'watchlist.json', {'tickers': []}) or {'tickers': []}
    prev = load_json(ROOT / 'data.json')
    prev_dd = load_json(ROOT / 'drawdowns.json')
    if args.page_only:
        build_page(load_json(args.feed) if args.feed else prev, args.out)
        return 0

    token = os.environ.get('TIINGO_API_KEY', '').strip()
    if not token:
        warn('TIINGO_API_KEY is not set, so prices were not refreshed. See README, step 2.')
        build_page(prev)
        return 0

    now_et = dt.datetime.now(ET)
    today, today_iso = now_et.date(), now_et.date().isoformat()
    final = now_et.hour >= SESSION_FINAL_HOUR_ET
    generated = dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')
    only = {t.strip().upper() for t in args.only.split(',')} if args.only else None
    src = Tiingo(token)

    keep = {t['ticker'] for t in ticker_list(universe, watch)}   # a ticker taken off the lists drops out
    recs = {s: r for s, r in {**decode_drawdowns(prev_dd), **decode_feed(prev)}.items() if s in keep}
    for r in recs.values():
        if r['status'] == 'ok':
            r['status'] = 'stale'      # until this run refreshes it
    fresh = failed = 0
    todo = ticker_list(universe, watch, only)
    log(f'Pulling {len(todo)} tickers from {src.label} (session rule: {"final" if final else "drop today"})')
    for t in todo:
        sym, crypto = t['ticker'], t['crypto']
        old = recs.get(sym)
        try:
            rows = src.crypto(sym, drawdowns_from(today)) if crypto else src.daily(sym, LONG_FROM)
            # Completed sessions only: today's bar counts once the close is final (crypto: once the UTC day ends)
            rows = [r for r in rows if r[0] < today_iso or (r[0] == today_iso and final and not crypto)]
            if len(rows) < 2:
                raise SourceError('not enough history')
            name = t['name'] or (old or {}).get('name') or ''
            if not name:
                try:
                    name = src.name(sym)
                except (NotFound, SourceError, ValueError):
                    name = sym
            recs[sym] = record_from_rows(sym, rows, 'crypto' if crypto else 'daily', name, src.label, generated)
            fresh += 1
            log(f'  {sym:8} ok     {rows[-1][0]}  {len(rows)} bars')
        except NotFound:
            failed += 1
            if old:
                old['note'] = f'{src.label} no longer lists this ticker'
            else:
                recs[sym] = {'kind': 'crypto' if crypto else 'daily', 'name': t['name'] or sym, 'dates': [],
                             'c': [], 'dist': [], 'months': [], 'status': 'missing', 'source': src.label,
                             'fetched': generated, 'note': f'{src.label} does not carry this ticker'}
            log(f'  {sym:8} not found at {src.label}')
        except (SourceError, ValueError, KeyError, IndexError) as e:
            failed += 1
            if old:
                old['note'] = f'refresh failed ({e}); showing last good data'
            log(f'  {sym:8} failed: {e}')

    fred = {}
    for sid in universe.get('drawdowns', {}).get('fred', []):
        try:
            fred[sid] = [[d, v] for d, v in fred_series(sid, drawdowns_from(today))]
            log(f'  {sid:8} ok     {fred[sid][-1][0]}  (FRED)')
        except Exception as e:  # FRED is a nice-to-have; keep last run's values
            fred = {}
            warn(f'FRED {sid} failed ({e}); kept the previous yields')
            break

    feed = encode_feed(recs, universe, watch, today, generated, src.label)
    write_json(ROOT / 'data.json', feed)
    write_json(ROOT / 'drawdowns.json', encode_drawdowns(recs, universe, today, generated, feed['session'], fred, prev_dd))
    build_page(feed)
    log(f'Done: {fresh} refreshed, {failed} kept from the last run or missing. Session {feed["session"]}.')
    if failed:
        warn(f'{failed} ticker(s) were not refreshed; see the log above')
    return 0 if fresh else 1


if __name__ == '__main__':
    sys.exit(main())

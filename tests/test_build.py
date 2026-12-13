"""Tests for pipeline/build.py. Run: python3 -m unittest discover -s tests"""

import datetime as dt
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'pipeline'))
import build  # noqa: E402


def make_rows():
    """Synthetic Tiingo-style rows: raw closes, a 2-for-1 split, two distributions.

    Adjusted closes are built the way the source builds them (CRSP), so the
    pipeline should recover the distributions exactly.
    """
    dates = [(dt.date(2026, 10, 1) + dt.timedelta(days=k)).isoformat() for k in range(60)]
    dates = [d for d in dates if dt.date.fromisoformat(d).weekday() < 5]
    split_day, ex1, ex2 = 15, 8, 30
    raw = []
    for i, _ in enumerate(dates):
        px = 100 + i * 0.7 + (3 if i % 7 == 0 else 0)
        raw.append(px * 2 if i < split_day else px)        # pre-split prices are doubled
    split = [2.0 if i == split_day else 1.0 for i in range(len(dates))]
    divs = {ex1: 1.20, ex2: 0.85}                          # paid per pre-split share at ex1
    # Split-adjusted closes, then CRSP adjustment for the distributions (in split-adjusted terms)
    sa = build.split_adjust([(d, c, c, s) for d, c, s in zip(dates, raw, split)])
    dist_sa = {ex1: divs[ex1] / 2, ex2: divs[ex2]}
    adj = build.rebuild_adjusted(sa, list(dist_sa.items()))
    rows = [(d, c, a * 1.0, s) for d, c, a, s in zip(dates, raw, adj, split)]
    return rows, sa, dist_sa


class SeriesMath(unittest.TestCase):
    def test_split_adjust(self):
        rows, sa, _ = make_rows()
        self.assertAlmostEqual(sa[0], rows[0][1] / 2)
        self.assertAlmostEqual(sa[-1], rows[-1][1])

    def test_distributions_round_trip(self):
        rows, sa, dist_sa = make_rows()
        found = dict(build.distributions(sa, [r[2] for r in rows]))
        self.assertEqual(set(found), set(dist_sa))
        for i, amt in dist_sa.items():
            self.assertAlmostEqual(found[i], amt, places=9)

    def test_month_ends_fill_gaps(self):
        out = build.month_ends(['2026-01-30', '2026-03-31'], [1.0, 1.1])
        self.assertEqual(out, [('2026-01', 1.0), ('2026-02', 1.0), ('2026-03', 1.1)])

    def test_parse_daily_csv_and_json(self):
        csv_text = 'date,close,adjClose,splitFactor\n2026-12-10,600.1,599.9,1.0\n2026-12-11,601.5,601.5,1.0\n'
        self.assertEqual(len(build.parse_daily(csv_text)), 2)
        js = json.dumps([{'date': '2026-12-11T00:00:00.000Z', 'close': 1, 'adjClose': 1, 'splitFactor': 1}])
        self.assertEqual(build.parse_daily(js)[0][0], '2026-12-11')


class FeedFiles(unittest.TestCase):
    def setUp(self):
        rows, _, _ = make_rows()
        self.today = dt.date(2026, 12, 12)
        self.universe = {'groups': [], 'benchmarks': [{'ticker': 'SPY', 'name': 'S&P 500'}],
                         'drawdowns': {'tickers': [{'ticker': 'SPY'}]}}
        self.rec = build.record_from_rows('SPY', rows, 'daily', 'S&P 500', 'Test', 'now')
        self.recs = {'SPY': self.rec}

    def test_encode_decode_round_trip(self):
        feed = build.encode_feed(self.recs, self.universe, {'tickers': []}, self.today, 'now', 'Test')
        back = build.decode_feed(json.loads(json.dumps(feed)))['SPY']
        self.assertEqual(back['dates'], self.rec['dates'])
        for a, b in zip(back['c'], self.rec['c']):
            self.assertAlmostEqual(a, b, places=4)
        self.assertEqual([d for d, _ in back['dist']], [d for d, _ in self.rec['dist']])
        self.assertEqual(feed['session'], self.rec['dates'][-1])

    def test_drawdowns_adjclose_matches_source(self):
        rows, _, _ = make_rows()
        dd = build.encode_drawdowns(self.recs, self.universe, self.today, 'now', '2026-11-27', {}, None)
        bars = dd['tickers']['SPY']['bars']
        self.assertAlmostEqual(bars[-1][1], bars[-1][2])           # adjclose ends at the close
        src = {r[0]: r[2] for r in rows}
        for d, _, a in bars:                                      # same shape as the source's adjusted closes
            self.assertAlmostEqual(a / bars[-1][2], src[d] / rows[-1][2], places=5)

    def test_drawdowns_window_keeps_finished_years(self):
        # The tracker builds finished years from this file, so the start must not roll forward
        for today in (dt.date(2026, 12, 12), dt.date(2028, 1, 5), dt.date(2031, 6, 1)):
            self.assertEqual(build.drawdowns_from(today), '2024-12-01')
        dd = build.encode_drawdowns(self.recs, self.universe, dt.date(2030, 1, 5), 'now', '2026-11-27', {}, None)
        self.assertEqual(dd['from'], '2024-12-01')

    def test_ticker_list_dedupes_and_orders(self):
        uni = {'building_blocks': [{'ticker': 'VTI'}, {'ticker': 'SPY'}], 'benchmarks': [{'ticker': 'SPY'}, {'ticker': 'QQQ'}],
               'drawdowns': {'tickers': [{'ticker': 'BTC-USD', 'crypto': True}]}}
        out = build.ticker_list(uni, {'tickers': ['fbtc', {'ticker': 'QQQ'}]})
        self.assertEqual([t['ticker'] for t in out], ['VTI', 'SPY', 'QQQ', 'BTC-USD', 'FBTC'])
        self.assertTrue(out[3]['crypto'])


class LongHistory(unittest.TestCase):
    """long_history.json: monthly index history since 1926 for the Risk & return tab (built by pipeline/long_history.py)."""

    def setUp(self):
        self.h = json.loads((build.ROOT / 'long_history.json').read_text(encoding='utf-8'))

    def test_shape(self):
        h = self.h
        self.assertEqual(h['v'], 1)
        self.assertEqual(h['start'], '1926-07')
        self.assertGreaterEqual(h['end'], '2007-06')              # reaches the feed's monthly history, so the two join up
        y0, m0, y1, m1 = int(h['start'][:4]), int(h['start'][5:]), int(h['end'][:4]), int(h['end'][5:])
        n = (y1 - y0) * 12 + (m1 - m0) + 1
        for k in ('us', 'intl', 'bond', 'cash'):
            self.assertEqual(len(h[k]), n, k)

    def test_values_are_plausible_monthly_percents(self):
        h = self.h
        for k, lo, hi in (('us', -35, 45), ('intl', -35, 45), ('bond', -10, 15), ('cash', -1, 2)):
            self.assertTrue(all(lo < x < hi for x in h[k]), k)
        self.assertEqual(h['intl'][:582], h['us'][:582])          # foreign stocks are U.S. stocks before 1975

    def test_page_build_puts_it_inside(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / 'page.html'
            build.build_page({'v': 1}, out=out)
            html = out.read_text(encoding='utf-8')
        self.assertNotIn(build.LONG_MARKER, html)
        self.assertIn('"start":"1926-07"', html)


if __name__ == '__main__':
    unittest.main()

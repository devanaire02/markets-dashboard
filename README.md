# Markets Dashboard: data feed and page

The daily data behind the A.A.I. Research Intelligence Markets tools: the Markets Dashboard (Markets and Risk / Return tabs) and the drawdowns and down-days tracker. A scheduled GitHub job pulls the prices after each close, so the pages never depend on the browser reaching a data source.

The live page and data are at `https://devanaire02.github.io/markets-dashboard/`.

## What's in this folder

| File | What it does |
| --- | --- |
| `universe.json` | The standing benchmark list, groups and the Risk / Return building blocks, plus the drawdowns tracker's tickers. |
| `watchlist.json` | Your own extra tickers. Edit this one. |
| `data.json` | Built by the job: daily closes and distributions for about six years, and monthly total returns back to 2007, for every ticker. |
| `drawdowns.json` | Built by the job: a smaller window for the drawdowns tracker, from Dec 1, 2024 to the latest close. The start is fixed so finished years stay in the file: the tracker builds every year after its built-in history from them, plus FRED 5- and 10-year Treasury yields. |
| `long_history.json` | Monthly index returns from July 1926 to December 2007 for the Risk & return story's "Since 1926" view. Built by hand once; the job only copies it into the page. |
| `index.html` | Built by the job once the page exists: the dashboard with that day's data inside it. Open it from the link, or save it and email it; it still works offline. |
| `src/dashboard.html` | The page itself. Edit this, never `index.html`. |
| `drawdowns.html` | The drawdowns and down-days tracker, published at `devanaire02.github.io/markets-dashboard/drawdowns.html`. A copy, not built by the job: the master is `market_drawdowns_and_down_days.html` in the Markets folder on Deejay's Mac. It reads `drawdowns.json` for the current year. |
| `pipeline/build.py` | Pulls the data and writes the files above. |
| `pipeline/long_history.py` | Builds `long_history.json` from public sources. Run it by hand (`python3 pipeline/long_history.py`) only to change the method; the history before 2007 doesn't change. |
| `tests/` | Checks for the pipeline. They run before every refresh. |
| `.github/workflows/refresh.yml` | The schedule: weekdays about 6:20 pm ET, and again about 6:17 am ET the next morning. |

## Working on the page

- Edit `src/dashboard.html` (and `pipeline/` for the data). Never edit `index.html`; the job rebuilds it. A push that changes the page but not the ticker lists or `pipeline/` rebuilds the page from the saved data in under a minute, without pulling prices.
- Build a copy to look at: `python3 pipeline/build.py --page-only` (from `data.json`), or before live data exists: `python3 tests/make_sample_feed.py` then `python3 pipeline/build.py --page-only --feed tests/sample_data.json --out /tmp/preview.html`. A sample build says "Sample figures for layout only" on the page.
- The page checks GitHub for newer data whenever a newer close should exist, keeps the newest copy in the browser, and always prefers real data over a sample, so an emailed copy keeps itself current.
- The drawdowns tracker: edit `market_drawdowns_and_down_days.html` in the Markets folder, then copy it here as `drawdowns.html` and push. Pushing it alone doesn't run the job or pull prices; GitHub Pages republishes it in about a minute.
- Present mode (both tabs): **Present** or P to start; → / Space / Page Down next; ← / Page Up back; F or Esc for the full view.

## One-time setup

1. **Get a free Tiingo key.** Sign up at tiingo.com with a personal email (the free plan is enough). Open your account page and copy the API token.
2. **Store the key in this repo.** Go to **Settings → Secrets and variables → Actions → New repository secret**. Name it `TIINGO_API_KEY` and paste the token. It stays private: it never appears in the page or the data files.
3. **Run the first refresh.** Go to the **Actions** tab, open **Refresh data** and click **Run workflow**. The first run takes about an hour, because the free plan allows 50 requests an hour. After that it runs on its own.

GitHub Pages is already turned on (Settings → Pages → main, root).

## Adding a ticker to the watchlist

Edit `watchlist.json` on github.com (pencil icon) and add a line inside the brackets, with commas between lines:

```json
{ "ticker": "FBTC", "name": "Bitcoin fund" }
```

Commit the change. A refresh starts right away, and the ticker shows on the page under Watchlist once it finishes. A ticker you add from the page itself is pulled live with your FMP key until it's in this file.

## How the data works

- **Prices:** Tiingo's end-of-day API. `c` is the split-adjusted close, the price quote sites show. Distributions (dividends, interest, capital gains) are recovered from Tiingo's adjusted closes and stored per date, so the page can rebuild total-return closes exactly.
- **Returns** use total-return (adjusted) closes. Last price, the 1-day move and the 52-week high and low use the plain close.
- **Completed sessions only.** A close counts once it's final (after 6 pm ET), the same rule the pages use.
- **Nothing goes blank.** If a ticker can't be refreshed, the last good data stays, marked `stale`.
- **Treasury yields** (`DGS5`, `DGS10`) come from FRED's public download, which needs no key.
- **Since 1926 (Risk & return story).** The funds' own history starts in 2007. Before that the mixes use index history from `long_history.json`, and the funds take over wherever both exist:
  - U.S. stocks: the CRSP value-weighted U.S. market (Mkt-RF + RF) from the Kenneth R. French Data Library.
  - Foreign stocks: U.S. stocks before 1975 (no monthly foreign index goes back further), then the library's EAFE-weighted index (MSCI data, value-weighted, dollar returns with dividends).
  - Bonds: a 5-year Treasury note priced each month from yields: FRED `GS5` from April 1953, NBER Macrohistory `M13057` (3–5 year issues) for 1945–1953, and NBER long-term Treasury yields before 1945, when no intermediate yields were published. In a month where the yield source changes, the note earns its coupon only.
  - Short-term: 1-month Treasury bills (RF) from the same library.
  - Checked December 13, 2026 against a published 1926–2025 asset-allocation table: the eight mixes come in 0.3–0.4 points a year below it, because these are total-market and Treasury proxies, not the S&P 500 and the aggregate bond index, and the funds after 2007 carry their costs. Worst falls match within about 2 points.

This product uses the FRED® API but is not endorsed or certified by the Federal Reserve Bank of St. Louis. Data is for educational illustration; not investment advice.

# tax_harvester

Tax-loss **and** gain harvesting planner for Indian investors in listed equity shares and
equity mutual funds. It reads your CAMS / KFintech CAS and broker tradebooks, then produces
an exact, FIFO-correct sell-and-rebuy checklist for every PAN in the household.

> **Not tax advice.** Estimates for Sections 111A / 112A only. Verify with a CA before trading.

## What V1 does

| Engine | What it does |
|---|---|
| **Loss harvesting** | Offsets realised STCG (20.8% incl. cess) and LTCG (13% incl. cess) with unrealised STCL / LTCL across all your platforms. Applies the real set-off rules: STCL offsets STCG and LTCG, LTCL offsets only LTCG, and losses are never "wasted" against LTCG that the ₹1.25L exemption already covers. |
| **₹1.25L LTCG gain harvesting** | Finds long-term (held > 12 months), exit-load-free lots and gives the exact units to sell and rebuy to use the year's remaining ₹1.25L exemption, without consuming carried-forward losses. |
| **SIP lot-aging and exit-load shield** | Treats every SIP instalment as its own lot and flags **SAFE** (long-term, no exit load), **TRAP** (exit load ≥ tax saved), **WAIT** (turns long-term before 28-Mar: 20.8% → 13% and no exit load), and **HARVEST_BEFORE** (a short-term loss that should be booked before it turns long-term and loses flexibility). |
| **Multi-PAN / family mode** | Self + spouse + HUF etc. in one run. Tax pools stay legally separate per PAN; you get one household execution checklist. Pass `--pan` for single mode. |
| **"True cost" ledger** | CSV and PDF of original buy price/date vs. reset price for every harvested unit, true vs. broker-reported average cost, and XIRR on true cost vs. what the post-harvest statement implies. |

### Why FIFO matters

RTAs and depositories always sell your **oldest** units first. You can't sell just the
loss-making SIP instalments from last month; selling them means first selling every older
instalment of that fund. The optimiser models this exactly. When reaching a loss lot would
realise more gains than it saves, it skips that lot.

## Web app (no install)

**https://anubhavgoyal011.github.io/tax_harvester/** runs the same Python engine in your
browser via [Pyodide](https://pyodide.org). Your statements stay on your device; only the
engine code is downloaded. Click **Try with sample family data** to see it work.

Build and preview the site locally:

```bash
python scripts/build_site.py && python -m http.server -d _site 8000
```

The `pages` workflow deploys `main` to GitHub Pages (Settings → Pages → Source: **GitHub Actions**).

## Install (command line)

Requires Python 3.11+. No runtime dependencies.

```bash
git clone https://github.com/anubhavgoyal011/tax_harvester.git
cd tax_harvester
pip install -e .            # or: pip install -e ".[cas]" to read CAS PDFs directly (casparser 0.9.1)
```

## Quick start

```bash
tax-harvester run --config examples/household.toml --out out/
```

Outputs in `out/`:

* `report.md`: household summary, per-PAN trades, SIP lot flags, numbered checklist
* `checklist.csv`: every SELL / BUY BACK step with member, PAN (masked), units and timing
* `sip_lot_aging.csv`: every open lot with status, days to wait and estimated benefit
* `true_cost_ledger.csv` / `.pdf`: original vs. reset cost for every harvested unit

Single PAN, no config file:

```bash
tax-harvester run --file cas.json --file tradebook.csv --pan ABCDE1234F --prices prices.csv
```

## Inputs

| Source | How |
|---|---|
| **CAMS / KFintech CAS** (detailed) | `casparser CAS.pdf -p <password> -o cas.json`, then pass the `.json`. Or pass the `.pdf` with `--pdf-password` after `pip install casparser`. |
| **Zerodha Console tradebook** | Download the equity (and Coin MF) tradebook CSVs for your **full** history. F&O rows are ignored. |
| **Any broker** | Generic CSV: `date, instrument_id, name, asset_type, side, units, price` (`amount` instead of `price` also works). `asset_type` is `stock`, `equity_mf` or `other`. |
| **Prices** | CAS valuation NAVs are used automatically. Add `prices.csv` (`instrument_id,price`) for stocks, or `--fetch-amfi` for today's AMFI NAVs. |

Upload the complete transaction history for each holding. FIFO cost and holding period
depend on it.

## Config (`household.toml`)

```toml
as_of = "2026-11-30"              # default: today
# harvest_cutoff = "2027-03-28"   # default: 28-Mar of the current FY
prices = ["prices.csv"]

[rules]
surcharge = 0.0                   # 0.10 / 0.15 for high incomes (capped at 15% on these gains)

[[members]]
pan = "ABCDE1234F"
name = "Self"
files = ["cas.json", "zerodha_tradebook.csv"]
carry_forward_stcl = 0            # from last year's ITR (Schedule CFL)
carry_forward_ltcl = 0
[members.adjustments]             # gains booked elsewhere this FY (negative = loss)
realized_stcg = 0
realized_ltcg = 0

[[members]]
pan = "PQRSX6789K"
name = "Spouse"
files = ["spouse_cas.json"]

[[instruments]]                   # optional per-instrument overrides
id = "INF966L01689"
exit_load_rate = 0.01
exit_load_days = 365
# asset_type = "equity_mf" | "stock" | "other"
# fmv_2018 = 123.45               # 31-Jan-2018 FMV for grandfathered lots
# price = 190.0
```

## Tax rules modelled

* STCG (111A) 20%, LTCG (112A) 12.5% above ₹1.25L, + 4% cess (+ optional surcharge). Rates apply to transfers on or after 23-Jul-2024.
* Long-term means held **more than 12 months**, i.e. sold on or after buy date + 1 year + 1 day.
* Set-off: current-year STCL → STCG then LTCG; LTCL → LTCG only; then brought-forward STCL/LTCL; the ₹1.25L exemption applies last.
* Grandfathering: for lots bought on or before 31-Jan-2018, cost = max(actual, min(FMV on 31-Jan-2018, sale price)).
* Exit load defaults to 1% within 365 days for equity funds (override per scheme). Transaction costs: STT/stamp duty for MFs, about 0.25% round trip for stocks (configurable in `[costs]`).

## Execution notes (also in the checklist)

* **Stocks:** buy back on the **next trading day**. A same-day sell and buy of the same scrip nets off as intraday and doesn't book the loss.
* **Mutual funds:** buy back after the redemption is processed. Rebought units start a **new exit-load and holding-period clock**.
* India has no wash-sale rule, but keep each sell and rebuy as a genuine pair of transactions. Carried-forward losses need an ITR filed by the due date.

## Not in V1

Debt / hybrid / international funds (taxed at slab rates), F&O, intraday, surcharge on total
income, the basic-exemption shortfall for residents, the 8-year carry-forward expiry, and
discounting the future tax cost of a lower basis after loss harvesting.

## Development

```bash
python -m unittest discover -s tests -v
```

## License

MIT

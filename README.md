# tax_harvester

Browser-side half of **TaxHarvest India**: file parsers and the anonymous payload builder
for Indian equity shares and equity mutual funds (CAMS/KFintech CAS, Zerodha tradebooks,
generic CSV).

> **Branch `mvp`:** the planning engine has moved to a private server. This repo now only
> reads files and builds an anonymous payload (no PAN, names, ISINs or folios). The web UI
> on this branch is being rebuilt; `main` still serves the previous all-in-browser app.

## What it does

1. Parses your statements (in the browser via Pyodide, or on the command line).
2. Builds FIFO lots and this year's realised gains per PAN.
3. Outputs `payload` (safe to send to the server) and `names` (id -> instrument map that
   stays on your device). Position ids are reshuffled on every run.

## Command line

```bash
pip install -e ".[cas]"   # casparser only needed for CAS PDFs
tax-harvester payload --member Self=ABCDE1234F --file Self=cas.pdf --password Self=secret \
    --file Self=tradebook.csv --out payload.json --names names.json
```

## Inputs

| Source | How |
|---|---|
| CAMS / KFintech CAS (detailed, since inception) | `.pdf` with password, or casparser `.json` |
| Zerodha Console tradebook | Equity and Coin MF tradebook CSVs for your **full** history |
| Any broker | Generic CSV: `date, instrument_id, name, asset_type, side, units, price` |

## Web app (branch `mvp`)

`web/` is a 5-step app (Get files → Upload → Questions → Check → Result → Plan).
Pyodide runs the Python readers in a Web Worker (`web/worker.js`); `web/app.js` sends only
the anonymous payload to the TaxHarvest API, then labels the plan locally and builds the
checklist, `.ics` reminders and CSVs on the device. Strict CSP with Trusted Types; no
`innerHTML`.

```bash
python scripts/build_site.py                       # TH_API_BASE=https://api... for a remote API
# Dev: the private server can serve _site on the same origin (TH_STATIC_DIR=../tax_harvester/_site)
```

## Development

```bash
python -m unittest discover -s tests -t .
```

Not tax advice. MIT licensed.

# Oblivion FinMath research

## 1. Understand the model and signals

Oblivion uses a DCF price, the basket's average yield and a quadratic yield curve to value corporate bonds. Issues are grouped by rating and time to maturity. Compare clean prices for **P+**, YTM to the basket mean for **Y+**, and YTM to the fitted curve at the bond's duration for **C+**. The baseline uses two simultaneous flags for entry. A qualifying episode creates at most one order until the condition clears and recurs.

## 2. Reproduce the frozen baseline

Start in the repository root with an activated Python 3.10+ environment and install the dependencies:

```sh
python -m pip install -r requirements.txt -r experiments/finmath/requirements-research.txt
python -m pip install pyarrow matplotlib
```

On macOS, the XGBoost wheel may also require the OpenMP runtime (`brew install libomp`). Historical replays do not require a brokerage API token.

Use the saved point-in-time snapshots below. The full snapshots are local data and may be absent from a fresh clone.

| Input directory | Required inputs or purpose |
| --- | --- |
| `data/finmath_half_indices/` | `selection.csv`, `daily_prices.csv`, `cashflows.csv` and `acra_issue_ratings.csv` |
| `data/finmath_corporate_expanded_baseline/` | `source.json`, including the key-rate history |
| `data/finmath_market_benchmarks/` | `lqdt_nav.csv` and `rucbtrns_nav.csv` |
| `data/finmath_historical_eqob/` and `data/finmath_historical_source/` | Daily prices and cash flows for pre-2022 calibration |
| `data/finmath_market_2018_2022/` | `source.json`, including the earlier key-rate series |
| `data/finmath_index_baseline/indices/` | AAA, AA and A corporate total-return index Parquet files |

Run:

```sh
python -m experiments.finmath.portfolio.vim_funded_hold
```

The portfolio starts with RUB 1 million, buys on the next session at its closing dirty price, sizes each ticket at 1% of NAV and charges 0.10% commission. Holdings stay in the portfolio until maturity or a recorded default. Coupons and principal return to LQDT. The replay covers 3 January 2022 through 30 December 2024.

It writes `vim_funded_1pct_min_anomalies_2_nav.csv` and `vim_funded_1pct_min_anomalies_2_purchases.csv` in `data/finmath_half_indices/`.

## 3. Run the hypotheses

**H1 (auxiliary)** compares NSS with a quadratic curve at the same rating grouping, using matched out-of-sample YTM errors. **H2 (principal)** compares the original DCF with discounting on the OFZ spot curve plus fixed, median or Ridge-estimated credit premiums. Its primary metric is clean-price MAE. Securities are still corporate bonds. H1 and H2 calibrate on 2021 and use the same funded portfolio dates as the baseline.

Save the [Bank of Russia OFZ curve archive](https://www.cbr.ru/hd_base/zcyc_params/) as HTML for 2022–2024 and separately through 31 December 2021. Import and run:

```sh
python -m experiments.finmath.hypotheses.math_validation --ofz-html /path/to/cbr-ofz-2022-2024.html
python -m experiments.finmath.hypotheses.math_validation --pre-2022 --ofz-html /path/to/cbr-ofz-pre2022.html
```

The first command also runs the later-start diagnostic. Once both curve archives are cached, run the second command with just `--pre-2022` to reproduce the aligned result. Outputs are under `data/finmath_half_indices/math_experiments/pre_2022/`.

**H3 (auxiliary)** checks whether XGBoost lowers the false-positive rate relative to the two-flag rule while maintaining TPR within two percentage points. The label is whether a bond outperforms its peers over the next 20 sessions. Calibration and test are chronologically separated, with outcome windows purged around boundaries. Test windows span 2023–2024.

```sh
python -m experiments.finmath.hypotheses.finmath_h3
```

H3 writes `h3_results.json` and `h3_walk_forward.csv` to the same aligned-results directory. The test windows share a single market history and are not independent replications.

## 4. Generate the figures and joint statistics

```sh
python -m experiments.finmath.reporting.finmath_report_assets
python -m experiments.finmath.reporting.math_validation_plot --pre-2022
```

The first command writes five study figures to `data/figures/` and recalculates `finmath_joint_tests.json`. The second writes the portfolio comparison chart to `output/charts/`. The paired block-bootstrap and HAC results are exploratory. Each procedure applies Holm correction across H1–H3. The formal tests remain marked **TEST NOT VALID / NOT PERFORMED**.

## 5. Read the results

| Item | Result |
| --- | --- |
| Funded baseline | +39.46%, 24 purchases across seven issues |
| Benchmarks | LQDT +42.31%; RUCBTRNS +17.19%; key-rate benchmark +46.14%; Sber scenario +30.15% |
| H1 | NSS increased YTM MAE by 9.65% against the matched quadratic curve. NSS portfolio return was +32.35%. |
| H2 | OFZ + Ridge lowered clean-price MAE by 51.56% with exploratory Holm-adjusted p = 0.0003. Returns were +42.63% for Ridge and +42.71% for the fixed premium over the OFZ curve. |
| H3 | XGBoost raised FPR from 0.89% to 2.10%. The TPR guardrail was met, but FPR did not improve. |

The Sber figure is a modeled chain of annual offers. The 2024 rate was advertised for new funds and was not verified for rollover. The full [report](../../output/pdf/oblivion_baseline.pdf) and [figures](../../output/pdf/oblivion_figures.pdf) explain the assumptions and per-test conclusions.

## Appendix: Code layout and older commands

- `portfolio/` contains the funded baseline. `hypotheses/` contains the current tests and exploratory research. `reporting/` builds the tables, statistics and charts.
- Shared inputs, simulation machinery and earlier pilot scripts remain at the top level of `experiments/finmath`. The previous runnable module names still delegate to the relocated scripts. For example, `python -m experiments.finmath.vim_funded_hold` still runs the baseline.
- Earlier pilots remain available as `baseline` (OFZ-PD), `corporate_dataset` and `corporate_baseline` (corporate data and pilot), `risky_baseline` and `risk_controls` (stress and risk limits), `historical_hold` and `fixed_ticket` (extended history and fixed tickets), `index_baseline` and `portfolio_index_mix` (rating benchmarks), `research_hold` (earlier walk-forward research), and `tune_nss` (exploratory NSS tuning). Run them with `python -m experiments.finmath.<module>`. Their results can use other capital, rating or execution assumptions.
- `python -m experiments.finmath.portfolio.vim_funded_hold --min-anomalies 1 --bond-cap 0.50` reproduces the one-flag 50% exposure-cap experiment. Add `--min-anomalies 1` alone for the uncapped one-flag comparison.
- `python -m experiments.finmath.bond_put_overlay` runs the separate model-priced put experiment. `python -m experiments.finmath.hypotheses.portfolio_signal_trials` runs the portfolio signal filters.
- For the Oblivion 2.0 spread-model study, first complete the aligned H1/H2 run. Then run `python -m experiments.finmath.hypotheses.oblivion_20` and `python -m experiments.finmath.reporting.oblivion_20_report`. Optionally pass `--issuer-workbook /path/to/final_result.xlsx` to improve issuer-name coverage. See the [protocol](../../output/research/oblivion_20_protocol.md) and [results](../../output/research/oblivion_20_results.md).

## Appendix: Live application

Install `requirements.txt`, then install the brokerage SDK:

```sh
python -m pip install t-tech-investments --index-url https://opensource.tbank.ru/api/v4/projects/238/packages/pypi/simple
```

Set `TINKOFF_TOKEN` in a local `app_secrets.py`, using your [T-Invest API token](https://www.tbank.ru/invest/settings/api/). Run `python main.py` and open [localhost:8000](http://127.0.0.1:8000). **Refresh Data** loads the SmartLab universe, matches instruments by ISIN, fetches brokerage quotes and the CBR key rate, builds the baskets and evaluates anomalies.

| Page | Purpose |
| --- | --- |
| `/` | Bond dashboard with sorting and filters |
| `/bond/{id}` | Bond valuations and market comparison |
| `/basket/{id}` | Basket members and yield curve |
| `/anomalies` | Anomalies by type |

The JSON API exposes `POST /api/run` and GET endpoints `/api/bonds`, `/api/bonds/{id}`, `/api/baskets`, `/api/yield-curve/{id}`, `/api/anomalies` and `/api/stats`.

# Oblivion

Oblivion values Russian corporate bonds and flags securities whose prices or yields stand out. The live application builds bond baskets and displays valuations. The FinMath experiments replay those signals on historical data and compare them with simple alternatives such as investing entirely in LQDT.

## 1. How Oblivion values a bond

Oblivion groups issues by credit rating and time to maturity. It discounts the coupon schedule and principal to estimate a clean price. The original discount rate is the Bank of Russia key rate plus a fixed credit premium for the issue's rating. Within each basket, it also computes an average yield to maturity (YTM) and fits a quadratic yield curve against duration.

## 2. How signals become trades

1. **P+** flags a clean market price sufficiently below the DCF valuation.
2. **Y+** flags a market YTM sufficiently above the basket average.
3. **C+** flags a market YTM more than two residual standard deviations above the fitted curve.

The backtest checks the three flags independently and requires at least two on the same close. A new qualifying episode can generate a purchase on the next trading session. The backtest uses ratings available before the signal date.

## 3. Funded baseline

The frozen portfolio starts with RUB 1 million in **LQDT (VIM Liquidity)** on 3 January 2022 and runs through 30 December 2024. Each qualifying purchase costs 1% of portfolio NAV plus a 0.10% commission. The portfolio holds bonds to maturity or a recorded default. Coupons and principal return to LQDT. The model skips orders it cannot fund and makes no external deposits.

The historical universe contains 213 unique issues drawn from the higher-weight half of the AAA, AA and A corporate index constituents at each prior year-end. Of these, 102 reached eligible signal baskets.

## 4. Hypotheses and tests

| Hypothesis | Role | Change | Primary metric |
| --- | --- | --- | --- |
| H2 | Principal | Replace the original DCF discount rate with the OFZ spot curve plus a Ridge-estimated credit spread. | Clean-price MAE |
| H1 | Auxiliary | Replace the quadratic curve with NSS and compare both curves at the same rating grouping. | YTM MAE |
| H3 | Auxiliary | Compare calibrated XGBoost with the two-anomaly entry rule. | False-positive rate, with a two-percentage-point TPR guardrail |

H1 and H2 calibrate on 2021 data and trade over the same dates as the baseline. H3 uses eight sequential test windows in 2023–2024 and assesses whether signals predict 20-session outperformance rather than portfolio return. Exploratory inference uses paired date-block bootstrap and HAC regression, with Holm correction across the three hypotheses. Formal independent-replication tests were not performed.

## 5. Reproduce the research

Run the baseline, the hypotheses and then the reporting scripts. The [FinMath guide](experiments/finmath/README.md) lists installation steps, required historical snapshots, exact commands and output paths.

The implementation is grouped into [portfolio](experiments/finmath/portfolio/), [hypotheses](experiments/finmath/hypotheses/) and [reporting](experiments/finmath/reporting/). The original module commands used in the PDF still work.

## 6. Results

| Comparison | Result |
| --- | --- |
| Funded Oblivion baseline | **+39.46%**, 24 purchases across seven issues |
| LQDT / broad corporate bond index | +42.31% / +17.19% |
| Key-rate benchmark / Sber deposit scenario | +46.14% / +30.15% |
| H1: NSS | YTM MAE rose **9.65%** against the rating-level quadratic curve. The NSS portfolio returned **+32.35%**. |
| H2: OFZ + Ridge | Clean-price MAE fell **51.56%**. Exploratory Holm-adjusted p-value **0.0003**. Portfolio return was **+42.63%**, compared with **+42.71%** for OFZ plus a fixed premium. |
| H3: XGBoost | FPR rose from **0.89% to 2.10%**. The hypothesis of fewer false signals was not supported. |

The Sber return is a scenario based on published annual offers. Eligibility for the 2024 rate on rolled-over funds was not verified. H2 supports more accurate price estimates on the historical sample. The study did not establish that Ridge itself improves portfolio returns.

## Appendices

- [FinMath report](output/pdf/oblivion_baseline.pdf) and [LaTeX source](output/pdf/oblivion_baseline.tex)
- [Figures and daily return charts](output/pdf/oblivion_figures.pdf)
- [Oblivion 2.0 exploratory model comparison](output/research/oblivion_20_results.md)
- [Run the live app and browse its API](experiments/finmath/README.md#appendix-live-application)

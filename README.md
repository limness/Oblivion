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

Run from the repository root in an activated Python 3.10+ environment:

```sh
python -m pip install -r requirements.txt -r experiments/finmath/requirements-research.txt
python -m experiments.finmath.dataset --download  # Omit --download to validate cached inputs
python -m experiments.finmath.portfolio          # Funded baseline
python -m experiments.finmath.hypotheses         # H1–H3, statistical tests and figures
```

See the [FinMath guide](experiments/finmath/README.md) for inputs and output paths.

The implementation is grouped into [portfolio](experiments/finmath/portfolio/), [hypotheses](experiments/finmath/hypotheses/) and [reporting](experiments/finmath/reporting/). The original module commands used in the PDF still work.

## 6. Results

### Portfolio and benchmarks

| Portfolio or benchmark | 2022 | 2023 | 2024 | Total |
| --- | ---: | ---: | ---: | ---: |
| Oblivion baseline | +9.65% | +8.59% | +17.12% | **+39.46%** |
| H1: NSS by rating | +9.79% | +6.01% | +13.72% | +32.35% |
| H2: OFZ + Ridge | +9.89% | +9.64% | +18.38% | +42.63% |
| OFZ + fixed credit premium | +9.61% | +9.70% | +18.68% | +42.71% |
| LQDT | +9.61% | +9.70% | +18.35% | +42.31% |
| RUCBTRNS | +9.08% | +3.18% | +4.13% | +17.19% |
| Key-rate benchmark | +11.10% | +10.36% | +19.20% | +46.14% |
| Sber deposit scenario | +7.01% | +8.50% | +12.10% | +30.15% |

The baseline executed 24 purchases across seven issues. The Sber scenario assumes annual reinvestment. Eligibility for the 2024 promotional rate on rolled-over funds was not verified.

### Hypothesis decisions

The table reports 95% confidence intervals and one-sided p-values from the paired 40-session block bootstrap. Holm adjustment covers the three hypotheses at a familywise α of 0.05. Each null states that the treatment does not reduce its primary error metric.

| Hypothesis | Observed effect | 95% CI | Raw p | Holm-adjusted p | Exploratory decision |
| --- | --- | --- | ---: | ---: | --- |
| H1 · NSS | YTM MAE rose 9.65% (+0.066 pp). | +0.030 to +0.122 pp | 0.9878 | 1.0000 | **DO NOT REJECT H₀** |
| H2 · Dynamic DCF + Ridge | Clean-price MAE fell 51.56% (−RUB 37.60). | −RUB 54.77 to −RUB 21.19 | 0.0001 | 0.0003 | **REJECT H₀** |
| H3 · XGBoost | FPR rose from 0.89% to 2.10% (+1.21 pp). | +0.24 to +2.72 pp | 0.9516 | 1.0000 | **DO NOT REJECT H₀** |

H2 supports a reduction in pricing error. OFZ with a fixed premium earned 0.08 pp more than OFZ + Ridge in the portfolio replay. H3 met the TPR guardrail, but FPR increased. The single market history supplies no independent replications, so the formal tests remain **TEST NOT VALID / NOT PERFORMED**.

## Appendices

- [FinMath report](output/pdf/oblivion_baseline.pdf) and [LaTeX source](output/pdf/oblivion_baseline.tex)
- [Figures and daily return charts](output/pdf/oblivion_figures.pdf)
- [Oblivion 2.0 exploratory model comparison](output/research/oblivion_20_results.md)
- [Run the live app and browse its API](experiments/finmath/README.md#appendix-live-application)

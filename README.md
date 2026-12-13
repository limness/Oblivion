# Oblivion

Oblivion values Russian corporate bonds using discounted cash flows and compares them with peers of similar rating and maturity.

## 1. Signals

- **P+** flags a market price below the DCF valuation by more than the rating-specific threshold.
- **Y+** flags a yield sufficiently above the basket average.
- **C+** flags a yield more than two residual standard deviations above the fitted yield curve.

## 2. Baseline

The portfolio starts with RUB 1 million in LQDT and runs from 3 January 2022 to 30 December 2024. Two simultaneous anomalies trigger a next-session order for 1% of NAV, plus a 0.10% commission. The portfolio holds each bond to maturity or a recorded default. Coupons and principal return to LQDT.

## 3. Run

From the repository root in an environment with Python 3.10+:

```sh
python -m pip install -r requirements.txt -r experiments/finmath/requirements-research.txt
python -m experiments.finmath.dataset --download  # Omit --download to check cached data
python -m experiments.finmath.portfolio          # Baseline backtest
python -m experiments.finmath.hypotheses         # H1–H3, tests and figures
```

[Inputs and outputs](experiments/finmath/README.md)

## 4. Hypotheses

| ID | Change | Primary metric |
| --- | --- | --- |
| H1 | Replace the rating-level quadratic curve with NSS. | Lower YTM MAE |
| H2 | Use the OFZ spot curve and a Ridge-estimated credit spread for the corporate bond DCF. | Lower clean-price MAE |
| H3 | Replace the two-anomaly entry rule with XGBoost. | Lower FPR, with TPR at most 2 percentage points below baseline |

H1 and H2 calibrate on 2021 and test on 2022–2024. H3 uses eight sequential test windows in 2023–2024. The decisions below use a paired 40-session block bootstrap with Holm correction across H1–H3 at α = 0.05. Formal tests requiring independent replications are **NOT PERFORMED**.

## 5. Results

| Test | Observed effect | Holm-adjusted p | Exploratory decision |
| --- | --- | ---: | --- |
| H1 · NSS | YTM MAE rose 9.65%. | 1.0000 | **DO NOT REJECT H₀** |
| H2 · Dynamic DCF + Ridge | Clean-price MAE fell 51.56%. | 0.0003 | **REJECT H₀** |
| H3 · XGBoost | FPR rose from 0.89% to 2.10%. | 1.0000 | **DO NOT REJECT H₀** |

Portfolio return was **+39.46%** for baseline, **+32.35%** for NSS, **+42.63%** for OFZ + Ridge and **+42.71%** for OFZ + fixed premium. Benchmarks were **+42.31%** for LQDT, **+17.19%** for RUCBTRNS, **+46.14%** for the key-rate benchmark and **+30.15%** for the Sber deposit scenario. H2 tests the improvement in price accuracy.

[Report](output/pdf/oblivion_baseline.pdf) · [Figures](output/pdf/oblivion_figures.pdf) · [Live app setup](experiments/finmath/README.md#live-app)

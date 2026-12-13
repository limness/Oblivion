"""Walk-forward H1–H3 on the frozen Oblivion sample and audit H4 inputs."""
import argparse
from bisect import bisect_left
from collections import defaultdict
from datetime import date
import json
from pathlib import Path
from statistics import mean

import numpy as np
from scipy.optimize import least_squares
from scipy.stats import norm, ttest_rel, wilcoxon
from sklearn.isotonic import IsotonicRegression

from app.config import CURVE_ANOMALY_ZSCORE
from app.services.comparison import _classify_anomaly
from app.services.valuation import compute_all_valuations, compute_discount_rate
from experiments.finmath.core.baseline import signal, write_csv
from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.core.half_index_hold import SOURCE, load_panel
from experiments.finmath.core.index_baseline import MIN_BASKET, portfolio
from experiments.finmath.core.risky_baseline import FEE

HORIZON = 20
WEIGHTS = (0, .25, .5, .75, 1)
OUTPUT = SOURCE / "research"


def folds(days):
    months = sorted({day[:7] for day in days})
    for i in range(12, len(months), 3):
        start = bisect_left(days, months[i])
        end = bisect_left(days, months[i + 3]) if i + 3 < len(months) else len(days)
        yield bisect_left(days, months[i - 12]), start, end


def forward_labels(days, panel, events, *, excess_returns=False):
    labels = {}
    for i in range(len(days) - HORIZON - 1):
        signal_day = days[i]
        entry_day = days[i + 1]
        exit_day = days[i + HORIZON + 1]
        baskets = defaultdict(dict)
        for isin, bond in panel[signal_day].items():
            if bond.basket_size < MIN_BASKET or isin not in panel[entry_day]:
                continue
            cash = 0.0
            closed = False
            for day in days[i + 2:i + HORIZON + 2]:
                for kind, amount in events.get(day, {}).get(isin, ()):
                    if kind in {"coupons", "amortizations"}:
                        cash += amount
                    elif kind in {"maturity", "default"}:
                        closed = True
                if closed:
                    break
            quote = panel[exit_day].get(isin)
            if not closed and quote is None:
                continue
            proceeds = cash if closed else cash + quote.dirty_price_rub * (1 - FEE)
            total_return = proceeds / (panel[entry_day][isin].dirty_price_rub * (1 + FEE)) - 1
            baskets[bond.rating_group, bond.maturity_group][isin] = total_return
        for returns in baskets.values():
            if len(returns) < 2:
                continue
            total = sum(returns.values())
            for isin, value in returns.items():
                excess = value - (total - value) / (len(returns) - 1)
                labels[signal_day, isin] = excess if excess_returns else int(excess > 0)
    return labels


def risk_premia(days, panel, events, cash_growth):
    returns = defaultdict(dict)
    last_rating = {}
    for prior, day in zip(days, days[1:]):
        for isin, current in panel[day].items():
            previous = panel[prior].get(isin)
            if not current.benchmark_eligible or previous is None or not previous.benchmark_eligible:
                continue
            flows = sum(amount for kind, amount in events.get(day, {}).get(isin, ())
                        if kind in {"coupons", "amortizations"})
            returns[isin][day] = (current.dirty_price_rub + flows) / previous.dirty_price_rub - cash_growth[day]
            last_rating[isin] = current.rating
    issues = sorted(isin for isin, observations in returns.items() if len(observations) >= .7 * (len(days) - 1))
    if len(issues) < 3:
        return {}, len(issues), None
    matrix = np.array([[returns[isin].get(day, np.nan) for isin in issues] for day in days[1:]])
    center = np.nanmean(matrix, axis=0)
    # Mean imputation affects only covariance estimation, and uses the training window.
    deviations = np.nan_to_num(matrix - center)
    covariance = deviations.T @ deviations / (len(matrix) - 1)
    _, vectors = np.linalg.eigh(covariance + 5 * np.outer(center, center))
    loadings = vectors[:, -3:]
    fitted = loadings @ (loadings.T @ center)
    by_rating = defaultdict(list)
    for isin, premium in zip(issues, fitted, strict=True):
        by_rating[last_rating[isin]].append(float(252 * premium))
    tss = float(np.sum((center - np.mean(center)) ** 2))
    r2 = 1 - float(np.sum((center - fitted) ** 2)) / tss if tss else None
    return {r: mean(v) for r, v in by_rating.items() if len(v) >= 10 and mean(v) > 0}, len(issues), r2


def nss_fit(bonds):
    # Six parameters need sufficient data and separately observed durations.
    if len(bonds) < 10 or len({b.duration_years for b in bonds}) < 10:
        return None
    duration = np.array([b.duration_years for b in bonds])
    ytm = np.array([b.ytm_percent for b in bonds])

    def residual(parameters):
        level, slope, hump, second_hump, first, second = parameters
        a, b = duration / first, duration / second
        first_slope, second_slope = -np.expm1(-a) / a, -np.expm1(-b) / b
        return ytm - (level + slope * first_slope + hump * (first_slope - np.exp(-a))
                      + second_hump * (second_slope - np.exp(-b)))

    fit = least_squares(residual, [np.mean(ytm), 0, 0, 0, 1, 4],
                        bounds=([-100] * 4 + [.1, .1], [100] * 4 + [10, 10]), max_nfev=150)
    if not fit.success or np.linalg.matrix_rank(fit.jac) < 6:
        return None
    scale = np.std(fit.fun)
    return dict(zip((b.secid for b in bonds), fit.fun / scale, strict=True)) if scale > 1e-8 else None


def nss_signals(days, panel):
    codes = {}
    fitted_baskets = 0
    for day in days:
        baskets = defaultdict(list)
        for bond in panel[day].values():
            if bond.basket_size >= MIN_BASKET and bond.ytm_percent is not None:
                baskets[bond.rating_group, bond.maturity_group].append(bond)
        for bonds in baskets.values():
            residuals = nss_fit(bonds)
            if residuals is None:
                continue
            fitted_baskets += 1
            for bond in bonds:
                comparison = type(bond)(**vars(bond))
                comparison.delta_curve_zscore = residuals[bond.secid]
                codes[day, bond.secid] = _classify_anomaly(comparison, bond.rating, bond.ytm_percent)
    return codes, fitted_baskets


def prediction_rows(days, panel, labels):
    return [(day, bond) for day in days for bond in panel[day].values()
            if bond.basket_size >= MIN_BASKET and (day, bond.secid) in labels]


def features(rows):
    names = ("delta_price", "delta_yield", "delta_curve_zscore", "ytm_percent",
             "duration_years", "years_to_maturity", "key_rate")
    return np.array([[getattr(bond, field) if getattr(bond, field) is not None else np.nan
                      for field in names] for _, bond in rows])


def boosted(train, calibration, test, labels, baseline):
    from xgboost import XGBClassifier

    y_train = np.array([labels[day, b.secid] for day, b in train])
    y_cal = np.array([labels[day, b.secid] for day, b in calibration])
    if len(set(y_train)) < 2 or len(set(y_cal)) < 2 or not test:
        raise ValueError("Both classes are required in training and calibration, and test must be nonempty")
    model = XGBClassifier(max_depth=3, n_estimators=150, learning_rate=.05, n_jobs=2,
                          scale_pos_weight=float(sum(y_train == 0) / sum(y_train == 1)), random_state=42)
    model.fit(features(train), y_train)
    probabilities = model.predict_proba(features(calibration))[:, 1]
    calibrator = IsotonicRegression(out_of_bounds="clip").fit(probabilities, y_cal)
    coverage = mean(bool(baseline[day, b.secid]) for day, b in calibration)
    # Break ties in the calibrated score by raw score, without looking at test coverage.
    ordered = sorted(zip(calibrator.predict(probabilities), probabilities), reverse=True)
    count = round(len(ordered) * coverage)
    threshold = ordered[count - 1] if count else (float("inf"), float("inf"))
    probabilities = model.predict_proba(features(test))[:, 1]
    return {(day, bond.secid): "XGB" if score >= threshold else None
            for (day, bond), score in zip(test, zip(calibrator.predict(probabilities), probabilities), strict=True)}


def quality(keys, labels, codes):
    n_positive = sum(labels[key] for key in keys)
    true = sum(bool(codes.get(key)) and labels[key] for key in keys)
    false = sum(bool(codes.get(key)) and not labels[key] for key in keys)
    n_negative = len(keys) - n_positive
    count = true + false
    return dict(rows=len(keys), signals=count, coverage=count / len(keys) if keys else None,
                fpr=false / n_negative if n_negative else None, tpr=true / n_positive if n_positive else None,
                hit_rate=true / count if count else None)


def historical_tests(daily, block_lengths=(20, 40, 60), draws=9999):
    """Conditional inference on one market path with paired session blocks."""
    rng = np.random.default_rng(42)
    results = {}
    for metric, rows in daily.items():
        values = np.asarray(rows, dtype=float)
        n = len(values)
        totals = values.sum(axis=0)
        base = totals[0] / totals[1]
        treatment = totals[2] / totals[3]
        effect = treatment - base
        influence = ((values[:, 2] - treatment * values[:, 3]) / values[:, 3].mean()
                     - (values[:, 0] - base * values[:, 1]) / values[:, 1].mean())
        scenarios = {}
        for block in block_lengths:
            if not 1 <= block < n:
                raise ValueError("Block length must be shorter than the historical sample")
            starts = rng.integers(0, n, size=(draws, (n + block - 1) // block))
            samples = ((starts[:, :, None] + np.arange(block)) % n).reshape(draws, -1)[:, :n]
            resampled = values[samples].sum(axis=1)
            valid = (resampled[:, 1] > 0) & (resampled[:, 3] > 0)
            records = resampled[valid]
            bootstrap = records[:, 2] / records[:, 3] - records[:, 0] / records[:, 1]
            if metric == "H3":
                statistic = effect
                p = (1 + np.count_nonzero(bootstrap - effect >= effect)) / (len(bootstrap) + 1)
                method = "one-sided centered circular block bootstrap"
            else:
                variance = influence @ influence / n
                for lag in range(1, block):
                    variance += 2 * (1 - lag / block) * (influence[lag:] @ influence[:-lag]) / n
                statistic = effect / np.sqrt(variance / n)
                p = norm.cdf(statistic)
                method = "one-sided HAC Wald z-test (Bartlett weights)"
            scenarios[str(block)] = dict(statistic=float(statistic), p=float(p), method=method,
                                         ci95=np.quantile(bootstrap, [.025, .975]).tolist(),
                                         valid_bootstrap_draws=int(valid.sum()))
        results[metric] = dict(sessions=n, baseline=float(base), treatment=float(treatment),
                               effect=float(effect), by_block=scenarios)
    for block in block_lengths:
        ordered = sorted((result["by_block"][str(block)] for result in results.values()),
                         key=lambda item: item["p"])
        running = 0.0
        for rank, record in enumerate(ordered):
            running = max(running, min(1.0, record["p"] * (len(ordered) - rank)))
            record["p_holm"] = running
    return dict(status="exploratory_dependent_history", primary_block=40, alpha=.05, results=results)


def h4_audit(path):
    if path is None or not path.is_file():
        return dict(status="workbook_missing")
    from openpyxl import load_workbook

    with path.open("rb") as source:
        workbook = load_workbook(source, read_only=True, data_only=True)
        rows = workbook.active.values
        headers = next(rows)
        fields = {"issue_date", "default_flag", "ISIN", "end_date"}
        if not fields <= set(headers):
            return dict(status="missing_columns", columns=sorted(fields - set(headers)))
        counts = defaultdict(lambda: {"issues": 0, "defaults": 0})
        for row in rows:
            record = dict(zip(headers, row))
            issued = record["issue_date"]
            if isinstance(issued, str):
                try:
                    issued = date.fromisoformat(issued[:10])
                except ValueError:
                    continue
            if not isinstance(issued, date) or record["default_flag"] not in (0, 1):
                continue
            period = "train_cohort" if 2015 <= issued.year <= 2021 else "test_cohort" if 2022 <= issued.year <= 2024 else None
            if period:
                counts[period]["issues"] += 1
                counts[period]["defaults"] += int(record["default_flag"])
        workbook.close()
    return dict(status="not_performed", cohorts=dict(counts),
                reason="Workbook does not timestamp availability of financial features or supply an issue rating at prediction time.")


def replication_tests(path):
    if path is None:
        return dict(status="not_performed", independent_replications=0,
                    reason="Only one historical market path is available. Walk-forward folds are descriptive.")
    rows = read_table(path)
    ids = {row["replication"] for row in rows}
    if len(ids) != len(rows) or len(ids) < 3:
        raise ValueError("Supply at least three distinct independent replications")
    results = {}
    rng = np.random.default_rng(42)
    for key, metric, alternative in (("H1", "mae", "less"), ("H2", "fpr", "less"),
                                     ("H3", "hit_rate", "greater")):
        base = np.array([float(r[f"baseline_{metric}"]) for r in rows])
        treatment = np.array([float(r[f"treatment_{metric}"]) for r in rows])
        delta = treatment - base
        if not np.all(np.isfinite(delta)) or not np.any(delta):
            raise ValueError(f"{key} requires finite effects with at least one nonzero difference")
        result = wilcoxon(delta, alternative=alternative) if key == "H3" else ttest_rel(treatment, base, alternative=alternative)
        statistic = np.median if key == "H3" else np.mean
        draws = rng.choice(delta, (5000, len(delta)), replace=True)
        results[key] = dict(n=len(delta), effect=float(statistic(delta)),
                            ci95=np.quantile(statistic(draws, axis=1), [.025, .975]).tolist(),
                            statistic=float(result.statistic), p=float(result.pvalue), alternative=alternative,
                            paired_differences=delta.tolist())
    running = 0.0
    for rank, result in enumerate(sorted(results.values(), key=lambda row: row["p"])):
        running = max(running, min(1.0, result["p"] * (len(results) - rank)))
        result["p_holm"] = running
    return dict(status="computed_pending_assumption_review", alpha=.05, results=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--default-workbook", type=Path)
    parser.add_argument("--independent-replications", type=Path,
                        help="External CSV of independent paired replications, with an ID and baseline/treatment metrics")
    args = parser.parse_args()
    raw, _, _, _, _, days, panel, events = load_panel()
    from experiments.finmath.core.baseline import key_rate_portfolio
    cash_growth = {row["date"]: 1 + row["daily_return"] for row in key_rate_portfolio(days, raw["rates"])}
    labels = forward_labels(days, panel, events)
    baseline = {(day, b.secid): b.anomaly_code for day in days for b in panel[day].values()}
    xgb_codes, nss_codes, h1_codes = {}, {}, {}
    observations = []
    sensitivity = {weight: [] for weight in WEIGHTS}
    daily = defaultdict(list)
    fold_rows = []
    splits = list(folds(days))
    for begin, start, end in splits:
        test_days = days[start:end]
        train_days = days[begin:start]
        premiums, n_issues, r2 = risk_premia(train_days, panel, events, cash_growth)
        calibration_start = start - 42
        train = prediction_rows(days[begin:calibration_start - HORIZON - 1], panel, labels)
        calibration = prediction_rows(days[calibration_start:start - HORIZON - 1], panel, labels)
        test = prediction_rows(test_days, panel, labels)
        # Predictions at the end of the sample still enter the trade simulator.
        test_unlabeled = [(d, b) for d in test_days for b in panel[d].values()
                          if b.basket_size >= MIN_BASKET]
        xgb_codes.update(boosted(train, calibration, test_unlabeled, labels, baseline))
        nss, fitted = nss_signals(test_days, panel)
        nss_codes.update(nss)
        covered = 0
        fold_errors = {weight: [] for weight in WEIGHTS}
        for day in test_days:
            error_start = len(fold_errors[0])
            for bond in panel[day].values():
                if bond.basket_size < MIN_BASKET or bond.calc_primary is None:
                    continue
                current, fixed = compute_discount_rate(bond.key_rate, bond.rating)
                estimate = premiums.get(bond.rating, fixed)
                covered += bond.rating in premiums
                for weight in WEIGHTS:
                    if weight and estimate != fixed:
                        value = compute_all_valuations(bond.coupon_annual, bond.nominal_rub,
                                                      bond.years_to_maturity, bond.coupon_frequency,
                                                      current + weight * (estimate - fixed))["calc_primary"]
                    else:
                        value = bond.calc_primary
                    fold_errors[weight].append(abs(value - bond.market_price_rub))
                    if weight == 1:
                        candidate = type(bond)(**vars(bond))
                        candidate.calc_primary = value
                        candidate.delta_price = abs(value / bond.market_price_rub - 1) * 100
                        h1_codes[day, bond.secid] = _classify_anomaly(candidate, bond.rating, bond.ytm_percent)
            day_errors = [fold_errors[w][error_start:] for w in (0, 1)]
            daily["H1"].append([value for errors in day_errors for value in (sum(errors), len(errors))])
        for weight in WEIGHTS:
            sensitivity[weight].extend(fold_errors[weight])
        keys = [(d, b.secid) for d, b in test]
        by_day = defaultdict(list)
        for key in keys:
            by_day[key[0]].append(key)
        nss_day_codes = baseline | nss
        for day in test_days:
            day_keys = by_day[day]
            negatives = [key for key in day_keys if not labels[key]]
            daily["H2"].append([value for codes in (baseline, xgb_codes)
                                for value in (sum(bool(codes.get(key)) for key in negatives), len(negatives))])
            base_selected = [key for key in day_keys if baseline[key]]
            nss_selected = [key for key in day_keys if nss_day_codes[key]]
            daily["H3"].append([value for selected in (base_selected, nss_selected)
                                for value in (sum(labels[key] for key in selected), len(selected))])
        observations.extend(keys)
        fold_rows.append(dict(start=test_days[0], end=test_days[-1], pca_issues=n_issues,
                              train_r2_cs=r2, premium_ratings=",".join(sorted(premiums)),
                              premium_rows=covered, nss_baskets=fitted,
                              mae_baseline=mean(fold_errors[0]), mae_rppca=mean(fold_errors[1]),
                              baseline_fpr=quality(keys, labels, baseline)["fpr"],
                              xgb_fpr=quality(keys, labels, xgb_codes)["fpr"],
                              baseline_hit=quality(keys, labels, baseline)["hit_rate"],
                              nss_hit=quality(keys, labels, baseline | nss)["hit_rate"]))
        print(f"Finished {test_days[0]}–{test_days[-1]}", flush=True)

    oos_start = splits[0][1]
    oos_days = set(days[oos_start:])
    portfolios = {}
    full_period_portfolios = {}
    for name, changes in (("baseline", {}), ("H1", h1_codes), ("H2", xgb_codes), ("H3", nss_codes)):
        for start_index, summary in ((oos_start, portfolios), (0, full_period_portfolios)):
            for day, snapshot in panel.items():
                for isin, bond in snapshot.items():
                    key = day, isin
                    if day in oos_days:
                        bond.anomaly_code = changes.get(key, baseline[key])
                    else:
                        bond.anomaly_code = baseline[key] if start_index == 0 else None
            nav, _, entries, _ = portfolio(days, panel, events)
            levels = {row["date"][:4]: row["twr_nav"] for row in nav[start_index:]}
            annual_twr = {year: end / start - 1 for (year, end), start in
                          zip(levels.items(), [1, *list(levels.values())[:-1]], strict=True)}
            summary[name] = dict(total_twr=nav[-1]["twr_nav"] - 1, trades=len(entries),
                                 annual_twr=annual_twr)
    report = dict(test_period=[days[oos_start], days[-1]], folds=len(splits),
                  sensitivity=[dict(weight=w, mae=mean(errors),
                                    relative_improvement=1 - mean(errors) / mean(sensitivity[0]))
                               for w, errors in sensitivity.items()],
                  H2=dict(baseline=quality(observations, labels, baseline),
                          treatment=quality(observations, labels, xgb_codes)),
                  H3=dict(baseline=quality(observations, labels, baseline),
                          treatment=quality(observations, labels, baseline | nss_codes)),
                  H4=h4_audit(args.default_workbook), portfolios=portfolios,
                  full_period_portfolios=full_period_portfolios,
                  historical_inference=historical_tests(daily),
                  significance=replication_tests(args.independent_replications))
    OUTPUT.mkdir(parents=True, exist_ok=True)
    write_csv(OUTPUT / "folds.csv", fold_rows)
    (OUTPUT / "results.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()

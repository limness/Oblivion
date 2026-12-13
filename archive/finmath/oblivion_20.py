"""Research credit-spread estimators without altering the canonical baseline."""

import argparse
import json
from bisect import bisect_left, bisect_right
from collections import defaultdict
from pathlib import Path

import numpy as np
from scipy.stats import norm
from sklearn.decomposition import PCA
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.kernel_approximation import Nystroem
from sklearn.linear_model import (
    BayesianRidge,
    ElasticNet,
    HuberRegressor,
    LinearRegression,
    QuantileRegressor,
    Ridge,
)
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import SplineTransformer, StandardScaler
from threadpoolctl import threadpool_limits

from experiments.finmath.core.baseline import key_rate_portfolio, write_csv
from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.core.half_index_hold import DATA, SOURCE, load_panel
from experiments.finmath.hypotheses.math_validation import OUT as MATH
from experiments.finmath.hypotheses.math_validation import (
    dcf,
    flag,
    historical_calibration,
    monthly_nav,
    portfolio_metrics,
    price_inputs,
    ridge_features,
    spread_from_price,
)
from experiments.finmath.core.index_baseline import MIN_BASKET
from experiments.finmath.core.research_hold import forward_labels, quality
from experiments.finmath.core.risky_baseline import FEE, simulate

OUT = SOURCE / "oblivion_20"
CAPITAL = 1_000_000
SEED = 42
FACTORIES = {
    "Huber": lambda: make_pipeline(
        StandardScaler(), HuberRegressor(epsilon=1.35, alpha=0.01, max_iter=500)
    ),
    "ElasticNet": lambda: make_pipeline(
        StandardScaler(), ElasticNet(alpha=0.0005, l1_ratio=0.5)
    ),
    "GAM": lambda: make_pipeline(
        SplineTransformer(n_knots=4, degree=2), Ridge(alpha=1.0)
    ),
    "Quantile": lambda: make_pipeline(
        StandardScaler(), QuantileRegressor(quantile=0.5, alpha=0.0005, solver="highs")
    ),
    "BayesianRidge": lambda: make_pipeline(StandardScaler(), BayesianRidge()),
    "PCR": lambda: make_pipeline(
        StandardScaler(), PCA(n_components=3), LinearRegression()
    ),
    "Kernel": lambda: make_pipeline(
        StandardScaler(),
        Nystroem(gamma=0.12, n_components=40, random_state=SEED),
        Ridge(alpha=1.0),
    ),
    "Boosting": lambda: HistGradientBoostingRegressor(
        max_iter=100,
        max_leaf_nodes=7,
        min_samples_leaf=25,
        l2_regularization=1.0,
        random_state=SEED,
    ),
    "RandomForest": lambda: RandomForestRegressor(
        n_estimators=80, max_depth=4, min_samples_leaf=15, n_jobs=1, random_state=SEED
    ),
}
METHODS = (*FACTORIES, "Kalman")


def observations(records, curves):
    dates = sorted(curves)
    inputs, features, spreads = {}, {}, {}
    for key, bond in records.items():
        i = bisect_left(dates, key[0]) - 1
        if i < 0 or bond.calc_primary is None:
            continue
        spot = curves[dates[i]]
        original = price_inputs(bond, spot)
        # Standardized features remain observable by the signal date.
        inputs[key], features[key] = original, ridge_features(bond, spot)
        spread = spread_from_price(original, bond.market_price_rub)
        if spread is not None:
            spreads[key] = spread
    return inputs, features, spreads


def fit_forecasts(name, target, sample, inputs, features, spreads):
    by_issue = defaultdict(list)
    for key in target:
        by_issue[key[1]].append(key)
    forecasts = {}
    for isin, rows in by_issue.items():
        other = [key for key in sample if key[1] != isin]
        model = FACTORIES[name]()
        model.fit([features[key] for key in other], [spreads[key] for key in other])
        for key, spread in zip(
            rows, model.predict([features[key] for key in rows]), strict=True
        ):
            forecasts[key] = dcf(inputs[key], float(np.clip(spread, -0.15, 0.75)))
    return forecasts


def kalman_forecasts(target, sample, inputs, spreads, records):
    by_day, by_issue = defaultdict(list), defaultdict(list)
    for key in sorted(set(sample) | (set(target) & spreads.keys())):
        by_day[key[0]].append((key[1], records[key].rating_group, spreads[key]))
    for key in target:
        by_issue[key[1]].append(key)
    result = {}
    for isin, rows in by_issue.items():
        own = {key[0]: key for key in rows}
        training_peers = [spreads[k] for k in sample if k[1] != isin]
        fallback = float(np.median(training_peers))
        states = {}
        for day in sorted(by_day.keys() | own.keys()):
            if day in own:
                key = own[day]
                group = records[key].rating_group
                state = states.get(group, (fallback, 0.0004))[0]
                result[key] = dcf(inputs[key], state)
            # Update after the day's prediction, and never use this issue's own spreads.
            obs = defaultdict(list)
            for other, group, spread in by_day[day]:
                if other != isin:
                    obs[group].append(spread)
            for group, values in obs.items():
                prior, variance = states.get(group, (fallback, 0.0004))
                variance += 0.000001
                gain = variance / (variance + 0.0004 / len(values))
                states[group] = (
                    prior + gain * (float(np.median(values)) - prior),
                    (1 - gain) * variance,
                )
    return result


def error_metrics(actual, value):
    residual = value - actual
    tss = float(np.sum((actual - np.mean(actual)) ** 2))
    return dict(
        mae=float(np.mean(np.abs(residual))),
        rmse=float(np.sqrt(np.mean(residual**2))),
        r2=1 - float(residual @ residual) / tss if tss else None,
    )


def position_metrics(nav, marks, panel, issuers, orders, events, vim_levels):
    weights = defaultdict(float)
    average_duration = duration_days = coverage_numerator = coverage_denominator = (
        concentration
    ) = 0.0
    group_latest = {}
    for row in nav:
        day = row["date"]
        held = marks[day]
        for isin, bond in panel[day].items():
            if isin in held:
                group_latest[isin] = (
                    bond.rating_group or "unrated",
                    bond.duration_years,
                )
        total = sum(held.values())
        if not total:
            continue
        by_issuer = defaultdict(float)
        for isin, value in held.items():
            weights[group_latest.get(isin, ("unrated", None))[0]] += value / total
            if isin in issuers:
                by_issuer[issuers[isin]] += value / total
                coverage_numerator += value
            coverage_denominator += value
        concentration = max(concentration, max(by_issuer.values(), default=0.0))
        known_durations = [
            (value, group_latest.get(isin, ("", None))[1])
            for isin, value in held.items()
        ]
        weighted = [
            (value, duration)
            for value, duration in known_durations
            if duration is not None
        ]
        if weighted:
            average_duration += sum(v * d for v, d in weighted) / sum(
                v for v, _ in weighted
            )
            duration_days += 1
    completed, open_marked = [], []
    days = [r["date"] for r in nav]
    day_index = {day: i for i, day in enumerate(days)}
    for order in orders:
        day, isin = order["date"], order["isin"]
        unit = order["notional_rub"] / panel[day][isin].dirty_price_rub
        cost = order["notional_rub"] + order["fee_rub"]
        wealth = 0.0
        end = days[-1]
        mature = False
        for future in days[day_index[day] + 1 :]:
            flows = events.get(future, {}).get(isin, ())
            wealth += unit * sum(
                amount for kind, amount in flows if kind in {"coupons", "amortizations"}
            )
            if any(kind in {"maturity", "default"} for kind, _ in flows):
                end, mature = future, True
                break
        if not mature:
            # All units of one issue share the same end mark; reconstruct its quote per unit.
            latest = next(
                (
                    panel[d][isin].dirty_price_rub
                    for d in reversed(days[day_index[day] :])
                    if isin in panel[d]
                ),
                None,
            )
            if latest is not None:
                wealth += unit * latest
        total_return = wealth / cost - 1
        excess = wealth / cost - vim_levels[end] / vim_levels[day]
        (completed if mature else open_marked).append((total_return, excess))
    count = sum(weights.values())
    return dict(
        mean_duration_years=average_duration / duration_days if duration_days else None,
        known_issuer_value_coverage=coverage_numerator / coverage_denominator
        if coverage_denominator
        else None,
        peak_known_issuer_share_of_bonds=concentration if coverage_numerator else None,
        rating_weights={k: v / count for k, v in weights.items()} if count else {},
        completed_lots=len(completed),
        open_lots=len(open_marked),
        completed_mean_return=float(np.mean(completed, axis=0)[0])
        if completed
        else None,
        completed_mean_excess=float(np.mean(completed, axis=0)[1])
        if completed
        else None,
        open_marked_mean_return=float(np.mean(open_marked, axis=0)[0])
        if open_marked
        else None,
        open_marked_mean_excess=float(np.mean(open_marked, axis=0)[1])
        if open_marked
        else None,
    )


def inference(keys, actual, baseline, forecast, navs):
    day_rows = defaultdict(list)
    for i, key in enumerate(keys):
        day_rows[key[0]].append(i)
    rng = np.random.default_rng(SEED)
    hypothesis = {}
    baseline_error = np.abs(baseline - actual)
    base_nav = np.array(navs["Oblivion_Base"])
    base_logs = np.diff(np.log(base_nav))
    for name in METHODS:
        error = np.abs(forecast[name] - actual)
        delta = error - baseline_error
        daily = np.asarray([[delta[idx].sum(), len(idx)] for idx in day_rows.values()])
        path = np.array(navs[name])
        portfolio_gap = np.diff(np.log(path)) - base_logs
        effect = float(delta.mean())
        tests = {}
        for size in (20, 40, 60):
            n = len(daily)
            starts = rng.integers(0, n, size=(4999, (n + size - 1) // size))
            indices = ((starts[:, :, None] + np.arange(size)) % n).reshape(4999, -1)[
                :, :n
            ]
            sampled = daily[indices].sum(axis=1)
            estimates = sampled[:, 0] / sampled[:, 1]
            price_p = (1 + np.count_nonzero(estimates - effect <= effect)) / 5000
            mean = portfolio_gap.mean()
            centered = portfolio_gap - mean
            m = len(centered)
            variance = centered @ centered / m
            for lag in range(1, size):
                variance += (
                    2 * (1 - lag / size) * (centered[lag:] @ centered[:-lag]) / m
                )
            se = np.sqrt(max(0, variance) / m)
            stat = mean / se if se else 0.0
            portfolio_p = float(norm.sf(stat)) if se else 1.0
            twr = float(path[-1] / path[0] - base_nav[-1] / base_nav[0])
            p_effect = float(mean * m)
            lo, hi = (mean - 1.96 * se) * m, (mean + 1.96 * se) * m
            scale = base_nav[-1] / base_nav[0]
            tests[str(size)] = dict(
                mae=dict(
                    effect=effect,
                    relative_effect=effect / float(baseline_error.mean()),
                    statistic=effect,
                    ci95=np.quantile(estimates, [0.025, 0.975]).tolist(),
                    p=price_p,
                ),
                portfolio=dict(
                    effect=twr,
                    log_effect=p_effect,
                    statistic=float(stat),
                    ci95=[float(scale * np.expm1(lo)), float(scale * np.expm1(hi))],
                    p=portfolio_p,
                ),
            )
        hypothesis[name] = tests
    for size in ("20", "40", "60"):
        ordered = sorted(
            (
                x[size][kind]
                for x in hypothesis.values()
                for kind in ("mae", "portfolio")
            ),
            key=lambda row: row["p"],
        )
        corrected = 0.0
        for rank, record in enumerate(ordered):
            corrected = max(corrected, min(1.0, (len(ordered) - rank) * record["p"]))
            record["p_holm"] = corrected
            record["decision"] = "REJECT H0" if corrected < 0.05 else "DO NOT REJECT H0"
    return hypothesis


def load_issuers(workbook):
    result = {
        r["isin"]: r["issuer"]
        for r in read_table(Path(__file__).with_name("risky_issuers.csv"))
    }
    if workbook:
        from openpyxl import load_workbook

        with workbook.open("rb") as source:
            book = load_workbook(source, read_only=True, data_only=True)
            data = book.active.values
            names = next(data)
            i, j = names.index("ISIN"), names.index("Эмитент")
            for row in data:
                if row[i] and row[j]:
                    result[str(row[i]).strip()] = str(row[j]).strip()
            book.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issuer-workbook", type=Path)
    args = parser.parse_args()
    OUT.mkdir(exist_ok=True)
    raw, _, _, _, _, days, panel, events = load_panel()
    early = json.loads((DATA / "finmath_market_2018_2022/source.json").read_text())
    train_records = historical_calibration({**early["rates"], **raw["rates"]})
    test_records = {
        (d, isin): bond
        for d in days
        for isin, bond in panel[d].items()
        if bond.basket_size >= MIN_BASKET
    }
    records = {**train_records, **test_records}
    curves = {
        **json.loads((MATH / "pre_2022/ofz_spot.json").read_text()),
        **json.loads((MATH / "ofz_spot.json").read_text()),
    }
    inputs, features, spreads = observations(records, curves)
    train = sorted(set(train_records) & spreads.keys())
    test = sorted(set(test_records) & inputs.keys())
    dates = sorted({d for d, _ in train})
    split = dates[int(0.7 * len(dates))]
    subtrain = [k for k in train if k[0] < split]
    valid = [k for k in train if k[0] >= split]
    actual = np.asarray([test_records[k].market_price_rub for k in test])
    actual_base = np.asarray([test_records[k].calc_primary for k in test])
    val_actual = np.asarray([train_records[k].market_price_rub for k in valid])
    forecasts, validation = {}, {}
    with threadpool_limits(limits=1):
        for name in METHODS:
            if name == "Kalman":
                v = kalman_forecasts(valid, subtrain, inputs, spreads, records)
                estimate = kalman_forecasts(test, train, inputs, spreads, records)
            else:
                v = fit_forecasts(name, valid, subtrain, inputs, features, spreads)
                estimate = fit_forecasts(name, test, train, inputs, features, spreads)
            validation[name] = error_metrics(
                val_actual, np.asarray([v[k] for k in valid])
            )
            forecasts[name] = np.asarray([estimate[k] for k in test])
            print(name, "validation MAE", validation[name]["mae"], flush=True)
    chosen = sorted(METHODS, key=lambda n: validation[n]["mae"])[:2]
    forecasts["Oblivion_2_candidate"] = (
        forecasts[chosen[0]] + forecasts[chosen[1]]
    ) / 2
    print("Selected on 2021 validation", chosen, flush=True)

    closes = {
        r["date"]: float(r["close"])
        for r in read_table(DATA / "finmath_market_benchmarks/lqdt_nav.csv")
    }
    close_dates = sorted(closes)
    marks = [closes[close_dates[bisect_right(close_dates, d) - 1]] for d in days]
    vim = np.asarray(marks) / marks[0]
    vim_levels = dict(zip(days, vim, strict=True))
    vim_returns = dict(zip(days, [0.0, *(vim[1:] / vim[:-1] - 1)], strict=True))
    riskfree = np.asarray([r["nav"] for r in key_rate_portfolio(days, raw["rates"])])
    ref = np.asarray(
        monthly_nav([dict(date=d, value=v) for d, v in zip(days, vim)], "value")
    )
    excess = forward_labels(days, panel, events, excess_returns=True)
    labels = {k: int(v > 0) for k, v in excess.items()}
    keys = sorted(test_records.keys() & labels.keys())
    issuers = load_issuers(args.issuer_workbook)
    configs, trajectories = {}, {}

    def replay(estimated=None, capital=CAPITAL, fee=FEE, detail=True):
        change = (
            dict(zip(test, estimated, strict=True)) if estimated is not None else {}
        )
        codes = {
            k: flag(b, change.get(k, b.calc_primary), b.delta_curve_zscore, 2.0)
            for k, b in test_records.items()
        }
        for day in days:
            for isin, bond in panel[day].items():
                bond.anomaly_code = (
                    "combined" if codes.get((day, isin), False) else None
                )
        orders, positions = [], {}
        nav, _ = simulate(
            days,
            panel,
            events,
            False,
            cash_fraction=0.01,
            starting_cash=capital,
            cash_returns=vim_returns,
            decisions=orders,
            fraction_of_nav=True,
            execution_sessions=closes,
            marked_positions=positions if detail else None,
            execution_fee=fee,
        )
        performance = portfolio_metrics(nav, orders, ref, riskfree)
        performance["profit_rub"] = float(nav[-1]["nav"] - capital)
        dd = performance["max_drawdown"]
        performance["calmar"] = performance["cagr"] / -dd if dd else None
        performance["volatility"] = float(
            np.std(np.diff(np.log([r["nav"] for r in nav])), ddof=1) * np.sqrt(252)
        )
        if not detail:
            return performance
        signals = quality(keys, labels, codes)
        selected = [k for k in keys if codes.get(k)]
        signals["mean_forward_excess"] = (
            float(np.mean([excess[k] for k in selected])) if selected else None
        )
        result = dict(
            portfolio=performance,
            signal=signals,
            positions=position_metrics(
                nav, positions, panel, issuers, orders, events, vim_levels
            ),
        )
        return result, [r["nav"] for r in nav]

    configs["Oblivion_Base"], trajectories["Oblivion_Base"] = replay()
    frozen = read_table(SOURCE / "vim_funded_1pct_min_anomalies_2_nav.csv")
    if len(frozen) != len(days) or not np.allclose(
        [float(r["nav"]) for r in frozen], trajectories["Oblivion_Base"], rtol=1e-12
    ):
        raise ValueError("Frozen base differs from replay")
    configs["Oblivion_Base"]["price"] = error_metrics(actual, actual_base)
    for name, estimate in forecasts.items():
        configs[name], trajectories[name] = replay(estimate)
        configs[name]["price"] = error_metrics(actual, estimate)
    print("Main portfolio comparisons complete", flush=True)

    # Sensitivity is diagnostic. No test-period values reselect the validation winner.
    mixture = forecasts["Oblivion_2_candidate"]
    sensitivity = dict(
        weight=[], finalists_weight={}, budgets=[], fees=[], training_window=[]
    )
    for name in (*chosen, "Oblivion_2_candidate"):
        estimates = []
        for weight in (0.0, 0.25, 0.50, 0.75, 1.0):
            estimate = actual_base + weight * (forecasts[name] - actual_base)
            estimates.append(
                dict(
                    weight=weight,
                    model=error_metrics(actual, estimate),
                    portfolio=replay(estimate, detail=False),
                )
            )
        if name == "Oblivion_2_candidate":
            sensitivity["weight"] = estimates
        else:
            sensitivity["finalists_weight"][name] = estimates
    for capital in (500_000, 1_000_000, 2_000_000):
        sensitivity["budgets"].append(
            dict(
                capital=capital,
                portfolio=replay(mixture, capital=capital, detail=False),
            )
        )
    for fee in (0.0, 0.001, 0.003):
        sensitivity["fees"].append(
            dict(fee=fee, portfolio=replay(mixture, fee=fee, detail=False))
        )
    with threadpool_limits(limits=1):
        for month in ("2021-01", "2021-04", "2021-07"):
            eligible = [k for k in train if k[0] >= month]
            parts = []
            for name in chosen:
                method = kalman_forecasts if name == "Kalman" else fit_forecasts
                estimate = (
                    method(test, eligible, inputs, spreads, records)
                    if name == "Kalman"
                    else method(name, test, eligible, inputs, features, spreads)
                )
                parts.append(np.asarray([estimate[k] for k in test]))
            combined = (parts[0] + parts[1]) / 2
            sensitivity["training_window"].append(
                dict(
                    from_month=month,
                    price=error_metrics(actual, combined),
                    portfolio=replay(combined, detail=False),
                )
            )

    previous = read_table(MATH / "pre_2022/trajectories.csv")
    if [r["date"] for r in previous] != days:
        raise ValueError("Earlier experiments use a different calendar")
    for name in (
        "nss_rating",
        "ofz_ridge",
        "ofz_fixed",
        "RUCBTRNS",
        "RUCBTRAAANS",
        "RUCBTRAANS",
        "RUCBTRANS",
        "Sber_scenario",
    ):
        trajectories[name] = [float(r[name]) for r in previous]
    trajectories["LQDT"] = (CAPITAL * vim).tolist()
    trajectories["key_rate"] = (CAPITAL * riskfree).tolist()
    # Rating index mix follows the original portfolio, with the remaining weight in LQDT.
    mixed = [CAPITAL]
    # Compute exposure weights from the same frozen bond holdings on prior close.
    for day in days:
        for isin, bond in panel[day].items():
            bond.anomaly_code = (
                "combined"
                if (day, isin) in test_records
                and flag(bond, bond.calc_primary, bond.delta_curve_zscore, 2.0)
                else None
            )
    positions = {}
    base_rows, _ = simulate(
        days,
        panel,
        events,
        False,
        cash_fraction=0.01,
        starting_cash=CAPITAL,
        cash_returns=vim_returns,
        fraction_of_nav=True,
        marked_positions=positions,
    )
    from experiments.finmath.core.index_baseline import RATING_FILES, rating_history
    from experiments.finmath.core.portfolio_index_mix import INDEXES, weights

    history = rating_history(*RATING_FILES, SOURCE / "acra_issue_ratings.csv")
    for i, day in enumerate(days[:-1]):
        w = weights(day, positions[day], base_rows[i]["nav"], history)
        change = w["cash"] * vim_returns[days[i + 1]]
        for group, ticker in (*INDEXES.items(), ("unmapped", "RUCBTRNS")):
            level = trajectories.get(ticker, trajectories["RUCBTRNS"])
            change += w[group] * (level[i + 1] / level[i] - 1)
        mixed.append(mixed[-1] * (1 + change))
    trajectories["rating_mix"] = mixed
    tests = inference(test, actual, actual_base, forecasts, trajectories)
    benchmarks = {}
    for name in trajectories.keys() - configs.keys():
        levels = trajectories[name]
        report_rows = [
            dict(date=day, nav=v, cash=v) for day, v in zip(days, levels, strict=True)
        ]
        result = portfolio_metrics(report_rows, [], ref, riskfree)
        result.pop("capital_utilization")
        result.pop("purchases")
        result["volatility"] = float(
            np.std(np.diff(np.log(levels)), ddof=1) * np.sqrt(252)
        )
        dd = result["max_drawdown"]
        result["calmar"] = result["cagr"] / -dd if dd else None
        benchmarks[name] = result
    report = dict(
        train=dict(
            rows=len(train),
            issues=len({k[1] for k in train}),
            validation_start=split,
            validation_rows=len(valid),
        ),
        test_period=[days[0], days[-1]],
        price_rows=len(test),
        selected_on_validation=chosen,
        validation=validation,
        configurations=configs,
        benchmarks=benchmarks,
        sensitivity=sensitivity,
        exploratory_tests=tests,
        formal_status="TEST NOT VALID / NOT PERFORMED",
        independent_replications=0,
        final_unseen_comparison="not_performed_missing_rated_universe",
    )
    write_csv(
        OUT / "trajectories.csv",
        [
            dict(date=day, **{n: v[i] for n, v in trajectories.items()})
            for i, day in enumerate(days)
        ],
    )
    (OUT / "results.json").write_text(
        json.dumps(report, indent=2, allow_nan=False) + "\n"
    )


if __name__ == "__main__":
    main()

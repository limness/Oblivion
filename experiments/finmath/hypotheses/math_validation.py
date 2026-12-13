"""Frozen 2022 calibration and 2023–2024 comparisons of NSS and dynamic DCF."""

import argparse
import json
import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date
from pathlib import Path
from statistics import median
from types import SimpleNamespace

import numpy as np
from scipy.optimize import brentq
from scipy.stats import norm
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from app.config import PRICE_ANOMALY_BY_RATING, YIELD_ANOMALY_BY_RATING
from app.utils import get_risk_premium, maturity_to_group, rating_to_group
from experiments.finmath.core.baseline import key_rate_portfolio, write_csv
from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.core.half_index_hold import DATA, SOURCE, load_panel
from experiments.finmath.core.index_baseline import MIN_BASKET, RATING_FILES, rating_history
from experiments.finmath.core.research_hold import forward_labels, quality
from experiments.finmath.core.risky_baseline import (
    DEFAULTS,
    UNVERIFIED,
    risky_bond,
    simulate,
)

OUT = SOURCE / "math_experiments"
TENORS = [0.25, 0.5, 0.75, 1, 2, 3, 5, 7, 10, 15, 20, 30]
DECAYS = [(a, b) for a in (0.5, 1.0, 2.0) for b in (3.0, 5.0, 8.0)]
THRESHOLDS = (1.0, 1.5, 2.0, 2.5, 3.0)
LAMBDAS = (0.01, 0.1, 1.0, 10.0, 100.0)
H1 = ("quadratic_basket", "quadratic_rating", "ns_rating", "nss_rating")
H2 = ("key_fixed", "ofz_fixed", "ofz_median", "ofz_ridge")
START = "2023-01-03"
CAPITAL = 1_000_000


def import_ofz(source, target=None):
    curves = {}
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", source.read_text(), re.S | re.I):
        cells = [
            re.sub("<[^>]+>", "", x).strip()
            for x in re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S | re.I)
        ]
        if len(cells) == 13 and re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", cells[0]):
            d, m, y = cells[0].split(".")
            curves[f"{y}-{m}-{d}"] = [
                float(x.replace(",", ".")) / 100 for x in cells[1:]
            ]
    if not curves:
        raise ValueError("No OFZ curves in the Bank of Russia HTML archive")
    (target or OUT / "ofz_spot.json").write_text(json.dumps(curves, indent=2) + "\n")


def historical_calibration(rates):
    history = rating_history(*RATING_FILES, SOURCE / "acra_issue_ratings.csv")
    schedule = defaultdict(set)
    paths = (DATA / "finmath_historical_eqob", DATA / "finmath_historical_source")
    for path in paths:
        for row in read_table(path / "cashflows.csv"):
            if row["event"] == "coupons":
                schedule[row["isin"]].add(row["payment_date"])
    rates_days = sorted(rates)
    output = {}
    for path in paths:
        for row in read_table(path / "daily_prices.csv"):
            day, isin = row["TRADEDATE"], row["isin"]
            if (
                not "2021" <= day < "2022"
                or isin in UNVERIFIED
                or isin not in history
                or day >= DEFAULTS.get(isin, ("9999", ""))[0]
                or not row["DURATION"]
                or float(row["DURATION"]) < 365.25
            ):
                continue
            dates, actions = history[isin]
            i = bisect_left(dates, day) - 1
            rating = actions[dates[i]] if i >= 0 else None
            paid_schedule = [d for d in schedule[isin] if d <= day]
            group = rating_to_group(rating)
            if group not in ("AAA", "AA", "A"):
                continue
            if len(paid_schedule) < 2:
                maturity = (
                    date.fromisoformat(row["MATDATE"]) - date.fromisoformat(day)
                ).days / 365.25
                output[day, isin] = SimpleNamespace(
                    secid=isin,
                    rating_group=group,
                    maturity_group=maturity_to_group(maturity),
                    duration_years=float(row["DURATION"]) / 365.25,
                    ytm_percent=float(row["YIELDCLOSE"]) if row["YIELDCLOSE"] else None,
                    calc_primary=None,
                )
                continue
            rate = rates[rates_days[bisect_right(rates_days, day) - 1]]
            bond = risky_bond(row, rate, paid_schedule, rating)
            if bond.market_price_rub <= 0 or bond.years_to_maturity <= 0:
                continue
            dates_paid = sorted(date.fromisoformat(d) for d in paid_schedule)
            frequency = round(
                365.25
                / median((b - a).days for a, b in zip(dates_paid, dates_paid[1:]))
            )
            if frequency < 1:
                continue
            bond.coupon_frequency = frequency
            bond.coupon_annual = float(row["COUPONVALUE"] or 0) * frequency
            bond.key_rate = rate
            output[day, isin] = bond
    return output


def design(duration, decay):
    if decay is None:
        x = (duration - duration.mean()) / max(duration.std(), 0.01)
        return np.column_stack((np.ones(len(x)), x, x * x))
    first = duration / decay[0]
    slope = -np.expm1(-first) / first
    terms = [np.ones(len(first)), slope, slope - np.exp(-first)]
    if len(decay) == 2:
        second = duration / decay[1]
        terms.append(-np.expm1(-second) / second - np.exp(-second))
    return np.column_stack(terms)


def curve_predictions(groups, decay):
    predictions = {}
    for day, bonds in groups:
        if len(bonds) < (7 if decay and len(decay) == 2 else 5):
            continue
        x = design(np.array([b.duration_years for b in bonds]), decay)
        y = np.array([b.ytm_percent for b in bonds])
        u, s, _ = np.linalg.svd(x, full_matrices=False)
        if s[-1] <= 0 or s[0] / s[-1] > 1e5:
            continue
        leverage = (u**2).sum(axis=1)
        full_residual = y - u @ (u.T @ y)
        sse = full_residual @ full_residual
        for i, bond in enumerate(bonds):
            adjustment = 1 - leverage[i]
            if adjustment < 0.01:
                continue
            residual = full_residual[i] / adjustment
            variance = max(0.0, sse - full_residual[i] ** 2 / adjustment) / (len(y) - 1)
            predictions[day, bond.secid] = (
                float(y[i] - residual),
                float(residual / np.sqrt(variance)) if variance > 1e-10 else 0.0,
            )
    return predictions


def metrics(errors):
    v = np.asarray(list(errors), dtype=float)
    return dict(
        rows=len(v), mae=float(np.abs(v).mean()), rmse=float(np.sqrt((v * v).mean()))
    )


def curve_experiment(records, training, testing):
    pools = defaultdict(list)
    baskets = defaultdict(list)
    for (day, _), bond in records.items():
        if bond.ytm_percent is not None and 0.5 < bond.ytm_percent <= 40:
            pools[day, bond.rating_group].append(bond)
            baskets[day, bond.rating_group, bond.maturity_group].append(bond)
    pooled = [(k[0], v) for k, v in pools.items()]
    bank = {pair: curve_predictions(pooled, pair) for pair in DECAYS + [(1.0,)]}
    supported = [pair for pair in DECAYS if training & bank[pair].keys()]
    if not supported:
        raise ValueError("No candidate NSS decay pair has a valid pre-test fit")
    train_common = sorted(
        training & set.intersection(*(set(bank[pair]) for pair in supported + [(1.0,)]))
    )
    if not train_common:
        raise ValueError(
            "No common pre-test observations support calibration of the NSS decay grid"
        )

    def measured(pred, keys):
        return metrics(pred[k][0] - records[k].ytm_percent for k in keys)

    best = min(supported, key=lambda pair: measured(bank[pair], train_common)["mae"])
    # The single NS decay is held fixed at one year for interpretability.
    configs = {
        H1[0]: curve_predictions([(k[0], v) for k, v in baskets.items()], None),
        H1[1]: curve_predictions(pooled, None),
        H1[2]: bank[(1.0,)],
        H1[3]: bank[best],
    }
    matched = sorted(testing & set.intersection(*(set(v) for v in configs.values())))
    primary = sorted(testing & configs[H1[1]].keys() & configs[H1[3]].keys())
    surface_support = sorted(
        testing & set.intersection(*(set(bank[p]) for p in supported))
    )
    sensitivity = [
        dict(
            decay=list(p),
            train=measured(bank[p], train_common),
            test=measured(bank[p], surface_support),
        )
        if p in supported
        else dict(decay=list(p), train=None, test=None, reason="no valid training fit")
        for p in DECAYS
    ]
    sensitivity.sort(key=lambda row: row["train"] is None)
    return (
        configs,
        best,
        {n: measured(p, matched) for n, p in configs.items()},
        primary,
        sensitivity,
    )


def price_inputs(bond, spot):
    periods = max(1, round(bond.years_to_maturity * bond.coupon_frequency))
    times = np.arange(1, periods + 1) / bond.coupon_frequency
    amounts = np.full(periods, bond.coupon_annual / bond.coupon_frequency)
    amounts[-1] += bond.nominal_rub
    return amounts, times, np.interp(times, TENORS, spot), bond.coupon_frequency


def dcf(inputs, spread):
    amounts, times, spot, frequency = inputs
    rate = np.maximum(spot + spread, -0.95)
    return float(np.sum(amounts / (1 + rate / frequency) ** (times * frequency)))


def spread_from_price(inputs, target):
    low, high = -0.20, 1.0
    if dcf(inputs, low) < target or dcf(inputs, high) > target:
        return None
    return float(brentq(lambda x: dcf(inputs, x) - target, low, high))


def ridge_features(bond, spot):
    return [
        bond.years_to_maturity,
        bond.coupon_annual / bond.nominal_rub,
        spot[3],
        spot[8] - spot[3],
        bond.key_rate,
        *(float(bond.rating_group == group) for group in ("AAA", "AA", "A")),
    ]


def price_experiment(records, training, testing, curves):
    dates = sorted(curves)
    inputs, spreads, features, peers = {}, {}, {}, defaultdict(dict)
    for key, bond in records.items():
        day, isin = key
        # The previous published curve avoids any ambiguity about close-time availability.
        idx = bisect_left(dates, day) - 1
        if idx < 0 or bond.calc_primary is None:
            continue
        spot = curves[dates[idx]]
        inputs[key] = price_inputs(bond, spot)
        features[key] = ridge_features(bond, spot)
        sp = spread_from_price(inputs[key], bond.market_price_rub)
        if sp is not None:
            spreads[key] = sp
            peers[day, bond.rating_group, bond.maturity_group][isin] = sp
    train_dates = sorted({d for d, _ in training})
    validation_start = train_dates[int(0.7 * len(train_dates))]
    train = sorted(training & spreads.keys())
    validation = [k for k in train if k[0] >= validation_start]
    test = sorted(testing & inputs.keys())

    def ridge(alpha, targets, sample):
        by_issue = defaultdict(list)
        for key in targets:
            by_issue[key[1]].append(key)
        forecast = {}
        for isin, own in by_issue.items():
            peers_only = [k for k in sample if k[1] != isin]
            model = make_pipeline(StandardScaler(), Ridge(alpha=alpha))
            model.fit(
                [features[k] for k in peers_only], [spreads[k] for k in peers_only]
            )
            for key, premium in zip(
                own, model.predict([features[k] for k in own]), strict=True
            ):
                forecast[key] = dcf(inputs[key], float(premium))
        return forecast

    validation_errors = {}
    for alpha in LAMBDAS:
        fitted = ridge(alpha, validation, [k for k in train if k[0] < validation_start])
        validation_errors[alpha] = metrics(
            fitted[k] - records[k].market_price_rub for k in validation
        )
    chosen = min(LAMBDAS, key=lambda a: validation_errors[a]["mae"])
    grid = {alpha: ridge(alpha, test, train) for alpha in LAMBDAS}
    configs = {n: {} for n in H2}
    for key in test:
        day, isin = key
        bond = records[key]
        own_peers = peers[day, bond.rating_group, bond.maturity_group]
        other = [spread for issue, spread in own_peers.items() if issue != isin]
        configs[H2[0]][key] = bond.calc_primary
        configs[H2[1]][key] = dcf(inputs[key], get_risk_premium(bond.rating))
        if other:
            configs[H2[2]][key] = dcf(inputs[key], median(other))
    configs[H2[3]] = grid[chosen]
    common = sorted(set.intersection(*(set(v) for v in configs.values())))

    def measured(price, keys):
        return metrics(price[k] - records[k].market_price_rub for k in keys)

    sensitivity = [
        dict(alpha=a, validation=validation_errors[a], test=measured(grid[a], test))
        for a in LAMBDAS
    ]
    return (
        configs,
        chosen,
        {n: measured(v, common) for n, v in configs.items()},
        test,
        sensitivity,
        validation_start,
    )


def flag(bond, valuation, z, threshold):
    if bond.ytm_percent is None or not 0.01 < bond.ytm_percent <= 40:
        return False
    pt = PRICE_ANOMALY_BY_RATING.get(bond.rating, PRICE_ANOMALY_BY_RATING["B"])
    yt = YIELD_ANOMALY_BY_RATING.get(bond.rating, YIELD_ANOMALY_BY_RATING["B"])
    return (
        sum(
            (
                valuation is not None
                and 100 * (valuation / bond.market_price_rub - 1) > pt,
                bond.delta_yield is not None and bond.delta_yield > yt,
                z is not None and z > threshold,
            )
        )
        >= 2
    )


def monthly_nav(rows, key):
    return list({r["date"][:7]: r[key] for r in rows}.values())


def portfolio_metrics(rows, orders, reference, riskfree):
    values = np.asarray([r["nav"] for r in rows])
    returns = values[1:] / values[:-1] - 1
    cash_rate = riskfree[1:] / riskfree[:-1] - 1
    excess = returns - cash_rate
    elapsed = (
        date.fromisoformat(rows[-1]["date"]) - date.fromisoformat(rows[0]["date"])
    ).days / 365.25
    monthly = np.asarray(monthly_nav(rows, "nav"))
    active = monthly[1:] / monthly[:-1] - reference[1:] / reference[:-1]
    sigma = np.std(excess, ddof=1)
    downside = np.sqrt(np.mean(np.minimum(excess, 0) ** 2))
    tracking = np.std(active, ddof=1)
    annual = {}
    start = values[0]
    for year, end in {r["date"][:4]: r["nav"] for r in rows}.items():
        annual[year] = end / start - 1
        start = end
    return dict(
        twr=values[-1] / values[0] - 1,
        cagr=(values[-1] / values[0]) ** (1 / elapsed) - 1,
        sharpe=float(np.sqrt(252) * np.mean(excess) / sigma) if sigma else None,
        sortino=float(np.sqrt(252) * np.mean(excess) / downside) if downside else None,
        information_ratio=float(np.sqrt(12) * np.mean(active) / tracking)
        if tracking > 1e-12
        else None,
        max_drawdown=float(np.min(values / np.maximum.accumulate(values) - 1)),
        profit_rub=float(values[-1] - CAPITAL),
        purchases=len(orders),
        capital_utilization=float(np.mean([1 - r["cash"] / r["nav"] for r in rows])),
        annual=annual,
    )


def dependent_comparison(keys, base_error, alt_error):
    groups = defaultdict(list)
    for key in keys:
        groups[key[0]].append((abs(base_error(key)), abs(alt_error(key))))
    statistics = np.array(
        [
            [sum(x for x, _ in group), sum(y for _, y in group), len(group)]
            for group in groups.values()
        ]
    )
    days = len(statistics)
    total = statistics.sum(axis=0)
    effect = (total[1] - total[0]) / total[2]
    paired_daily = (statistics[:, 1] - statistics[:, 0]) / statistics[:, 2]
    daily_sd = np.std(paired_daily, ddof=1)
    influence = (
        statistics[:, 1] - statistics[:, 0] - effect * statistics[:, 2]
    ) / statistics[:, 2].mean()
    variance = influence @ influence / days
    for lag in range(1, min(40, days)):
        variance += 2 * (1 - lag / 40) * (influence[lag:] @ influence[:-lag]) / days
    se = np.sqrt(max(0.0, variance) / days)
    z = effect / se if se else 0.0
    rng = np.random.default_rng(42)
    blocks = {}
    for length in (20, 40, 60):
        start = rng.integers(0, days, size=(9999, (days + length - 1) // length))
        index = ((start[:, :, None] + np.arange(length)) % days).reshape(9999, -1)[
            :, :days
        ]
        samples = statistics[index].sum(axis=1)
        differences = (samples[:, 1] - samples[:, 0]) / samples[:, 2]
        blocks[length] = dict(
            ci95=np.quantile(differences, [0.025, 0.975]).tolist(),
            p=(1 + np.count_nonzero(differences - effect <= effect)) / 10000,
        )
    return dict(
        formal_status="TEST NOT VALID / NOT PERFORMED",
        independent_replications=0,
        formal_statistic=None,
        formal_raw_p=None,
        formal_holm_p=None,
        observations=len(keys),
        days=days,
        effect=effect,
        relative_effect=(total[1] - total[0]) / total[0],
        descriptive_daily_cohen_dz=float(paired_daily.mean() / daily_sd)
        if daily_sd
        else None,
        exploratory_hac=dict(
            z=float(z),
            p=float(norm.cdf(z)),
            ci95=[float(effect - 1.96 * se), float(effect + 1.96 * se)],
        ),
        exploratory_blocks=blocks,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ofz-html", type=Path, help="Import the official Bank of Russia HTML archive"
    )
    parser.add_argument(
        "--pre-2022",
        action="store_true",
        help="Calibrate on 2021 and test from the first 2022 session",
    )
    args = parser.parse_args()
    OUT.mkdir(exist_ok=True)
    output = OUT / "pre_2022" if args.pre_2022 else OUT
    output.mkdir(exist_ok=True)
    if args.ofz_html:
        import_ofz(args.ofz_html, output / "ofz_spot.json")
    curves = json.loads((OUT / "ofz_spot.json").read_text())
    raw, _, _, _, _, days, panel, events = load_panel()
    excess = forward_labels(days, panel, events, excess_returns=True)
    labels = {k: int(v > 0) for k, v in excess.items()}
    records = {
        (d, isin): b
        for d in days
        for isin, b in panel[d].items()
        if b.basket_size >= MIN_BASKET
    }
    start = days[0] if args.pre_2022 else START
    if args.pre_2022:
        curves = {**json.loads((output / "ofz_spot.json").read_text()), **curves}
        early = json.loads((DATA / "finmath_market_2018_2022/source.json").read_text())
        records.update(historical_calibration({**early["rates"], **raw["rates"]}))
    training = {key for key in records if key[0] < start}
    testing = records.keys() - training
    print(
        "Calibration coverage",
        len(training),
        len({k[0] for k in training}),
        len({k[1] for k in training}),
        flush=True,
    )
    curve, decay, curve_errors, curve_keys, decay_grid = curve_experiment(
        records, training, testing
    )
    value, alpha, price_errors, price_keys, ridge_grid, validation_start = (
        price_experiment(records, training, testing, curves)
    )
    print("Fits and training selection complete", decay, alpha, flush=True)

    oos = [d for d in days if d >= start]
    warmup = {
        key: flag(bond, bond.calc_primary, bond.delta_curve_zscore, 2.0)
        for key, bond in records.items()
        if days[0] <= key[0] < start
    }
    closes = {
        r["date"]: float(r["close"])
        for r in read_table(DATA / "finmath_market_benchmarks/lqdt_nav.csv")
    }
    close_dates = sorted(closes)
    marks = [closes[close_dates[bisect_right(close_dates, d) - 1]] for d in oos]
    vim = np.asarray(marks) / marks[0]
    vim_returns = dict(zip(oos, [0.0, *(vim[1:] / vim[:-1] - 1)], strict=True))
    riskfree = np.asarray([r["nav"] for r in key_rate_portfolio(oos, raw["rates"])])
    reference = np.asarray(
        monthly_nav([dict(date=d, value=v) for d, v in zip(oos, vim)], "value")
    )
    common_quality = sorted(testing & labels.keys())
    trajectories = {
        d: dict(date=d, LQDT=CAPITAL * v, key_rate=CAPITAL * r)
        for d, v, r in zip(oos, vim, riskfree)
    }
    full_marks = np.asarray(
        [closes[close_dates[bisect_right(close_dates, d) - 1]] for d in days]
    )
    full_vim = full_marks / full_marks[0]
    full_returns = dict(
        zip(days, [0.0, *(full_vim[1:] / full_vim[:-1] - 1)], strict=True)
    )
    full_riskfree = np.asarray(
        [r["nav"] for r in key_rate_portfolio(days, raw["rates"])]
    )
    full_reference = np.asarray(
        monthly_nav([dict(date=d, value=v) for d, v in zip(days, full_vim)], "value")
    )
    full_trajectories = {
        d: dict(date=d, LQDT=CAPITAL * v, key_rate=CAPITAL * r)
        for d, v, r in zip(days, full_vim, full_riskfree)
    }

    def replay(period, signals, cash_returns, monthly_reference, key_rate):
        for day in period:
            for isin, bond in panel[day].items():
                bond.anomaly_code = (
                    "combined" if signals.get((day, isin), False) else None
                )

        orders = []
        nav, _ = simulate(
            period,
            panel,
            events,
            False,
            cash_fraction=0.01,
            starting_cash=CAPITAL,
            decisions=orders,
            cash_returns=cash_returns,
            fraction_of_nav=True,
        )
        if any(order["date"] not in closes for order in orders):
            raise ValueError("An order lacks a contemporaneous LQDT close")
        return nav, portfolio_metrics(nav, orders, monthly_reference, key_rate)

    def evaluate(
        name, curve_predictions=None, price_predictions=None, threshold=2.0, save=False
    ):
        codes = {}
        fallback_rows = 0
        for key in sorted(testing):
            bond = records[key]
            curve_zscore = bond.delta_curve_zscore
            valuation = bond.calc_primary
            missing_curve = (
                curve_predictions is not None and key not in curve_predictions
            )
            missing_price = (
                price_predictions is not None and key not in price_predictions
            )
            fallback_rows += missing_curve or missing_price
            if curve_predictions is not None and not missing_curve:
                curve_zscore = curve_predictions[key][1]
            if price_predictions is not None and not missing_price:
                valuation = price_predictions[key]
            codes[key] = flag(bond, valuation, curve_zscore, threshold)

        score = quality(common_quality, labels, codes)
        selected_excess = [excess[key] for key in common_quality if codes[key]]
        score["mean_forward_excess"] = (
            float(np.mean(selected_excess)) if selected_excess else None
        )
        score["signal_rows_total"] = sum(codes.values())
        nav, metrics = replay(oos, codes, vim_returns, reference, riskfree)
        result = dict(signals=score, portfolio=metrics, fallback_rows=fallback_rows)
        if save:
            for row in nav:
                trajectories[row["date"]][name] = row["nav"]
            full_nav, full_metrics = replay(
                days,
                warmup | codes,
                full_returns,
                full_reference,
                full_riskfree,
            )
            for row in full_nav:
                full_trajectories[row["date"]][name] = row["nav"]
            result["full_period_portfolio"] = full_metrics
        return result

    configs = {"Oblivion_Base": evaluate("Oblivion_Base", save=True)}
    for name in H1:
        configs[name] = evaluate(name, curve_predictions=curve[name], save=True)
    for name in H2:
        configs[name] = (
            configs["Oblivion_Base"]
            if name == H2[0]
            else evaluate(name, price_predictions=value[name], save=True)
        )
    threshold_grid = [
        dict(
            threshold=t,
            **evaluate("threshold", curve_predictions=curve[H1[3]], threshold=t),
        )
        for t in THRESHOLDS
    ]
    for row, item in zip(ridge_grid, LAMBDAS, strict=True):
        if item == alpha:
            row.update(configs[H2[3]])

    def ytm_error(name, key):
        return curve[name][key][0] - records[key].ytm_percent

    def price_error(name, key):
        return value[name][key] - records[key].market_price_rub

    tests = {
        "H1": dependent_comparison(
            curve_keys, lambda k: ytm_error(H1[1], k), lambda k: ytm_error(H1[3], k)
        ),
        "H2": dependent_comparison(
            price_keys, lambda k: price_error(H2[0], k), lambda k: price_error(H2[3], k)
        ),
    }
    for block in (20, 40, 60):
        ordered = sorted(
            (x["exploratory_blocks"][block] for x in tests.values()),
            key=lambda x: x["p"],
        )
        ordered[0]["holm_p"] = min(1.0, 2 * ordered[0]["p"])
        ordered[1]["holm_p"] = max(ordered[0]["holm_p"], ordered[1]["p"])
    broad = {
        r["date"]: float(r["close"])
        for r in read_table(DATA / "finmath_market_benchmarks/rucbtrns_nav.csv")
    }
    import pyarrow.parquet as pq

    market = {"RUCBTRNS": broad}
    for name in ("RUCBTRAAANS", "RUCBTRAANS", "RUCBTRANS"):
        market[name] = {
            r["TRADEDATE"]: r["CLOSE"]
            for r in pq.read_table(
                DATA / "finmath_index_baseline/indices" / f"{name}.parquet"
            ).to_pylist()
        }
    annual_sber = {"2022": 0.0701, "2023": 0.085, "2024": 0.121}
    for day in oos:
        year = day[:4]
        year_start = next(d for d in oos if d.startswith(year))
        year_end = max(d for d in oos if d.startswith(year))
        frac = (date.fromisoformat(day) - date.fromisoformat(year_start)).days
        term = (date.fromisoformat(year_end) - date.fromisoformat(year_start)).days
        earlier = np.prod(
            [1 + rate for y, rate in annual_sber.items() if oos[0][:4] <= y < year]
        )
        trajectories[day]["Sber_scenario"] = (
            CAPITAL * earlier * (1 + annual_sber[year] * frac / term)
        )
        for name, levels in market.items():
            trajectories[day][name] = CAPITAL * levels[day] / levels[oos[0]]
    sber_capital = CAPITAL
    for year, rate in annual_sber.items():
        year_days = [day for day in days if day.startswith(year)]
        start = date.fromisoformat(year_days[0])
        term = (date.fromisoformat(year_days[-1]) - start).days
        for day in year_days:
            elapsed = (date.fromisoformat(day) - start).days
            full_trajectories[day]["Sber_scenario"] = sber_capital * (
                1 + rate * elapsed / term
            )
            for name, levels in market.items():
                full_trajectories[day][name] = CAPITAL * levels[day] / levels[days[0]]
        sber_capital *= 1 + rate
    benchmarks = {}
    for name in ("LQDT", "key_rate", "Sber_scenario", *market):
        rows = [
            dict(date=d, nav=r[name], cash=r[name]) for d, r in trajectories.items()
        ]
        benchmarks[name] = portfolio_metrics(rows, [], reference, riskfree)
    report = dict(
        train_period=[min(d for d, _ in training), max(d for d, _ in training)],
        train_coverage=dict(
            rows=len(training),
            sessions=len({k[0] for k in training}),
            issues=len({k[1] for k in training}),
            nss_common_rows=decay_grid[0]["train"]["rows"],
            ridge_valuation_rows=sum(
                records[k].calc_primary is not None for k in training
            ),
        ),
        test_period=[oos[0], oos[-1]],
        nss_decay=decay,
        ridge_alpha=alpha,
        ridge_validation_start=validation_start,
        curve_errors=curve_errors,
        price_errors=price_errors,
        strategies=configs,
        sensitivity=dict(
            curve_decay=decay_grid,
            curve_threshold=threshold_grid,
            ridge_lambda=ridge_grid,
        ),
        statistical_tests=tests,
        benchmarks=benchmarks,
    )
    (output / "results.json").write_text(
        json.dumps(report, indent=2, allow_nan=False) + "\n"
    )
    write_csv(output / "trajectories.csv", list(trajectories.values()))
    write_csv(output / "full_period_trajectories.csv", list(full_trajectories.values()))


if __name__ == "__main__":
    main()

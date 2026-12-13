"""Exploratory signal experiments with unchanged Oblivion funding and hold rules."""

import json
from bisect import bisect_right
from collections import defaultdict

import numpy as np

from experiments.finmath.core.baseline import key_rate_portfolio, write_csv
from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.core.half_index_hold import DATA, SOURCE, load_panel
from experiments.finmath.hypotheses.math_validation import (
    flag,
    monthly_nav,
    portfolio_metrics,
)
from experiments.finmath.core.index_baseline import MIN_BASKET
from experiments.finmath.portfolio.vim_funded_hold import (
    BASELINE_MIN_ANOMALIES,
    CAPITAL,
    TICKET_FRACTION,
    anomaly_count,
)
from experiments.finmath.core.research_hold import forward_labels, quality
from experiments.finmath.core.risky_baseline import simulate

OUT = SOURCE / "signal_trials"
CARRY_BUFFER_PP = 2.0
MOMENTUM_SESSIONS = 20
MAX_PRICE_FALL = 0.05
CURVE_THRESHOLD = 2.0


def robust_curve_flags(snapshot):
    groups = defaultdict(list)
    for bond in snapshot.values():
        if (
            bond.basket_size >= MIN_BASKET
            and bond.ytm_percent is not None
            and 0.5 < bond.ytm_percent <= 40
        ):
            groups[bond.rating_group, bond.maturity_group].append(bond)
    scores = {}
    for members in groups.values():
        durations = np.array([b.duration_years for b in members])
        yields = np.array([b.ytm_percent for b in members])
        for i, bond in enumerate(members):
            x = np.delete(durations, i)
            y = np.delete(yields, i)
            left, right = np.triu_indices(len(x), 1)
            spread = x[right] - x[left]
            distinct = np.abs(spread) > 0.05
            if distinct.sum() < 3:
                continue
            slope = np.median((y[right] - y[left])[distinct] / spread[distinct])
            intercept = np.median(y - slope * x)
            residuals = y - slope * x - intercept
            mad = 1.4826 * np.median(np.abs(residuals - np.median(residuals)))
            # The floor is in YTM percentage points.
            scores[bond.secid] = (yields[i] - slope * durations[i] - intercept) / max(
                0.25, mad
            )
    return scores


def dependent_return_tests(nav_by_variant, draws=9999):
    base = np.asarray(nav_by_variant["baseline"])
    other = {
        name: np.asarray(v) for name, v in nav_by_variant.items() if name != "baseline"
    }
    n = len(base) - 1
    base_log_returns = np.diff(np.log(base))
    rng = np.random.default_rng(42)
    results = {name: {} for name in other}
    for size in (20, 40, 60):
        start = rng.integers(0, n, size=(draws, (n + size - 1) // size))
        index = ((start[:, :, None] + np.arange(size)) % n).reshape(draws, -1)[:, :n]
        base_resampled = base_log_returns[index].sum(axis=1)
        for name, values in other.items():
            logs = np.diff(np.log(values))
            effects = logs - base_log_returns
            observed = effects.sum()
            diff = (effects[index]).sum(axis=1)
            alternative = base_resampled + diff
            results[name][size] = dict(
                statistic_log_return_gap=float(observed),
                effect_twr=float(values[-1] / values[0] - base[-1] / base[0]),
                ci95_twr_gap=np.quantile(
                    np.exp(alternative) - np.exp(base_resampled), [0.025, 0.975]
                ).tolist(),
                p=float(
                    (1 + np.count_nonzero(diff - observed >= observed)) / (draws + 1)
                ),
            )
        ordered = sorted(
            (result[size] for result in results.values()), key=lambda x: x["p"]
        )
        corrected = 0.0
        for rank, record in enumerate(ordered):
            corrected = max(corrected, min(1.0, (len(ordered) - rank) * record["p"]))
            record["p_holm"] = corrected
    return results


def main():
    raw, _, _, _, _, days, panel, events = load_panel()
    excess = forward_labels(days, panel, events, excess_returns=True)
    truth = {key: int(value > 0) for key, value in excess.items()}
    keys = sorted(truth)
    codes = {
        name: {}
        for name in ("baseline", "carry_buffer", "falling_price_filter", "robust_curve")
    }
    last_quotes = {}
    for i, day in enumerate(days):
        past = panel[days[i - MOMENTUM_SESSIONS]] if i >= MOMENTUM_SESSIONS else {}
        current = panel[day]
        robust = robust_curve_flags(current)
        last_quotes.update(
            (isin, bond.price_percent)
            for isin, bond in past.items()
            if bond.price_percent
        )
        for isin, bond in current.items():
            if bond.basket_size < MIN_BASKET:
                continue
            key = day, isin
            base = anomaly_count(bond) >= BASELINE_MIN_ANOMALIES
            codes["baseline"][key] = base
            codes["carry_buffer"][key] = (
                base and bond.ytm_percent - 100 * bond.key_rate >= CARRY_BUFFER_PP
            )
            old = last_quotes.get(isin)
            codes["falling_price_filter"][key] = base and (
                old is None or bond.price_percent / old - 1 >= -MAX_PRICE_FALL
            )
            codes["robust_curve"][key] = flag(
                bond,
                bond.calc_primary,
                robust.get(isin, bond.delta_curve_zscore),
                CURVE_THRESHOLD,
            )
    closes = {
        r["date"]: float(r["close"])
        for r in read_table(DATA / "finmath_market_benchmarks/lqdt_nav.csv")
    }
    close_dates = sorted(closes)
    marks = np.asarray(
        [closes[close_dates[bisect_right(close_dates, d) - 1]] for d in days]
    )
    vim = marks / marks[0]
    vim_returns = dict(zip(days, [0.0, *(vim[1:] / vim[:-1] - 1)], strict=True))
    riskfree = np.asarray([r["nav"] for r in key_rate_portfolio(days, raw["rates"])])
    reference = np.asarray(
        monthly_nav([dict(date=d, value=v) for d, v in zip(days, vim)], "value")
    )
    trajectories = {
        d: dict(date=d, LQDT=CAPITAL * v, key_rate=CAPITAL * r)
        for d, v, r in zip(days, vim, riskfree)
    }
    configs, nav_by_variant = {}, {}
    for name, flags in codes.items():
        for day in days:
            for isin, bond in panel[day].items():
                bond.anomaly_code = (
                    "combined" if flags.get((day, isin), False) else None
                )
        orders = []
        nav, _ = simulate(
            days,
            panel,
            events,
            False,
            cash_fraction=TICKET_FRACTION,
            starting_cash=CAPITAL,
            cash_returns=vim_returns,
            decisions=orders,
            fraction_of_nav=True,
            execution_sessions=closes,
        )
        score = quality(keys, truth, flags)
        selected = [k for k in keys if flags.get(k)]
        score["mean_forward_excess"] = (
            float(np.mean([excess[k] for k in selected])) if selected else None
        )
        configs[name] = dict(
            portfolio=portfolio_metrics(nav, orders, reference, riskfree),
            signals=score,
            coupons=sum(r["coupon_cash"] for r in nav),
        )
        nav_by_variant[name] = [row["nav"] for row in nav]
        for row in nav:
            trajectories[row["date"]][name] = row["nav"]
    expected = read_table(SOURCE / "vim_funded_1pct_min_anomalies_2_nav.csv")
    if len(expected) != len(days) or any(
        row["date"] != day or not np.isclose(float(row["nav"]), value, rtol=1e-12)
        for row, day, value in zip(expected, days, nav_by_variant["baseline"])
    ):
        raise ValueError("The portfolio control did not match the frozen baseline")
    report = dict(
        test_period=[days[0], days[-1]],
        configurations=configs,
        vim_return=float(vim[-1] - 1),
        key_rate_return=float(riskfree[-1] - 1),
        sber_scenario_return=1.0701 * 1.085 * 1.121 - 1,
        exploratory_return_tests=dependent_return_tests(nav_by_variant),
        formal_status="TEST NOT VALID / NOT PERFORMED",
        independent_replications=0,
    )
    OUT.mkdir(exist_ok=True)
    write_csv(OUT / "trajectories.csv", list(trajectories.values()))
    (OUT / "results.json").write_text(
        json.dumps(report, indent=2, allow_nan=False) + "\n"
    )
    for name, result in configs.items():
        print(
            name,
            result["portfolio"]["twr"],
            result["portfolio"]["purchases"],
            flush=True,
        )


if __name__ == "__main__":
    main()

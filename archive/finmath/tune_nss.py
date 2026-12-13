"""Tune NSS signal gating in 2023, then replay the frozen choice in 2024."""
from collections import defaultdict
import json

from app.services.comparison import _classify_anomaly
from experiments.finmath.core.half_index_hold import SOURCE, load_panel
from experiments.finmath.core.index_baseline import MIN_BASKET, portfolio
from experiments.finmath.core.research_hold import HORIZON, forward_labels, nss_fit, quality

MIN_SIGNAL_RETENTION = .90
THRESHOLDS = (-1., -.5, 0., .5, 1., 1.5, 2., 2.5)


def nss_inputs(days, panel, pooled=False):
    data = {}
    for day in days:
        groups = defaultdict(list)
        for bond in panel[day].values():
            if bond.basket_size >= MIN_BASKET and bond.ytm_percent is not None:
                maturity = None if pooled else bond.maturity_group
                groups[bond.rating_group, maturity].append(bond)
        for bonds in groups.values():
            residuals = nss_fit(bonds)
            if residuals is None:
                continue
            for bond in bonds:
                candidate = type(bond)(**vars(bond))
                candidate.delta_curve_zscore = residuals[bond.secid]
                data[day, bond.secid] = residuals[bond.secid], _classify_anomaly(
                    candidate, bond.rating, bond.ytm_percent)
    return data


def main():
    _, _, _, _, _, days, panel, events = load_panel()
    labels = forward_labels(days, panel, events)
    split = next(i for i, day in enumerate(days) if day.startswith("2024"))
    train = {d for d in days[:split - HORIZON - 1] if d.startswith("2023")}
    test = set(days[split:])
    train_keys = [k for k in labels if k[0] in train]
    test_keys = [k for k in labels if k[0] in test]
    baseline = {(day, isin): b.anomaly_code for day in days for isin, b in panel[day].items()}
    reference = quality(train_keys, labels, baseline)
    active_days = [d for d in days if d in train or d in test]
    inputs = {name: nss_inputs(active_days, panel, pooled)
              for name, pooled in (("basket", False), ("rating", True))}
    experiments = []
    signals = {}
    for curve, estimates in inputs.items():
        for mode in ("confirm_baseline", "confirm_nss"):
            for threshold in THRESHOLDS:
                name = f"{curve}:{mode}:{threshold:g}"
                codes = {key: (baseline[key] if mode == "confirm_baseline" else nss_code)
                         if score >= threshold else None for key, (score, nss_code) in estimates.items()}
                score = quality(train_keys, labels, baseline | codes)
                retention = score["signals"] / reference["signals"]
                experiments.append(dict(name=name, threshold=threshold, mode=mode, curve=curve, train=score,
                                        retention=retention, eligible=retention >= MIN_SIGNAL_RETENTION))
                signals[name] = codes

    chosen = max((x for x in experiments if x["eligible"]),
                 key=lambda x: (x["train"]["hit_rate"], x["retention"]))
    selected = baseline | signals[chosen["name"]]
    report = dict(train_period=[min(train), max(train)], test_period=[min(test), max(test)],
                  nss_fit_rows_test=sum(k[0] in test for k in inputs[chosen["curve"]]), baseline_train=reference,
                  selected_trial=chosen, baseline_test=quality(test_keys, labels, baseline),
                  treatment_test=quality(test_keys, labels, selected), tuning_trials=experiments)
    portfolios = {}
    for name, codes in (("baseline", baseline), ("tuned_nss", selected)):
        for day in days:
            for isin, bond in panel[day].items():
                bond.anomaly_code = codes[day, isin] if day in test else baseline[day, isin]
        nav, _, entries, _ = portfolio(days, panel, events)
        portfolios[name] = dict(twr_2024=nav[-1]["twr_nav"] / nav[split - 1]["twr_nav"] - 1,
                                twr_total=nav[-1]["twr_nav"] - 1,
                                purchases_2024=sum(row["date"] in test for row in entries))
    report["portfolios"] = portfolios
    output = SOURCE / "research" / "nss_tuning.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "tuning_trials"}, indent=2))


if __name__ == "__main__":
    main()

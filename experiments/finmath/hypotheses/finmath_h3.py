"""Auxiliary XGBoost experiment against the frozen two-anomaly decision."""

import json
from collections import defaultdict

import numpy as np
from scipy.stats import norm

from experiments.finmath.core.baseline import write_csv
from experiments.finmath.core.half_index_hold import SOURCE, load_panel
from experiments.finmath.portfolio.vim_funded_hold import anomaly_count
from experiments.finmath.core.research_hold import (
    HORIZON,
    boosted,
    folds,
    forward_labels,
    prediction_rows,
    quality,
)

OUT = SOURCE / "math_experiments" / "pre_2022"


def inference(days, keys, y, control, model, positive=False):
    selected = defaultdict(list)
    for k in keys:
        if bool(y[k]) == positive:
            selected[k[0]].append(int(bool(model[k])) - int(bool(control[k])))
    data = np.asarray([(sum(selected[d]), len(selected[d])) for d in days])
    effect = data[:, 0].sum() / data[:, 1].sum()
    delta = np.asarray([a / b for a, b in data if b])
    dz = delta.mean() / delta.std(ddof=1) if delta.std(ddof=1) else None
    influence = (data[:, 0] - effect * data[:, 1]) / data[:, 1].mean()
    n = len(days)
    variance = influence @ influence / n
    for lag in range(1, 40):
        variance += 2 * (1 - lag / 40) * (influence[lag:] @ influence[:-lag]) / n
    se = np.sqrt(max(0.0, variance) / n)
    stat = effect / se if se else 0.0
    rng = np.random.default_rng(42)
    blocks = {}
    for length in (20, 40, 60):
        start = rng.integers(0, n, size=(9999, (n + length - 1) // length))
        indices = ((start[:, :, None] + np.arange(length)) % n).reshape(9999, -1)[:, :n]
        total = data[indices].sum(axis=1)
        draws = total[:, 0] / total[:, 1]
        null = -0.02 if positive else 0.0
        extreme = (
            draws - effect >= effect - null
            if positive
            else draws - effect <= effect - null
        )
        blocks[length] = dict(
            ci95=np.quantile(draws, [0.025, 0.975]).tolist(),
            p=float((1 + extreme.sum()) / 10000),
        )
    return dict(
        effect=float(effect),
        dz=float(dz) if dz is not None else None,
        hac_z=float(stat),
        hac_p_lower=float(norm.cdf(stat)),
        blocks=blocks,
    )


def main():
    _, _, _, _, _, days, panel, events = load_panel()
    labels = forward_labels(days, panel, events)
    base = {
        (d, isin): anomaly_count(b) >= 2 for d in days for isin, b in panel[d].items()
    }
    output, estimates, keys = [], {}, []
    for begin, start, end in folds(days):
        calibration_start = start - 42
        train = prediction_rows(
            days[begin : calibration_start - HORIZON - 1], panel, labels
        )
        calibration = prediction_rows(
            days[calibration_start : start - HORIZON - 1], panel, labels
        )
        test = prediction_rows(days[start:end], panel, labels)
        codes = boosted(train, calibration, test, labels, base)
        estimates.update(codes)
        seen = [(d, b.secid) for d, b in test]
        keys.extend(seen)
        b, m = quality(seen, labels, base), quality(seen, labels, estimates)
        output.append(
            dict(
                train_from=days[begin],
                calibration_from=days[calibration_start],
                test_from=days[start],
                test_to=days[end - 1],
                rows=len(seen),
                base_fpr=b["fpr"],
                model_fpr=m["fpr"],
                base_tpr=b["tpr"],
                model_tpr=m["tpr"],
            )
        )
    negatives = [key for key in keys if not labels[key]]
    removed = sum(bool(base[k]) and not estimates[k] for k in negatives)
    added = sum(not base[k] and bool(estimates[k]) for k in negatives)
    test_days = [day for day in days if day >= output[0]["test_from"]]
    report = dict(
        control=quality(keys, labels, base),
        treatment=quality(keys, labels, estimates),
        period=[test_days[0], test_days[-1]],
        folds=len(output),
        paired_rows=len(keys),
        formal_status="TEST NOT VALID / NOT PERFORMED",
        independent_replications=0,
        discordant_removed=removed,
        discordant_added=added,
        fpr=inference(test_days, keys, labels, base, estimates),
        tpr=inference(test_days, keys, labels, base, estimates, positive=True),
    )
    write_csv(OUT / "h3_walk_forward.csv", output)
    (OUT / "h3_results.json").write_text(
        json.dumps(report, indent=2, allow_nan=False) + "\n"
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

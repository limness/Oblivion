"""Combine the three exploratory test results and render report figures."""

import json
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.hypotheses.finmath_h3 import OUT

FIGURES = Path("data/figures")


def save(name):
    plt.tight_layout()
    plt.savefig(FIGURES / name, dpi=160)
    plt.close()


def main():
    FIGURES.mkdir(parents=True, exist_ok=True)
    prior = json.loads((OUT / "results.json").read_text())
    h3 = json.loads((OUT / "h3_results.json").read_text())
    combined = {
        k: dict(block=x["exploratory_blocks"]["40"]["p"], hac=x["exploratory_hac"]["p"])
        for k, x in prior["statistical_tests"].items()
    }
    combined["H3"] = dict(
        block=h3["fpr"]["blocks"]["40"]["p"], hac=h3["fpr"]["hac_p_lower"]
    )
    for method in ("block", "hac"):
        running = 0.0
        for i, key in enumerate(sorted(combined, key=lambda k: combined[k][method])):
            running = max(
                running, min(1.0, combined[key][method] * (len(combined) - i))
            )
            combined[key][method + "_holm"] = running
    (OUT / "finmath_joint_tests.json").write_text(json.dumps(combined, indent=2) + "\n")

    folds = read_table(OUT / "h3_walk_forward.csv")
    quarters = [r["test_from"][:7] for r in folds]
    fig, ax = plt.subplots(figsize=(10, 4))
    for label, field in (
        ("Oblivion, FPR", "base_fpr"),
        ("XGBoost, FPR", "model_fpr"),
        ("Oblivion, TPR", "base_tpr"),
        ("XGBoost, TPR", "model_tpr"),
    ):
        ax.plot(
            quarters, [100 * float(r[field]) for r in folds], marker="o", label=label
        )
    ax.set(title="H3 · ошибки и обнаружение по восьми тестовым окнам", ylabel="%")
    ax.legend(ncol=2)
    save("finmath_h3_fpr_tpr.png")

    from datetime import date

    import matplotlib.dates as mdates

    fig, ax = plt.subplots(figsize=(10, 4.5))
    for i, row in enumerate(folds):
        a, b, c, d = [
            mdates.date2num(date.fromisoformat(row[k]))
            for k in ("train_from", "calibration_from", "test_from", "test_to")
        ]
        ax.broken_barh(
            [(a, b - a), (b, c - b), (c, d - c)],
            (i - 0.31, 0.62),
            facecolors=("#9aaed1", "#dfb568", "#5a9d8f"),
        )
    ax.xaxis_date()
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%m.%Y"))
    ax.set(
        yticks=range(8),
        yticklabels=quarters,
        title="H3 · окно обучения, калибровки и теста",
    )
    save("finmath_h3_walk_forward.png")

    fig, axes = plt.subplots(1, 2, figsize=(10, 4))
    for ax, key, title in zip(
        axes,
        ("curve_errors", "price_errors"),
        ("H1 · MAE YTM, п.п.", "H2 · MAE цены, ₽"),
        strict=True,
    ):
        data = prior[key]
        ax.barh(list(data), [v["mae"] for v in data.values()], color="#559789")
        ax.invert_yaxis()
        ax.set_title(title)
    save("finmath_mae_comparison.png")

    fig, ax = plt.subplots(figsize=(7, 4))
    data = prior["sensitivity"]["curve_decay"]
    first, second = (
        sorted({x["decay"][0] for x in data}),
        sorted({x["decay"][1] for x in data}),
    )
    values = np.full((len(first), len(second)), np.nan)
    for row in data:
        if row["test"]:
            i, j = row["decay"]
            values[first.index(i), second.index(j)] = row["test"]["mae"]
    heat = ax.imshow(values, cmap="YlGnBu", aspect="auto")
    ax.set(
        xticks=range(len(second)),
        xticklabels=second,
        yticks=range(len(first)),
        yticklabels=first,
        xlabel="Второе затухание, годы",
        ylabel="Первое затухание, годы",
        title="H1 · MAE YTM по сетке NSS",
    )
    fig.colorbar(heat, ax=ax, label="п.п.")
    save("finmath_nss_sensitivity.png")

    fig, ax = plt.subplots(figsize=(8, 4))
    keys = ("control", "treatment")
    values = [h3[k]["signals"] for k in keys]
    ax.bar(["Oblivion", "XGBoost"], values, color=["#7187ac", "#5a9d8f"])
    ax.set(
        title="H3 · сигналы с наблюдаемым 20-дневным исходом", ylabel="Число наблюдений"
    )
    for i, v in enumerate(values):
        ax.text(i, v, str(v), ha="center", va="bottom")
    save("finmath_h3_coverage.png")


if __name__ == "__main__":
    main()

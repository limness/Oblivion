"""Render the two experiment comparisons from the saved daily trajectories."""

import argparse
from datetime import date
from pathlib import Path

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib.ticker import PercentFormatter

from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.hypotheses.math_validation import CAPITAL, H1, H2, OUT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full-period", action="store_true")
    parser.add_argument("--pre-2022", action="store_true")
    args = parser.parse_args()
    directory = OUT / "pre_2022" if args.pre_2022 else OUT
    rows = read_table(
        directory
        / ("full_period_trajectories.csv" if args.full_period else "trajectories.csv")
    )
    dates = [date.fromisoformat(r["date"]) for r in rows]
    labels = {
        "Oblivion_Base": "Oblivion · бейзлайн",
        "quadratic_basket": "Квадратичная · корзина",
        "quadratic_rating": "Квадратичная · рейтинг",
        "ns_rating": "NS · рейтинг",
        "nss_rating": "NSS · рейтинг",
        "ofz_fixed": "ОФЗ + фикс. премия",
        "ofz_median": "ОФЗ + медианный спред",
        "ofz_ridge": "ОФЗ + Ridge",
        "LQDT": "ВИМ Ликвидность",
        "Sber_scenario": "Сценарий вклада Сбера",
        "RUCBTRNS": "Корпоративный индекс",
        "key_rate": "Ключевая ставка",
    }
    fig, axes = plt.subplots(
        3, 1, figsize=(11.5, 11), sharex=True, layout="constrained"
    )
    fig.suptitle(
        "Oblivion · оценка облигаций и доходность портфеля",
        fontsize=18,
        fontweight="bold",
    )
    for ax, title, variants in (
        (axes[0], "H1 · форма кривой доходности", ("Oblivion_Base", *H1)),
        (axes[1], "H2 · ставка дисконтирования", ("Oblivion_Base", *H2[1:])),
        (
            axes[2],
            "Сравнение с рыночными ориентирами",
            (
                "Oblivion_Base",
                H1[-1],
                H2[-1],
                "LQDT",
                "Sber_scenario",
                "RUCBTRNS",
                "key_rate",
            ),
        ),
    ):
        for key in variants:
            values = [float(row[key]) / CAPITAL - 1 for row in rows]
            ax.plot(
                dates,
                values,
                label=f"{labels[key]}  {values[-1]:+.2%}".replace(".", ","),
                linestyle="--" if key == "Oblivion_Base" else "-",
                linewidth=1.6,
            )
        ax.set_title(title, loc="left")
        ax.yaxis.set_major_formatter(PercentFormatter(1, decimals=0))
        ax.grid(axis="y", alpha=0.28)
        ax.spines[["top", "right"]].set_visible(False)
        ax.legend(loc="upper left", ncol=2, fontsize=8, frameon=False)
        if args.full_period and not args.pre_2022:
            ax.axvline(date(2023, 1, 3), color="#6b7280", linestyle=":", linewidth=1)
    axes[-1].xaxis.set_major_locator(mdates.MonthLocator(interval=3))
    axes[-1].xaxis.set_major_formatter(mdates.DateFormatter("%m.%Y"))
    suffix = (
        "_calibrated_2021"
        if args.pre_2022
        else "_2022_2024"
        if args.full_period
        else ""
    )
    output = Path(f"output/charts/oblivion_nss_dynamic_dcf{suffix}.png")
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output, dpi=165, facecolor="white")


if __name__ == "__main__":
    main()

"""Generate tables and charts for the saved Oblivion 2.0 research run."""

import json
from datetime import date
from pathlib import Path

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.ticker import PercentFormatter

from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.hypotheses.oblivion_20 import METHODS, OUT

REPORT = Path("output/research/oblivion_20_results.md")
CHART = Path("output/charts/oblivion_20_trajectories.png")


def number(x, digits=2):
    return "—" if x is None else f"{x:,.{digits}f}".replace(",", " ").replace(".", ",")


def percent(x):
    return "—" if x is None else number(100 * x) + "%"


def table(headers, rows):
    return "\n".join(
        [
            "| " + " | ".join(headers) + " |",
            "| " + " | ".join(["---"] * len(headers)) + " |",
            *["| " + " | ".join(map(str, row)) + " |" for row in rows],
        ]
    )


def charts(economic_order):
    rows = read_table(OUT / "trajectories.csv")
    dates = [date.fromisoformat(r["date"]) for r in rows]
    options = list(
        dict.fromkeys(
            [
                "Oblivion_Base",
                "Oblivion_2_candidate",
                *economic_order[:3],
                "LQDT",
                "key_rate",
                "rating_mix",
            ]
        )
    )
    fig, axes = plt.subplots(2, 1, figsize=(11, 8), sharex=True, layout="constrained")
    fig.suptitle("Oblivion 2.0 · доходность и просадка", fontsize=18, fontweight="bold")
    for option in options:
        level = np.array([float(r[option]) for r in rows])
        (line,) = axes[0].plot(dates, level / level[0] - 1, label=option, linewidth=1.6)
        axes[1].plot(
            dates,
            level / np.maximum.accumulate(level) - 1,
            color=line.get_color(),
            linewidth=1.6,
        )
    for ax, title in zip(
        axes,
        ("Накопленная доходность", "Просадка от предыдущего максимума"),
        strict=True,
    ):
        ax.set_title(title, loc="left")
        ax.yaxis.set_major_formatter(PercentFormatter(1))
        ax.grid(axis="y", alpha=0.28)
        ax.spines[["top", "right"]].set_visible(False)
    axes[0].legend(loc="upper left", ncol=3, fontsize=8, frameon=False)
    axes[1].xaxis.set_major_locator(mdates.MonthLocator(interval=4))
    axes[1].xaxis.set_major_formatter(mdates.DateFormatter("%m.%Y"))
    CHART.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(CHART, dpi=165)


def main():
    report = json.loads((OUT / "results.json").read_text())
    configs = report["configurations"]
    tests = report["exploratory_tests"]
    economically = sorted(
        METHODS, key=lambda n: configs[n]["portfolio"]["twr"], reverse=True
    )
    statistically = sorted(
        METHODS,
        key=lambda n: (
            tests[n]["40"]["mae"]["p_holm"],
            tests[n]["40"]["mae"]["effect"],
        ),
    )
    train = report["train"]
    selected = report["selected_on_validation"]
    lines = [
        "# Oblivion 2.0. Предварительный исследовательский прогон",
        f"Период портфеля {report['test_period'][0]}–{report['test_period'][1]}. "
        f"Обучающие данные 2021 года содержат {train['rows']} наблюдений по {train['issues']} выпускам. "
        f"Валидация начинается {train['validation_start']} и содержит {train['validation_rows']} наблюдений. "
        f"На валидации для ансамбля выбраны {selected[0]} и {selected[1]}. "
        "Кандидат объединяет две расчётные цены с равными весами. Оба компонента прогнаны отдельно.",
        "## Экономическое сравнение",
        table(
            [
                "Вариант",
                "TWR",
                "CAGR",
                "Sharpe",
                "Sortino",
                "IR",
                "Calmar",
                "Просадка",
                "Волатильность",
                "Прибыль ₽",
                "Доля облигаций",
                "Покупки",
            ],
            [
                [
                    name,
                    percent(p["twr"]),
                    percent(p["cagr"]),
                    number(p["sharpe"]),
                    number(p["sortino"]),
                    number(p["information_ratio"]),
                    number(p["calmar"]),
                    percent(p["max_drawdown"]),
                    percent(p["volatility"]),
                    number(p["profit_rub"], 0),
                    percent(p["capital_utilization"]),
                    p["purchases"],
                ]
                for name in ("Oblivion_Base", *economically, "Oblivion_2_candidate")
                for p in (configs[name]["portfolio"],)
            ],
        ),
        "XIRR не применяется: после начального капитала внешних денежных потоков не было. "
        "Наиболее прибыльные методы на старой истории показаны по убыванию TWR. "
        "Этот порядок описывает результаты и не меняет выбор ансамбля.",
        "## Рыночные ориентиры и предыдущие модификации",
        table(
            [
                "Вариант",
                "TWR",
                "Прибыль ₽",
                "CAGR",
                "Sharpe",
                "Sortino",
                "IR",
                "Просадка",
                "Волатильность",
            ],
            [
                [
                    name,
                    percent(x["twr"]),
                    number(x["profit_rub"], 0),
                    percent(x["cagr"]),
                    number(x["sharpe"]),
                    number(x["sortino"]),
                    number(x["information_ratio"]),
                    percent(x["max_drawdown"]),
                    percent(x["volatility"]),
                ]
                for name, x in sorted(report["benchmarks"].items())
            ],
        ),
        "Индексный микс использует рейтинговые веса исходного Oblivion на предыдущее закрытие. "
        "Остаток приносит доход ВИМ. При отсутствии рейтингового индекса используется широкий корпоративный.",
        "## Оценка цены и сигналы",
        table(
            [
                "Метод",
                "MAE ₽",
                "RMSE ₽",
                "R²",
                "Hit Rate",
                "FPR",
                "TPR",
                "Сигналов",
                "Средняя изб. за 20 дней",
            ],
            [
                [
                    name,
                    number(x["price"]["mae"]),
                    number(x["price"]["rmse"]),
                    number(x["price"]["r2"]),
                    percent(x["signal"]["hit_rate"]),
                    percent(x["signal"]["fpr"]),
                    percent(x["signal"]["tpr"]),
                    x["signal"]["signals"],
                    percent(x["signal"]["mean_forward_excess"]),
                ]
                for name, x in configs.items()
            ],
        ),
        "В таблице сигналов считаются строки «выпуск × день» с наблюдаемым 20-дневным исходом. "
        "Таблица портфеля показывает исполненные покупки. Экономическое объяснение нельзя выводить из Hit Rate в отрыве от объёма позиций.",
        "## Длительность удержания и структура",
        table(
            [
                "Метод",
                "Дюрация, лет",
                "Пик доли известного эмитента",
                "Покрытие эмитентов",
                "Доля AAA / AA / A",
                "Закрытых / открытых лотов",
                "Доходность закрытых",
                "Изб. закрытых",
                "Изб. открытых по оценке",
            ],
            [
                [
                    name,
                    number(p["mean_duration_years"]),
                    percent(p["peak_known_issuer_share_of_bonds"]),
                    percent(p["known_issuer_value_coverage"]),
                    " / ".join(
                        percent(p["rating_weights"].get(g, 0.0))
                        for g in ("AAA", "AA", "A")
                    ),
                    f"{p['completed_lots']} / {p['open_lots']}",
                    percent(p["completed_mean_return"]),
                    percent(p["completed_mean_excess"]),
                    percent(p["open_marked_mean_excess"]),
                ]
                for name, x in configs.items()
                for p in (x["positions"],)
            ],
        ),
        "Лоты сравниваются с ВИМ за собственный интервал удержания. "
        "Открытые лоты оцениваются на конец теста; их доходность до погашения ещё не наблюдается. "
        "Доля известного эмитента является нижней оценкой максимальной концентрации при неполном покрытии.",
        "## Статистическое сравнение",
        "**Формально для каждого из 20 сравнений: TEST NOT VALID / NOT PERFORMED.** "
        "Независимых репликаций 0. Общие выпуски и даты позволяют спарить наблюдения. "
        "Независимость повторов и предпосылки на их уровне проверить невозможно. "
        "Формальные t, p, доверительные интервалы и решения отсутствуют. ",
        "Для ошибки цены H₀: ΔMAE ≥ 0, H₁: ΔMAE < 0. Использован парный круговой блочный бутстрэп, "
        "статистика — разница MAE. Для портфеля H₀: средний прирост дневной лог-доходности ≤ 0, "
        "H₁: он положителен. Использована регрессия разницы доходностей на константу со статистикой Вальда и HAC-ошибкой. "
        "В таблице блок или ширина окна 40 сессий; длины 20 и 60 в JSON. В рамках каждой длины Holm поправляет все 20 тестов. "
        "Интервал портфельного эффекта переведён в п.п. накопленной доходности при фиксированной наблюдаемой базе. "
        "Датовый бутстрэп пересэмплирует все выпуски одной даты вместе; долгосрочная устойчивость к смене режима не установлена.",
        table(
            [
                "Метод",
                "Проверка",
                "Статистика",
                "Эффект",
                "95% ДИ",
                "p",
                "p Холма",
                "Исследовательское решение",
            ],
            [
                [
                    name,
                    kind,
                    number(x["statistic"], 4),
                    display(x["effect"]),
                    " … ".join(display(y) for y in x["ci95"]),
                    number(x["p"], 4),
                    number(x["p_holm"], 4),
                    x["decision"],
                ]
                for name in statistically
                for kind, stat_key, display in (
                    ("MAE, ₽", "mae", number),
                    ("TWR, п.п.", "portfolio", lambda v: number(100 * v)),
                )
                for x in (tests[name]["40"][stat_key],)
            ],
        ),
        "## Интерпретация по методам",
        table(
            ["Метод", "Точность оценки", "Практический результат"],
            [
                [
                    name,
                    f"{number(tests[name]['40']['mae']['effect'])} ₽ к ошибке; {tests[name]['40']['mae']['decision']}",
                    f"{number(100 * tests[name]['40']['portfolio']['effect'])} п.п. к TWR; {configs[name]['portfolio']['purchases']} покупок; "
                    f"{percent(configs[name]['portfolio']['capital_utilization'])} в облигациях в среднем",
                ]
                for name in economically
            ],
        ),
        "## Чувствительность и абляция",
    ]
    for key, title, field in (
        ("weight", "Смесь оценки ансамбля и исходного DCF", "weight"),
        ("budgets", "Стартовый капитал, ₽", "capital"),
        ("fees", "Комиссия на покупку", "fee"),
        ("training_window", "Начало окна обучения", "from_month"),
    ):
        lines.extend(
            [
                f"### {title}",
                table(
                    [title, "TWR", "Покупки", "Средняя доля облигаций"],
                    [
                        [
                            x[field],
                            percent(x["portfolio"]["twr"]),
                            x["portfolio"]["purchases"],
                            percent(x["portfolio"]["capital_utilization"]),
                        ]
                        for x in report["sensitivity"][key]
                    ],
                ),
            ]
        )
    for name in selected:
        lines.append(
            f"- Абляция до одного компонента {name}: TWR {percent(configs[name]['portfolio']['twr'])}, "
            f"MAE {number(configs[name]['price']['mae'])} ₽."
        )
        lines.append(
            table(
                ["Вес модели относительно базового DCF", "MAE, ₽", "TWR", "Покупки"],
                [
                    [
                        x["weight"],
                        number(x["model"]["mae"]),
                        percent(x["portfolio"]["twr"]),
                        x["portfolio"]["purchases"],
                    ]
                    for x in report["sensitivity"]["finalists_weight"][name]
                ],
            )
        )
    lines.append(
        "Результаты по календарным годам отражают смену режима. Это описательная разбивка, а не независимые повторы."
    )
    lines.append(
        table(
            ["Вариант", "2022", "2023", "2024"],
            [
                [name, *[percent(v) for v in x["portfolio"]["annual"].values()]]
                for name, x in configs.items()
            ],
        )
    )
    lines.extend(
        [
            "## Что можно зафиксировать",
            "Архитектура исследовательского кандидата: факторы срока, купона, рейтинга и кривой ОФЗ → "
            "два выбранных в 2021 году оценщика спреда → усреднение чистых цен DCF → исходный порог P+ → "
            "две аномалии и исходный торговый контур. Кандидат не заменяет продовый Oblivion.",
            "Финальная проверка на ранее не использованном рынке не проведена. Для 2025–2026 есть отдельные рыночные ориентиры, "
            "но нет готовой сопоставимой панели корпоративных ISIN с историческими рейтингами и выплатами. "
            "Исторический состав тестовой выборки фиксировался перед каждым годом и включает погасившиеся выпуски. "
            "Неполная история рейтингов, неполное покрытие дефолтов и ограниченная архивная выборка обучения "
            "оставляют остаточный риск селекции. Для независимых проверок нужны отдельно согласованные репликации, "
            "например независимые симулированные рыночные траектории из заранее валидированной модели, либо действительно раздельные рынки.",
            "Мотивация методов: [Duffie и Singleton, кредитный риск в срочной структуре](https://web.stanford.edu/~duffie/jstorlinks/ds2.pdf), "
            "[Dick-Nielsen et al., ликвидность корпоративных облигаций](https://www.feldhutter.com/BondLiqFinalPaper.pdf), "
            "[Zou и Hastie, Elastic Net](https://web.stanford.edu/~hastie/Papers/B67.2%20%282005%29%20301-320%20Zou%20%26%20Hastie.pdf), "
            "[Lin et al., комбинации прогнозов доходности корпоративных облигаций](https://pubsonline.informs.org/doi/abs/10.1287/mnsc.2017.2734).",
        ]
    )
    lines.extend(
        [
            "## Воспроизведение",
            "```sh\npython -m experiments.finmath.oblivion_20 --issuer-workbook ~/Downloads/final_result.xlsx\n"
            "python -m experiments.finmath.oblivion_20_report\n```",
            "Перед запуском нужны сохранённые выгрузки исходного бейзлайна, кривые ОФЗ и результаты прежнего прогона с обучением на 2021 годе. "
            "Файл Excel нужен только для дополнительного покрытия идентификаторов эмитентов и не участвует в прогнозах.",
        ]
    )
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text("\n\n".join(lines) + "\n")
    charts(economically)


if __name__ == "__main__":
    main()

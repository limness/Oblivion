# Базовый бэктест Oblivion

Первая итерация проекта по финансовой математике использует торговую историю шести ОФЗ-ПД за 2022–2024 годы. Все выпуски платят постоянный полугодовой купон и погашаются после конца выборки. Для группировки и премии за риск задан единый прокси AAA.

## Запуск

Из корня репозитория в Python 3.10+ с зависимостями проекта:

    python -m experiments.finmath.baseline

Команда загружает историю торгов режима TQOB и купоны из MOEX ISS, а также ключевую ставку Банка России. Токен Tinkoff и запуск приложения не требуются. Календарь состоит из дат с ценой закрытия и хотя бы одной сделкой по каждому выпуску. Ставка берётся на дату торгов или на ближайшую предшествующую дату из истории ЦБ.

Повторный расчёт по тому же снимку можно выполнить без сети:

    python -m experiments.finmath.baseline --source data/finmath_baseline/source.json

## Методика

- Бейзлайн использует DCF, корзины, пороги и классификацию аномалий из текущего Oblivion. DCF сопоставляется с чистой рыночной ценой в рублях. Паритет с текущим снапшотом приложения отдельно не измерялся.
- Стратегия держит в равных весах бумаги с сигналом на предыдущем закрытии. Сделки исполняются на первом общем закрытии нового месяца. Для старта используется второе закрытие выборки. При отсутствии сигналов капитал лежит в деньгах с нулевой доходностью. Бенчмарк применяет те же правила исполнения ко всем шести ОФЗ.
- Портфель оценивается по грязной цене, купоны увеличивают денежную позицию на дату выплаты или на первое общее закрытие после неё. Комиссия составляет 10 б.п. от каждого объёма покупки и продажи. Спреды, проскальзывание, налоги и ограничения на дробные лоты не моделируются. Итоговый NAV оценивается по рынку без принудительной продажи.
- Форвардная метка измеряет доходность с закрытия после сигнала до закрытия через 20 общих торговых интервалов после входа, с купонами и комиссией на входе и выходе. Форвардное опережение вычитает среднюю доходность других облигаций той же корзины по сроку и рейтингу. Эти поля используются для оценки после построения сигналов.
- Sharpe и Sortino используют нулевую ставку сравнения и 252 сессии в год. Turnover суммирует объём покупок и продаж относительно NAV перед каждой сделкой. Последние 21 дата без полного горизонта не входят в расчёт hit rate.

## Файлы прогона

В data/finmath_baseline/ сохраняются:

- source.json — снимок входных данных.
- panel.csv — рынок, DCF, сигналы, купоны и форвардные метки по дате и выпуску.
- baseline_nav.csv и benchmark_nav.csv — траектории NAV, доходности, оборот и доля денег.
- metrics.json — охват сигналов, hit rate, MAE, RMSE, доходность, просадка, Sharpe, Sortino, Calmar, оборот и контрольные суммы входов, панели, параметров и кода.

Выборка задана вручную. Результаты описывают эту корзину. Для расширения на корпоративный рынок потребуются исторический универсум, рейтинги на дату и обработка амортизаций и оферт. Гипотезы H1–H3 в этом прогоне не тестируются.

Код эксперимента подготовлен с помощью OpenAI Codex на основе функций Oblivion и материалов проекта.

## Корпоративный пилот

    python -m experiments.finmath.corporate_dataset
    python -m experiments.finmath.corporate_baseline

Вторая команда использует дневные котировки и выплаты TQCB из первой и сохранённую историю ключевой ставки из data/finmath_baseline/source.json. Из выгрузки берутся выпуски с покрытием от 95% наблюдаемых дат, постоянным купоном и единственным погашением после выборки. Частота купона определяется по расписанию. Для всех выпусков используется одинаковый прокси BBB, поскольку исторических рейтингов на дату в источнике нет. Календарь прогона — пересечение валидных дат торгов отобранных выпусков. Остальные правила и комиссия совпадают с пилотом ОФЗ.

Результаты сохраняются в data/finmath_corporate_baseline/. Воспроизвести прогон без повторного отбора и сети:

    python -m experiments.finmath.baseline --source data/finmath_corporate_baseline/source.json --output data/finmath_corporate_baseline

Для сравнения с ключевой ставкой добавлена условная денежная позиция. За каждый календарный день, включая выходные, к ней применяется действующая на начало интервала ставка ЦБ, делённая на 365, с ежедневной капитализацией. Комиссии и налоги у этой серии отсутствуют. Она оценивается на тех же датах, что и облигационные портфели. Денежная позиция внутри сигнального портфеля по-прежнему приносит 0%.

Файл annual_returns.csv содержит дробные доходности между последними наблюдаемыми закрытиями календарных лет. Первый год считается от старта прогона, последний — до конца выборки. Среднегодовой CAGR отдельно записан в metrics.json.

### Расширенная корпоративная выборка

    python -m experiments.finmath.corporate_dataset --isins experiments/finmath/corporate_isins.txt --output data/finmath_corporate_expanded
    python -m experiments.finmath.corporate_baseline --dataset data/finmath_corporate_expanded --output data/finmath_corporate_expanded_baseline --min-basket-size 5

Список ISIN составлен из рублёвых выпусков Excel, размещённых до начала 2022 года и с датой погашения после 2024 года. Для покрытия разных сроков в список вошли кандидаты по годам погашения, включая дополнительную группу длинных выпусков. Затем применяются фильтры корпоративного пилота и берутся общие даты с котировками. Это ретроспективно выбранная фиксированная панель с единым рейтинговым прокси BBB.

При минимуме пять сигнальная корзина активна только при наличии пяти бумаг с пригодными входами для кривой доходности. На каждой дате есть хотя бы одна такая корзина. Выпуски в малых группах не дают торговых сигналов, но включены в равновзвешенный бенчмарк общего набора.

### Стресс-прогон с дефолтами

    python -m experiments.finmath.corporate_dataset --isins experiments/finmath/risky_isins.txt --output data/finmath_risky
    python -m experiments.finmath.risky_baseline

Прогон добавляет к прежней панели корпоративные выпуски с высоким риском и ряд заранее выбранных исторических дефолтов. У обоих портфелей общий набор на каждую дату. Для новых бумаг нужны хотя бы 10 котировок за последние 20 сессий на дату сигнала и цена исполнения. Портфели ребалансируются ежемесячно. Перед ребалансировкой закрываются только позиции со свежей котировкой, остальные оцениваются по последней доступной цене. Сигналы рассчитываются при наличии хотя бы пяти выпусков в корзине. Исторические рейтинги отсутствуют, поэтому сохраняется единый прокси BBB.

При первом подтверждённом пропуске выплаты бумага исключается из торговли, а позиция списывается в сценарии нулевого возмещения. Фактически выплаченный в день дефолта по номиналу купон Росгеологии начислен. Прочие купоны и амортизация до дефолта считаются по расписанию MOEX, подтверждение каждой выплаты отдельно не проводилось. Поздние возмещения не моделируются. Росгеология погасила выпуск в июле 2025 года, за пределами периода прогона. Это ретроспективный стресс-тест с подбором известных дефолтов, поэтому его нельзя интерпретировать как оценку доходности на всём корпоративном рынке.

В data/finmath_risky_baseline/ сохраняются годовые доходности, ежедневные NAV, покрытие корзин и потери по каждой дефолтной позиции.

### Кредитный фильтр и лимит на эмитента

    python -m experiments.finmath.risk_controls

Используется тот же набор и календарь, что в стресс-прогоне. Сравниваются исходный сигнал, фильтр, лимит и оба ограничения. Рыночный прокси кредитного риска пропускает положительную YTM не более чем на 5 п.п. выше ключевой ставки на предыдущем закрытии. Отсутствующая YTM блокирует покупку. Порог выбран для эксперимента после просмотра исходного стресс-прогона. Дефолтные метки используются для учёта убытков, а не для фильтра.

Лимит 10% применяется на ребалансировке к совокупной позиции по юридическому эмитенту, по данным risky_issuers.csv. Сумма, высвобожденная лимитом, остаётся в деньгах под 0%. Если позиция временно недоступна к продаже, её стоимость учитывается в лимите при новых покупках. Между ребалансировками фактические веса могут измениться. Допущения о дефолтах, комиссиях и выплатах из предыдущего прогона сохранены.

### Удержание до погашения

    python -m experiments.finmath.risky_baseline --compare-hold --output data/finmath_hold_to_maturity

На тех же месячных датах свободный кэш после комиссии делится поровну между новыми выпусками с сигналом и доступной котировкой. Уже открытые позиции не продаются и не доводятся до целевых весов. Купоны и амортизация поступают в кэш и могут финансировать последующие покупки. Позиции закрываются при погашении или списываются в сценарии нулевого возмещения при дефолте. Бумаги с погашением после конца 2024 года оцениваются по последней доступной грязной цене, без принудительной продажи.

### Непрерывный прогон 2018–2024

    python -m experiments.finmath.corporate_dataset --isins experiments/finmath/historical_isins.txt --board TQCB --start 2017-12-29 --end 2024-12-31 --output data/finmath_historical_source
    python -m experiments.finmath.corporate_dataset --isins experiments/finmath/historical_isins.txt --board EQOB --start 2017-12-29 --end 2019-12-31 --output data/finmath_historical_eqob
    python -m experiments.finmath.historical_hold

Для рыночных бенчмарков нужны сохранённые снимки за 2018–2022 и 2022–2024. В ранние годы используются закрытия EQOB, при пересечении предпочтение отдаётся фактической котировке TQCB. Календарь основан на датах RUCBITR до конца 2022 года и сохранённых датах RUCBTRNS после. Стратегия держит купленные по сигналам бумаги до погашения или подтверждённого дефолта. Старые выпуски выбраны ретроспективно, преимущественно из бумаг с фиксированным купоном без отметок о дефолте или раннем погашении в исходном Excel. Из стресс-набора сохранены пять проверенных дефолтов. Исторические рейтинги полностью не собраны, используется прокси BBB.

Сводка использует сквозной NAV без перезапуска портфеля в 2022 году. Доходности подпериодов 2018–2022 и 2022–2024 показаны с пересечением в 2022 году. Общий итог 2018–2024 берётся напрямую по NAV и включает 2022 год один раз. Для LQDT в 2020 показана доходность с первого закрытия фонда и учтено дробление 1:1000.

### Фиксированная покупка при новой аномалии

    python -m experiments.finmath.fixed_ticket

Каждый переход от отсутствия аномалии к любой аномалии создаёт заявку на 1 000 ₽ по цене закрытия следующей сессии. Переход между кодами при продолжающейся аномалии новую заявку не создаёт. После исчезновения и повторного появления аномалии разрешена докупка того же выпуска. При отсутствии котировки на сессии исполнения заявка пропускается. Для каждой исполненной заявки вносится 1 001 ₽, включая комиссию. Полученные купоны и погашения учитываются в NAV и остаются в деньгах под 0%. Рыночные и дефолтные допущения сквозного прогона сохранены.

Годовые TWR учитывают внешние взносы на закрытии. XIRR измеряет годовую доходность с учётом дат и сумм взносов. Для денежного бенчмарка те же взносы поступают в те же даты и приносят ключевую ставку с ежедневной капитализацией.

### Бейзлайн относительно рейтингового индекса

    pip install pyarrow scipy
    python -m experiments.finmath.index_baseline
    python -m experiments.finmath.index_baseline --cached

Источник методики оценки — OBLIVION_baseline.pdf. Торговое правило уточнено после подготовки PDF. На следующем торговом закрытии после новой аномалии покупается 1 000 ₽ выпуска плюс комиссия 10 б.п. из отдельного взноса. Позиция удерживается до погашения или дефолта. При повторном возникновении аномалии после её исчезновения делается новая покупка. При отсутствии котировки на сессии исполнения покупка пропускается. Купоны и амортизация поступают в денежную позицию под 0%. Для IR и TE используются месячные изменения индекса TWR портфеля, чтобы внешние взносы не попадали в доходность. При оценке открытых позиций на конец периода используется рыночная стоимость, принудительной продажи нет.

По умолчанию сегмент BBB рассчитывается по истории рейтингов выпусков и сравнивается с национальным индексом совокупного дохода RUCBTRBBBNS. Старый сценарий с прокси запускается только явно через --proxy-rating. К покупкам допускаются бумаги дюрацией от года. Для другого сегмента есть параметры --segment BB и --segment B, для узких корзин 1–3 года — --short-duration. Старые индексы могут покрывать только часть окна, пропуски не заполняются. В расчёт входят месяцы с закрытием портфеля и индекса на обеих границах. Годовые IR и TE рассчитаны на основе месячной выборки. p-value относится к двустороннему t-тесту средней активной доходности против нуля, а не к прямому сравнению двух IR.

Опциональный --ratings принимает CSV с isin,published,rating. Рейтинг используется после даты публикации, пустое значение обозначает отзыв. При наличии истории сигналы пересчитываются по рейтингам на дату. Для смешанного портфеля --weights принимает JSON с фиксированными весами рейтинговых сегментов, заданными до прогона. Опциональный --treatment принимает CSV с date,secid для положительных сигналов и сравнивает его с бейзлайном на тех же месяцах и индексе. При росте IR и p < 0,05 проверяется ограничение TE до 2× исходного и доля крупнейшего рейтингового сегмента в инвестированной части портфеля. При концентрации выше 50% требуется отдельная проверка, в том числе для портфеля из одного сегмента.

### Бенчмарк по рейтинговому составу портфеля

    python -m experiments.finmath.portfolio_index_mix

Прогон пересчитывает сигналы по опубликованным рейтингам выпусков из verified_rating_history.csv и portfolio_rating_updates.csv. Входы с пометкой issuer не используются: это рейтинги эмитента, а не выпуска. До первого известного рейтинга выпуск не входит в сигнальные корзины. Доходность бенчмарка за день взвешивается по рыночным долям портфеля на предыдущем закрытии. AAA соответствует RUCBTRAAANS, AA — RUCBTRAANS, A — RUCBTRANS, BBB — RUCBTRBBBNS. Для B и BB используется широкий индекс ВДО RUCBTRB2B3B с доступной даты, до неё — RUCBTRNS. Позиции без подтверждённого рейтинга сравниваются с RUCBTRNS и отмечаются отдельно.  Доходность денежного остатка принимается равной 0%, как в портфеле. Подбор индексов выполняется по кредитной группе, без динамического совпадения дюрации.

Дневные значения индексов нужны в data/finmath_index_baseline/indices/ под именами тикеров с расширением parquet. Результат включает дневные веса, разрез по годам и месячный расчёт IR и tracking error.

## Walk-forward research on the frozen half-index universe

Install the research dependencies with `python -m pip install -r experiments/finmath/requirements-research.txt`.
On macOS, the XGBoost wheel also requires an OpenMP runtime (`brew install libomp`).
Run from the repository root, using the same inputs as the frozen baseline.

```sh
python -m experiments.finmath.research_hold --default-workbook ~/Downloads/final_result.xlsx
```

Results are written to `data/finmath_half_indices/research/results.json` and
`folds.csv`. The report and the original baseline outputs are not overwritten.
Walk-forward uses a 12-month training window and successive three-month test
windows. For H2 the last 42 trading sessions before each test window are reserved
for calibration with a 20-session label purge before calibration and before test.
Labels use signed net 20-session returns against rating-and-maturity peers from
the signal day, excluding the subject's own return. A label requires an
observable exit or a recorded maturity/default and one comparable peer.
Coupons and principal payments during the window enter the label. The trade
simulation uses the original next-session entry and hold-to-maturity rules.
The out-of-sample baseline and treatments all start flat.
The separate `full_period_portfolios` comparison starts in 2022 with the
original baseline for every variant. It carries accumulated positions into
2023 when the experimental rules become active.

H1 estimates annualized factor risk premia from excess dirty-price returns
including known payments. It uses three factors and a mean-return penalty of 5.
Issues must have observations in at least 70% of the training sessions. A
rating needs at least 10 eligible issues and a positive estimate, otherwise its
fixed issue-rating premium is used. MAE is evaluated on the matched test panel.
Sensitivity weights are 0, 0.25, 0.5, 0.75 and 1. The factor R² recorded by fold
is a training diagnostic. H3 replaces only the curve input in the baseline
classifier. It falls back to the original curve if NSS cannot fit at least ten
distinct durations with full local rank. H4 audits cohort coverage and flags
missing point-in-time financial and rating inputs.

The market history yields one realized trajectory. The fold results are
descriptive. `historical_inference` reports exploratory inference on the
fixed walk-forward predictions, using session-level paired sufficient
statistics. H1 and H2 use one-sided HAC Wald tests, and H3 uses a one-sided
centered circular block bootstrap. All confidence intervals resample paired
session blocks. The primary block is 40 sessions, with 20 and 60 for
sensitivity. Holm correction covers H1–H3 at each block length. This
inference assumes weak dependence and a sufficiently stable series, and
does not account for refitting models under alternative market histories.
To compute the planned paired tests using separately established
independent replications, pass `--independent-replications PATH` with columns
`replication,baseline_mae,treatment_mae,baseline_fpr,treatment_fpr,baseline_hit_rate,treatment_hit_rate`.
The CSV caller is responsible for demonstrating independence and reviewing test
assumptions. Rates in the CSV are fractions.

## Exploratory NSS tuning

Run `python -m experiments.finmath.tune_nss` to compare basket-level and
rating-level NSS curves. The script chooses the maximum 2023 Hit Rate among
rules retaining at least 90% of baseline training signals, then evaluates
that rule on 2024. The end of the tuning period is purged to keep 20-session
labels out of 2024. The portfolio starts under the original strategy and
uses the selected rule from 2024 onward. The output is
`data/finmath_half_indices/research/nss_tuning.json`. Both years were
seen in earlier research, so this split is exploratory.

## Funded baseline and portfolio experiments

The canonical funded baseline is `python -m experiments.finmath.vim_funded_hold`.
Its default requires two simultaneous anomaly flags, uses 1%-of-NAV tickets
from an initial RUB 1 million, and invests residual capital in LQDT.
Use `--min-anomalies 1` to recreate the earlier one-flag funded comparison.

Run `python -m experiments.finmath.vim_funded_hold --min-anomalies 1 --bond-cap 0.50` to
test a 50% cap on bond exposure for purchases funded from LQDT. A new
order is skipped if its full 1%-of-NAV ticket and fee would breach the cap.
Existing bonds remain in the portfolio until maturity or default. The
limit can be exceeded passively by changes in market value.

The rolling bond-put overlay is a separate model experiment, available via
`python -m experiments.finmath.bond_put_overlay`. Its hypothetical option
premiums and payouts are excluded from the funded baseline.

Use `python -m experiments.finmath.vim_funded_hold --min-anomalies 2` to
require at least two simultaneous price, yield, and curve flags. The flag
count uses the underlying thresholds because the display code prioritizes
one signal label and can hide a simultaneous curve flag. Entry occurs on
the next trading session after the combined condition first becomes true.

## NSS and dynamic DCF validation

The Bank of Russia daily OFZ curve archive is required for this experiment.
Use https://www.cbr.ru/hd_base/zcyc_params/ with the range 01.01.2022 to
31.12.2024 and save the HTML locally. From the repository root, run

```sh
python -m experiments.finmath.math_validation --ofz-html /path/to/cbr-ofz-2022-2024.html
python -m experiments.finmath.math_validation_plot
```

Subsequent runs can omit the HTML argument and use the parsed cache under
`data/finmath_half_indices/math_experiments/`. Results and daily NAV
trajectories are saved there. The experiment uses 2022 for calibration and
starts each portfolio flat in LQDT in January 2023. It does not modify the
frozen 2022–2024 benchmark exports.

For the separate full-period holdout, save the Bank of Russia curve archive
through 31.12.2021 and run

```sh
python -m experiments.finmath.math_validation --pre-2022 --ofz-html /path/to/cbr-ofz-pre2022.html
python -m experiments.finmath.math_validation_plot --pre-2022
```

This mode uses 2021 archived corporate quotes and ratings published before
each training date. Early coupon observations supply the historical coupon
frequency where available. Rows without sufficient coupon history are only
eligible for curve calibration. The full-modification portfolios start on
03.01.2022 with the same initial NAV as the baseline. This run writes to
`data/finmath_half_indices/math_experiments/pre_2022/`.

## Exploratory portfolio signal trials

Run `python -m experiments.finmath.portfolio_signal_trials`. The trials use
the frozen two-flag funded baseline and independently test a 2 percentage
point YTM cushion over the key rate, a filter for a quoted-price decline
over 5% relative to the latest observation at least 20 sessions earlier, and
a leave-one-out Theil–Sen curve with robust residual scaling (MAD).
The thresholds are fixed for the exploratory run. The report compares
paired historical portfolio paths using 20-, 40-, and 60-session block
bootstraps with Holm correction across the three trials. Outputs are saved
under `data/finmath_half_indices/signal_trials/`. This is a reused market
history and is not an independent replication test.

## Oblivion 2.0 spread-model research

The preregistered comparison is in `output/research/oblivion_20_protocol.md`.
After reproducing the pre-2022 calibration inputs and canonical funded
baseline, run:

```sh
python -m experiments.finmath.oblivion_20 --issuer-workbook ~/Downloads/final_result.xlsx
python -m experiments.finmath.oblivion_20_report
```

The optional workbook contributes issuer names only. The run freezes the
ten model definitions, ranks models on the 2021 validation split for an
equal-weight two-component ensemble, and evaluates all portfolios at the
same 2022–2024 dates. Raw outputs are under
`data/finmath_half_indices/oblivion_20/`. The report and chart are written
under `output/research/` and `output/charts/`. The independent-replication
tests and a fresh market holdout remain separate from this historical run.

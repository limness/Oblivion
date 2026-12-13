"""Fund frozen Oblivion trades from a fixed cash balance earning the key rate."""
import argparse
import json

from experiments.finmath.core.baseline import key_rate_portfolio, write_csv
from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.core.half_index_hold import DATA, SOURCE


def replay(rows, rates, capital):
    days = [row["date"] for row in rows]
    key = key_rate_portfolio(days, rates)
    cash = capital
    output = []
    for i, (row, reference) in enumerate(zip(rows, key, strict=True)):
        if i:
            cash *= reference["nav"] / key[i - 1]["nav"]
        cash += float(row["coupon_cash"]) + float(row["principal_cash"])
        cash -= float(row["contribution"])
        if cash < -1e-8:
            raise ValueError(f"Insufficient cash for frozen orders on {row['date']}")
        bonds = float(row["nav"]) - float(row["cash"])
        nav = cash + bonds
        output.append(dict(date=row["date"], cash=cash, bonds=bonds, nav=nav,
                           key_only_nav=capital * reference["nav"],
                           bond_weight=bonds / nav if nav else 0))
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capital", type=float, default=1_000_000)
    parser.add_argument("--legacy-2018-2022", action="store_true",
                        help="Use the historical fixed-ticket run, which used a BBB proxy")
    args = parser.parse_args()
    if args.capital <= 0:
        parser.error("--capital must be positive")
    rates = json.loads((DATA / "finmath_corporate_expanded_baseline/source.json").read_text())["rates"]
    directory = SOURCE
    if args.legacy_2018_2022:
        directory = DATA / "finmath_fixed_ticket"
        early = json.loads((DATA / "finmath_market_2018_2022/source.json").read_text())
        rates = {**early["rates"], **rates}
    rows = read_table(directory / "nav.csv")
    if args.legacy_2018_2022:
        rows = [row for row in rows if "2017-12-29" <= row["date"] <= "2022-12-31"]
    output = replay(rows, rates, args.capital)
    write_csv(directory / ("funded_hold_2018_2022.csv" if args.legacy_2018_2022 else "funded_hold.csv"), output)
    end_of_year = {r["date"][:4]: r for r in output if r["date"][:4] != "2017"}
    prior = dict(nav=args.capital, key_only_nav=args.capital)
    for year, row in end_of_year.items():
        print(year, {k: row[k] / prior[k] - 1 for k in ("nav", "key_only_nav")}, row["bond_weight"])
        prior = row
    print("Final", output[-1])
    print("Minimum cash", min(r["cash"] for r in output))
    print("Max bond weight", max(r["bond_weight"] for r in output))
    print("Coupons", sum(float(r["coupon_cash"]) for r in rows))
    print("Principal", sum(float(r["principal_cash"]) for r in rows))
    print("Purchases with contributions", round(sum(float(r["contribution"]) for r in rows) / 1001))


if __name__ == "__main__":
    main()

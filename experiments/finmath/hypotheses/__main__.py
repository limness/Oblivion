"""Run H1–H3, apply the joint tests, and render the report figures."""

import subprocess
import sys


def main():
    for module, *options in (
        ("hypotheses.math_validation", "--pre-2022"),
        ("hypotheses.finmath_h3",),
        ("reporting.finmath_report_assets",),
        ("reporting.math_validation_plot", "--pre-2022"),
    ):
        subprocess.run(
            [sys.executable, "-m", f"experiments.finmath.{module}", *options],
            check=True,
        )


if __name__ == "__main__":
    main()

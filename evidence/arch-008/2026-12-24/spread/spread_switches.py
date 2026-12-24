"""Cross frozen annual decisions and signal eligibility on the same dates. Attribution only."""

from __future__ import annotations
import argparse
from spread_source import NAMES, PRODUCTS, YEARS, HERE, read, require, publish, src
from spread_collect import assemble
from spread_confirmation import TARGET
from spread_confirm_inputs import confirm, inputs
from spread_eval import OUTPUT, validate_book
from spread_account import WALK, operate, metrics, calendar
from spread_allocation import policy
from spread_labels import CASELABEL, amount
from spread_signals import CASES
from spread_stability import file_buffer

HEAD = (
    "品种 代码 成本情景 区间 原年度选择 新年度选择 "
    "原选原信号笔数 原选新信号笔数 新选原信号笔数 新选新信号笔数 "
    "原选原信号元 原选新信号元 新选原信号元 新选新信号元 "
    "总差额元 先改信号元 再改选择元 先改选择元 再改信号元 交互元"
)


def closed_policy(choices):
    require(
        set(choices) == {str(y) for y in YEARS[2:]}
        and all(int(choices[str(y)]["training_end"][:4]) == y - 1 for y in YEARS[2:]),
        "TRAIN_BEFORE",
    )
    return policy(choices)


def effects(a, b, c, d):
    """Exact fen. The effect of changing both is measured along both orders."""
    net = d - a
    filter_first, choice_second = b - a, d - b
    choice_first, filter_second = c - a, d - c
    interaction = filter_second - filter_first
    require(
        interaction == choice_second - choice_first
        and net == filter_first + choice_second == choice_first + filter_second,
        "BOTH_ORDERS",
    )
    return net, filter_first, choice_second, choice_first, filter_second, interaction


def run(check=False):
    archive = assemble(True)
    eligible = confirm(archive, inputs())[0]
    original = read(OUTPUT)["products"]
    updated = read(TARGET)
    pace = src.Pacer()
    buffer, writer = file_buffer(HEAD)
    rows = 0
    for p in PRODUCTS:
        maps = original[p]["choices"], updated["decisions"][p]
        panels = calendar(archive, p), calendar(eligible, p)
        old = original[p]["scores"][WALK]["metrics"]
        new = updated["accounts"][p + "/" + WALK]["values"]
        for case in CASES:
            books = []
            for choices in maps:
                for tape in panels:
                    book = operate(tape, case, policy=closed_policy(choices))
                    validate_book(book, case)
                    require(not book.incomplete, "NO_FROZEN_PATHS")
                    books.append(metrics(book))
            require(books[0] == old[case] and books[3] == new[case], "CROSS_ANCHORS")
            totals = [0] * 6
            for year in [*(str(y) for y in YEARS[2:]), "合计"]:
                whole = year == "合计"
                labels = ["逐年" if whole else q[year]["pick"] or "空仓" for q in maps]
                cash = [b["net"] if whole else b["annual"][year] for b in books]
                counts = [b["trades"] if whole else b["counts"][year] for b in books]
                diff = effects(*cash)
                if whole:
                    require(list(diff) == totals, "NO_EQUITY_RESET")
                else:
                    totals = [a + b for a, b in zip(totals, diff, strict=True)]
                writer.writerow(
                    [NAMES[p], p, CASELABEL[case], year, *labels, *counts, *map(amount, cash), *map(amount, diff)]
                )
                rows += 1
            pace.pace()
    require(rows == 550, "CROSS_ROWS")
    publish(HERE / "selection-effects.csv", buffer.getvalue().encode("utf-8-sig"), check)
    print(rows, "records, 440 cross replays with frozen annual policies")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)

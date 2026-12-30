"""Publish standalone offline reports, using only project-local derived records."""

from __future__ import annotations
import argparse
from html import escape
from session_source import STUDY, PRODUCTS, read, publish, require, prior


def watches():
    from weekly_priority import NAMES
    from weekly_capacity import PROFILES

    data = read(STUDY / "watch-history.json")["records"]
    accounts = read(STUDY / "watch-capacity.json.gz")

    def cells(label, metric, stress, positive):
        return (
            f'<tr><th scope="row">{escape(label)}</th><td>{metric["trades"]}</td>'
            f"<td>{metric['net'] / 100:+,.2f}</td><td>{stress['net'] / 100:+,.2f}</td>"
            f"<td>{metric['dd'] / 100:,.2f}</td><td>{metric['annual']['2026'] / 100:+,.2f}</td>"
            f"<td>{positive} / 260</td></tr>"
        )

    def group(title, body):
        head = ("账户", "笔数", "累计净额", "加压净额", "最大回撤", "其中 2026 年净额", "盈利的 52 周窗口")
        return (
            "<h3>"
            + title
            + '</h3><div class="tablebox"><table><thead><tr>'
            + "".join('<th scope="col">' + name + "</th>" for name in head)
            + "</tr></thead><tbody>"
            + "".join(body)
            + "</tbody></table></div>"
        )

    base = accounts["15/base"]["books"]
    stress = accounts["15/stress"]["books"]
    one = group(
        "每条策略独立使用 100 万元",
        [
            cells(
                title,
                data[key]["base"]["all_through_monday"],
                data[key]["stress"]["all_through_monday"],
                data[key]["base"]["positive"],
            )
            for key, title in NAMES.items()
        ],
    )
    shared = group(
        "每组共用 100 万元，同时只持一组仓位",
        [
            cells(title, base[k]["metric"], stress[k]["metric"], base[k]["weekly"]["positive_52"])
            for k, (title, _, _) in zip(("pair", "three", "three_retry"), PROFILES, strict=True)
        ],
    )
    net = base["three_retry"]["metric"]
    share = net["annual"]["2026"] / net["net"]
    delta = accounts["15/base"]["increments"]["three_retry-three"]
    return (
        '<details id="baseline" class="sheet watch"><summary>三条周度跟踪策略　·　历史净额和共用资金对照</summary>'
        "<p>聚丙烯区间回摆、玉米周区间收复和燃料油相对聚丙烯。金额为元，含开平手续费和滑点。各行独立，不能相加。</p>"
        + one
        + shared
        + f"<p>三条共用资金、允许重试时，重试相对仅试一次多了 {delta['added']} 笔，挤掉 {delta['lost']} 笔。全组净额的 {share:.1%} 集中在 2026 年，仍需新增样本验证。</p>"
        '<p class="hint">历史截至 2026-12-21。最大回撤按日末权益计算。滚动窗口截至 12 月 18 日，高度重叠。'
        '下方的新策略和本表的固定观察规则分别计分。<a href="watch.md">核对未成交原因和同日起点</a></p></details>'
    )


def html(groups):
    label = (groups[0]["name"] if len(groups) == 1 else "十品种") + "分时段回测"
    detail = len(groups) == 1
    body = (STUDY / "report.template").read_text()
    script = (STUDY / "dashboard.js").read_text()
    payload = (
        prior.encode(groups).decode().strip().replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    )
    require("</script" not in payload.lower() and "</script" not in script.lower(), "UNSAFE_SCRIPT")
    page = (
        body.replace("@@TITLE@@", escape(label))
        .replace("@@P@@", "../" if detail else "")
        .replace("@@WATCH@@", "" if detail else watches())
        .replace("@@TOP@@", "../report.html" if detail else "#comparison")
        .replace("@@SCRIPT@@", script)
        .replace("@@DATA@@", payload)
    )
    require("@@" not in page and "https://" not in page and "http://" not in page, "INCOMPLETE_REPORT")
    return page.encode()


def run(check=False):
    groups = []
    for p in PRODUCTS:
        detail = read(STUDY / "products" / (p + "-result.json"))
        require(detail["code"] == p and len(detail["offers"]) == 16, "BAD_PRODUCT_PAGE")
        groups.append(detail)
        publish(STUDY / "products" / (p + ".html"), html([detail]), check)
    page = html(groups)
    publish(STUDY / "report.html", page, check)
    print("reports", len(groups) + 1, "overview bytes", len(page))


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--check", action="store_true")
    run(a.parse_args().check)

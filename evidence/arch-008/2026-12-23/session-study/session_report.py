"""Publish standalone offline reports, using only project-local derived records."""

from __future__ import annotations
import argparse
from html import escape
from session_source import STUDY, PRODUCTS, read, publish, require, prior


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

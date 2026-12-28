"""The attribution page must reflect the archived accounts and disclose the limits of each contrast."""

from html.parser import HTMLParser
import json

from protect_rules import HERE, read
from protect_explain import DEST, MARKER, render, FOCUS, WIDTH
from protect_cross import STORE, PLAN


class Bundle(HTMLParser):
    def __init__(self):
        super().__init__()
        self.capture = False
        self.links = []
        self.data = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script":
            assert not a.get("src")
            self.capture = a.get("type") == "application/json"
        if tag == "a":
            self.links.append(a["href"])

    def handle_endtag(self, tag):
        if tag == "script":
            self.capture = False

    def handle_data(self, data):
        if self.capture:
            self.data.append(data)


def test_offline_explanation_and_interactive_cases():
    text = DEST.read_text()
    assert MARKER not in text and render() == text
    b = Bundle()
    b.feed(text)
    assert (
        len(b.data) == 1
        and len(b.links) >= 12
        and all(":" not in link and not link.startswith("/") for link in b.links)
    )
    assert all((HERE / link).is_file() for link in b.links)
    data = json.loads(b.data[0])
    old = read(STORE)["accounts"]
    assert data["orders"] == WIDTH == 120
    assert len(data["records"]) == 8
    assert [q["key"] for q in data["records"][:2]] == [FOCUS, PLAN["probe"]]
    assert len({r["label"] for r in data["records"]}) == 8
    for r in data["records"]:
        assert set(r["cases"]) == {f"{y}-{c}" for y in (2021, 2023) for c in ("stress", "base")}
        for key, scope in r["cases"].items():
            y, c = key.split("-")
            m = old[r["key"]]["metrics" if y == "2021" else "recent"][c]
            assert (
                scope["net"]
                == sum(scope["annual"].values())
                == scope["gross"] - scope["fee"] - scope["slip"]
                == m["net"]
            )
            assert scope["net"] - scope["year"] - scope["top"] == scope["tail"] == m["after_both"]
            assert all(sum(v[k] for v in scope["parts"]) == scope[k] * WIDTH for k in ("net", "dd", "tail"))
            assert len(scope["parts"]) == 5 and all(v["no"] + v["marginal"] == m["net"] for v in scope["parts"])
            assert bool(scope["miss"]) == old[r["key"]]["gate"]["cost_and_tail"]
            assert len(scope["lag"]) == (3 if scope["miss"] and c == "stress" else 0)
            if scope["miss"]:
                full, skipped, absent = scope["miss"]["rows"]
                assert full[1] == scope["net"] and full[4] == scope["tail"]
                assert absent[2] == 0 and absent[1] == scope["parts"][1]["no"]
                assert sum(v[-1] * (1 if v[0] == "新增" else -1) for v in scope["miss"]["logs"]) == skipped[1] - full[1]

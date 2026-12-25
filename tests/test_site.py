"""The page is a faithful, safe copy of results/matrix.json. It is read back with an HTML parser."""
import copy
import importlib.util
import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location("site_build", ROOT / "site" / "build.py")
site_build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(site_build)

VOID = {"meta", "link", "input", "img"}


class Page(HTMLParser):
    """Per schema: the summary cells, and the text of every row of its table of values."""

    def __init__(self, html: str):
        super().__init__()
        self.cases, self.tags, self.stack = {}, [], []
        self.case = self.cells = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        self.tags.append((tag, attributes))
        if tag == "tbody" and "data-name" in attributes:
            self.case = self.cases[attributes["data-name"]] = {"cells": [], "probes": [], "schema": ""}
        if tag == "tr" and self.case is not None:
            self.cells = {"case": self.case["cells"], "more": None}.get(attributes.get("class"), [])
            if "class" not in attributes and self.stack[-1] == "tbody":
                self.case["probes"].append(self.cells)
        if tag in ("td", "th") and self.cells is not None:
            self.cells.append([attributes.get("class", ""), ""])
        if tag not in VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        assert self.stack.pop() == tag, f"unbalanced {tag} at {self.getpos()}"

    def handle_data(self, data):  # craft-guard: allow tell-name because HTMLParser calls this method by name
        if self.case is not None and "summary" in self.stack and "code" in self.stack:
            self.case["schema"] += data
        elif self.cells and {"td", "th"} & set(self.stack):
            self.cells[-1][1] += data


@pytest.fixture(scope="module")
def matrix():
    return json.loads((ROOT / "results" / "matrix.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def page_html(matrix):
    return site_build.render(matrix)


def test_committed_page_is_what_the_build_writes(page_html, matrix):
    assert (ROOT / "site" / "index.html").read_text(encoding="utf-8") == page_html
    assert site_build.render(copy.deepcopy(matrix)) == page_html


def test_every_cell_and_every_value_is_on_the_page(matrix, page_html):
    cases, engines = Page(page_html).cases, list(matrix["engines"])
    rows = matrix["single"] + matrix["pairs"]
    assert list(cases) == [row["name"].lower() for row in rows]
    for row in rows:
        case = cases[row["name"].lower()]
        assert json.loads(case["schema"]) == row["schema"]
        assert len(case["cells"]) == 1 + len(engines)
        invalid = sum(not probe["valid"] for probe in row["probes"])
        for engine, (kinds, text) in zip(engines, case["cells"][1:]):
            cell = row["engines"][engine]
            assert kinds.split()[0] == cell["label"]
            assert text.startswith(site_build.WORDS[cell["label"]])
            if cell["label"] != "refused":
                assert f"{cell['invalid_accepted']} of {invalid} invalid values got through" in text
            assert ("same without" in text) == bool(cell.get("same_without_keywords"))
        assert len(case["probes"]) == len(row["probes"])
        for probe, shown in zip(row["probes"], case["probes"]):
            value, verdict, *outcomes = [text for _, text in shown]
            assert json.loads(value) == probe["value"]
            assert verdict.startswith("valid" if probe["valid"] else "invalid")
            for engine, text in zip(engines, outcomes, strict=True):
                measured = probe.get(engine, "")
                assert ("got through" in text) == (not probe["valid"] and measured.startswith("accept"))
                assert ("cannot write" in text) == (probe["valid"] and measured == "reject")
                assert ("error" in text) == ("error: " in measured)
                assert ("schema refused" in text) == (engine not in probe)


def test_planted_html_stays_text(matrix):
    planted = '</code></script><img src=x onerror=alert(1)>"\'&{{OPENING}}'
    poisoned = copy.deepcopy(matrix)
    first = poisoned["single"][0]
    first["name"] = f"type {planted}"
    first["schema"]["description"] = planted
    first["probes"][0]["value"] = planted
    first["probes"][-1]["breaks"] = [planted]
    refused = next(row for row in poisoned["single"] if row["engines"]["llguidance"]["label"] == "refused")
    refused["engines"]["llguidance"]["reason"] = planted
    leaky = next(row for row in poisoned["single"] if row["engines"]["llama.cpp"]["label"] == "not_enforced")
    leaky["engines"]["llama.cpp"]["note"] = planted
    for probe in leaky["probes"]:
        if not probe["valid"]:
            probe["value"] = planted
    hostile_engine = json.dumps("</style><img src=x>")
    poisoned = json.loads(json.dumps(poisoned).replace('"llguidance"', hostile_engine))
    html = site_build.render(poisoned)
    page = Page(html)
    assert "<img" not in html
    assert not [name for _, attributes in page.tags for name in attributes if name.startswith("on")]
    case = page.cases[f"type {planted}".lower()]
    assert json.loads(case["probes"][0][0][1]) == planted
    assert planted in case["probes"][-1][1][1]


def test_an_added_engine_gets_a_column_and_no_borrowed_date(matrix):
    extended = copy.deepcopy(matrix)
    extended["engines"]["new-engine"] = "9.9"
    first = extended["single"][0]
    first["engines"]["new-engine"] = first["engines"]["llguidance"]
    for probe in first["probes"]:
        probe["new-engine"] = probe["llguidance"]
    html = site_build.render(extended)
    cases = list(Page(html).cases.values())
    assert cases[0]["cells"][-1][1].startswith("enforced")
    assert cases[1]["cells"][-1][1] == "not measured"
    assert "<th scope=row>new-engine</th><td>9.9</td><td>date not recorded</td>" in html


def test_a_count_the_probes_do_not_support_stops_the_build(matrix):
    wrong = copy.deepcopy(matrix)
    wrong["single"][0]["engines"]["llguidance"]["invalid_accepted"] = 1
    with pytest.raises(ValueError, match="the probes show 0"):
        site_build.render(wrong)


def test_a_value_that_needs_an_odd_spelling_shows_it(matrix, page_html):
    case = Page(page_html).cases["object properties"]
    text = case["cells"][1 + list(matrix["engines"]).index("llguidance")][1]
    assert "3 of 3 invalid values got through" in text and "\\u0061" in text
    assert "All only when a name is escaped or repeated" in text
    wrong = copy.deepcopy(matrix)
    row = next(row for row in wrong["single"] if row["name"] == "object properties")
    del row["engines"]["llguidance"]["only_with_odd_name"]
    with pytest.raises(ValueError, match="only_with_odd_name is 0 but the probes show 3"):
        site_build.render(wrong)


def test_the_page_does_not_promise_that_every_refusal_comes_first(page_html):
    assert "before any token is generated" not in page_html


def test_the_page_loads_nothing_and_prints_no_percentages(page_html):
    assert "default-src 'none'" in page_html
    links = [link for _, attributes in Page(page_html).tags for name, link in attributes.items() if name in ("src", "href")]
    assert [link for link in links if not link.startswith("#")] == ["data:,"]
    assert not re.search(r"url\(|@import|fetch\(", page_html)
    assert not re.search(r"\d ?%", page_html.split("</style>")[1])

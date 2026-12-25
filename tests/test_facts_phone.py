"""A table of facts on a phone (base.html, below 560px): a label and its value side by side.

Below 560px every table stacks into one block per row, and a row's title cell becomes a 16px
heading. For a table of facts that made each one-word fact a heading over its value: Manage Shows'
five facts filled the first screen of a phone."""

from __future__ import annotations

import re

from test_web import _FakeSonarr, web_client  # noqa: F401


def _phone_rules(style: str) -> str:
    """Every rule inside a `@media (max-width: 560px)` block, joined."""
    out, at = [], 0
    while (at := style.find("@media (max-width: 560px) {", at)) != -1:
        depth, i = 0, style.index("{", at)
        for j in range(i, len(style)):
            depth += {"{": 1, "}": -1}.get(style[j], 0)
            if depth == 0:
                out.append(style[i + 1:j])
                break
        at = j
    return re.sub(r"/\*.*?\*/", "", "\n".join(out), flags=re.S)


def _rule(css: str, selector: str) -> str:
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert m, selector
    return m.group(1)


def test_a_fact_and_its_value_stay_side_by_side_on_a_phone(web_client):  # noqa: F811
    client, _, _ = web_client
    _FakeSonarr.series = []
    style = client.get("/").get_data(as_text=True).split("<style>")[1].split("</style>")[0]
    phone = _phone_rules(style)
    row = _rule(phone, "table.facts tbody tr")
    assert "display: grid" in row and "grid-template-columns:" in row
    label = _rule(phone, "table.facts tbody td.title-cell")
    size = re.search(r"font-size:\s*([\d.]+)rem", label)
    assert size and float(size.group(1)) < 1, "not the 1rem heading a series' title cell becomes"


def test_an_episodes_title_block_has_no_rule_between_it_and_its_evidence_on_a_phone(web_client):  # noqa: F811
    client, _, _ = web_client
    style = client.get("/").get_data(as_text=True).split("<style>")[1].split("</style>")[0]
    assert "border-bottom: none" in _rule(_phone_rules(style), "table.verify tbody tr.ep-title")

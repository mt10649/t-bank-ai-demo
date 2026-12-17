"""Checks that the fictional sample data is labelled and internally consistent."""

import json
import re
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
POLICIES = sorted((DATA / "policies").glob("*.md"))


def headings(path):
    return re.findall(r"^## (.+)$", path.read_text(), flags=re.MULTILINE)


def test_every_file_starts_with_the_fictional_notice():
    for path in [*POLICIES, DATA / "faq.md"]:
        assert "Fictional sample data for a demo" in path.read_text().splitlines()[0], path
    customers = json.loads((DATA / "customers.json").read_text())
    assert next(iter(customers)) == "_notice"
    assert "Fictional sample data for a demo" in customers["_notice"]


def test_policies_have_unique_section_headings():
    assert 6 <= len(POLICIES) <= 8
    for path in POLICIES:
        found = headings(path)
        assert found and len(found) == len(set(found)), path


def test_every_faq_source_points_to_a_real_section():
    faq = DATA / "faq.md"
    sources = re.findall(r"^Source: `(.+)`, (.+)$", faq.read_text(), flags=re.MULTILINE)
    assert len(sources) == len(headings(faq)) == 15
    for file, section in sources:
        assert section in headings(DATA / file), (file, section)


def test_customers_have_ids_names_and_products():
    customers = json.loads((DATA / "customers.json").read_text())["customers"]
    assert len({c["id"] for c in customers}) == 6
    assert all(c["name"] and c["products"] for c in customers)
    maria = next(c for c in customers if c["name"].startswith("Maria"))
    assert {p["type"] for p in maria["products"]} == {"cd", "mortgage"}

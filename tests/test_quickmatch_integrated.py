"""Integration tests for /quickmatch mounted on TruNego's FastAPI app."""
import json

from fastapi.testclient import TestClient

import tests  # noqa: F401 - sets DB_PATH=:memory: and TURN_PACE_SECONDS=0
from app.main import app
from quickmatch.engine import DEFAULT


def test_quickmatch_page_and_settings():
    c = TestClient(app)
    html = c.get("/quickmatch").text
    assert c.get("/quickmatch").status_code == 200
    assert "Tell TruNego what you want." in html
    assert "Negotiate for Me" in html
    assert "/static/arena.html" not in html
    assert "Negotiation Timeline" in html

    s = c.get("/api/quickmatch/settings")
    assert s.status_code == 200
    data = s.json()
    assert len(data["sellers"]) == 3
    for forbidden in ("floor", "ceiling"):
        assert forbidden not in json.dumps(data)


def test_quickmatch_nl_extraction():
    c = TestClient(app)
    r = c.post("/api/quickmatch/extract", json={"goal": DEFAULT})
    assert r.status_code == 200
    req = r.json()["requirements"]
    assert req["maximum_budget"] == 45000
    assert req["maximum_delivery_days"] == 5
    assert req["minimum_warranty_years"] == 2
    assert c.post("/api/quickmatch/extract", json={"goal": "cheap laptop"}).status_code == 422


def test_quickmatch_market_3x3_comparison_agreements_and_privacy():
    c = TestClient(app)
    assert c.post("/api/quickmatch/run", json={"goal": DEFAULT}).status_code == 403
    res = c.post("/api/quickmatch/run", json={"goal": DEFAULT, "mode": "market"},
                 headers={"X-TruNego-Demo": "1"})
    assert res.status_code == 200
    events = [json.loads(line) for line in res.text.splitlines() if line]
    end = events[-1]
    assert end["type"] == "result"
    assert len(end["rows"]) == 9 and len(end["selected"]) == 3
    # No double allocation of seller inventory
    matched_sellers = [r["seller"] for r in end["rows"] if r["id"] in end["selected"]]
    assert len(set(matched_sellers)) == len(matched_sellers) == 3

    # Why TruNego? comparison present
    cmp = end["comparison"]
    assert cmp["lowest_bidding"]["seller"] == "Byteworks"
    assert cmp["trunego_negotiated"]["compliant"] is True

    # Proposed agreements generated for matched pairs
    assert len(end["agreements"]) == 3
    assert all(a["agreement_uid"].startswith("TN-QM-") and a["quantity"] == 1 for a in end["agreements"])

    # Confidential fields never exposed
    for k in ("ceiling", "seller_limit", "buyer_limit", "briefs", "zopa", "nash_point", "floor", "fairness_score", "API_KEY"):
        assert f'"{k}"' not in res.text


def test_quickmatch_incompatible_price_and_delivery():
    c = TestClient(app)
    # Incompatible price
    r1 = c.post("/api/quickmatch/run",
                json={"goal": "Laptop under ₹30,000 with 2-year warranty and delivery within 5 days.", "mode": "single", "shop": 1},
                headers={"X-TruNego-Demo": "1"})
    end1 = [json.loads(x) for x in r1.text.splitlines() if x][-1]
    assert end1["selected"] == []

    # Incompatible delivery (1 day < quickest 2 days across all shops)
    r2 = c.post("/api/quickmatch/run",
                json={"goal": "Laptop under ₹49,000 with 2-year warranty and delivery within 1 day.", "mode": "single", "shop": 1},
                headers={"X-TruNego-Demo": "1"})
    end2 = [json.loads(x) for x in r2.text.splitlines() if x][-1]
    assert end2["selected"] == []

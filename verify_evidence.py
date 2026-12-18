"""Check a downloaded JSON file with only the Python standard library."""

import hashlib
import json
import sys
from pathlib import Path


def check(packet):
    r = packet["report"]
    data = json.dumps(
        r, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode()
    if hashlib.sha256(data).hexdigest() != packet["sha256"]:
        raise ValueError("Checksum mismatch")

    def require(test, msg):
        if not test:
            raise ValueError(msg)

    def walk(o):
        if isinstance(o, dict):
            require(
                not {
                    "floor",
                    "budget",
                    "minimum",
                    "api_key",
                    "secret",
                    "password",
                    "token",
                }
                & o.keys(),
                "Private field found",
            )
            for item in o.values():
                walk(item)
        if isinstance(o, list):
            for item in o:
                walk(item)

    walk(r)
    pairs = r["pairs"]
    require(
        {
            (i, j)
            for i in range(1, r["client_count"] + 1)
            for j in range(1, r["seller_count"] + 1)
        }
        == {(p["client"], p["freelancer"]) for p in pairs}
        and len(pairs) == r["client_count"] * r["seller_count"],
        "Bad matrix",
    )
    selected = [p for p in pairs if p["selected"]]
    for role in ("client", "freelancer"):
        require(
            len({p[role] for p in selected}) == len(selected) == r["matched"],
            "Duplicate allocation",
        )
    require(sum(p["proposal"]["price"] for p in selected) == r["total"], "Wrong total")
    require(
        sum(p["checks"] for p in pairs) == r["checks"]
        and sum(p["rounds"] for p in pairs) == r["rounds"],
        "Wrong counts",
    )
    for p in pairs:
        turns = p["transcript"]
        require(p["checks"] == sum("terms" in t for t in turns), "Move count")
        require(p["rounds"] == turns[-1]["round"] <= 5, "Round count")
        if p["proposal"]:
            require(
                turns[-1]["action"] == "accept"
                and turns[-1]["terms"] == turns[-2]["terms"] == p["proposal"]
                and turns[-2]["agent"] != turns[-1]["agent"],
                "Acceptance mismatch",
            )
        else:
            require(
                not p["selected"] and turns[-1]["action"] in {"stop", "walk away"},
                "Invalid walk-away",
            )
    return f"{len(pairs)} pairings, {len(selected)} selected, {r['checks']} moves, INR {r['total']}"


if __name__ == "__main__":
    for path in list(map(Path, sys.argv[1:])) or sorted(
        Path("evidence").glob("*.json")
    ):
        print(path, check(json.loads(path.read_text(encoding="utf8"))))

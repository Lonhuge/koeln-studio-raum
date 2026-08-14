#!/usr/bin/env python3
"""Lightweight watcher: email when a NEW loud-capable studio appears in Köln.

Reuses the scraping + filtering from find_studios.py, diffs against
seen_ids.json committed in the repo, and prints/writes the new ones so a GitHub
Actions workflow can email them. First run seeds silently.

Outputs (via $GITHUB_OUTPUT): has_new, count.  Artifacts: new_studios.txt, seen_ids.json.
"""
from __future__ import annotations
import json, os, sys

from find_studios import scrape_kleinanzeigen, scrape_quoka, is_relevant, MAX_PRICE

ALERT_MAX = 1100          # alert on anything up to a little over budget
STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seen_ids.json")


def main():
    listings = [l for l in (scrape_kleinanzeigen() + scrape_quoka()) if is_relevant(l)]
    matches = {}
    for l in listings:
        if l.score() <= 0:                       # must be loud-suitable
            continue
        if l.price is not None and l.price > ALERT_MAX:
            continue
        matches[l.uid] = l
    print(f"{len(matches)} loud-suitable studios in scan window")

    seeding = not os.path.exists(STATE)
    seen = set()
    if not seeding:
        try:
            seen = set(json.load(open(STATE)).get("uids", []))
        except (OSError, ValueError):
            pass
    new = [m for uid, m in matches.items() if uid not in seen]
    json.dump({"uids": sorted(seen | set(matches))}, open(STATE, "w"))

    gh = os.environ.get("GITHUB_OUTPUT")
    def out(k):
        if gh:
            open(gh, "a").write(k)

    if seeding:
        print(f"SEEDED {len(matches)} listings — no alert on first run.")
        out("has_new=false\ncount=0\n")
        return 0
    if not new:
        print("no new studios.")
        out("has_new=false\ncount=0\n")
        return 0

    lines = [f"{len(new)} neue laute Studio-Räume in Köln (≤ {ALERT_MAX} €):\n"]
    for m in sorted(new, key=lambda x: (x.price if x.price is not None else 9999)):
        pr = f"{m.price} €" if m.price is not None else "Preis a.A."
        tags = ", ".join(m.tags) or "—"
        lines.append(f"• [{pr} · {m.location or 'Köln'}] {m.title}\n  [{tags}]\n  {m.url}\n")
    body = "\n".join(lines)
    open(os.path.join(os.path.dirname(STATE), "new_studios.txt"), "w").write(body)
    print("\n" + body)
    out(f"has_new=true\ncount={len(new)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

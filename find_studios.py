#!/usr/bin/env python3
"""Find a loud-capable music studio / rehearsal space to rent in Köln, ~1000 €/mo.

Same idea as the flat-scraper, retargeted: a loud studio is a commercial/Gewerbe
or dedicated Proberaum problem, not a residential one. No portal has a "loud OK"
filter, so we search the sources that actually list these spaces and score each
listing for loud-suitability (music-ready / industrial / 24h / soundproofed).

Sources
  * kleinanzeigen.de  — the workhorse: Proberaum, Tonstudio, Musikstudio, Atelier,
                        Gewerbehalle, Lagerhalle, Werkstatt (keyword search, Köln)
  * quoka.de          — Ateliers/Übungsräume Köln
  * immoscout24 / immowelt / markt Gewerbe — best-effort (bot-gated; see notes)

Usage:  python find_studios.py            # -> studios.csv + ranked console list
"""

from __future__ import annotations

import csv
import os
import re
import sys
import time

import requests
from bs4 import BeautifulSoup

CITY = "koeln"
KA_LOC = "l945"                 # Kleinanzeigen location code for Köln
MAX_PRICE = 1000                # €/month budget
SOFT_MAX = 1300                 # still show up to here, flagged "über Budget"
HERE = os.path.dirname(os.path.abspath(__file__))

# Keyword searches on Kleinanzeigen (each returns ~12-27 Köln ads).
KA_KEYWORDS = ["proberaum", "tonstudio", "musikstudio", "atelier",
               "gewerbehalle", "lagerhalle", "werkstatt", "gewerbe-halle"]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "de-DE,de;q=0.9",
    # Kleinanzeigen serves a JS-shell (no listings) on a *reused* session cookie,
    # so we use a fresh session per request; drop brotli so requests can decode.
    "Accept-Encoding": "gzip, deflate",
}


def fresh_get(url, referer=None):
    """GET with a brand-new session (fresh cookies) — dodges KA's soft-block."""
    s = requests.Session()
    s.headers.update(HEADERS)
    if referer:
        s.headers["Referer"] = referer
    try:
        return s.get(url, timeout=20)
    except requests.RequestException:
        return None

# ---- loud-suitability scoring -------------------------------------------
LOUD_SIGNALS = {
    "music-ready": ["proberaum", "probenraum", "tonstudio", "musikstudio", "musik",
                    "band", "schlagzeug", "drum", "recording", "übungsraum", "studio"],
    "industrial": ["gewerbegebiet", "industriegebiet", "gewerbehalle", "lagerhalle",
                   "halle", "werkstatt", "freistehend", "gewerbeeinheit", "produktion"],
    "24h-access": ["24 stunden", "24/7", "24h", "rund um die uhr", "jederzeit zugang",
                   "tag und nacht"],
    "soundproofed": ["schallisoliert", "schallschutz", "schallgedämmt", "schalldicht",
                     "schallgedaemmt", "akustik"],
}
# things that argue AGAINST a loud space
NEG_SIGNALS = ["ruhige wohnlage", "wohnhaus", "reihenhaus", "büroetage", "praxis",
               "wohnung", "ruhiges umfeld"]
# a whole/own space vs a shared corner of someone else's room
SHARED_SIGNALS = ["mitbenutzung", "mitnutzung", "anteilig", "stundenweise",
                  "untervermietung", "untermiete", "mitmusiker", "teilzeit",
                  "tagsüber", "stundenbasis", "probetag"]
# free-text keyword search also returns objects for SALE, not spaces — drop these
PRODUCT_NEG = ["werkzeugwagen", "werkstattwagen", "toolcar", "werkbank", "presse",
               "starter-kit", "mikrofon", "audiointerface", "interface ", "mischpult",
               "aufstelldach", "faltenbalg", "zeltbalg", "lochwand", "schränke",
               "hubdach", "camper", "wohnmobil", "anhänger", "gabelstapler",
               "werkstattbuch", "reparaturanleitung", "anleitung", "handbuch",
               "akustik-elemente", "auflösung", "zu verkaufen", "(reste)"]
# an actual rentable space names one of these; pure studio *services* name none
SPACE_SIGNALS = ["vermiet", "zu vermiet", "mieten", " miete", "m²", "qm",
                 "quadratmeter", "proberaum", "probenraum", "gewerberaum",
                 "gewerbeeinheit", "gewerbefläche", "halle", "lagerraum",
                 "lagerhalle", "atelier", "stellplatz", "garage", "fläche",
                 "büro", "gewerbe", "lager", "einheit", "raum"]

PLZ_RE = re.compile(r"\b(\d{5})\b")
KM_RE = re.compile(r"\(\s*\d+\s*km|kommt zu dir|\+\s*\d+\s*km", re.I)


def clean(t):
    return " ".join((t or "").split())


class Listing:
    __slots__ = ("source", "sid", "title", "url", "price", "location", "plz",
                 "desc", "img", "tags", "over_budget", "wanted")

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw.get(k))
        self.tags = self.tags or []

    @property
    def uid(self):
        return f"{self.source}:{self.sid}"

    def score(self):
        text = f"{self.title} {self.desc or ''} {self.location or ''}".lower()
        tags = []
        for tag, words in LOUD_SIGNALS.items():
            if any(w in text for w in words):
                tags.append(tag)
        shared = any(w in text for w in SHARED_SIGNALS)
        if shared:
            tags.append("shared")
        self.tags = tags
        self.wanted = bool(re.search(r"\b(suche|gesucht|suchen)\b", (self.title or "").lower()))
        neg = any(w in text for w in NEG_SIGNALS)
        # Goal: a dedicated, loud, freestanding-ish space near the €1000 budget.
        s = 0
        if "industrial" in tags:      # freestanding hall / Gewerbe = best fit
            s += 30
        if "music-ready" in tags:
            s += 15
        if "soundproofed" in tags:
            s += 12
        if "24h-access" in tags:
            s += 8
        if shared:                    # a corner of someone's room, not your own space
            s -= 25
        if neg:
            s -= 20
        if self.wanted:
            s -= 10
        # reward a real budget (a €50 ad is a shared slot; a proper space costs more)
        if self.price is not None and 300 <= self.price <= MAX_PRICE:
            s += 15
        elif self.price is not None and self.price < 150:
            s -= 10
        return s


def price_of(text):
    if not text:
        return None
    m = re.search(r"(\d[\d.]*)\s*€", text)
    if not m:
        return None
    try:
        return int(m.group(1).replace(".", ""))
    except ValueError:
        return None


# ---- Kleinanzeigen -------------------------------------------------------
def scrape_kleinanzeigen():
    base = "https://www.kleinanzeigen.de"
    seen = {}
    for kw in KA_KEYWORDS:
        url = f"{base}/s-{CITY}/{kw}/k0{KA_LOC}"
        r = fresh_get(url, referer=base)   # fresh session each time
        if r is None:
            print(f"  kleinanzeigen '{kw}': failed")
            continue
        soup = BeautifulSoup(r.text, "lxml")
        arts = soup.select("article.aditem")
        if not arts:
            print(f"  kleinanzeigen '{kw}': 0 (blocked/empty)")
            time.sleep(2.0)
            continue
        for a in arts:
            sid = a.get("data-adid")
            if not sid or sid in seen:
                continue
            href = a.get("data-href", "")
            loc = a.select_one(".aditem-main--top--left")
            title = a.select_one(".text-module-begin") or a.select_one("h2")
            price = a.select_one(".aditem-main--middle--price-shipping--price") \
                or a.select_one("[class*=price]")
            desc = a.select_one(".aditem-main--middle--description")
            img = a.select_one("img")
            loc_txt = clean(loc.get_text(" ", strip=True)) if loc else ""
            plz_m = PLZ_RE.search(loc_txt)
            img_src = None
            if img:
                img_src = img.get("src") or img.get("data-imgsrc") or img.get("data-src")
            seen[sid] = Listing(
                source="kleinanzeigen", sid=sid,
                title=(title.get_text(" ", strip=True) if title else "")[:150],
                url=base + href if href.startswith("/") else href,
                price=price_of(price.get_text(" ", strip=True) if price else ""),
                location=loc_txt, plz=plz_m.group(1) if plz_m else None,
                desc=(desc.get_text(" ", strip=True) if desc else "")[:400],
                img=img_src,
            )
        print(f"  kleinanzeigen '{kw}': {len(arts)} ads")
        time.sleep(2.0)   # be polite
    return list(seen.values())


# ---- quoka ---------------------------------------------------------------
def scrape_quoka():
    url = ("https://www.quoka.de/vermietungen/vermietung-ateliers-uebungsraeume/"
           "koeln/cat_21_2220_ct_119524.html")
    r = fresh_get(url)
    if r is None:
        return []
    soup = BeautifulSoup(r.text, "lxml")
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        m = re.search(r"/(?:vermietungen|detail)[^\"']*?(\d{6,})", a["href"])
        if not m:
            continue
        sid = m.group(1)
        if sid in seen:
            continue
        seen.add(sid)
        card = a
        for _ in range(4):
            if card.parent is None:
                break
            card = card.parent
            if card.name in ("li", "article", "div") and card.get("class"):
                break
        text = " ".join(card.get_text(" ", strip=True).split())
        plz_m = PLZ_RE.search(text)
        out.append(Listing(
            source="quoka", sid=sid,
            title=(a.get_text(" ", strip=True) or "Atelier/Übungsraum")[:150],
            url=a["href"] if a["href"].startswith("http") else "https://www.quoka.de" + a["href"],
            price=price_of(text), location=None,
            plz=plz_m.group(1) if plz_m else None, desc=text[:400], img=None,
        ))
    print(f"  quoka: {len(out)} ads")
    return out


def is_relevant(l):
    """Keep only rentable spaces in the Köln region; drop products & far ads."""
    loc = l.location or ""
    hay = f"{l.title} {l.desc or ''} {loc}".lower()
    if KM_RE.search(loc) or KM_RE.search(hay):        # shippable product, not a room
        return False
    if any(w in hay for w in PRODUCT_NEG):            # tool cart, mic kit, …
        return False
    in_koeln = (l.plz and l.plz[:2] in ("50", "51")) or "köln" in hay or "koeln" in hay
    if not in_koeln:                                  # out-of-region keyword hit
        return False
    if not any(w in hay for w in SPACE_SIGNALS):      # a service, not a space
        return False
    return True


def main():
    print("Scanning sources for loud studio space in Köln …")
    listings = scrape_kleinanzeigen() + scrape_quoka()
    listings = [l for l in listings if is_relevant(l)]

    kept = []
    over = []
    for l in listings:
        l.score()
        if l.price is not None and l.price > SOFT_MAX:
            continue
        if l.price is not None and l.price > MAX_PRICE:
            l.over_budget = True
            over.append(l)
        else:
            l.over_budget = False
            kept.append(l)

    # rank: loud-suitability score desc, then cheaper first
    rank = lambda l: (-l.score(), l.price if l.price is not None else 9999)
    kept.sort(key=rank)
    over.sort(key=rank)

    # CSV
    out_path = os.path.join(HERE, "studios.csv")
    with open(out_path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["source", "title", "price_eur", "over_budget", "location",
                    "tags", "wanted", "url", "img"])
        for l in kept + over:
            w.writerow([l.source, l.title, l.price, l.over_budget, l.location,
                        ",".join(l.tags), l.wanted, l.url, l.img or ""])

    def show(l):
        pr = f"{l.price} €" if l.price is not None else "Preis a.A."
        flag = " ⚠über Budget" if l.over_budget else ""
        w = " · GESUCH?" if l.wanted else ""
        tags = f"  [{', '.join(l.tags)}]" if l.tags else "  [—]"
        print(f"  {pr:>10}{flag}{w} · {l.location or l.plz or '?'}{tags}")
        print(f"     {l.title}")
        print(f"     {l.url}")

    print(f"\n=== {len(kept)} loud-capable studios in Köln ≤ {MAX_PRICE} € "
          f"(+{len(over)} just over budget) ===\n")
    print("TOP MATCHES (best loud-suitability first):")
    for l in kept[:15]:
        show(l)
    if over:
        print(f"\n— Just over {MAX_PRICE} € (≤{SOFT_MAX} €): —")
        for l in over[:5]:
            show(l)
    print(f"\nFull list ({len(kept)+len(over)}) written to {out_path}")


if __name__ == "__main__":
    sys.exit(main())

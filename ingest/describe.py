"""A short "what is this place" line for every place.

Famous places (an OSM wikidata or wikipedia tag) get the first sentences of their English
Wikipedia article. Every other place gets a line built from its OSM tags, such as
"Restaurant serving Hyderabadi and biryani food." Wikipedia text is CC BY-SA, so each
description says where it came from and the website names Wikipedia next to it.

Each place also keeps its own website from OSM, when it lists one.

Saved as descriptions.json next to places.json ({place_id: {"text", "source", "website"?}}),
not inside the place records, so every place still matches contracts/place.schema.json.
"""

from __future__ import annotations

import re
import time

import requests

from .geocode import USER_AGENT

WIKIDATA_API = "https://www.wikidata.org/w/api.php"
WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
HEADERS = {"User-Agent": USER_AGENT}
WIKIDATA_BATCH = 50  # the most ids wbgetentities takes in one request
WIKIPEDIA_BATCH = 20  # the most intros prop=extracts returns in one request
MAX_WIKI_PLACES = 500  # the most popular famous places of a city; a trip needs far fewer
MAX_CHARS = 280

KIND = {
    "restaurant": "Restaurant",
    "cafe": "Café",
    "bakery": "Bakery",
    "bar": "Bar",
    "nightclub": "Nightclub",
    "museum": "Museum",
    "gallery": "Art gallery",
    "palace": "Palace",
    "castle": "Castle or fort",
    "church": "Church",
    "landmark": "Landmark",
    "monument": "Monument",
    "viewpoint": "Viewpoint",
    "park": "Park",
    "garden": "Garden",
    "beach": "Beach",
    "market": "Market",
    "shop": "Shop",
    "neighborhood": "Neighbourhood",
    "day_trip": "Day trip",
}
RELIGION = {
    "hindu": "Hindu temple",
    "muslim": "Mosque",
    "buddhist": "Buddhist temple",
    "jain": "Jain temple",
    "sikh": "Gurdwara",
    "jewish": "Synagogue",
    "shinto": "Shinto shrine",
    "taoist": "Taoist temple",
    "christian": "Church",
}
HISTORIC = {
    "ruins": "Historic ruins",
    "archaeological_site": "Archaeological site",
    "city_gate": "Historic city gate",
    "tower": "Historic tower",
    "fort": "Fort",
    "monastery": "Monastery",
    "citywalls": "Historic city walls",
    "aqueduct": "Historic aqueduct",
    "memorial": "Memorial",
}
_LATIN = re.compile(r"^[\x00-ɏḀ-ỿ -⁯\s]+$")


def _words(value: str) -> str:
    """'indian;biryani' -> 'Indian and biryani'; 'fast_food' -> 'fast food'."""
    parts = [p.strip().replace("_", " ") for p in value.split(";") if p.strip()]
    if not parts:
        return ""
    parts[0] = parts[0][:1].upper() + parts[0][1:]
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def _year(start_date: str) -> str:
    match = re.match(r"^\s*~?(\d{3,4})", start_date or "")
    return match.group(1) if match else ""


def describe_from_tags(tags: dict, categories: list[str]) -> str:
    """One line from the place's OSM tags. Uses the OSM description when it is readable."""
    own = (tags.get("description:en") or tags.get("description") or "").strip()
    if own and _LATIN.match(own) and len(own) > 15:
        return _short(own)

    kind = categories[0] if categories else ""
    label = KIND.get(kind, "Place")
    if tags.get("amenity") == "place_of_worship":
        label = RELIGION.get(tags.get("religion", ""), "Place of worship")
    elif tags.get("historic") in HISTORIC and kind in ("landmark", "monument", "castle", ""):
        label = HISTORIC[tags["historic"]]

    line = label
    cuisine = _words(tags.get("cuisine", ""))
    if cuisine and kind in ("restaurant", "cafe", "bakery", "bar"):
        line += f" serving {cuisine[:1].lower() + cuisine[1:]} food"
    year = _year(tags.get("start_date", ""))
    if year:
        line += f", built in {year}"
    return line + "."


def contacts_from_tags(tags: dict) -> dict:
    """The place's own website from OSM, when it lists one (the "Tickets" link uses it).

    Only http(s) links are kept; a bare "example.com" gets https://. The first of several
    ("a; b") is used.
    """
    out: dict = {}
    site = (tags.get("website") or tags.get("contact:website") or tags.get("url") or "").strip()
    site = site.split(";")[0].strip()
    if site and " " not in site:
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", site):  # no scheme: a bare domain
            site = "https://" + site
        if site.lower().startswith(("http://", "https://")) and len(site) <= 300:
            out["website"] = site
    return out


# How a name is said. Only marks that never appear in a written name count: stress and
# length (ˈ ˌ ː) and IPA-only letters. Letters such as ð, þ, æ, ə or ŋ are left alone,
# because Icelandic, Danish, Azerbaijani or Sami names use them ("Þjóðminjasafn Íslands").
_IPA = "ˈˌːɪʊʃʒʁɐɡɫʔɲʎɾɕʂɨʉɯɤɑɒʌɜɘɵʏɹɻɽʋɣ"
_STRESS = re.compile(rf"[{_IPA}]")
# An English respelling such as KOL-ə-SEE-əm or bur-LIN: hyphenated syllables, stressed
# ones in capitals and the others in lower case.
_RESPELLING = re.compile(r"^(?=.*\b[A-Z]{2,}\b)(?=.*\b[a-zə]+\b)[A-Za-zə]+(?:-[A-Za-zə]+)+$")


def _said(part: str) -> bool:
    """True when this piece is how the name is said rather than a name or translation."""
    return bool(_STRESS.search(part) or _RESPELLING.match(part))


_SQUARE = re.compile(r"\s*\[[^\[\]]*\]")
_LABEL_ONLY = re.compile(r"^[\w ]*:$|^[\w ]*\bpronunciation$", re.IGNORECASE)  # "Italian:"


def _without_saying(part: str) -> str:
    """One piece of a bracket ("Italian: Colosseo [kolosˈsɛːo]") without how it is said."""
    part = _SQUARE.sub("", part)
    part = re.sub(r"\b(?:\w+ )?pronunciation:\s*|\bpronounced\b\s*", "", part, flags=re.IGNORECASE)
    part = " ".join(part.split()).strip(" ,;")
    if not part or _said(part) or _LABEL_ONLY.match(part):
        return ""
    return re.sub(r"\s+[A-Z]\w*:$", "", part)  # "Rotes Rathaus German:" -> "Rotes Rathaus"


def _bracket(inner: str) -> str:
    """The bracket with only the pronunciation removed; '' when nothing else was in it."""
    pieces = re.findall(r"(^|[;,])([^;,]*)", inner)
    # "( ROHM; Italian: Roma)": Wikipedia leaves a space where its audio link was, and a word
    # in capitals there is a respelling. "(NATO; French: OTAN)" has no space and is kept.
    spoken_first = inner.startswith(" ") and re.fullmatch(r"[A-Z]{2,}", pieces[0][1].strip())
    if not (
        spoken_first
        or "[" in inner
        or "pronounc" in inner.lower()
        or any(_said(part.strip()) for _, part in pieces)
    ):
        return f" ({inner})"
    kept: list[str] = []
    for i, (sep, part) in enumerate(pieces):
        part = "" if (i == 0 and spoken_first) else _without_saying(part)
        if part:
            kept.append(part if not kept else f"{sep} {part}")
    return f" ({''.join(kept)})" if kept else ""


def without_pronunciation(text: str) -> str:
    """Leave out how a name is said, keep what it means.

    'The Colosseum ( KOL-ə-SEE-əm; Italian: Colosseo [kolosˈsɛːo]) is'
        -> 'The Colosseum (Italian: Colosseo) is'
    'Campo de' Fiori (Italian: [ˈkampo de ˈfjoːri], lit. 'Field of Flowers') is'
        -> 'Campo de' Fiori (lit. 'Field of Flowers') is'
    'Berlin [bɛʁˈliːn] is' -> 'Berlin is'
    """
    out = re.sub(r"\s*\(([^()]*)\)", lambda m: _bracket(m.group(1)), text)
    out = re.sub(rf"\s*\[[^\[\]]*[{_IPA}][^\[\]]*\]", "", out)  # outside any ( )
    return re.sub(r"\s+([,.;])", r"\1", " ".join(out.split()))


def _short(text: str) -> str:
    """At most MAX_CHARS, cut at the end of a sentence when there is one."""
    text = " ".join(text.split())
    if len(text) <= MAX_CHARS:
        return text
    cut = text[:MAX_CHARS]
    end = cut.rfind(". ")
    return cut[: end + 1] if end > 80 else cut.rsplit(" ", 1)[0] + "…"


def _dict(payload) -> dict:
    """The answer when it is the JSON object asked for; an empty one otherwise."""
    if not isinstance(payload, dict):
        raise ValueError(f"unexpected answer: {type(payload).__name__}")
    return payload


def _wikidata_titles(ids: list[str], get, log) -> dict[str, str]:
    """{wikidata id: English Wikipedia title} for the ids that have an English article."""
    titles: dict[str, str] = {}
    for start in range(0, len(ids), WIKIDATA_BATCH):
        batch = ids[start:start + WIKIDATA_BATCH]
        try:
            resp = get(
                WIKIDATA_API,
                params={
                    "action": "wbgetentities",
                    "ids": "|".join(batch),
                    "props": "sitelinks",
                    "sitefilter": "enwiki",
                    "format": "json",
                },
                headers=HEADERS,
                timeout=30,
            )
            resp.raise_for_status()
            entities = _dict(resp.json()).get("entities") or {}
        except (requests.RequestException, ValueError) as exc:
            log(f"  descriptions: Wikidata unavailable ({exc}); using OSM lines")
            return titles
        for qid, entity in entities.items():
            title = ((entity.get("sitelinks") or {}).get("enwiki") or {}).get("title")
            if title:
                titles[qid] = title
    return titles


def _wikipedia_intros(titles: list[str], get, log) -> dict[str, dict]:
    """{title: {"text"}} from English Wikipedia, following redirects."""
    intros: dict[str, dict] = {}
    for start in range(0, len(titles), WIKIPEDIA_BATCH):
        batch = titles[start:start + WIKIPEDIA_BATCH]
        try:
            resp = get(
                WIKIPEDIA_API,
                params={
                    "action": "query",
                    "prop": "extracts",
                    "exintro": 1,
                    "explaintext": 1,
                    "exsentences": 2,
                    "redirects": 1,
                    "titles": "|".join(batch),
                    "format": "json",
                },
                headers=HEADERS,
                timeout=30,
            )
            resp.raise_for_status()
            query = _dict(resp.json()).get("query") or {}
        except (requests.RequestException, ValueError) as exc:
            log(f"  descriptions: Wikipedia unavailable ({exc}); using OSM lines")
            return intros
        # A redirected title answers under its target's name: map it back.
        back = {r["to"]: r["from"] for r in query.get("redirects", [])}
        back.update({n["to"]: n["from"] for n in query.get("normalized", [])})
        for page in (query.get("pages") or {}).values():
            text = (page.get("extract") or "").strip()
            if text and "may refer to" not in text:
                title = page.get("title", "")
                intros[back.get(title, title)] = {"text": _short(without_pronunciation(text))}
    return intros


# Wikipedia asks API clients to slow down with HTTP 429 when they go too fast (Paris has
# hundreds of famous places). Wait as asked and try again rather than give up on the city.
RATE_LIMIT_TRIES = 4
BATCH_PAUSE_S = 1.0


def _patient(get, sleep, log):
    """get() that waits and retries on 429, and pauses between batches to the same API."""
    last_url: list[str] = []

    def call(url, params=None, **kw):
        if last_url and last_url[-1] == url:
            sleep(BATCH_PAUSE_S)  # the next batch to the same API: be polite
        last_url.append(url)
        for attempt in range(RATE_LIMIT_TRIES):
            resp = get(url, params=params, **kw)
            if getattr(resp, "status_code", 200) != 429 or attempt == RATE_LIMIT_TRIES - 1:
                return resp
            headers = getattr(resp, "headers", None) or {}
            try:
                wait = float(headers.get("Retry-After", 0)) or 2.0 * 2 ** attempt
            except (TypeError, ValueError):
                wait = 2.0 * 2 ** attempt
            log(f"  descriptions: Wikipedia asked us to slow down; waiting {min(wait, 30):.0f} s")
            sleep(min(wait, 30))
        return resp

    return call


def describe_places(
    places: list[dict],
    info: dict[str, dict],
    *,
    wikipedia: bool = True,
    get=requests.get,
    sleep=time.sleep,
    log=print,
) -> dict[str, dict]:
    """{place_id: {"text", "source"}} for every place, plus "website" when the place lists
    one in OpenStreetMap.

    info holds what the OSM element said about each place id: {"tags": {...}}. Wikipedia is
    asked only for famous places, most popular first, and any failure falls back to the
    line built from the tags, so a description never stops a city from loading.
    """
    out: dict[str, dict] = {}
    famous: dict[str, str] = {}  # place id -> English Wikipedia title or wikidata id
    for place in places:
        tags = (info.get(place["id"]) or {}).get("tags") or {}
        out[place["id"]] = {
            "text": describe_from_tags(tags, place.get("categories") or []),
            "source": "openstreetmap",
            **contacts_from_tags(tags),
        }
        wiki = tags.get("wikipedia") or ""
        if wiki.startswith("en:"):
            famous[place["id"]] = "title:" + wiki[3:]
        elif re.fullmatch(r"Q\d+", tags.get("wikidata") or ""):
            famous[place["id"]] = tags["wikidata"]

    if not wikipedia or not famous:
        return out
    get = _patient(get, sleep, log)

    popularity = {p["id"]: float(p.get("popularity") or 0) for p in places}
    by_popularity = sorted(famous, key=lambda pid: -popularity[pid])
    famous = {pid: famous[pid] for pid in by_popularity[:MAX_WIKI_PLACES]}
    qids = sorted({ref for ref in famous.values() if not ref.startswith("title:")})
    qid_titles = _wikidata_titles(qids, get, log) if qids else {}
    title_of = {
        pid: ref[6:] if ref.startswith("title:") else qid_titles.get(ref)
        for pid, ref in famous.items()
    }
    intros = _wikipedia_intros(sorted({t for t in title_of.values() if t}), get, log)
    for pid, title in title_of.items():
        if title and title in intros:
            out[pid].update(text=intros[title]["text"], source="wikipedia")
    log(f"  descriptions: {sum(d['source'] == 'wikipedia' for d in out.values())} from Wikipedia")
    return out


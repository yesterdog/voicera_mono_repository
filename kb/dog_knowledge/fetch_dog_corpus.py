#!/usr/bin/env python3
"""Download an openly licensed dog-knowledge text corpus for the voice assistant's RAG KB.

Stdlib only (urllib, json, csv). Re-runnable: every output file is overwritten.
Writes one UTF-8 .txt per source document into ./data/ next to this script, each
starting with a header block:

    Title: <title>
    Source: <url>
    License: <license>

followed by a blank line and clean prose text.

Usage:
    python3 fetch_dog_corpus.py            # fetch everything
    python3 fetch_dog_corpus.py --wiki-only
    python3 fetch_dog_corpus.py --github-only

See SOURCES.md for the list of sources, licenses and attribution.
"""

import argparse
import csv
import io
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

USER_AGENT = "VoiceraDogKB/1.0 (amarchandradotg@gmail.com)"
REQUEST_DELAY_S = 0.5
DATA_DIR = Path(__file__).resolve().parent / "data"

WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKI_LICENSE = "CC BY-SA 4.0 (https://creativecommons.org/licenses/by-sa/4.0/); text from Wikipedia contributors"

# Requested titles. Redirects are followed by the API (e.g. "Dobermann" style
# variants, "Dog vaccine" -> "Vaccination of dogs"); the resolved title is used.
WIKI_TITLES = [
    # --- Core dog topics ---
    "Dog",
    "Dog breed",
    "Dog type",
    "Puppy",
    "Dog behavior",
    "Dog communication",
    "Dog intelligence",
    "Dog anatomy",
    "Dog coat",
    "Dog ears",
    "Canine tooth",
    "Dog health",
    "Dog food",
    "Dog training",
    "Clicker training",
    "Housebreaking",
    "Crate training",
    "Dog grooming",
    "Canine reproduction",
    "Domestication of the dog",  # requested as "Origin of the domestic dog"
    "Working dog",
    "Mongrel",
    "Toy dog",
    "Lap dog",
    "Dog aggression",
    "Separation anxiety in dogs",
    "Human–canine bond",
    "Cat–dog relationship",
    "Dog walking",
    "Dog park",
    "Dog collar",
    "Leash",
    "Dog daycare",
    "Dog show",
    "Breed standard",
    "Kennel club",
    "Fédération Cynologique Internationale",
    "Kennel Club of India",
    "List of dog sports",
    # --- Health, disease, parasites ---
    "Vaccination of dogs",
    "Rabies",
    "Canine parvovirus",
    "Canine distemper",
    "Canine coronavirus",
    "Kennel cough",
    "Leptospirosis",
    "Babesia canis",
    "Ehrlichiosis (canine)",
    "Rhipicephalus sanguineus",
    "Flea",
    "Dirofilaria immitis",
    "Mange",
    "Canine hip dysplasia",
    "Gastric dilatation volvulus",
    "Cancer in dogs",
    "Obesity in pets",
    "Theobromine poisoning",
    "Grape toxicity in dogs",
    "Neutering",
    "Dog bite",
    # --- Strays, welfare, India, culture ---
    "Free-ranging dog",
    "Indian pariah dog",
    "Animal welfare and rights in India",
    "Prevention of Cruelty to Animals Act, 1960",
    "Animal shelter",
    "Pet adoption",
    "Shvana",  # dogs in Hindu mythology
    "Sarama",
    "Dogs in religion",
    "Cultural depictions of dogs",
    "Dogs in warfare",
    "Laika",
    "Hachikō",
    # --- Working roles ---
    "Assistance dog",
    "Guide dog",
    "Therapy dog",
    "Police dog",
    "Detection dog",
    "Search and rescue dog",
    "Herding dog",
    "Hunting dog",
    "Sled dog",
    "Livestock guardian dog",
    # --- Indian breeds ---
    # "List of dog breeds from India" is table-only (empty plain-text extract), so omitted.
    "Indian Spitz",
    "Rajapalayam dog",
    "Mudhol Hound",
    "Chippiparai",
    "Kombai dog",
    "Rampur Greyhound",
    "Bakharwal dog",
    "Himalayan Sheepdog",  # Gaddi Kutta redirects here
    "Tibetan Mastiff",
    "Bully Kutta",
    "Jonangi",
    "Lhasa Apso",
    # --- Popular breeds (worldwide / common in India) ---
    "Labrador Retriever",
    "German Shepherd",
    "Golden Retriever",
    "Beagle",
    "Pug",
    "Shih Tzu",
    "Rottweiler",
    "Dobermann",
    "Pomeranian dog",
    "Dachshund",
    "Siberian Husky",
    "Boxer (dog breed)",
    "Great Dane",
    "Pit bull",
    "American Pit Bull Terrier",
    "Chihuahua (dog breed)",
    "Cocker Spaniel",
    "Bulldog",
    "French Bulldog",
    "Poodle",
    "St. Bernard (dog breed)",
    "Border Collie",
    "Dalmatian dog",
    "Cavalier King Charles Spaniel",
    "Yorkshire Terrier",
    "Maltese dog",
    "Akita (dog breed)",
    "Shiba Inu",
    "Chow Chow",
    "Belgian Shepherd",
    "Alaskan Malamute",
    "Samoyed dog",
    "Mastiff",
    "Cane Corso",
    "Pekingese",
    "Greyhound",
    "Saluki",
    "Afghan Hound",
    "Basset Hound",
    "Bichon Frisé",
]

# Level-2 sections dropped entirely (with their subsections).
DROP_SECTIONS = {
    "see also", "references", "external links", "further reading", "notes",
    "citations", "sources", "bibliography", "footnotes", "notes and references",
    "references and notes", "explanatory notes", "general and cited references",
    "cited sources", "works cited", "literature", "gallery", "image gallery",
    "photo gallery", "links",
}

# --- GitHub datasets (each license verified via `gh api repos/<repo>/license`) ---
GITHUB_DOG_FACTS = {
    "repo": "DucNgn/Dog-Facts-API-v2",
    "raw": "https://raw.githubusercontent.com/DucNgn/Dog-Facts-API-v2/main/data.json",
    "url": "https://github.com/DucNgn/Dog-Facts-API-v2",
    "license": "MIT (https://github.com/DucNgn/Dog-Facts-API-v2/blob/main/LICENSE)",
}
GITHUB_FCI = {
    "repo": "paiv/fci-breeds",
    "raw": "https://raw.githubusercontent.com/paiv/fci-breeds/main/fci-breeds.csv",
    "url": "https://github.com/paiv/fci-breeds",
    "license": "MIT (https://github.com/paiv/fci-breeds/blob/main/LICENSE); data compiled from the FCI nomenclature",
}


def http_get(url, retries=4):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read().decode("utf-8")
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
            code = getattr(exc, "code", None)
            if attempt == retries - 1 or (code is not None and code < 500 and code != 429):
                raise
            wait = 2 ** (attempt + 1)
            print(f"  retrying in {wait}s after error: {exc}", file=sys.stderr)
            time.sleep(wait)
    raise RuntimeError("unreachable")


def slugify(title):
    s = unicodedata.normalize("NFKD", title.replace("–", "-").replace("—", "-")).encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"[^a-z0-9\s-]", " ", s)
    s = re.sub(r"[\s-]+", "_", s).strip("_")
    return s or "untitled"


def write_doc(filename, title, source, license_, body):
    body = body.strip() + "\n"
    text = f"Title: {title}\nSource: {source}\nLicense: {license_}\n\n{body}"
    path = DATA_DIR / filename
    path.write_text(text, encoding="utf-8")
    return path, len(text)


HEADING_RE = re.compile(r"^(={2,6})\s*(.*?)\s*\1\s*$")


def clean_wiki_extract(text):
    """Turn a MediaWiki explaintext extract into clean prose.

    - drops reference/see-also/etc. tails
    - drops sections that have no prose of their own and no non-empty subsections
    - renders headings as Markdown-style '## Heading' lines
    """
    # Split into (level, heading, lines) sections; level 1 = lead.
    sections = [[1, None, []]]
    for line in text.split("\n"):
        m = HEADING_RE.match(line)
        if m:
            sections.append([len(m.group(1)), m.group(2).strip(), []])
        else:
            sections[-1][2].append(line)

    # Drop unwanted sections and their subsections.
    kept = []
    drop_level = None
    for level, heading, lines in sections:
        if drop_level is not None:
            if level > drop_level:
                continue
            drop_level = None
        if heading and heading.lower() in DROP_SECTIONS:
            drop_level = level
            continue
        kept.append((level, heading, lines))

    def body_of(lines):
        out = "\n".join(lines)
        out = re.sub(r"\{\\displaystyle[^}]*\}", "", out)
        out = re.sub(r"[ \t]+\n", "\n", out)
        out = re.sub(r"\n{3,}", "\n\n", out)
        return out.strip()

    bodies = [body_of(lines) for _, _, lines in kept]

    # A section is non-empty if it, or any of its descendants, has prose.
    n = len(kept)
    has_content = [False] * n
    for i in range(n - 1, -1, -1):
        if bodies[i]:
            has_content[i] = True
            continue
        lvl = kept[i][0]
        j = i + 1
        while j < n and kept[j][0] > lvl:
            if has_content[j]:
                has_content[i] = True
                break
            j += 1

    parts = []
    for (level, heading, _), body, ok in zip(kept, bodies, has_content):
        if not ok:
            continue
        if heading:
            parts.append("#" * level + " " + heading)
        if body:
            parts.append(body)
    return "\n\n".join(parts)


def fetch_wikipedia(titles):
    results, failures, redirects, seen = [], [], [], set()
    for i, requested in enumerate(titles, 1):
        params = {
            "action": "query",
            "prop": "extracts",
            "explaintext": "1",
            "exsectionformat": "wiki",
            "redirects": "1",
            "format": "json",
            "formatversion": "2",
            "titles": requested,
        }
        url = WIKI_API + "?" + urllib.parse.urlencode(params)
        try:
            data = json.loads(http_get(url))
        except Exception as exc:  # noqa: BLE001
            failures.append((requested, f"request failed: {exc}"))
            print(f"[wiki {i}/{len(titles)}] FAIL {requested}: {exc}")
            time.sleep(REQUEST_DELAY_S)
            continue
        query = data.get("query", {})
        for r in query.get("redirects", []):
            redirects.append((r["from"], r["to"]))
        pages = query.get("pages", [])
        page = pages[0] if pages else {}
        if not page or page.get("missing") or page.get("invalid"):
            failures.append((requested, "missing page"))
            print(f"[wiki {i}/{len(titles)}] MISSING {requested}")
        else:
            title = page["title"]
            extract = page.get("extract", "") or ""
            body = clean_wiki_extract(extract)
            if title in seen:
                print(f"[wiki {i}/{len(titles)}] duplicate after redirect: {requested} -> {title}, skipped")
            elif len(body) < 200:
                failures.append((requested, f"extract too short ({len(body)} chars)"))
                print(f"[wiki {i}/{len(titles)}] EMPTY {requested}")
            else:
                seen.add(title)
                src = "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_"), safe="(),_'-.")
                path, n = write_doc(f"wiki_{slugify(title)}.txt", title, src, WIKI_LICENSE, body)
                results.append((path, n))
                print(f"[wiki {i}/{len(titles)}] {title}: {n:,} chars")
        time.sleep(REQUEST_DELAY_S)
    return results, failures, redirects


def fetch_github_dog_facts():
    raw = http_get(GITHUB_DOG_FACTS["raw"])
    items = json.loads(raw)
    facts, seen = [], set()
    for item in items:
        fact = item.get("fact", "") if isinstance(item, dict) else str(item)
        fact = re.sub(r"\s+", " ", fact).strip()
        key = fact.lower()
        if fact and key not in seen:
            seen.add(key)
            facts.append(fact)
    body = (
        "A collection of short general facts about dogs, one fact per line.\n\n"
        + "\n".join(facts)
    )
    return [write_doc(
        "github_dog_facts.txt",
        "Dog facts (Dog-Facts-API-v2 dataset)",
        GITHUB_DOG_FACTS["url"],
        GITHUB_DOG_FACTS["license"],
        body,
    )], len(facts)


def _title_case(s):
    """'GREAT BRITAIN' -> 'Great Britain', 'WEST-SIBERIAN LAIKA' -> 'West-Siberian Laika'."""
    s = re.sub(r"\s+", " ", (s or "").strip())
    return re.sub(r"[^\s\-()/]+", lambda m: m.group(0)[:1].upper() + m.group(0)[1:].lower(), s)


def fetch_github_fci_breeds():
    raw = http_get(GITHUB_FCI["raw"])
    rows = list(csv.DictReader(io.StringIO(raw)))
    lines = []
    for r in rows:
        name = _title_case(r.get("name", ""))
        if not name:
            continue
        group = (r.get("group") or "").strip()
        section = (r.get("section") or "").strip()
        country = _title_case(r.get("country", ""))
        provisional = (r.get("provisional") or "").strip()
        s = f"{name}"
        s += f" is a dog breed from {country}" if country else " is a dog breed"
        s += " recognised by the FCI (Fédération Cynologique Internationale)"
        if provisional:
            s += " on a provisional basis"
        if group:
            s += f", classified in the {group} group"
            if section and section.lower() != group.lower():
                s += f" (section: {section})"
        s += f"; FCI standard number {r.get('id', '').strip()}."
        lines.append(s)
    body = (
        "List of dog breeds recognised by the Fédération Cynologique Internationale (FCI), "
        "the international federation of kennel clubs, with each breed's country of origin "
        "and FCI group. One breed per line.\n\n" + "\n".join(lines)
    )
    return [write_doc(
        "github_fci_breeds.txt",
        "FCI recognised dog breeds (fci-breeds dataset)",
        GITHUB_FCI["url"],
        GITHUB_FCI["license"],
        body,
    )], len(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wiki-only", action="store_true")
    ap.add_argument("--github-only", action="store_true")
    args = ap.parse_args()

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # Remove stale outputs of the parts being regenerated so renamed/dropped sources vanish.
    stale = []
    if not args.github_only:
        stale += list(DATA_DIR.glob("wiki_*.txt"))
    if not args.wiki_only:
        stale += list(DATA_DIR.glob("github_*.txt"))
    for p in stale:
        p.unlink()
    written, failures, redirects = [], [], []

    if not args.github_only:
        res, fails, redirs = fetch_wikipedia(WIKI_TITLES)
        written += res
        failures += fails
        redirects += redirs

    if not args.wiki_only:
        for name, fn in (("dog facts", fetch_github_dog_facts), ("FCI breeds", fetch_github_fci_breeds)):
            try:
                res, count = fn()
                written += res
                print(f"[github] {name}: {count} entries, {res[0][1]:,} chars")
            except Exception as exc:  # noqa: BLE001
                failures.append((name, f"github fetch failed: {exc}"))
                print(f"[github] FAIL {name}: {exc}")
            time.sleep(REQUEST_DELAY_S)

    total = sum(n for _, n in written)
    print("\n=== Summary ===")
    print(f"Output dir     : {DATA_DIR}")
    print(f"Files written  : {len(written)}")
    print(f"Total chars    : {total:,}")
    if written:
        biggest = sorted(written, key=lambda x: -x[1])[:5]
        print("Largest files  : " + ", ".join(f"{p.name} ({n:,})" for p, n in biggest))
    if redirects:
        print(f"Redirects      : {len(redirects)}")
        for a, b in redirects:
            print(f"  {a} -> {b}")
    if failures:
        print(f"Failures       : {len(failures)}")
        for t, why in failures:
            print(f"  {t}: {why}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

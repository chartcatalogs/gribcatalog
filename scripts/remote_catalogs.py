#!/usr/bin/env python3
"""Merge externally maintained catalogs into sources.json.

Data providers that publish their own catalog fragment (same format as
sources.json: {"sources": [...]}) are listed in remote_catalogs.json:

    [
        {"url": "https://example.org/opencpn/sources.json"}
    ]

On every run each fragment is fetched, checked, and its sources replace the
ones merged from that URL before. Merged sources carry a "remote_catalog"
member with their origin URL (grib_pi ignores unknown members) and are kept
together at the end of the "sources" array. The hand-maintained sources
before them are left byte-for-byte unchanged.

If a fragment cannot be fetched or fails the checks, the sources merged from
it earlier are kept, a warning is printed and the script still exits 0, so
other catalog updates in the same workflow run are not blocked.
"""

import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
SOURCES = os.path.join(ROOT, "sources.json")
CONFIG = os.path.join(ROOT, "remote_catalogs.json")
TAG = "remote_catalog"
TAIL = "\n    ]\n}\n"
MAX_SOURCES = 50
MAX_AREAS = 1000
MAX_BYTES = 5 * 1024 * 1024


def warn(msg):
    print(f"warning: {msg}", file=sys.stderr)


def is_https(value):
    return isinstance(value, str) and value.startswith("https://")


def is_text(value):
    return isinstance(value, str) and value.strip() != ""


def clean_source(src, origin):
    """Return a checked copy of one remote source with only known members."""
    if not is_text(src.get("source")):
        raise ValueError("source without a name")
    out = {TAG: origin, "source": src["source"]}
    if "url" in src:
        if not is_https(src["url"]):
            raise ValueError(f"{src['source']}: url must be https")
        out["url"] = src["url"]
    if is_text(src.get("description")):
        out["description"] = src["description"]
    areas = src.get("areas")
    if not isinstance(areas, list) or not areas:
        raise ValueError(f"{src['source']}: no areas")
    out["areas"] = []
    for area in areas:
        b = area.get("boundary") or {}
        keys = ("lat_min", "lon_min", "lat_max", "lon_max")
        if not is_text(area.get("name")) or not all(
                isinstance(b.get(k), (int, float)) and not isinstance(b.get(k), bool) for k in keys):
            raise ValueError(f"{src['source']}: area without a name or boundary")
        if not (-90 <= b["lat_min"] < b["lat_max"] <= 90 and -180 <= b["lon_min"] < b["lon_max"] <= 360):
            raise ValueError(f"{src['source']}/{area['name']}: boundary out of range")
        gribs = []
        for grib in area.get("gribs") or []:
            link = [k for k in ("url", "cat_url") if k in grib]
            if not is_text(grib.get("name")) or len(link) != 1 or not is_https(grib[link[0]]):
                raise ValueError(f"{src['source']}/{area['name']}: grib needs a name and one https url or cat_url")
            g = {"name": grib["name"], link[0]: grib[link[0]]}
            if is_text(grib.get("filename")):
                g["filename"] = grib["filename"]
            gribs.append(g)
        if not gribs:
            raise ValueError(f"{src['source']}/{area['name']}: no gribs")
        out["areas"].append({"name": area["name"], "boundary": {k: b[k] for k in keys}, "gribs": gribs})
    return out


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "gribcatalog-merge"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = resp.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("catalog larger than 5 MB")
    sources = json.loads(data).get("sources")
    if not isinstance(sources, list) or not sources:
        raise ValueError("no sources")
    if len(sources) > MAX_SOURCES:
        raise ValueError(f"more than {MAX_SOURCES} sources")
    cleaned = [clean_source(s, url) for s in sources]
    if sum(len(s["areas"]) for s in cleaned) > MAX_AREAS:
        raise ValueError(f"more than {MAX_AREAS} areas")
    return cleaned


def block(sources):
    return ",\n".join("\n".join("        " + line for line in json.dumps(s, indent=4).splitlines())
                      for s in sources)


def main():
    with open(SOURCES, encoding="utf-8") as fh:
        text = fh.read()
    current = json.loads(text)["sources"]
    local = [s for s in current if TAG not in s]
    remote_old = [s for s in current if TAG in s]
    if current[:len(local)] != local:
        sys.exit(f"error: {TAG} sources must be at the end of sources.json")

    try:
        with open(CONFIG, encoding="utf-8") as fh:
            urls = [entry["url"] for entry in json.load(fh)]
    except FileNotFoundError:
        urls = []

    remote_new = []
    for url in urls:
        if not is_https(url):
            warn(f"{url}: not an https URL, skipped")
            continue
        try:
            fresh = fetch(url)
            print(f"{url}: {len(fresh)} sources, {sum(len(s['areas']) for s in fresh)} areas")
        except Exception as exc:  # keep the last good copy on any failure
            fresh = [s for s in remote_old if s[TAG] == url]
            warn(f"{url}: {exc}; keeping {len(fresh)} previously merged sources")
        remote_new.extend(fresh)

    if remote_new == remote_old:
        print("remote catalogs unchanged")
        return

    # Cut the text right before the first merged source (or at the closing
    # bracket when there is none) so the local part stays exactly as written.
    marker = f',\n        {{\n            "{TAG}":'
    cut = text.find(marker)
    if cut < 0:
        if remote_old or not text.endswith(TAIL):
            sys.exit("error: unexpected layout of sources.json")
        cut = len(text) - len(TAIL)
    new_text = text[:cut] + ("," + "\n" + block(remote_new) if remote_new else "") + TAIL

    merged = json.loads(new_text)["sources"]
    if merged[:len(local)] != local or merged[len(local):] != remote_new:
        sys.exit("error: merge check failed, sources.json not written")
    with open(SOURCES, "w", encoding="utf-8") as fh:
        fh.write(new_text)
    print(f"sources.json updated: {len(local)} local + {len(remote_new)} remote sources")


if __name__ == "__main__":
    main()

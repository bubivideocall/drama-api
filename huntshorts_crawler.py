#!/usr/bin/env python3
"""
HuntShorts -> drama-api crawler.

Mirrors the HuntShorts SDK catalog (appid 95981463) into two static JSON files
that the Drama app reads at runtime, exactly like video_list.csv / posters.csv:

  dramas.json       app-ready catalog: [{id,title,updated,poster,episodes:[{240p,480p,720p}]}]
  huntshorts.json   richer raw dump (desc, categories, tags, covers) for reference
  categories.json   genre list (optional)

Why this works without the app's signing key
---------------------------------------------
Every request needs an `apisignature` header. The server checks it against
`size` / `sortType` / `dataType` (and the device/pkg block) but NOT against
`current` (page number) or `vid`. So one captured signature can be reused for
every page of the list, and one for every per-drama episode fetch. We just
replay captured credentials and vary only `current` / `vid`.

  * LIST creds were captured from a getDefaultDramasList call with
        size=12, sortType=4, dataType=1   -> vary `current` 1..pages
  * EP   creds were captured from a getDefaultDramasList call with
        size=1,  sortType=1, dataType=0   -> vary `vid`

The playInfoUrl / playSign tokens expire (~10-12 days), so this crawler is
meant to run on a schedule (see .github/workflows/refresh-huntshorts.yml) to
keep the committed URLs fresh.

Credentials
-----------
Never commit credentials. Provide them one of two ways:

  1. Environment variables (used by the GitHub Action, from repo Secrets):
       HS_UID, HS_APPID (default 95981463), HS_LANG (default en)
       HS_LIST_SIG, HS_LIST_NONCE, HS_LIST_TS, HS_LIST_TOKEN
       HS_EP_SIG,   HS_EP_NONCE,   HS_EP_TS,   HS_EP_TOKEN
       HS_CAT_SIG,  HS_CAT_NONCE,  HS_CAT_TS,  HS_CAT_TOKEN   (optional)

  2. A local file `huntshorts_creds.json` (git-ignored) with the same keys,
     lowercased without the HS_ prefix, e.g.:
       {
         "uid": "...", "appid": "95981463", "lang": "en",
         "list": {"sig": "...", "nonce": "...", "ts": "...", "token": "..."},
         "ep":   {"sig": "...", "nonce": "...", "ts": "...", "token": "..."},
         "cat":  {"sig": "...", "nonce": "...", "ts": "...", "token": "..."}
       }

When the catalog stops updating, the token has rotated: recapture one list and
one episode request from the app and refresh these values.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
import urllib.error

BASE = "https://developer.huntshorts.ai/sdk/sdk/app"
PKG = "com.dramahouse.shorts.drama"
TIMEOUT = 30
SLEEP = float(os.environ.get("HS_SLEEP", "0.9"))  # politeness delay between requests
RETRIES = 6
# The server rate-limits bursts and rejects the overflow with a generic
# "Signature verification failed". These are the cooldowns (seconds) between
# retries — long enough to ride out the throttle.
BACKOFF = [5, 12, 25, 40, 60]


# --------------------------------------------------------------------------- creds
def _load_creds() -> dict:
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "huntshorts_creds.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def grp(prefix: str) -> dict | None:
        sig = os.environ.get(f"HS_{prefix}_SIG")
        if not sig:
            return None
        return {
            "sig": sig,
            "nonce": os.environ.get(f"HS_{prefix}_NONCE", ""),
            "ts": os.environ.get(f"HS_{prefix}_TS", ""),
            "token": os.environ.get(f"HS_{prefix}_TOKEN", ""),
        }

    creds = {
        "uid": os.environ.get("HS_UID", ""),
        "appid": os.environ.get("HS_APPID", "95981463"),
        "lang": os.environ.get("HS_LANG", "en"),
        "list": grp("LIST"),
        "ep": grp("EP"),
        "cat": grp("CAT"),
    }
    if not (creds["uid"] and creds["list"] and creds["ep"]):
        sys.exit(
            "Missing credentials. Set HS_UID, HS_LIST_* and HS_EP_* env vars, "
            "or create huntshorts_creds.json next to this script "
            "(see the module docstring)."
        )
    return creds


def _headers(c: dict, grp: dict) -> dict:
    return {
        "uid": c["uid"],
        "appid": c["appid"],
        "version": "3.0.3",
        "apisignature": grp["sig"],
        "nonce": grp["nonce"],
        "timestamp": grp["ts"],
        "token": grp["token"],
        "content-type": "application/json; charset=utf-8",
        "user-agent": "okhttp/4.12.0",
    }


# --------------------------------------------------------------------------- http
def _post(endpoint: str, headers: dict, body: dict) -> dict:
    data = json.dumps(body, separators=(",", ":")).encode("utf-8")
    url = f"{BASE}/{endpoint}"
    last = None
    for attempt in range(1, RETRIES + 1):
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            if payload.get("code") != 200:
                dm = (payload.get("data") or {}).get("dataMsg") if isinstance(payload.get("data"), dict) else None
                raise RuntimeError(f"API code={payload.get('code')} dataMsg={dm}")
            return payload
        except Exception as e:  # noqa: BLE001 - retry any transient failure
            last = e
            if attempt < RETRIES:
                wait = BACKOFF[min(attempt - 1, len(BACKOFF) - 1)]
                print(f"    retry {attempt}/{RETRIES - 1} after {wait}s ({e})", flush=True)
                time.sleep(wait)
    raise RuntimeError(f"{endpoint} failed after {RETRIES} tries: {last}")


# --------------------------------------------------------------------------- crawl
def fetch_drama_list(c: dict) -> list[dict]:
    """All dramas, paging with the LIST credentials (vary only `current`)."""
    out: list[dict] = []
    current = 1
    pages = None
    while True:
        body = {
            "baseInfo": {"pkgName": PKG},
            # These four MUST match what the LIST signature was captured with.
            "data": {"current": current, "size": 12, "languageCodes": [c["lang"]],
                     "sortType": 4, "dataType": 1},
        }
        try:
            d = _post("getDefaultDramasList", _headers(c, c["list"]), body)["data"]
        except Exception as e:  # noqa: BLE001 - keep the pages we already have
            print(f"  list page {current} failed, stopping list early: {e}", flush=True)
            break
        recs = d.get("records") or []
        pages = d.get("pages", pages)
        out.extend(recs)
        print(f"  list page {current}/{pages}: +{len(recs)} (total {len(out)})", flush=True)
        if not recs or (pages is not None and current >= pages):
            break
        current += 1
        time.sleep(SLEEP)
    return out


def fetch_episodes(c: dict, vid: str) -> list[dict]:
    """All episodes for one drama, with the EP credentials (vary only `vid`)."""
    body = {
        "baseInfo": {"pkgName": PKG},
        # These MUST match what the EP signature was captured with.
        "data": {"current": 1, "size": 1, "vid": [str(vid)], "languageCodes": [c["lang"]],
                 "sortType": 1, "dataType": 0},
    }
    recs = _post("getDefaultDramasList", _headers(c, c["ep"]), body)["data"].get("records") or []
    if not recs:
        return []
    eps = recs[0].get("episodes") or []
    eps.sort(key=lambda e: e.get("index", 0))
    return eps


def fetch_categories(c: dict) -> list[dict]:
    if not c.get("cat"):
        return []
    body = {"baseInfo": {"pkgName": PKG}, "data": {"contentLanguages": c["lang"]}}
    try:
        return _post("getCategoryList", _headers(c, c["cat"]), body)["data"].get("records") or []
    except Exception as e:  # noqa: BLE001 - categories are optional
        print(f"  categories skipped: {e}", flush=True)
        return []


# --------------------------------------------------------------------------- build
def build_app_drama(drama: dict, episodes: list[dict]) -> dict | None:
    """Map one drama into the app's Series.fromJson shape.

    The playInfoUrl is an adaptive HLS master (360/540/720 in one), so the same
    URL is offered for every quality slot; the player picks the rendition.
    """
    good = [e for e in episodes if e.get("playInfoUrl")]
    if not good:
        return None
    # The playInfoUrl is one adaptive HLS master (360/540/720 in it), so a single
    # quality key is enough — the player picks the rendition, and the app's
    # Episode.urlFor() returns this URL for any requested quality. Storing it once
    # (not per quality) keeps dramas.json ~3x smaller, which matters because every
    # refresh rewrites every URL (new tokens).
    ep_sources = [{"720p": e["playInfoUrl"]} for e in good]
    poster = drama.get("coverImage") or drama.get("thumbnailLarge") or drama.get("thumbnailMedium")
    updated = drama.get("publishTime") or drama.get("createTime") or ""
    return {
        "id": f"hs-{drama['vid']}",   # hs- prefix keeps ids distinct from the CSV source
        "title": drama.get("title") or f"Drama {drama['vid']}",
        "updated": updated,
        "poster": poster,
        "episodes": ep_sources,
    }


def main() -> int:
    c = _load_creds()
    here = os.path.dirname(os.path.abspath(__file__))

    print("Fetching drama list...", flush=True)
    dramas = fetch_drama_list(c)
    print(f"Got {len(dramas)} dramas. Fetching episodes...", flush=True)

    app_catalog: list[dict] = []
    raw: list[dict] = []
    for i, drama in enumerate(dramas, 1):
        vid = drama.get("vid")
        if not vid:
            continue
        try:
            eps = fetch_episodes(c, vid)
        except Exception as e:  # noqa: BLE001 - skip a failing drama, keep the rest
            print(f"  [{i}/{len(dramas)}] vid {vid} episodes failed: {e}", flush=True)
            eps = []
        app = build_app_drama(drama, eps)
        if app:
            app_catalog.append(app)
        raw.append({
            "vid": vid,
            "title": drama.get("title"),
            "desc": drama.get("desc"),
            "total": drama.get("total"),
            "language": drama.get("language"),
            "orientation": drama.get("orientation"),
            "coverImage": drama.get("coverImage"),
            "thumbnailLarge": drama.get("thumbnailLarge"),
            "categories": drama.get("categories"),
            "tags": drama.get("tags"),
            "publishTime": drama.get("publishTime"),
            "episodeCount": len(eps),
            # playInfoUrls live in dramas.json (they change every refresh); keep
            # this reference dump small and stable with metadata only.
            "episodes": [
                {"index": e.get("index"), "id": e.get("id"), "coverImage": e.get("coverImage")}
                for e in eps
            ],
        })
        if i % 10 == 0 or i == len(dramas):
            print(f"  episodes {i}/{len(dramas)}", flush=True)
        time.sleep(SLEEP)

    cats = fetch_categories(c)

    def dump(name: str, obj) -> None:
        with open(os.path.join(here, name), "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=2)
        print(f"Wrote {name} ({len(obj)} items)", flush=True)

    total_eps = sum(len(d["episodes"]) for d in app_catalog)
    dump("dramas.json", app_catalog)
    dump("huntshorts.json", raw)
    if cats:
        dump("categories.json", cats)
    print(f"Done: {len(app_catalog)} playable dramas, {total_eps} episodes.", flush=True)
    if not app_catalog:
        print("WARNING: no playable dramas — credentials/token may have expired.", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

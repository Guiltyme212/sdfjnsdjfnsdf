#!/usr/bin/env python3
"""
fb_ads_scraper.py
=================

Download ad creatives (images + video preview frames, optionally the videos
themselves) from a Facebook Ads Library page, using the *public* Ads Library
interface. No login, password, or cookies required.

How it works
------------
The Ads Library is a public transparency tool. Its web page is a JavaScript
app that loads ad data from Facebook's internal GraphQL endpoint. This script:

  1. Opens the page in a real Chromium browser (via Playwright).
  2. Dismisses the cookie banner if one appears.
  3. Scrolls through the infinite-scroll results until everything is loaded.
  4. Captures the JSON the page itself fetches and extracts the media URLs.
  5. Downloads the creatives to a local folder and writes a metadata CSV.

Because it captures the data the page already requests, it does not need to
log in and does not impersonate your account.

Setup & usage: see README.md

Note: automated access to Facebook is a gray area under Meta's Terms of
Service even for public pages. You are responsible for deciding whether and
how to use this on data you're allowed to collect. Be gentle: keep the
default pauses so you're not hammering their servers.
"""

import argparse
import csv
import hashlib
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

try:
    import requests
except ImportError:
    requests = None

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------

DEFAULT_URL = (
    "https://www.facebook.com/ads/library/"
    "?active_status=active&ad_type=all&country=ALL&is_targeted_country=false"
    "&media_type=all&search_type=page&sort_data[direction]=desc"
    "&sort_data[mode]=total_impressions&view_all_page_id=328627523855071"
)

URL_TEMPLATE = (
    "https://www.facebook.com/ads/library/"
    "?active_status=active&ad_type=all&country=ALL&is_targeted_country=false"
    "&media_type=all&search_type=page&sort_data[direction]=desc"
    "&sort_data[mode]=total_impressions&view_all_page_id={page_id}"
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

# Facebook sometimes prefixes JSON with this anti-JSON-hijacking token.
_FOR_LOOP_PREFIX = re.compile(r"^\s*for\s*\(\s*;\s*;\s*\)\s*;\s*")


def parse_fb_payload(text):
    """Parse a Facebook GraphQL response body into a list of JSON objects.

    The body may be a single JSON object, or several JSON objects concatenated
    (one per line, or back-to-back). Returns whatever decoded successfully.
    """
    if not text:
        return []
    text = _FOR_LOOP_PREFIX.sub("", text.strip())

    objects = []
    decoder = json.JSONDecoder()
    idx = 0
    n = len(text)
    while idx < n:
        # skip whitespace / newlines between concatenated objects
        while idx < n and text[idx] in " \t\r\n":
            idx += 1
        if idx >= n:
            break
        try:
            obj, end = decoder.raw_decode(text, idx)
        except json.JSONDecodeError:
            break
        objects.append(obj)
        idx = end
    return objects


def _key_kind(key):
    """Classify a media URL by the JSON key it was found under.

    Returns 'video', 'image', or None (not a media key we care about).
    """
    k = key.lower()
    if "preview_image" in k or "image_url" in k or k.endswith("imageurl"):
        return "image"
    if "video" in k and "url" in k:
        return "video"
    return None


def collect_media(obj, out):
    """Recursively collect media URLs from a decoded JSON object.

    `out` is a list of dicts: {"url": str, "kind": "image"|"video"}.
    """
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str) and v.startswith("http"):
                kind = _key_kind(k)
                if kind:
                    out.append({"url": v, "kind": kind})
            else:
                collect_media(v, out)
    elif isinstance(obj, list):
        for item in obj:
            collect_media(item, out)


def first_value(obj, *key_names):
    """Recursively find the first string value stored under any of key_names."""
    targets = {k.lower() for k in key_names}
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            for k, v in cur.items():
                if k.lower() in targets and isinstance(v, (str, int)):
                    return str(v)
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return ""


def find_ads(obj, ads):
    """Find ad records (dicts that carry an ad_archive_id) anywhere in the tree."""
    if isinstance(obj, dict):
        lower = {k.lower() for k in obj.keys()}
        if "ad_archive_id" in lower or "adarchiveid" in lower:
            ads.append(obj)
        for v in obj.values():
            find_ads(v, ads)
    elif isinstance(obj, list):
        for item in obj:
            find_ads(item, ads)


def dedupe_key(url):
    """Identify a CDN asset ignoring the expiring query-string tokens."""
    p = urlparse(url)
    return p.netloc.split(".facebook")[0] + p.path  # path uniquely names the asset


def guess_ext(url, kind):
    path = urlparse(url).path
    ext = Path(path).suffix.lower()
    if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".mov"):
        return ext
    return ".mp4" if kind == "video" else ".jpg"


# ---------------------------------------------------------------------------
# Extraction over captured payloads
# ---------------------------------------------------------------------------


def extract(texts, ads_by_id, media_index):
    """Process raw response bodies. Mutates ads_by_id and media_index in place.

    ads_by_id:    {archive_id: {page_name, media: [ {url, kind, dkey} ]}}
    media_index:  {dedupe_key: {url, kind, archive_id, page_name}}
    Returns the number of *new* ads discovered in this batch.
    """
    new_ads = 0
    for text in texts:
        for payload in parse_fb_payload(text):
            ads = []
            find_ads(payload, ads)
            for ad in ads:
                archive_id = (
                    first_value(ad, "ad_archive_id", "adArchiveID") or "unknown"
                )
                if archive_id not in ads_by_id:
                    ads_by_id[archive_id] = {
                        "page_name": first_value(ad, "page_name"),
                        "link": first_value(ad, "link_url", "snapshot_url"),
                        "media": [],
                    }
                    new_ads += 1
                record = ads_by_id[archive_id]

                found = []
                collect_media(ad, found)
                for m in found:
                    dkey = dedupe_key(m["url"])
                    if dkey in media_index:
                        continue
                    media_index[dkey] = {
                        "url": m["url"],
                        "kind": m["kind"],
                        "archive_id": archive_id,
                        "page_name": record["page_name"],
                    }
                    record["media"].append({**m, "dkey": dkey})
    return new_ads


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------


def download_all(media_index, out_dir, include_video, pause):
    if requests is None:
        sys.exit("The 'requests' package is required to download. pip install requests")

    out_dir.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    session.headers.update(
        {"User-Agent": USER_AGENT, "Referer": "https://www.facebook.com/"}
    )

    saved = 0
    skipped_video = 0
    for dkey, m in media_index.items():
        if m["kind"] == "video" and not include_video:
            skipped_video += 1
            continue
        ext = guess_ext(m["url"], m["kind"])
        stem = f"{m['archive_id']}_{hashlib.md5(dkey.encode()).hexdigest()[:8]}"
        dest = out_dir / f"{stem}{ext}"
        m["saved_file"] = dest.name
        if dest.exists():
            continue
        try:
            with session.get(m["url"], stream=True, timeout=60) as resp:
                resp.raise_for_status()
                with open(dest, "wb") as fh:
                    for chunk in resp.iter_content(chunk_size=65536):
                        fh.write(chunk)
            saved += 1
            print(f"  saved {dest.name}  ({m['kind']})")
            time.sleep(pause)
        except Exception as exc:  # noqa: BLE001 - best effort, keep going
            print(f"  ! failed {m['url'][:80]}... -> {exc}")
    if skipped_video:
        print(f"  (skipped {skipped_video} video files; pass --include-video to fetch)")
    return saved


def write_metadata(media_index, ads_by_id, out_dir):
    out_dir.mkdir(parents=True, exist_ok=True)

    csv_path = out_dir / "ads_metadata.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["archive_id", "page_name", "kind", "saved_file", "url"])
        for m in media_index.values():
            writer.writerow(
                [
                    m["archive_id"],
                    m["page_name"],
                    m["kind"],
                    m.get("saved_file", ""),
                    m["url"],
                ]
            )

    json_path = out_dir / "ads_metadata.json"
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(ads_by_id, fh, indent=2, ensure_ascii=False)

    return csv_path, json_path


# ---------------------------------------------------------------------------
# Browser driving
# ---------------------------------------------------------------------------


def dismiss_cookie_banner(page):
    labels = [
        "Allow all cookies",
        "Only allow essential cookies",
        "Accept all",
        "Allow all",
    ]
    for label in labels:
        try:
            btn = page.get_by_role("button", name=re.compile(label, re.I))
            if btn.count() > 0:
                btn.first.click(timeout=3000)
                return
        except Exception:  # noqa: BLE001
            continue


def run_browser(url, headful, max_scrolls, scroll_pause, patience, max_ads):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        sys.exit(
            "Playwright is not installed. Run:\n"
            "    pip install playwright requests\n"
            "    playwright install chromium"
        )

    captured = []  # raw response bodies
    ads_by_id = {}
    media_index = {}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not headful)
        context = browser.new_context(
            user_agent=USER_AGENT,
            viewport={"width": 1366, "height": 900},
            locale="en-US",
        )
        page = context.new_page()

        def on_response(response):
            try:
                if "graphql" in response.url:
                    captured.append(response.text())
            except Exception:  # noqa: BLE001 - some bodies aren't readable
                pass

        page.on("response", on_response)

        print(f"Opening {url}")
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        time.sleep(3)
        dismiss_cookie_banner(page)
        time.sleep(2)

        processed = 0
        stagnant = 0
        for i in range(max_scrolls):
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            time.sleep(scroll_pause)

            # process whatever new payloads arrived
            new_texts = captured[processed:]
            processed = len(captured)
            new_ads = extract(new_texts, ads_by_id, media_index)

            total_ads = len(ads_by_id)
            total_media = len(media_index)
            print(
                f"  scroll {i + 1}/{max_scrolls}: "
                f"{total_ads} ads, {total_media} media (+{new_ads} ads)"
            )

            if max_ads and total_ads >= max_ads:
                print("  reached --max-ads, stopping scroll")
                break

            if new_ads == 0:
                stagnant += 1
                if stagnant >= patience:
                    print("  no new ads loading, stopping scroll")
                    break
            else:
                stagnant = 0

        # final sweep over anything captured after the last scroll
        extract(captured[processed:], ads_by_id, media_index)

        browser.close()

    return ads_by_id, media_index


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main():
    parser = argparse.ArgumentParser(
        description="Scrape ad creatives from a public Facebook Ads Library page."
    )
    parser.add_argument(
        "--url", default=DEFAULT_URL, help="Full Ads Library URL (defaults to the built-in one)."
    )
    parser.add_argument(
        "--page-id", help="Advertiser page id; builds the URL for you (overrides --url)."
    )
    parser.add_argument("--out", default="ads_output", help="Output directory.")
    parser.add_argument(
        "--max-scrolls", type=int, default=200, help="Safety cap on scroll iterations."
    )
    parser.add_argument(
        "--scroll-pause", type=float, default=2.5, help="Seconds to wait between scrolls."
    )
    parser.add_argument(
        "--patience",
        type=int,
        default=4,
        help="Stop after this many consecutive scrolls with no new ads.",
    )
    parser.add_argument(
        "--max-ads", type=int, default=0, help="Stop after this many ads (0 = no limit)."
    )
    parser.add_argument(
        "--include-video",
        action="store_true",
        help="Also download full video files (large). Off by default.",
    )
    parser.add_argument(
        "--download-pause",
        type=float,
        default=0.3,
        help="Seconds to wait between downloads.",
    )
    parser.add_argument(
        "--no-download",
        action="store_true",
        help="Only collect URLs + metadata; do not download files.",
    )
    parser.add_argument(
        "--headful", action="store_true", help="Show the browser window (default: headless)."
    )
    args = parser.parse_args()

    url = URL_TEMPLATE.format(page_id=args.page_id) if args.page_id else args.url
    out_dir = Path(args.out)

    ads_by_id, media_index = run_browser(
        url=url,
        headful=args.headful,
        max_scrolls=args.max_scrolls,
        scroll_pause=args.scroll_pause,
        patience=args.patience,
        max_ads=args.max_ads,
    )

    print(f"\nFound {len(ads_by_id)} ads and {len(media_index)} unique media assets.")

    if not args.no_download:
        print(f"Downloading into {out_dir.resolve()} ...")
        saved = download_all(
            media_index, out_dir, args.include_video, args.download_pause
        )
        print(f"Downloaded {saved} new files.")

    csv_path, json_path = write_metadata(media_index, ads_by_id, out_dir)
    print(f"Metadata written to:\n  {csv_path}\n  {json_path}")

    if len(ads_by_id) == 0:
        print(
            "\nNo ads were captured. Common causes:\n"
            "  - The advertiser has no active ads for country=ALL.\n"
            "  - A cookie/consent wall blocked the page (try --headful to see).\n"
            "  - Facebook changed their internal API. Re-run with --headful to inspect."
        )


if __name__ == "__main__":
    main()

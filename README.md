# Facebook Ads Library scraper

A small tool that downloads ad creatives (images, video preview frames, and
optionally the videos) from a **public** Facebook Ads Library page — the kind
of page you get when you click *"See all ads"* for an advertiser.

It uses the public Ads Library, so **no login, password, or cookies are
needed**. It drives a real Chromium browser, scrolls through every ad, captures
the data the page itself loads, and saves the creatives to a local folder.

> ⚠️ **Please read first.** Automated access to Facebook is a gray area under
> Meta's Terms of Service even on public pages. You are responsible for
> deciding whether to use this for your own competitor research. Keep the
> default pauses so you're gentle on their servers, and don't redistribute
> scraped creatives. There is also an **official Meta Ad Library API**
> (https://www.facebook.com/ads/library/api/) — prefer it where it covers your
> advertiser (best for political / social-issue / EU ads).

## 1. Install (one time)

You need Python 3.9+ on **your own computer** (Facebook blocks cloud/datacenter
IPs, so run this locally, not on a server).

```bash
# from this folder
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate

pip install -r requirements.txt
playwright install chromium      # downloads the browser Playwright drives
```

## 2. Run

The advertiser you asked about is built in as the default, so the simplest run is:

```bash
python fb_ads_scraper.py
```

That will:

- open the Ads Library page headless,
- scroll until all ads are loaded,
- download every image into `ads_output/`,
- write `ads_output/ads_metadata.csv` and `ads_output/ads_metadata.json`.

### Common variations

```bash
# Watch it work in a visible browser window (good for debugging)
python fb_ads_scraper.py --headful

# A different advertiser — just give the page id from the library URL
python fb_ads_scraper.py --page-id 328627523855071

# Or paste a full library URL (with your filters baked in)
python fb_ads_scraper.py --url "https://www.facebook.com/ads/library/?...&view_all_page_id=XXXX"

# Also download the full video files (can be large)
python fb_ads_scraper.py --include-video

# Just collect the URLs + metadata, don't download the files
python fb_ads_scraper.py --no-download

# Save somewhere specific
python fb_ads_scraper.py --out ./competitor_X
```

### All options

| Flag | Default | Meaning |
|------|---------|---------|
| `--url` | built-in | Full Ads Library URL. |
| `--page-id` | — | Advertiser page id; builds the URL for you (overrides `--url`). |
| `--out` | `ads_output` | Output directory. |
| `--max-scrolls` | `200` | Safety cap on scroll iterations. |
| `--scroll-pause` | `2.5` | Seconds between scrolls (raise if ads load slowly). |
| `--patience` | `4` | Stop after this many scrolls with no new ads. |
| `--max-ads` | `0` | Stop after N ads (`0` = no limit). |
| `--include-video` | off | Also download full video files. |
| `--download-pause` | `0.3` | Seconds between downloads. |
| `--no-download` | off | Only write URLs/metadata, skip downloading. |
| `--headful` | off | Show the browser window. |

## 3. What you get

```
ads_output/
├── 1234567890_a1b2c3d4.jpg     # <archive_id>_<hash>.<ext>
├── 1234567890_e5f6a7b8.jpg
├── ...
├── ads_metadata.csv            # archive_id, page_name, kind, saved_file, url
└── ads_metadata.json           # per-ad grouping of all media
```

Files are named by the ad's **archive id**, so creatives from the same ad share
a prefix. The CSV is the easiest way to browse what came from where.

## 4. Troubleshooting

- **"No ads were captured."** Run with `--headful` to see the page. Usual causes:
  a cookie/consent wall, the advertiser has no active ads for `country=ALL`, or
  Facebook changed their internal API.
- **It stops too early.** Increase `--patience` and/or `--scroll-pause` — slow
  connections sometimes need a beat for the next batch to load.
- **CDN download fails / images look broken.** Facebook's image URLs carry
  expiring tokens, so run the download soon after scraping (the script does both
  in one pass by default).
- **Playwright errors on launch.** Make sure you ran `playwright install chromium`.

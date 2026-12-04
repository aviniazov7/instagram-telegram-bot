#!/usr/bin/env python3
"""InstaWatch checker — runs in GitHub Actions, once an hour.

Fetches the watched profile list from the Cloudflare Worker, checks each
public Instagram profile anonymously with instaloader (downloads nothing),
and reports the latest posts back to the Worker, which forwards new ones
to Telegram.

Configuration (environment, never committed):
  WORKER_URL — base URL of the Worker, e.g. https://instawatch.aviniazov7.workers.dev
  WORKER_KEY — shared secret, must match the Worker's WORKER_KEY secret.

Secrets are never printed.
"""

import json
import os
import sys
import traceback
import urllib.error
import urllib.request
from itertools import islice

import instaloader

MAX_POSTS_PER_PROFILE = 12
CAPTION_MAX_CHARS = 500
HTTP_TIMEOUT = 30


def log(msg):
    print(msg, flush=True)


def log_error(msg):
    print(msg, file=sys.stderr, flush=True)


def worker_request(url, key, payload=None):
    """GET (payload None) or POST (payload dict) against the Worker."""
    headers = {
        "X-InstaWatch-Key": key,
        "Accept": "application/json",
        # Cloudflare's edge blocks the default Python-urllib UA (error 1010),
        # so identify as a regular browser.
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    }
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if payload is not None else "GET")
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def post_media(post):
    """Best downloadable media for a post: photo, video, or album.

    Returns a dict the Worker can send to Telegram directly
    (sendPhoto / sendVideo / sendMediaGroup), or None.
    """
    try:
        if post.typename == "GraphSidecar":
            items = []
            for node in post.get_sidecar_nodes():
                if node.is_video and node.video_url:
                    items.append({"type": "video", "media": node.video_url})
                elif node.display_url:
                    items.append({"type": "photo", "media": node.display_url})
            if items:
                return {"kind": "album", "items": items[:10]}
            return None
        if post.is_video:
            url = post.video_url
            return {"kind": "video", "url": url} if url else None
        if post.url:
            return {"kind": "photo", "url": post.url}
    except Exception:
        return None
    return None


def fetch_profile_items(loader, username):
    """Return the latest posts of a public profile, newest first."""
    profile = instaloader.Profile.from_username(loader.context, username)
    items = []
    for post in islice(profile.get_posts(), MAX_POSTS_PER_PROFILE):
        items.append({
            "shortcode": post.shortcode,
            "type": "video" if post.is_video else "photo",
            "caption": (post.caption or "")[:CAPTION_MAX_CHARS],
            "timestamp": int(post.date_utc.timestamp()),
            "media": post_media(post),
        })
    return items


def main():
    worker_url = os.environ.get("WORKER_URL", "").rstrip("/")
    worker_key = os.environ.get("WORKER_KEY", "")
    if not worker_url or not worker_key:
        log_error("WORKER_URL and WORKER_KEY must both be set.")
        return 2

    try:
        watchlist = worker_request(worker_url + "/watchlist", worker_key)
    except urllib.error.HTTPError as e:
        log_error(f"Failed to fetch watchlist: HTTP {e.code}")
        return 1
    except Exception:
        log_error("Failed to fetch watchlist:")
        traceback.print_exc()
        return 1

    usernames = watchlist.get("profiles") or []
    log(f"Watching {len(usernames)} profile(s).")

    loader = instaloader.Instaloader(
        download_pictures=False,
        download_videos=False,
        download_video_thumbnails=False,
        download_geotags=False,
        download_comments=False,
        save_metadata=False,
        compress_json=False,
        max_connection_attempts=2,
    )

    report_profiles = []
    total_items = 0
    failed = 0
    for username in usernames:
        try:
            items = fetch_profile_items(loader, username)
        except Exception as e:
            log_error(f"@{username}: failed ({type(e).__name__}: {e})")
            failed += 1
            continue
        total_items += len(items)
        log(f"@{username}: {len(items)} latest post(s).")
        report_profiles.append({"username": username, "items": items})

    try:
        result = worker_request(
            worker_url + "/report", worker_key,
            {"profiles": report_profiles},
        )
        log(f"Report accepted: {result}")
    except urllib.error.HTTPError as e:
        log_error(f"Failed to send report: HTTP {e.code}")
        return 1
    except Exception:
        log_error("Failed to send report:")
        traceback.print_exc()
        return 1

    log(f"Done: {len(usernames)} checked, {total_items} item(s), {failed} failed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

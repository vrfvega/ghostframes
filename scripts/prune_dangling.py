#!/usr/bin/env python3
"""Remove library symlinks whose debrid target has been evicted.

Decypharr exposes debrid content as a FUSE mount and the Arr applications import
symlinks into /mnt/streaming that point into it. When a provider drops a torrent
the symlink is left dangling, but it still looks like a file to everything above
it: Plex keeps listing the title, the Arr keeps reporting hasFile, and Seerr
therefore keeps reporting the request as available.

This reconciles that state, in the only order that works:

  1. delete the Arr file record   -> the Arr stops claiming the file, and with
                                     autoUnmonitorPreviouslyDownloaded* enabled
                                     the entry goes dormant instead of re-grabbing
  2. delete the symlink           -> Plex can see the file is gone
  3. Plex scan + empty trash      -> the library entry disappears
  4. Seerr availability-sync      -> the request flips back to unavailable

A re-request in Seerr re-monitors the dormant entry and searches again.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 30


def env(name, default=None, required=False):
    v = os.environ.get(name, default)
    if required and not v:
        sys.exit(f"FATAL: {name} is required")
    return v


DRY_RUN = env("DRY_RUN", "false").lower() in ("1", "true", "yes")

STREAMING_ROOTS = [p for p in env("STREAMING_ROOTS", "/mnt/streaming").split(",") if p]
DECYPHARR_MOUNT = env("DECYPHARR_MOUNT", "/mnt/decypharr")

# A partial VFS outage makes every symlink look dangling at once. Refuse to act
# when the blast radius is implausible; a real eviction wave is a small fraction.
MAX_DELETE = int(env("MAX_DELETE", "75"))
MAX_DELETE_PCT = float(env("MAX_DELETE_PCT", "40"))

RADARR_URL = env("RADARR_URL", "http://radarr:7878")
RADARR_KEY = env("RADARR_API_KEY")
SONARR_URL = env("SONARR_URL", "http://sonarr:8989")
SONARR_KEY = env("SONARR_API_KEY")

PLEX_URL = env("PLEX_URL", "http://plex:32400")
PLEX_TOKEN = env("PLEX_TOKEN")
SEERR_URL = env("SEERR_URL", "http://seerr:5055")
SEERR_KEY = env("SEERR_API_KEY")


def log(msg):
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {msg}", flush=True)


def request(url, method="GET", key=None, key_header="X-Api-Key", body=None, raw=False):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if key:
        req.add_header(key_header, key)
    if data:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        payload = r.read()
    if raw:
        return payload.decode("utf-8", "replace")
    return json.loads(payload) if payload.strip() else None


# --------------------------------------------------------------------------- #
# guards
# --------------------------------------------------------------------------- #

def mount_is_healthy():
    """A missing or empty VFS would make the whole library look evicted."""
    if not os.path.isdir(DECYPHARR_MOUNT):
        log(f"GUARD FAIL: {DECYPHARR_MOUNT} is not a directory")
        return False
    alldir = os.path.join(DECYPHARR_MOUNT, "__all__")
    if not os.path.isdir(alldir):
        log(f"GUARD FAIL: {alldir} missing")
        return False
    try:
        n = len(os.listdir(alldir))
    except OSError as e:
        log(f"GUARD FAIL: cannot read {alldir}: {e}")
        return False
    if n == 0:
        log("GUARD FAIL: __all__ is empty; treating as VFS outage")
        return False
    log(f"guard ok: {alldir} has {n} entries")
    return True


def scan_symlinks():
    """Return (dangling, total) symlinks across the streaming roots."""
    dangling, total = [], 0
    for root in STREAMING_ROOTS:
        for dirpath, _dirnames, filenames in os.walk(root):
            for fn in filenames:
                p = os.path.join(dirpath, fn)
                if not os.path.islink(p):
                    continue
                total += 1
                if not os.path.exists(p):
                    dangling.append(p)
    return sorted(dangling), total


# --------------------------------------------------------------------------- #
# arr reconciliation
# --------------------------------------------------------------------------- #

def radarr_records():
    """path -> (label, delete_url) for every movie file Radarr knows about."""
    if not RADARR_KEY:
        return {}
    out = {}
    for m in request(f"{RADARR_URL}/api/v3/movie", key=RADARR_KEY) or []:
        f = m.get("movieFile") or {}
        if f.get("path"):
            out[f["path"]] = (m.get("title", "?"), f"{RADARR_URL}/api/v3/moviefile/{f['id']}")
    return out


def sonarr_records():
    if not SONARR_KEY:
        return {}
    out = {}
    for s in request(f"{SONARR_URL}/api/v3/series", key=SONARR_KEY) or []:
        if (s.get("statistics") or {}).get("episodeFileCount", 0) == 0:
            continue
        files = request(f"{SONARR_URL}/api/v3/episodefile?seriesId={s['id']}", key=SONARR_KEY) or []
        for f in files:
            if f.get("path"):
                out[f["path"]] = (s.get("title", "?"), f"{SONARR_URL}/api/v3/episodefile/{f['id']}")
    return out


def delete_arr_records(dangling):
    """Drop file records first; the Arr then auto-unmonitors instead of re-grabbing."""
    records = {}
    for fetch, name in ((radarr_records, "radarr"), (sonarr_records, "sonarr")):
        try:
            got = fetch()
            log(f"{name}: {len(got)} file records")
            records.update(got)
        except Exception as e:  # a single Arr being down must not block the rest
            log(f"WARN: {name} unreachable ({e}); its records will be left alone")

    deleted = orphans = 0
    for path in dangling:
        hit = records.get(path)
        if not hit:
            orphans += 1
            continue
        title, url = hit
        if DRY_RUN:
            log(f"  [dry-run] would delete Arr record: {title}")
            deleted += 1
            continue
        try:
            request(url, method="DELETE", key=RADARR_KEY if "7878" in url else SONARR_KEY)
            log(f"  deleted Arr record: {title}")
            deleted += 1
        except Exception as e:
            log(f"  ERROR deleting Arr record for {title}: {e}")
    log(f"arr records deleted={deleted} orphaned_links={orphans}")
    return deleted


def delete_symlinks(dangling):
    removed = 0
    for p in dangling:
        # re-check: the VFS may have restored the target since the scan
        if not (os.path.islink(p) and not os.path.exists(p)):
            log(f"  skip (no longer dangling): {p}")
            continue
        if DRY_RUN:
            log(f"  [dry-run] would rm {p}")
            removed += 1
            continue
        try:
            os.unlink(p)
            removed += 1
        except OSError as e:
            log(f"  ERROR removing {p}: {e}")
    log(f"symlinks removed={removed}")
    return removed


def prune_empty_dirs():
    pruned = 0
    for root in STREAMING_ROOTS:
        for dirpath, _dn, _fn in sorted(os.walk(root, topdown=False), key=lambda x: -len(x[0])):
            if os.path.abspath(dirpath) in (os.path.abspath(r) for r in STREAMING_ROOTS):
                continue
            try:
                if not os.listdir(dirpath):
                    if DRY_RUN:
                        pruned += 1
                        continue
                    os.rmdir(dirpath)
                    pruned += 1
            except OSError:
                pass
    log(f"empty dirs pruned={pruned}")


# --------------------------------------------------------------------------- #
# downstream: plex then seerr
# --------------------------------------------------------------------------- #

def plex_refresh_and_trash():
    if not PLEX_TOKEN:
        log("PLEX_TOKEN unset; skipping Plex refresh")
        return
    import re
    sep = "&" if "?" in PLEX_URL else "?"
    try:
        xml = request(f"{PLEX_URL}/library/sections{sep}X-Plex-Token={PLEX_TOKEN}", raw=True)
    except Exception as e:
        log(f"WARN: cannot list Plex sections: {e}")
        return
    keys = re.findall(r'<Directory\b[^>]*?key="(\d+)"', xml)
    if not keys:
        log("WARN: no Plex sections found")
        return
    if DRY_RUN:
        log(f"  [dry-run] would refresh + emptyTrash sections {keys}")
        return
    for k in keys:
        try:
            request(f"{PLEX_URL}/library/sections/{k}/refresh?X-Plex-Token={PLEX_TOKEN}", raw=True)
        except Exception as e:
            log(f"  WARN: refresh section {k}: {e}")
    # trash must only be emptied once scanning has settled, or Plex removes
    # titles it simply has not re-seen yet
    for _ in range(60):
        time.sleep(5)
        try:
            xml = request(f"{PLEX_URL}/library/sections{sep}X-Plex-Token={PLEX_TOKEN}", raw=True)
        except Exception:
            break
        if 'refreshing="1"' not in xml:
            break
    for k in keys:
        try:
            request(f"{PLEX_URL}/library/sections/{k}/emptyTrash?X-Plex-Token={PLEX_TOKEN}",
                    method="PUT", raw=True)
            log(f"  plex section {k}: refreshed + trash emptied")
        except Exception as e:
            log(f"  WARN: emptyTrash section {k}: {e}")


def seerr_sync():
    if not SEERR_KEY:
        log("SEERR_API_KEY unset; skipping availability-sync")
        return
    if DRY_RUN:
        log("  [dry-run] would run seerr availability-sync")
        return
    try:
        request(f"{SEERR_URL}/api/v1/settings/jobs/availability-sync/run",
                method="POST", key=SEERR_KEY)
        log("  seerr availability-sync triggered")
    except Exception as e:
        log(f"  WARN: seerr availability-sync: {e}")


def main():
    log(f"=== prune_dangling start (dry_run={DRY_RUN}) ===")
    if not mount_is_healthy():
        log("aborting: VFS guard failed")
        return 1

    dangling, total = scan_symlinks()
    log(f"symlinks: total={total} dangling={len(dangling)}")
    if not dangling:
        log("nothing to do")
        return 0

    pct = (len(dangling) / total * 100) if total else 0
    if len(dangling) > MAX_DELETE or pct > MAX_DELETE_PCT:
        log(f"ABORT: {len(dangling)} dangling ({pct:.1f}%) exceeds "
            f"MAX_DELETE={MAX_DELETE} / MAX_DELETE_PCT={MAX_DELETE_PCT}. "
            f"This looks like an outage, not eviction. Investigate manually.")
        return 2

    for p in dangling:
        log(f"  dangling: {p}")

    delete_arr_records(dangling)
    if delete_symlinks(dangling):
        prune_empty_dirs()
        plex_refresh_and_trash()
        seerr_sync()

    log("=== done ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())

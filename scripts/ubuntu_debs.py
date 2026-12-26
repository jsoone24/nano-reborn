# SPDX-License-Identifier: MIT
"""Download a pinned Ubuntu package.

The Ubuntu archive drops a package version as soon as a newer one replaces it. Ubuntu's snapshot service and
Launchpad, its build service, keep older versions, so they are asked when the archive no longer has the file. The
caller's SHA-256 decides whether the file is the right one, whichever server it came from.
"""
import hashlib
import os
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SNAPSHOT = 'https://snapshot.ubuntu.com/ubuntu/20261012T120000Z/'
LAUNCHPAD = 'https://launchpad.net/ubuntu/+archive/primary/+files/'


def urls(url):
    """The places to try for an archive URL, in order."""
    name = urllib.parse.unquote(url.rsplit('/', 1)[1])
    pool = [SNAPSHOT + url[url.index('/pool/') + 1:]] if '/pool/' in url else []
    return [url, *pool, LAUNCHPAD + urllib.parse.quote(name)]


def fetch(url, dest, sha256, timeout=60, tries=3):
    """Download url to dest and check it; returns the URL that delivered the file."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name('%s.%d.partial' % (dest.name, os.getpid()))          # another build step may fetch the same file now
    errors = []
    for place in urls(url):
        for attempt in range(tries):
            try:
                with urllib.request.urlopen(place, timeout=timeout) as r, partial.open('wb') as f:
                    shutil.copyfileobj(r, f)
            except urllib.error.HTTPError as e:
                errors.append('%s: HTTP %d' % (place, e.code))
                if e.code in (403, 404, 410):
                    break
            except OSError as e:
                errors.append('%s: %s' % (place, e))
            else:
                with partial.open('rb') as f:
                    got = hashlib.file_digest(f, 'sha256').hexdigest()
                if got == sha256:
                    partial.replace(dest)
                    return place
                errors.append('%s: SHA-256 is %s, expected %s' % (place, got, sha256))
                break
            time.sleep(2 * (attempt + 1))
    partial.unlink(missing_ok=True)
    raise RuntimeError('cannot download ' + dest.name + '\n  ' + '\n  '.join(errors))

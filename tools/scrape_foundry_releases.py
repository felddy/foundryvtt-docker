#!/usr/bin/env python3
"""Scrape stable Foundry VTT releases and emit Renovate datasource JSON.

Foundry VTT publishes no machine-readable release feed.  The licensed
download page, however, lists every downloadable build grouped by release
channel the moment it becomes available, so that is what this script reads
(felddy/foundryvtt-docker#1636 records why other signals are unreliable).

The script logs into foundryvtt.com with the ``FOUNDRY_USERNAME`` and
``FOUNDRY_PASSWORD`` environment variables (the same credentials the
container uses), fetches the account's licenses page, parses the
"Stable Releases" option group from the build selector, and writes a JSON
document in the shape Renovate's custom datasource expects::

    {
      "homepage": "https://foundryvtt.com",
      "sourceUrl": "https://github.com/foundryvtt/foundryvtt",
      "releases": [
        {
          "version": "14.371.0",
          "changelogUrl": "https://foundryvtt.com/releases/14.371"
        },
        ...
      ]
    }

Foundry versions have two components (``<generation>.<build>``); a ``.0``
patch level is appended so the published versions compare as semver against
``src/version.txt``, whose patch level release-please bumps for image-only
fixes.  Releases that predate the generation.build scheme (the 0.x era) are
omitted.
"""

from __future__ import annotations

# Standard Python Libraries
import argparse
from collections.abc import Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
import http.cookiejar
import json
import os
import re
import sys
import urllib.parse
import urllib.request

BASE_URL = "https://foundryvtt.com"
LOGIN_URL = BASE_URL + "/auth/login/"
LICENSES_URL = BASE_URL + "/me/licenses"
STABLE_GROUP_LABEL = "Stable Releases"
USER_AGENT = (
    "foundryvtt-docker release-check" " (+https://github.com/felddy/foundryvtt-docker)"
)

CSRF_TOKEN_RE = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')


class ScrapeError(Exception):
    """Raised when the site does not look the way this script expects."""


@dataclass(frozen=True)
class StableRelease:
    """A downloadable stable release parsed from the build selector."""

    generation: int
    build: int

    @property
    def foundry_version(self) -> str:
        """Return the upstream two-component version, e.g. ``14.371``."""
        return f"{self.generation}.{self.build}"


class BuildSelectParser(HTMLParser):
    """Collect the option groups of the ``<select name="build">`` element.

    The licenses page groups downloadable builds by release channel::

        <select name="build" ...>
          <optgroup label="Recommended Releases">...</optgroup>
          <optgroup label="Stable Releases">
            <option value="371" data-generation="14">
              Release 14.371 (Build 371)
            </option>
            ...

    ``groups`` maps each optgroup label to its options as
    ``(value, data-generation, text)`` tuples.
    """

    def __init__(self) -> None:
        """Initialize an empty parser."""
        super().__init__()
        self.groups: dict[str, list[tuple[str, str, str]]] = {}
        self._in_build_select = False
        self._group_label: str | None = None
        self._option_attrs: tuple[str, str] | None = None
        self._option_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Track entry into the build select, its optgroups, and options."""
        attr_map = dict(attrs)
        if tag == "select":
            self._in_build_select = attr_map.get("name") == "build"
        elif not self._in_build_select:
            return
        elif tag == "optgroup":
            self._group_label = attr_map.get("label")
        elif tag == "option" and self._group_label is not None:
            value = attr_map.get("value") or ""
            generation = attr_map.get("data-generation") or ""
            self._option_attrs = (value, generation)
            self._option_text = []

    def handle_data(self, data: str) -> None:
        """Accumulate the text of the option currently being parsed."""
        if self._option_attrs is not None:
            self._option_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        """Record completed options and close optgroup / select scopes."""
        if not self._in_build_select:
            return
        if tag == "option" and self._option_attrs is not None:
            value, generation = self._option_attrs
            text = " ".join("".join(self._option_text).split())
            label = self._group_label or ""
            self.groups.setdefault(label, []).append((value, generation, text))
            self._option_attrs = None
        elif tag == "optgroup":
            self._group_label = None
        elif tag == "select":
            self._in_build_select = False


def parse_stable_releases(html: str) -> list[StableRelease]:
    """Extract stable releases from the licenses page HTML, newest first.

    Only entries using the modern ``<generation>.<build>`` numbering are
    returned: the option title must contain exactly the version implied by
    its ``data-generation`` and build attributes, which excludes the 0.x
    legacy releases.
    """
    parser = BuildSelectParser()
    parser.feed(html)
    if not parser.groups:
        raise ScrapeError("no build selector found on the licenses page")
    options = parser.groups.get(STABLE_GROUP_LABEL)
    if not options:
        raise ScrapeError(
            f'no "{STABLE_GROUP_LABEL}" option group found; '
            f"saw groups: {sorted(parser.groups)}"
        )

    releases = set()
    for value, generation, text in options:
        if not (value.isdigit() and generation.isdigit()):
            continue
        release = StableRelease(generation=int(generation), build=int(value))
        if f"Release {release.foundry_version} " in text + " ":
            releases.add(release)
    if not releases:
        raise ScrapeError(
            "no stable releases matched the expected "
            '"Release <generation>.<build>" numbering'
        )
    return sorted(releases, key=lambda r: (r.generation, r.build), reverse=True)


def build_document(releases: Sequence[StableRelease]) -> dict:
    """Render releases as the JSON document Renovate's datasource reads."""
    return {
        "homepage": BASE_URL,
        "sourceUrl": "https://github.com/foundryvtt/foundryvtt",
        "releases": [
            {
                "version": f"{release.foundry_version}.0",
                "changelogUrl": (f"{BASE_URL}/releases/{release.foundry_version}"),
            }
            for release in releases
        ],
    }


def fetch_licenses_page(username: str, password: str) -> str:
    """Log into foundryvtt.com and return the licenses page HTML."""
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [
        ("User-Agent", USER_AGENT),
        ("Referer", BASE_URL),
    ]

    front_page = opener.open(BASE_URL, timeout=30).read().decode()
    token_match = CSRF_TOKEN_RE.search(front_page)
    if not token_match:
        raise ScrapeError("no CSRF token found on the front page")

    form = urllib.parse.urlencode(
        {
            "csrfmiddlewaretoken": token_match.group(1),
            "next": "/",
            "password": password,
            "username": username,
        }
    ).encode()
    opener.open(urllib.request.Request(LOGIN_URL, data=form), timeout=30)
    if not any(cookie.name == "sessionid" for cookie in jar):
        raise ScrapeError("login failed: no session cookie was issued")

    return opener.open(LICENSES_URL, timeout=30).read().decode()


def main(argv: Sequence[str] | None = None) -> int:
    """Scrape the releases and write the datasource document."""
    arg_parser = argparse.ArgumentParser(
        description="Publish stable Foundry VTT releases as Renovate JSON."
    )
    arg_parser.add_argument(
        "--output",
        type=argparse.FileType("w"),
        default=sys.stdout,
        help="file to write the JSON document to (default: stdout)",
    )
    args = arg_parser.parse_args(argv)

    username = os.environ.get("FOUNDRY_USERNAME")
    password = os.environ.get("FOUNDRY_PASSWORD")
    if not username or not password:
        print(
            "FOUNDRY_USERNAME and FOUNDRY_PASSWORD must be set",
            file=sys.stderr,
        )
        return 1

    try:
        html = fetch_licenses_page(username, password)
        releases = parse_stable_releases(html)
    except ScrapeError as err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 1

    print(
        f"Found {len(releases)} stable releases; "
        f"newest is {releases[0].foundry_version}",
        file=sys.stderr,
    )
    with args.output as output:
        json.dump(build_document(releases), output, indent=2)
        output.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

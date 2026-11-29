"""Unit tests for tools/scrape_foundry_releases.py.

The parser is exercised against a trimmed copy of the build selector from
the foundryvtt.com licenses page; no network access is involved.
"""

# Standard Python Libraries
import importlib.util
import json
from pathlib import Path
import sys

# Third-Party Libraries
import pytest

MODULE_PATH = Path(__file__).parent.parent / "tools" / "scrape_foundry_releases.py"
_spec = importlib.util.spec_from_file_location("scrape_foundry_releases", MODULE_PATH)
assert _spec is not None and _spec.loader is not None
scraper = importlib.util.module_from_spec(_spec)
# Registration must precede execution: dataclasses resolves field types
# through sys.modules[cls.__module__].
sys.modules[_spec.name] = scraper
_spec.loader.exec_module(scraper)

# A trimmed licenses page: the recommended release repeats a stable entry,
# non-stable channels must be ignored, and the 0.x options predate the
# generation.build numbering scheme.
LICENSES_HTML = """
<html><body>
<select name="platform">
  <option value="linux">Linux</option>
</select>
<select name="build" onchange="updateDownloadURL(event)">
  <option value="" disabled selected>&mdash; Select &mdash;</option>
  <optgroup label="Recommended Releases">
    <option value="371" data-generation="14">Release 14.371 (Build 371)</option>
  </optgroup>
  <optgroup label="Stable Releases">
    <option value="371" data-generation="14">Release 14.371 (Build 371)</option>
    <option value="370" data-generation="14">Release 14.370 (Build 370)</option>
    <option value="351" data-generation="13">Release 13.351 (Build 351)</option>
    <option value="77" data-generation="7">Release 0.7.0 (Build 77)</option>
  </optgroup>
  <optgroup label="Feature Testing Releases">
    <option value="372" data-generation="15">Release 15.372 (Build 372)</option>
  </optgroup>
  <optgroup label="Prototype Releases">
    <option value="339" data-generation="13">Release 13.339 (Build 339)</option>
  </optgroup>
</select>
</body></html>
"""


def test_parses_stable_releases_newest_first():
    """Stable releases parse into descending (generation, build) order."""
    releases = scraper.parse_stable_releases(LICENSES_HTML)
    assert [r.foundry_version for r in releases] == [
        "14.371",
        "14.370",
        "13.351",
    ]


def test_ignores_other_channels():
    """Testing and prototype builds never appear in the results."""
    releases = scraper.parse_stable_releases(LICENSES_HTML)
    versions = {r.foundry_version for r in releases}
    assert "15.372" not in versions
    assert "13.339" not in versions


def test_skips_legacy_numbering():
    """Options predating the generation.build scheme are dropped."""
    releases = scraper.parse_stable_releases(LICENSES_HTML)
    assert all(r.generation >= 13 for r in releases)


def test_missing_build_selector_raises():
    """A page without the build selector fails loudly."""
    with pytest.raises(scraper.ScrapeError, match="no build selector"):
        scraper.parse_stable_releases("<html><body></body></html>")


def test_missing_stable_group_raises():
    """A build selector without a stable group fails loudly."""
    html = """
    <select name="build">
      <optgroup label="Feature Testing Releases">
        <option value="372" data-generation="15">
          Release 15.372 (Build 372)
        </option>
      </optgroup>
    </select>
    """
    with pytest.raises(scraper.ScrapeError, match="Stable Releases"):
        scraper.parse_stable_releases(html)


def test_build_document_shape():
    """The emitted document matches Renovate's datasource schema."""
    releases = scraper.parse_stable_releases(LICENSES_HTML)
    document = scraper.build_document(releases)
    assert document["homepage"] == "https://foundryvtt.com"
    assert document["sourceUrl"] == "https://github.com/foundryvtt/foundryvtt"
    assert document["releases"][0] == {
        "version": "14.371.0",
        "changelogUrl": "https://foundryvtt.com/releases/14.371",
    }
    # The document must round-trip as JSON for publication.
    assert json.loads(json.dumps(document)) == document

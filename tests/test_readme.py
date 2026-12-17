"""README guards.

The README is the landing page and the PyPI long description. These tests keep
its images and local links from rotting, keep the demo GIF small enough for
the Claude plugin directory, which stops validating when a file in the
plugin folder — the repository root — reaches 5 MiB, and keep the Status
section's release series in step with the package version.
"""
import re
from pathlib import Path

import pytest

import compoundops

REPO = Path(__file__).resolve().parents[1]
IN_GIT_CHECKOUT = (REPO / ".git").exists()
NEEDS_GIT = pytest.mark.skipif(
    not IN_GIT_CHECKOUT,
    reason="README.md is not copied into the wheel-check directory",
)
README = REPO / "README.md"
RAW_BASE = "https://raw.githubusercontent.com/kufeng76/compound-ops/main/"
LINK = re.compile(r"\]\(([^)\s]+)")
IMAGE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)\)")
MAX_GIF_BYTES = 4_500_000


def readme() -> str:
    return README.read_text(encoding="utf-8")


def _local_target(target: str) -> str | None:
    """Return the repository-relative path for a local/raw target, or None."""
    if target.startswith(RAW_BASE):
        path = target[len(RAW_BASE):]
    elif target.startswith(("http://", "https://", "mailto:")):
        return None
    else:
        path = target
    path = path.split("#", 1)[0].split("?", 1)[0]
    return path or None


def local_targets(text: str) -> list[str]:
    """Link targets that name a file in this repository, as repository paths."""
    return [path for target in LINK.findall(text) if (path := _local_target(target))]


@NEEDS_GIT
def test_images_in_the_readme_exist_in_the_repository():
    local = [path for target in IMAGE.findall(readme()) if (path := _local_target(target))]
    assert local, "the README should show the demo, from a file in this repository"
    missing = [target for target in local if not (REPO / target).exists()]
    assert not missing, missing


def test_demo_gif_stays_under_the_plugin_directory_file_limit():
    gif = REPO / "docs" / "assets" / "demo-c.gif"
    assert gif.is_file()
    assert gif.stat().st_size < MAX_GIF_BYTES


@NEEDS_GIT
def test_local_links_in_the_readme_resolve():
    missing = [target for target in local_targets(readme())
               if not (REPO / target).exists()]
    assert not missing, missing


@NEEDS_GIT
def test_readme_states_its_status_and_points_to_the_community_files():
    text = readme()
    for needle in ("## Proof from real projects", "## Status", "no external users",
                   "48 hours", "labels/adoption", "[ROADMAP.md](ROADMAP.md)",
                   "[CONTRIBUTING.md](CONTRIBUTING.md)"):
        assert needle in text, needle


@NEEDS_GIT
def test_readme_status_section_tracks_the_release_series():
    """Issue 27: the Status section used to stay on the previous release
    series after a version bump. Major and minor only, so a patch release
    passes unchanged; versions elsewhere in the README are not checked."""
    text = readme()
    assert "## Status" in text
    section = text.split("## Status", 1)[1].split("\n## ", 1)[0]
    series = re.findall(r"Version (\d+\.\d+)\.x", section)
    expected = ".".join(compoundops.__version__.split(".")[:2])
    assert series == [expected], (
        f"Status section names {series}, the package is {compoundops.__version__}")

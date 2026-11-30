"""pytest configuration."""

# Standard Python Libraries
import os
from pathlib import Path
import re

# Third-Party Libraries
import docker
import pytest

from .utils import RedactedPrinter

MAIN_SERVICE_NAME = "foundry"
REDACTION_REGEXES = [
    # AWS S3 pre-signed URL
    re.compile(r"AWSAccessKeyId=(.*?)&Signature=(.*?)&"),
    # Cloudflare R2 pre-signed URL
    re.compile(r"\?verify=([0-9]+-[a-zA-Z0-9%]+)"),
]
VERSION_FILE = "src/version.txt"
VERSION_SERVICE_NAME = f"{MAIN_SERVICE_NAME}-version"


def _docker_client():
    """Lazy Docker client — only connects when actually needed."""
    return docker.from_env()


@pytest.fixture(scope="session")
def docker_client():
    """Session Docker client for tests that run ad-hoc containers."""
    return _docker_client()


@pytest.fixture(autouse=True)
def group_github_log_lines(request):
    """Group log lines when running in GitHub actions."""
    # Group output from each test with workflow log groups
    # https://help.github.com/en/actions/reference/workflow-commands-for-github-actions#grouping-log-lines

    if os.environ.get("GITHUB_ACTIONS") != "true":
        # Not running in GitHub actions
        yield
        return
    # Group using the current test name
    print()
    print(f"::group::{request.node.name}")
    yield
    print()
    print("::endgroup::")


@pytest.fixture(scope="session")
def main_container(image_tag):
    """Fixture for the main Foundry container."""
    container = _docker_client().containers.run(
        image_tag,
        detach=True,
        environment={
            "CONTAINER_URL_FETCH_RETRY": 5,
            "CONTAINER_VERBOSE": True,
            "FOUNDRY_ADMIN_KEY": os.environ.get("FOUNDRY_ADMIN_KEY", "atropos"),
            "FOUNDRY_PASSWORD": os.environ.get("FOUNDRY_PASSWORD"),
            "FOUNDRY_USERNAME": os.environ.get("FOUNDRY_USERNAME"),
            "TZ": "UTC",
        },
        name=MAIN_SERVICE_NAME,
        ports={"30000/tcp": None},
        user=f"{os.getuid()}:{os.getgid()}",
        volumes={str(Path.cwd() / Path("data")): {"bind": "/data", "driver": "local"}},
    )
    yield container
    container.remove(force=True)


@pytest.fixture(scope="session")
def version_container(image_tag):
    """Fixture for the version container."""
    container = _docker_client().containers.run(
        image_tag,
        command="--version",
        detach=True,
        name=VERSION_SERVICE_NAME,
    )
    yield container
    container.remove(force=True)


@pytest.fixture(scope="session")
def project_version():
    """Get the project version."""
    with open(VERSION_FILE) as f:
        version = f.read().strip()
    return version


@pytest.fixture(scope="session")
def redacted_printer():
    """Return a configured redacted printer object."""
    return RedactedPrinter(REDACTION_REGEXES)


@pytest.fixture(scope="session")
def image_tag(request):
    """Get the image tag to test."""
    return request.config.getoption("--image-tag")


def pytest_collection_modifyitems(config, items):
    """Modify collected tests based on custom marks and commandline options."""
    if config.getoption("--runslow"):
        # --runslow given in cli: do not skip slow tests
        return
    skip_slow = pytest.mark.skip(reason="need --runslow option to run")
    for item in items:
        if "slow" in item.keywords:
            item.add_marker(skip_slow)

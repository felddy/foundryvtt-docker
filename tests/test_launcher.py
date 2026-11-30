"""Tests for configuration generation and environment passthrough in the launcher."""

# Standard Python Libraries
import json
from pathlib import Path
import re

# Third-Party Libraries
import docker
import pytest

LAUNCHER_SH = Path(__file__).parent.parent / "src" / "launcher.sh"


def test_failed_generation_preserves_options(image_tag, tmp_path: Path) -> None:
    """A malformed demo configuration leaves the last generated options intact."""
    client = docker.from_env()
    owner = tmp_path.stat()

    def launch(demo_config: str) -> None:
        client.containers.run(
            image_tag,
            ["--version"],
            entrypoint="./launcher.sh",
            environment={"FOUNDRY_DEMO_CONFIG": demo_config},
            volumes={str(tmp_path): {"bind": "/data/Config", "mode": "rw"}},
            user=f"{owner.st_uid}:{owner.st_gid}",
            remove=True,
        )

    launch('{"worldName":"example"}')
    options = tmp_path / "options.json"
    previous = options.read_bytes()
    assert json.loads(previous)["demo"]["worldName"] == "example"

    with pytest.raises(docker.errors.ContainerError) as error:
        launch("{")
    assert error.value.exit_status == 1
    assert options.read_bytes() == previous


def _launcher_passlist_regexes() -> list[str]:
    launcher = LAUNCHER_SH.read_text()
    match = re.search(r"^ENV_VAR_PASSLIST_REGEX='([^']+)'$", launcher, re.MULTILINE)
    assert match, "ENV_VAR_PASSLIST_REGEX is not defined in launcher.sh"
    return match.group(1).split()


def _is_allowed(env_var_name: str) -> bool:
    return any(re.search(regex, env_var_name) for regex in _launcher_passlist_regexes())


@pytest.mark.parametrize(
    "env_var_name",
    [
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "CUSTOM_PROXY",
        "custom_proxy",
    ],
)
def test_proxy_env_vars_are_allowlisted(env_var_name: str) -> None:
    """Proxy environment variable names are allowed through launcher passlist."""
    assert _is_allowed(env_var_name)

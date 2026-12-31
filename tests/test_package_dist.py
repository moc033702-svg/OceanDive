"""Packaging guard for the shareable OceanDive zip.

Builds ``dist/OceanDive-win64.zip`` into a tmp dir (importing the packager, not
shelling out) and asserts it is safe to hand to somebody else: no secrets or
runtime state, screen-watch disabled in the shipped config, ``--start-paused``
present, and the repo's own ``config.toml`` untouched.
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import package_dist  # noqa: E402

PREFIX = package_dist.ARCHIVE_PREFIX


def _rel_names(zip_path: Path) -> list[str]:
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
    return [n[len(PREFIX) + 1 :] if n.startswith(PREFIX + "/") else n for n in names]


def _read_member(zip_path: Path, rel: str) -> str:
    with zipfile.ZipFile(zip_path) as zf:
        return zf.read(f"{PREFIX}/{rel}").decode("utf-8")


def _agent_flag(text: str, key: str = "proactive_screen_watch") -> str | None:
    """Independent [agent] key reader (deliberately not the packager's own parser)."""
    section = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and "]" in stripped:
            section = stripped[1 : stripped.index("]")].strip().lower()
            continue
        if section == "agent" and "=" in stripped and not stripped.startswith("#"):
            name, _, value = stripped.partition("=")
            if name.strip() == key:
                return value.split("#", 1)[0].strip()
    return None


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    config_path = REPO_ROOT / "config.toml"
    before = config_path.read_bytes()
    out_dir = tmp_path_factory.mktemp("dist")
    zip_path = package_dist.build_package(out_dir, quiet=True)
    after = config_path.read_bytes()
    return {"zip": zip_path, "before": before, "after": after}


def test_zip_exists(built):
    assert built["zip"].is_file()
    assert built["zip"].name == "OceanDive-win64.zip"
    assert built["zip"].stat().st_size > 0


def test_entries_are_prefixed_and_posix(built):
    with zipfile.ZipFile(built["zip"]) as zf:
        names = zf.namelist()
    assert names, "archive is empty"
    for name in names:
        assert name.startswith(PREFIX + "/"), name
        assert "\\" not in name, name


def test_no_secret_or_runtime_entries(built):
    for rel in _rel_names(built["zip"]):
        parts = [p for p in rel.split("/") if p]
        assert parts, rel
        assert parts[-1] not in {".env", ".env.local"}, rel
        assert not any(part in {".venv", "venv", "runs"} for part in parts), rel
        assert parts[0] not in {"tests", "plugin", "app", "android", "linux", "skydive-arena"}, rel


def test_only_oceandive_brand_assets_ship(built):
    """assets/ also holds upstream benchmark art and personal contact images."""
    assets = [rel for rel in _rel_names(built["zip"]) if rel.startswith("assets/")]
    assert assets == ["assets/oceandive.ico", "assets/oceandive_icon.png"]
    for rel in _rel_names(built["zip"]):
        assert "wechat" not in rel.lower(), rel
        assert not rel.endswith((".gif", ".svg")), rel


def test_other_platform_docs_are_not_shipped(built):
    for rel in _rel_names(built["zip"]):
        assert not rel.startswith("docs/linux"), rel
        assert not rel.startswith("docs/phone"), rel


def test_shipped_config_disables_screen_watch(built):
    text = _read_member(built["zip"], "config.toml")
    assert _agent_flag(text) == "false"


def test_launch_args_present(built):
    assert "windows/launch.args" in _rel_names(built["zip"])
    content = _read_member(built["zip"], "windows/launch.args")
    assert "--start-paused" in content
    assert content.strip() == "--start-paused"


@pytest.mark.parametrize(
    "entry",
    [
        "windows/OceanDive.vbs",
        "windows/install_windows.bat",
        "src/skydive_agent/cli.py",
        "assets/oceandive.ico",
        "安装 OceanDive.bat",
    ],
)
def test_required_entries_present(built, entry):
    assert entry in _rel_names(built["zip"])


def test_repo_config_untouched(built):
    assert built["after"] == built["before"]
def test_pyproject_metadata_tables_valid_pep621():
    import tomllib

    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    proj = data["project"]
    assert isinstance(proj.get("dependencies"), list) and len(proj["dependencies"]) >= 15
    assert "httpx>=0.27" in proj["dependencies"] and "sherpa-onnx>=1.10" in proj["dependencies"]
    assert proj.get("optional-dependencies", {}).get("dev") == ["pytest>=8.0"]
    assert "skydive-agent" in proj.get("scripts", {}) and "skydive-agent-mcp" in proj.get("scripts", {})
    urls = proj.get("urls", {})
    assert urls and all(isinstance(v, str) and v.startswith("https://") for v in urls.values()), urls
    assert "dependencies" not in urls and "optional-dependencies" not in urls
    assert proj["version"] == "1.0.0"
    assert proj.get("readme") == "README.md" and (REPO_ROOT / "README.md").is_file()
    assert proj.get("license") == {"file": "LICENSE"} and (REPO_ROOT / "LICENSE").is_file()


def test_shipped_pyproject_in_zip_has_runtime_dependencies(built):
    import tomllib

    text = _read_member(built["zip"], "pyproject.toml")
    proj = tomllib.loads(text)["project"]
    assert isinstance(proj.get("dependencies"), list) and "httpx>=0.27" in proj["dependencies"]
    assert all(isinstance(v, str) and v.startswith("https://") for v in proj.get("urls", {}).values())


def test_shipped_env_example_has_only_placeholders(built):
    text = _read_member(built["zip"], ".env.example")
    for line in text.splitlines():
        if "TOKEN=" in line and not line.lstrip().startswith("#"):
            value = line.split("=", 1)[1].strip().strip('"').strip("'")
            assert "your-" in value, f"non-placeholder token value in shipped .env.example: {line}"

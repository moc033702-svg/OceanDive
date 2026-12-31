#!/usr/bin/env python3
"""Build the shareable OceanDive Windows distribution zip.

    python scripts/package_dist.py [--output-dir dist] [--repo-root .]

Output: ``<output-dir>/OceanDive-win64.zip`` with every entry under a top-level
``OceanDive/`` prefix, POSIX separators and UTF-8 names. Standard library only.

Hard guarantees (all asserted, not just intended):

* the repository's own ``config.toml`` is never modified -- the copy written into
  the archive is patched **in memory** so ``[agent] proactive_screen_watch = false``;
* no secret / runtime path (``.env``, ``.env.local``, ``runs/``, ``.venv``, caches,
  other-platform trees, logs, zips) can enter the archive -- asserted before the
  zip is written and re-checked on the finished archive;
* ``windows/launch.args`` is generated inside the zip (``--start-paused``) so the
  shipped client starts with the microphone off.
"""

from __future__ import annotations

import argparse
import os
import re
import stat
import sys
import zipfile
from pathlib import Path

ARCHIVE_PREFIX = "OceanDive"
ZIP_NAME = "OceanDive-win64.zip"

DEFAULT_REPO_ROOT = Path(__file__).resolve().parent.parent

# Per-file ceiling (~8 MB). Anything bigger is skipped and reported.
MAX_FILE_BYTES = 8 * 1024 * 1024
# docs/ is only shipped when the whole tree stays small.
DOCS_MAX_TOTAL_BYTES = 2 * 1024 * 1024

# `assets/` is an explicit allowlist, never the whole directory: it also holds upstream
# benchmark artwork and personal contact images that must not ship.
INCLUDE_DIRS = ("src", "windows", "licenses")
OPTIONAL_DIRS = ("docs",)

INCLUDE_ROOT_FILES = (
    "pyproject.toml",
    "MANIFEST.in",
    ".env.example",
    "LICENSE",
    "NOTICE",
    "THIRD_PARTY_NOTICES.md",
    "SECURITY.md",
    "README.zh-CN.md",
    "安装 OceanDive.bat",
    "assets/oceandive.ico",
    "assets/oceandive_icon.png",
)
# Shipped only when present at build time.
OPTIONAL_ROOT_FILES = ("使用说明.md",)
# Not in the brief, but pyproject.toml declares `readme = "README.md"`; shipping it
# keeps `pip install -e .` working on a machine that only has the zip.
EXTRA_ROOT_FILES = ("README.md",)

LAUNCH_ARGS = "--start-paused"

# Entries that must exist in the finished archive (cheap "did we ship a working app" net).
REQUIRED_ENTRIES = (
    "config.toml",
    "pyproject.toml",
    "MANIFEST.in",
    ".env.example",
    "LICENSE",
    "NOTICE",
    "THIRD_PARTY_NOTICES.md",
    "SECURITY.md",
    "licenses/SenseVoiceSmall-MODEL_LICENSE.md",
    "licenses/LICENSE.silero.txt",
    "src/skydive_agent/models/silero_vad.onnx",
    "src/skydive_agent/models/LICENSE.silero.txt",
    "README.zh-CN.md",
    "安装 OceanDive.bat",
    "windows/OceanDive.vbs",
    "windows/install_windows.bat",
    "windows/i18n/installer_next_steps.txt",
    "windows/i18n/installer_python_missing.txt",
    "windows/launch.args",
    "src/skydive_agent/cli.py",
    "assets/oceandive.ico",
    "assets/oceandive_icon.png",
)

# Never allowed at any depth inside the archive.
EXCLUDED_DIR_NAMES_ANYWHERE = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "runs",
        "dist",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "skydive-arena",
        "launcher",
    }
)
# Repo-root trees we never ship. Depth-1 only on purpose: the include whitelist above
# already keeps them out, and pruning these names inside src/ would silently drop
# real source modules if one ever gains such a directory.
EXCLUDED_TOP_LEVEL_NAMES = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "runs",
        "dist",
        "skydive-arena",
        "app",
        "android",
        "linux",
        "tests",
        "plugin",
        "install.sh",
        "start_app.sh",
        "start_phone.sh",
        "MiniSkydive_Technical_Report.pdf",
    }
)
EXCLUDED_DIR_SUFFIXES = (".egg-info",)
EXCLUDED_FILE_NAMES = frozenset(
    {
        ".env",
        ".env.local",
        "settings.json",
        "config.live_test.toml",
        "build_exe.bat",
        "package_windows.sh",
        "install.sh",
        "start_app.sh",
        "start_phone.sh",
        "MiniSkydive_Technical_Report.pdf",
        ".DS_Store",
        # Upstream docs for platforms OceanDive does not ship.
        "linux.md",
        "linux.zh-CN.md",
        "phone.md",
        "phone.zh-CN.md",
    }
)
EXCLUDED_FILE_SUFFIXES = (".pyc", ".log", ".zip")

_SECTION_RE = re.compile(r"^\s*\[\s*([^\]]*?)\s*\]\s*(?:[#;].*)?$")
_FLAG_RE = re.compile(r"^(\s*proactive_screen_watch\s*=\s*)([^#]*?)(\s*)([#;].*)?$")


# ---------------------------------------------------------------------------
# config.toml patching (in memory only)
# ---------------------------------------------------------------------------
def patch_agent_flag(text: str, *, key: str = "proactive_screen_watch", value: str = "false") -> str:
    """Return ``text`` with ``[agent] <key> = <value>``; the caller's file is untouched."""
    flag_re = _FLAG_RE if key == "proactive_screen_watch" else re.compile(
        rf"^(\s*{re.escape(key)}\s*=\s*)([^#]*?)(\s*)([#;].*)?$"
    )
    out: list[str] = []
    in_agent = False
    replaced = 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        eol = line[len(body) :]
        header = _SECTION_RE.match(body)
        if header is not None:
            in_agent = header.group(1).strip().lower() == "agent"
            out.append(line)
            continue
        if in_agent:
            m = flag_re.match(body)
            if m is not None:
                out.append(f"{m.group(1)}{value}{m.group(3)}{m.group(4) or ''}{eol}")
                replaced += 1
                continue
        out.append(line)
    if replaced != 1:
        raise RuntimeError(
            f"expected exactly one '[agent] {key} = ...' line in config.toml, found {replaced}; "
            "refusing to ship a config whose screen-watch setting was not patched"
        )
    return "".join(out)


def read_agent_flag(text: str, *, key: str = "proactive_screen_watch") -> str | None:
    """Return the raw value of ``key`` inside ``[agent]`` (used for the post-patch check)."""
    in_agent = False
    for line in text.splitlines():
        header = _SECTION_RE.match(line)
        if header is not None:
            in_agent = header.group(1).strip().lower() == "agent"
            continue
        if in_agent:
            m = _FLAG_RE.match(line) if key == "proactive_screen_watch" else None
            if m is not None:
                return m.group(2).strip()
    return None


# ---------------------------------------------------------------------------
# collection
# ---------------------------------------------------------------------------
def _dir_excluded(name: str) -> bool:
    return name in EXCLUDED_DIR_NAMES_ANYWHERE or name.endswith(EXCLUDED_DIR_SUFFIXES)


def _file_excluded(name: str) -> bool:
    return name in EXCLUDED_FILE_NAMES or name.endswith(EXCLUDED_FILE_SUFFIXES)


def _collect_dir(root: Path, rel_dir: str, out: dict[str, Path], skipped: list[str]) -> None:
    top = root / rel_dir
    if not top.is_dir():
        raise FileNotFoundError(f"required directory missing: {top}")
    for dirpath, dirnames, filenames in os.walk(top, topdown=True):
        dirnames[:] = sorted(d for d in dirnames if not _dir_excluded(d))
        for fname in sorted(filenames):
            if _file_excluded(fname):
                continue
            src = Path(dirpath) / fname
            arcname = src.relative_to(root).as_posix()
            if arcname in out:
                continue
            try:
                st = src.lstat()
            except OSError as exc:  # pragma: no cover - defensive
                skipped.append(f"{arcname} (unreadable: {exc})")
                continue
            if stat.S_ISLNK(st.st_mode):
                skipped.append(f"{arcname} (symlink)")
                continue
            if st.st_size > MAX_FILE_BYTES:
                skipped.append(f"{arcname} ({st.st_size} bytes > {MAX_FILE_BYTES} byte limit)")
                continue
            out[arcname] = src


def _collect_root_file(root: Path, name: str, out: dict[str, Path], skipped: list[str]) -> None:
    src = root / name
    if not src.is_file():
        raise FileNotFoundError(f"required file missing: {src}")
    if _file_excluded(name):
        raise AssertionError(f"refusing to ship excluded file name: {name}")
    size = src.stat().st_size
    if size > MAX_FILE_BYTES:
        skipped.append(f"{name} ({size} bytes > {MAX_FILE_BYTES} byte limit)")
        return
    out[name] = src


# ---------------------------------------------------------------------------
# safety assertions
# ---------------------------------------------------------------------------
def _assert_entries_safe(arcnames: list[str]) -> None:
    """Pre-write gate: no excluded secret / runtime path may reach the archive."""
    for arcname in arcnames:
        parts = [p for p in arcname.split("/") if p]
        if not parts:
            raise AssertionError(f"empty archive entry name: {arcname!r}")
        if parts[0] in EXCLUDED_TOP_LEVEL_NAMES:
            raise AssertionError(f"excluded top-level entry in archive: {arcname}")
        for part in parts[:-1]:
            if _dir_excluded(part):
                raise AssertionError(f"excluded directory in archive: {arcname}")
        if _file_excluded(parts[-1]):
            raise AssertionError(f"excluded file in archive: {arcname}")


def _assert_archive_clean(zip_path: Path) -> list[str]:
    """Post-write gate: re-read the archive and re-check the forbidden paths."""
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
    for name in names:
        if "\\" in name:
            raise AssertionError(f"archive entry is not POSIX-separated: {name}")
        if not name.startswith(ARCHIVE_PREFIX + "/"):
            raise AssertionError(f"archive entry outside the {ARCHIVE_PREFIX}/ prefix: {name}")
        parts = [p for p in name[len(ARCHIVE_PREFIX) + 1 :].split("/") if p]
        if not parts:
            continue
        if parts[-1] in {".env", ".env.local"}:
            raise AssertionError(f"secret file leaked into archive: {name}")
        if any(part in {".venv", "venv", "runs"} for part in parts):
            raise AssertionError(f"runtime path leaked into archive: {name}")
    return names


def _assert_archive_complete(zip_path: Path) -> None:
    with zipfile.ZipFile(zip_path) as zf:
        names = {n[len(ARCHIVE_PREFIX) + 1 :] for n in zf.namelist() if n.startswith(ARCHIVE_PREFIX + "/")}
    missing = [entry for entry in REQUIRED_ENTRIES if entry not in names]
    if missing:
        raise AssertionError(f"archive is missing required entries: {missing}")


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------
def build_package(
    output_dir: str | os.PathLike[str],
    *,
    repo_root: str | os.PathLike[str] | None = None,
    quiet: bool = False,
) -> Path:
    """Build ``<output_dir>/OceanDive-win64.zip`` and return its path."""
    root = Path(repo_root).resolve() if repo_root is not None else DEFAULT_REPO_ROOT
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / ZIP_NAME

    files: dict[str, Path] = {}
    skipped: list[str] = []

    for rel_dir in INCLUDE_DIRS:
        _collect_dir(root, rel_dir, files, skipped)

    docs_files: dict[str, Path] = {}
    docs_skipped: list[str] = []
    if (root / "docs").is_dir():
        _collect_dir(root, "docs", docs_files, docs_skipped)
        docs_bytes = sum(p.stat().st_size for p in docs_files.values())
        if docs_bytes <= DOCS_MAX_TOTAL_BYTES:
            files.update(docs_files)
            skipped.extend(docs_skipped)
        else:
            skipped.append(f"docs/ ({docs_bytes} bytes > {DOCS_MAX_TOTAL_BYTES} byte limit)")
    else:
        skipped.append("docs/ (not present)")

    for name in INCLUDE_ROOT_FILES:
        _collect_root_file(root, name, files, skipped)
    for name in OPTIONAL_ROOT_FILES + EXTRA_ROOT_FILES:
        src = root / name
        if not src.is_file():
            if name in OPTIONAL_ROOT_FILES:
                skipped.append(f"{name} (not present at build time)")
            continue
        _collect_root_file(root, name, files, skipped)

    # config.toml: patched copy only, the repo file is opened read-only.
    config_src = root / "config.toml"
    if not config_src.is_file():
        raise FileNotFoundError(f"required file missing: {config_src}")
    patched = patch_agent_flag(config_src.read_text(encoding="utf-8"))
    if read_agent_flag(patched) != "false":
        raise AssertionError("patched config.toml does not set [agent] proactive_screen_watch = false")

    generated: dict[str, bytes] = {
        "config.toml": patched.encode("utf-8"),
        "windows/launch.args": LAUNCH_ARGS.encode("utf-8"),
    }
    for arcname in generated:
        files.pop(arcname, None)

    _assert_entries_safe(sorted(set(files) | set(generated)))

    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for arcname in sorted(set(files) | set(generated)):
            full_name = f"{ARCHIVE_PREFIX}/{arcname}"
            if arcname in generated:
                zf.writestr(full_name, generated[arcname])
            else:
                zf.write(files[arcname], full_name)

    names = _assert_archive_clean(zip_path)
    _assert_archive_complete(zip_path)

    size_mb = zip_path.stat().st_size / (1024 * 1024)
    if not quiet:
        print(f"[package_dist] wrote {zip_path}")
        print(f"[package_dist] size: {size_mb:.2f} MB")
        print(f"[package_dist] entries: {len(names)}")
        if skipped:
            print(f"[package_dist] skipped {len(skipped)} item(s):")
            for item in skipped:
                print(f"    - {item}")
    return zip_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build dist/OceanDive-win64.zip")
    parser.add_argument(
        "--output-dir",
        default=None,
        help="directory for the zip (default: <repo>/dist)",
    )
    parser.add_argument(
        "--repo-root",
        default=None,
        help="repository root (default: parent of scripts/)",
    )
    args = parser.parse_args(argv)
    root = Path(args.repo_root).resolve() if args.repo_root else DEFAULT_REPO_ROOT
    out_dir = Path(args.output_dir) if args.output_dir else root / "dist"
    build_package(out_dir, repo_root=root)
    return 0


if __name__ == "__main__":
    sys.exit(main())

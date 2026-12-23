"""The release files: one version source, scripts that parse, and an uninstaller that only
removes what the installer made."""

import re
import subprocess
from pathlib import Path

import localcua

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ["release/install.sh", "release/Install localcua.command", "scripts/build_release.sh",
           "scripts/release.sh", "scripts/install.sh"]


def test_the_version_lives_in_one_place():
    assert re.fullmatch(r"\d+\.\d+\.\d+", localcua.__version__)
    pyproject = (ROOT / "pyproject.toml").read_text()
    assert 'dynamic = ["version"]' in pyproject and 'attr = "localcua.__version__"' in pyproject
    assert not re.search(r'^version\s*=\s*"', pyproject, re.M)  # no second, hard-coded version


def test_release_scripts_parse_and_are_templated():
    for script in SCRIPTS:
        subprocess.run(["bash", "-n", str(ROOT / script)], check=True)
    assert 'VERSION="${LOCALCUA_VERSION:-@VERSION@}"' in (ROOT / "release/install.sh").read_text()
    assert "localcua @VERSION@" in (ROOT / "release/README.txt").read_text()


def test_uninstall_removes_the_install_and_keeps_your_data(tmp_path):
    share, bins, apps, data = tmp_path / "share", tmp_path / "bin", tmp_path / "apps", tmp_path / ".localcua"
    (share / "venv" / "bin").mkdir(parents=True)
    (share / "venv" / "bin" / "localcua").write_text("")
    bins.mkdir()
    (bins / "localcua").symlink_to(share / "venv" / "bin" / "localcua")
    (bins / "other-tool").write_text("")
    (apps / "localcua.app" / "Contents").mkdir(parents=True)
    data.mkdir()
    (data / "memory.db").write_text("")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "LOCALCUA_PREFIX": str(share),
           "LOCALCUA_BIN_DIR": str(bins), "LOCALCUA_APP_DIR": str(apps)}
    out = subprocess.run(["bash", str(ROOT / "release/install.sh"), "--uninstall"], env=env,
                         capture_output=True, text=True, check=True).stdout
    assert "still in ~/.localcua" in out
    assert not share.exists() and not (apps / "localcua.app").exists() and not (bins / "localcua").exists()
    assert (bins / "other-tool").exists() and (data / "memory.db").exists()

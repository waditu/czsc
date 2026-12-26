import platform
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / ".github/scripts/smoke_release_wheel.py"
WORKFLOW = ROOT / ".github/workflows/python-publish.yml"


@pytest.mark.parametrize("job", ["smoke-test", "smoke-musllinux"])
def test_workflow_version_command_reads_utf8_under_windows_default(job, monkeypatch, capsys):
    workflow = WORKFLOW.read_text(encoding="utf-8")
    section = workflow.split(f"  {job}:", 1)[1].split("\n  #", 1)[0].split("\n  smoke-musllinux:", 1)[0]
    command = re.search(r"VERSION=\$\(python3? -c '(.*?)'\)", section).group(1)
    original_read_text = Path.read_text

    def read_with_windows_default(path, encoding=None, errors=None):
        return original_read_text(path, encoding=encoding or "cp1252", errors=errors)

    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(Path, "read_text", read_with_windows_default)
    exec(command, {})
    assert capsys.readouterr().out.strip() == "1.0.4"


def test_installed_wheel_runs_outside_repository(tmp_path):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--expected-version", "1.0.4", "--expected-machine", platform.machine()],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS installed release wheel" in result.stdout
    assert "migrated signal contract" in result.stdout


def test_incorrect_release_version_is_rejected(tmp_path):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--expected-version", "0.0.0", "--expected-machine", platform.machine()],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert "Installed version" in result.stderr


def test_wrong_architecture_is_rejected(tmp_path):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--expected-version", "1.0.4", "--expected-machine", "wrong-architecture"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert "Runner architecture" in result.stderr


def test_build_and_smoke_cover_the_same_five_platforms():
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    builds = jobs["build-wheels"]["strategy"]["matrix"]["platform"]
    native = jobs["smoke-test"]["strategy"]["matrix"]
    alpine = jobs["smoke-musllinux"]["strategy"]["matrix"]
    platforms = {
        ("ubuntu-latest", "x86_64", "2014"),
        ("ubuntu-latest", "aarch64", "2014"),
        ("macos-latest", "aarch64", ""),
        ("windows-latest", "x64", ""),
    }
    musl = ("ubuntu-latest", "x86_64", "musllinux_1_2")

    def target(row):
        return row["os"], row["target"], row["manylinux"]

    assert len(builds) == 5 and set(map(target, builds)) == platforms | {musl}
    assert len(native["smoke"]) == 4 and set(map(target, native["smoke"])) == platforms
    assert native["python"] == alpine["python"] == ["3.10", "3.11", "3.12", "3.13"]
    runners = {target(row): row["runner"] for row in native["smoke"]}
    assert runners["macos-latest", "aarch64", ""] == "macos-latest"
    assert runners["ubuntu-latest", "aarch64", "2014"] == "ubuntu-24.04-arm"


def test_release_smoke_requires_full_install_including_alpine():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    smoke = workflow.split("  smoke-test:", 1)[1].split("  publish-to-testpypi:", 1)[0]
    assert "wheels-ubuntu-latest-x86_64-musllinux_1_2" in smoke
    assert "python:${{ matrix.python }}-alpine" in smoke
    assert "--no-deps" not in smoke


def test_upload_jobs_still_require_explicit_publish_events():
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    test_event = "github.event_name == 'workflow_dispatch' && inputs.publish_to_testpypi && !inputs.retry_v104"
    release_event = (
        "(github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')) || "
        "(github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/master' "
        "&& inputs.retry_v104 && !inputs.publish_to_testpypi)"
    )
    assert jobs["publish-to-testpypi"]["if"] == test_event
    assert jobs["publish-to-pypi"]["if"] == jobs["create-github-release"]["if"] == release_event
    for name in ("publish-to-testpypi", "publish-to-pypi"):
        assert set(jobs[name]["needs"]) == {"build-wheels", "build-sdist", "smoke-test", "smoke-musllinux"}
    assert jobs["create-github-release"]["needs"] == "publish-to-pypi"


def test_retry_pins_every_checkout_and_verifies_the_original_tag():
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert "'7ffe4aabe6bd78c4746bb240538c31167d0da9a3'" in workflow["env"]["RELEASE_SOURCE"]
    assert "'v1.0.4'" in workflow["env"]["RELEASE_TAG"]
    for job in workflow["jobs"].values():
        for step in job["steps"]:
            if step.get("uses", "").startswith("actions/checkout@"):
                assert step["with"]["ref"] == "${{ env.RELEASE_SOURCE }}"
    for name in ("publish-to-pypi", "create-github-release"):
        steps = workflow["jobs"][name]["steps"]
        assert any("git ls-remote --exit-code" in step.get("run", "") for step in steps)


def test_musl_full_install_provisions_source_build_tools_before_pip():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    musl = workflow.split("  smoke-musllinux:", 1)[1].split("  publish-to-testpypi:", 1)[0]
    packages = re.search(r"apk add --no-cache ([^\n]+)", musl)
    assert packages is not None, "Alpine must provision wbt source-build prerequisites"
    assert {"build-base", "libgcc", "libstdc++", "rustup", "pkgconf", "openssl-dev"} <= set(packages.group(1).split())
    assert musl.index("apk add") < musl.index("rustup-init -y --profile minimal --default-toolchain stable")
    assert musl.index("cargo --version") < musl.index("python -m venv") < musl.index("-m pip install")
    assert 'export PATH="$HOME/.cargo/bin:$PATH"' in musl
    assert "CARGO_BUILD_JOBS=2" in musl
    assert "sh -ec" in musl
    assert "--no-cache-dir --index-url https://pypi.org/simple" in musl
    assert musl.index("-m pip install") < musl.index("-m pip check") < musl.index("/smoke/smoke_release_wheel.py")

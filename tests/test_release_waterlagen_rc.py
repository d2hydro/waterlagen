"""Verify the RC selection, locked dependency update and pull request safeguards."""

import importlib
import io
import json
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.error import HTTPError

import pytest
import yaml
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
updater = importlib.import_module("tools.update_waterlagen_rc")
verifier = importlib.import_module("tools.verify_pypi_release")
event = importlib.import_module("tools.release_event")
wheels = importlib.import_module("tools.product_waterlagen")
VERSION = "2026.12.3rc1"
REPOSITORY = "owner/waterlagen"
BRANCH = f"automation/waterlagen-rc-{VERSION}"
REF = f"refs/heads/{BRANCH}"


@pytest.mark.parametrize(
    "tag, expected",
    [
        (f"waterlagen-v{VERSION}", VERSION),
        ("waterlagen-v2026.12.3", ""),
        ("waterlagen-v2026.12.3.dev1", ""),
        (f"wswo-lagen-v{VERSION}", ""),
        (f"afwateringseenheden-v{VERSION}", ""),
    ],
)
def test_release_only_outputs_a_waterlagen_rc(monkeypatch, capsys, tag, expected):
    package, version = event.select_package(tag)
    release = event.ReleaseEvent(REPOSITORY, 1, tag, "1" * 40, package, version, "1")
    monkeypatch.setattr(event, "read_event", lambda: release)
    monkeypatch.setattr(event, "live_release", lambda _: {"prerelease": True})

    event.main()

    outputs = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    assert outputs.get("waterlagen_rc", "") == expected


def test_release_and_dispatch_share_the_queued_update():
    workflows = ROOT / ".github/workflows"
    release = yaml.load(
        (workflows / "release.yml").read_text("utf-8"), Loader=yaml.BaseLoader
    )
    job = release["jobs"]["update-productdependencies"]
    assert job["needs"] == ["build", "verify-pypi"]
    assert job["if"] == (
        "needs.verify-pypi.result == 'success' && needs.build.outputs.waterlagen_rc != ''"
    )
    assert job["with"] == {"version": "${{ needs.build.outputs.waterlagen_rc }}"}
    workflow = yaml.load(
        (ROOT / job["uses"]).read_text("utf-8"), Loader=yaml.BaseLoader
    )
    assert (
        workflow["on"]["workflow_dispatch"]["inputs"]["version"]["required"] == "true"
    )
    assert workflow["on"]["workflow_call"]["inputs"]["version"]["required"] == "true"
    update = workflow["jobs"]["update"]
    assert update["concurrency"] == {
        "group": "waterlagen-rc-productdependencies",
        "queue": "max",
    }
    assert update["steps"][0]["with"]["ref"] == "main"
    assert update["steps"][-1]["env"]["WATERLAGEN_RC"] == "${{ inputs.version }}"


@pytest.mark.parametrize(
    "version", ["", "2026.12.3", "2026.12.3.dev1", "2026.012.3rc1"]
)
def test_only_canonical_rc_versions_are_accepted(monkeypatch, version):
    monkeypatch.setattr(
        verifier, "urlopen", lambda *_, **__: pytest.fail("Unexpected PyPI request")
    )
    with pytest.raises(ValueError, match="exact Waterlagen RC"):
        updater.open_product_update(version, REPOSITORY)


@pytest.mark.parametrize("case", ["valid", "missing", "partial", "yanked", "wrong"])
def test_exact_published_wheel_and_sdist_required(monkeypatch, case):
    files = [
        {
            "filename": f"waterlagen-{VERSION}-py3-none-any.whl",
            "packagetype": "bdist_wheel",
            "yanked": False,
        },
        {
            "filename": f"waterlagen-{VERSION}.tar.gz",
            "packagetype": "sdist",
            "yanked": False,
        },
    ]
    if case == "partial":
        files.pop()
    if case == "yanked":
        files[1]["yanked"] = True
    if case == "wrong":
        files[0]["filename"] = f"waterlagen-{VERSION}-py3-none-win_amd64.whl"

    def response(request, *, timeout):
        assert request.full_url == f"https://pypi.org/pypi/waterlagen/{VERSION}/json"
        assert timeout == 15
        if case == "missing":
            raise HTTPError(request.full_url, 404, "Not Found", None, None)
        return io.StringIO(
            json.dumps(
                {
                    "info": {"name": "waterlagen", "version": VERSION},
                    "urls": files,
                }
            )
        )

    monkeypatch.setattr(verifier, "urlopen", response)
    if case == "valid":
        assert verifier.published_waterlagen_rc(VERSION) == files
    else:
        monkeypatch.setattr(
            updater, "_git", lambda *_: pytest.fail("Unexpected Git command")
        )
        with pytest.raises(
            ValueError, match="missing on PyPI|expected non-yanked wheel and sdist"
        ):
            updater.open_product_update(VERSION, REPOSITORY)


def _write_manifests(requirement: str, local_version: str) -> None:
    updater.WATERLAGEN.parent.mkdir(parents=True, exist_ok=True)
    updater.WATERLAGEN.write_text(
        f'[project]\nname = "waterlagen"\nversion = "{local_version}"\n',
        encoding="utf-8",
    )
    for path in updater.PRODUCTS:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f'[project]\nname = "{path.parent.name}"\n'
            f'dependencies = [\n  "waterlagen{requirement}",\n  "affine",\n]\n',
            encoding="utf-8",
        )


@pytest.mark.parametrize("requirement", [">=2026.12.2,<=2026.12.2", "==2026.12.3rc0"])
def test_updates_both_requirements_and_keeps_local_provenance(
    tmp_path, monkeypatch, requirement
):
    monkeypatch.chdir(tmp_path)
    _write_manifests(requirement, "2026.12.2+local")

    manifests = updater.updated_manifests(VERSION)

    local_version = tomllib.loads(manifests[updater.WATERLAGEN])["project"]["version"]
    assert local_version == f"{VERSION}+local"
    for path in updater.PRODUCTS:
        dependencies = tomllib.loads(manifests[path])["project"]["dependencies"]
        assert dependencies == [f"waterlagen=={VERSION}", "affine"]
        assert local_version in Requirement(dependencies[0]).specifier


@pytest.mark.parametrize(
    "requirement, local_version",
    [
        (">=2026.12.2,<=2026.12.2", "2026.12.3+local"),
        (">=2026.12.2,<=2026.12.3", "2026.12.2+local"),
        ("==2026.12.3rc2", "2026.12.2+local"),
    ],
)
def test_refuses_to_downgrade(tmp_path, monkeypatch, requirement, local_version):
    monkeypatch.chdir(tmp_path)
    _write_manifests(requirement, local_version)
    with pytest.raises(ValueError, match="older than"):
        updater.updated_manifests(VERSION)


@pytest.fixture
def local_origin(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    updater._git("init", "--bare", "origin")
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    monkeypatch.chdir(checkout)
    updater._git("init", "--initial-branch=main")
    updater._git("config", "user.name", "Test")
    updater._git("config", "user.email", "test@example.com")
    updater._git("config", "core.autocrlf", "false")
    updater._git("remote", "add", "origin", str(tmp_path / "origin"))
    _write_manifests(">=2026.12.2,<=2026.12.2", "2026.12.2+local")
    updater.LOCK.write_text("stable lock\n", encoding="utf-8")
    updater._git("add", ".")
    updater._git("commit", "-m", "main")
    updater._git("push", "origin", "main")
    return updater._git("rev-parse", "HEAD")


@pytest.fixture
def actions(monkeypatch):
    pull_requests = []
    real_run = subprocess.run
    monkeypatch.setattr(updater, "published_waterlagen_rc", lambda _: None)

    def run(command, **kwargs):
        if command[:2] == ["pixi", "lock"]:
            updater.LOCK.write_text(f"locked {VERSION}\n", encoding="utf-8")
        elif command[:2] == ["pixi", "run"]:
            assert "--locked" in command
            assert VERSION + "+local" in command[-1]
        elif command[:2] == ["gh", "pr"]:
            assert command[command.index("--head") + 1] == BRANCH
            assert command[command.index("--base") + 1] == "main"
            pull_requests.append("https://example.test/1")
        elif command[:2] != ["gh", "auth"]:
            return real_run(command, **kwargs)
        return subprocess.CompletedProcess(command, 0)

    def get_existing(*args):
        assert f"head=owner:{BRANCH}" in args
        assert "base=main" in args
        assert "state=all" in args
        return "\n".join(pull_requests)

    monkeypatch.setattr(updater.subprocess, "run", run)
    monkeypatch.setattr(updater, "github", get_existing)
    return pull_requests


def test_repeat_closed_pr_and_merged_noop(local_origin, actions, monkeypatch):
    updater.open_product_update(VERSION, REPOSITORY)
    head = updater._remote_head(REF)
    expected = {
        path.as_posix()
        for path in (*updater.PRODUCTS, updater.WATERLAGEN, updater.LOCK)
    }
    assert (
        set(updater._git("diff", "--name-only", local_origin, head).splitlines())
        == expected
    )

    updater._git("checkout", "--detach", local_origin)
    updater.open_product_update(VERSION, REPOSITORY)
    assert len(actions) == 1
    assert updater._remote_head(REF) == head

    updater._git("checkout", "--force", "--detach", head)
    updater._git("push", "origin", f"HEAD:{updater.MAIN_REF}")
    monkeypatch.setattr(
        updater, "github", lambda *_: pytest.fail("No-op would create a PR")
    )
    updater.open_product_update(VERSION, REPOSITORY)
    assert not updater._git("status", "--porcelain")
    assert len(actions) == 1


@pytest.mark.parametrize("changed", [False, True])
def test_only_reuses_an_unmodified_orphan_update(local_origin, actions, changed):
    updater.open_product_update(VERSION, REPOSITORY)
    actions.clear()  # A previous execution pushed a branch without opening its PR.
    generated = updater._remote_head(REF)
    if changed:
        updater.LOCK.write_text("manual change to the lock\n", encoding="utf-8")
        updater._git("add", updater.LOCK.as_posix())
        updater._git("commit", "--amend", "--no-edit")
        updater._git(
            "push", f"--force-with-lease={REF}:{generated}", "origin", f"HEAD:{REF}"
        )
    head = updater._remote_head(REF)
    updater._git("checkout", "--detach", local_origin)

    if changed:
        with pytest.raises(ValueError, match="differs from the intended update"):
            updater.open_product_update(VERSION, REPOSITORY)
        assert actions == []
    else:
        updater.open_product_update(VERSION, REPOSITORY)
        assert len(actions) == 1
    assert updater._remote_head(REF) == head


def test_create_branch_lease_rejects_a_concurrent_fast_forward(local_origin):
    assert updater._remote_head(REF) == ""
    updater._push_new_branch(REF)
    updater._git("commit", "--allow-empty", "-m", "Would overwrite the other update")
    with pytest.raises(subprocess.CalledProcessError):
        updater._push_new_branch(REF)
    assert updater._remote_head(REF) == local_origin


def test_leaves_the_checkout_untouched_when_it_has_manual_edits(local_origin, actions):
    updater.LOCK.write_text("manual edit\n", encoding="utf-8")
    with pytest.raises(ValueError, match="clean checkout"):
        updater.open_product_update(VERSION, REPOSITORY)
    assert updater.LOCK.read_text("utf-8") == "manual edit\n"
    assert updater._remote_head(REF) == ""
    assert actions == []


def test_refuses_to_push_if_main_changes_while_preparing(
    local_origin, actions, monkeypatch
):
    remote_head = updater._remote_head
    reads = []

    def main_changed(ref):
        if ref == updater.MAIN_REF:
            reads.append(ref)
            if len(reads) > 1:
                return "0" * 40
        return remote_head(ref)

    monkeypatch.setattr(updater, "_remote_head", main_changed)
    with pytest.raises(ValueError, match="Main changed"):
        updater.open_product_update(VERSION, REPOSITORY)
    assert remote_head(REF) == ""
    assert actions == []


@pytest.mark.parametrize("rc", [None, VERSION])
def test_product_wheels_use_the_selected_waterlagen_distribution(
    tmp_path, monkeypatch, rc
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(wheels, "ROOT", tmp_path)
    _write_manifests(f"=={rc}" if rc else ">=2026.12.2,<=2026.12.2", "2026.12.2+local")
    chosen = []
    monkeypatch.setattr(wheels, "published_waterlagen_rc", lambda version: [version])
    monkeypatch.setattr(
        wheels,
        "download_waterlagen_wheel",
        lambda version, files, _: chosen.extend(files),
    )
    monkeypatch.setattr(wheels.subprocess, "run", lambda args, **_: chosen.extend(args))

    wheels.build_product_wheels(
        ["wswo-lagen", "afwateringseenheden"], tmp_path / "wheels"
    )

    assert (tmp_path / "packages/waterlagen" in chosen) is (rc is None)
    assert (VERSION in chosen) is (rc is not None)
    assert tmp_path / "packages/wswo-lagen" in chosen
    assert tmp_path / "packages/afwateringseenheden" in chosen

"""Verify PyPI byte provenance across new, partial and repeated publication."""

import hashlib
import importlib
import io
import json
import sys
from pathlib import Path
from urllib.error import HTTPError

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
verifier = importlib.import_module("tools.verify_pypi_release")


@pytest.fixture
def distributions(tmp_path):
    def build(version):
        hashes = {}
        for suffix, contents in [
            ("-py3-none-any.whl", b"wheel"),
            (".tar.gz", b"sdist"),
        ]:
            path = tmp_path / f"wswo_lagen-{version}{suffix}"
            path.write_bytes(contents)
            hashes[path.name] = hashlib.sha256(contents).hexdigest()
        return version, tmp_path, hashes

    return build


@pytest.mark.parametrize("version", ["2027.1.0", "2027.1.0rc1", "2027.1.0.dev1"])
@pytest.mark.parametrize("attestations", [False, True])
def test_pypi_hashes_accept_an_exact_wheel_and_sdist_after_upload(
    distributions, monkeypatch, version, attestations
):
    tag, directory, hashes = distributions(version)
    if attestations:
        for name in hashes:
            (directory / f"{name}.publish.attestation").write_bytes(b"attestation")

    def response(request, *, timeout):
        assert request.full_url == f"https://pypi.org/pypi/wswo-lagen/{version}/json"
        assert timeout == 15
        files = [
            {
                "filename": name,
                "digests": {"sha256": digest},
                "yanked": False,
                "packagetype": "bdist_wheel" if name.endswith(".whl") else "sdist",
            }
            for name, digest in hashes.items()
        ]
        return io.StringIO(
            json.dumps(
                {"info": {"name": "wswo-lagen", "version": version}, "urls": files}
            )
        )

    monkeypatch.setattr(verifier, "urlopen", response)
    assert verifier.verify_release("wswo-lagen", tag, directory, after_upload=True)


@pytest.mark.parametrize(
    "case", ["unrelated", "missing wheel", "directory", "preflight"]
)
def test_invalid_local_attestations_or_missing_distribution_are_rejected(
    distributions, monkeypatch, case
):
    tag, directory, hashes = distributions("2027.1.0rc1")
    wheel = next(name for name in hashes if name.endswith(".whl"))
    attestation = directory / f"{wheel}.publish.attestation"
    if case == "directory":
        attestation.mkdir()
    else:
        attestation.write_bytes(b"attestation")
    if case == "unrelated":
        (directory / "other.whl.publish.attestation").write_bytes(b"attestation")
    if case == "missing wheel":
        (directory / wheel).unlink()
    monkeypatch.setattr(
        verifier, "_published_hashes", lambda *args: pytest.fail("Invalid local files")
    )
    with pytest.raises(ValueError, match="requires exactly the wheel and sdist"):
        verifier.verify_release(
            "wswo-lagen", tag, directory, after_upload=case != "preflight"
        )


def test_preflight_allows_a_missing_version_and_a_matching_partial_upload(
    distributions, monkeypatch
):
    tag, directory, hashes = distributions("2027.1.0")

    def missing(request, *, timeout):
        raise HTTPError(request.full_url, 404, "Not Found", None, None)

    monkeypatch.setattr(verifier, "urlopen", missing)
    verifier.verify_release("wswo-lagen", tag, directory)
    monkeypatch.setattr(
        verifier, "_published_hashes", lambda *args: dict(list(hashes.items())[:1])
    )
    verifier.verify_release("wswo-lagen", tag, directory)


@pytest.mark.parametrize("after_upload", [False, True])
@pytest.mark.parametrize("unexpected_filename", [False, True])
def test_conflicting_files_fail_without_waiting(
    distributions, monkeypatch, after_upload, unexpected_filename
):
    tag, directory, hashes = distributions("2027.1.0")
    filename = next(iter(hashes))
    if after_upload:
        (directory / f"{filename}.publish.attestation").write_bytes(b"attestation")
    expected_error = "different SHA-256"
    if unexpected_filename:
        filename = "wswo_lagen-2027.1.0-py3-none-win_amd64.whl"
        expected_error = "Unexpected file"
    monkeypatch.setattr(
        verifier, "_published_hashes", lambda *args: {filename: "0" * 64}
    )
    monkeypatch.setattr(
        verifier.time, "sleep", lambda _: pytest.fail("Conflicts are definitive")
    )
    with pytest.raises(ValueError, match=expected_error):
        verifier.verify_release("wswo-lagen", tag, directory, after_upload=after_upload)


@pytest.mark.parametrize("propagates", [False, True])
def test_postcheck_waits_for_both_pypi_files(distributions, monkeypatch, propagates):
    tag, directory, hashes = distributions("2027.1.0")
    partial = dict(list(hashes.items())[:1])
    responses = iter([{}, partial, hashes if propagates else partial])
    delays = []
    monkeypatch.setattr(verifier, "POST_ATTEMPTS", 3)
    monkeypatch.setattr(verifier, "_published_hashes", lambda *args: next(responses))
    monkeypatch.setattr(verifier.time, "sleep", delays.append)
    if propagates:
        verifier.verify_release("wswo-lagen", tag, directory, after_upload=True)
    else:
        with pytest.raises(ValueError, match=r"did not list both files.*tar.gz"):
            verifier.verify_release("wswo-lagen", tag, directory, after_upload=True)
    assert delays == [verifier.RETRY_SECONDS] * 2


def test_postcheck_accepts_files_that_become_visible_after_four_minutes(
    distributions, monkeypatch
):
    tag, directory, hashes = distributions("2027.1.0")
    delays = []

    def published_hashes(*args):
        elapsed = sum(delays)
        if elapsed < 120:
            return {}
        if elapsed < 240:
            return dict(list(hashes.items())[:1])
        return hashes

    monkeypatch.setattr(verifier, "_published_hashes", published_hashes)
    monkeypatch.setattr(verifier.time, "sleep", delays.append)
    verifier.verify_release("wswo-lagen", tag, directory, after_upload=True)
    assert sum(delays) == 240

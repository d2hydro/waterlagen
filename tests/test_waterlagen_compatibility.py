import hashlib
import io
import json
from subprocess import CalledProcessError
from urllib.error import HTTPError, URLError
from zipfile import ZipFile

import pytest

from tools import check_waterlagen_compatibility as compatibility


def _file(version, *, yanked=False, kind="bdist_wheel"):
    name = f"waterlagen-{version}-py3-none-any.whl"
    return {
        "filename": name,
        "packagetype": kind,
        "url": f"https://files.pythonhosted.org/{name}",
        "yanked": yanked,
        "digests": {"sha256": hashlib.sha256(version.encode()).hexdigest()},
    }


def _mock_pypi(monkeypatch, responses):
    seen = []

    def open_url(url, *, timeout):
        seen.append(url)
        response = responses[url]
        if isinstance(response, Exception):
            raise response
        if isinstance(response, bytes):
            return io.BytesIO(response)
        return io.BytesIO(json.dumps(response).encode())

    monkeypatch.setattr(compatibility, "urlopen", open_url)
    return seen


def _candidate(directory, requirement, *, package="wswo-lagen", version="2026.12.3rc1"):
    normalized = package.replace("-", "_")
    wheel = directory / f"{normalized}-{version}-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        archive.writestr(
            f"{normalized}-{version}.dist-info/METADATA",
            f"Name: {package}\nVersion: {version}\nRequires-Dist: {requirement}\n",
        )
    return wheel


@pytest.mark.parametrize(
    ("requirements", "version", "expected"),
    [
        (["waterlagen>=2026.12.2,<=2026.12.3"], "2026.12.2", True),
        (["waterlagen>=2026.12.2,<=2026.12.3"], "2026.12.3", True),
        (["waterlagen>=2026.12.2,<=2026.12.3"], "2026.12.4", False),
        (["waterlagen>=2026.12.2,<=2026.12.3"], "2026.12.3rc1", False),
        (["waterlagen>=2026.12.2"], "2026.12.2", False),
        (["waterlagen"], "2026.12.2", False),
        (["waterlagen>=2026.12.2,<=2026.12.3; extra == 'dev'"], "2026.12.3", False),
        (None, "2026.12.2", False),
    ],
)
def test_support_uses_exact_published_consumer_metadata(
    monkeypatch, requirements, version, expected
):
    url = "https://pypi.org/pypi/wswo-lagen/2026.10.2/json"
    seen = _mock_pypi(
        monkeypatch,
        {
            url: {
                "info": {
                    "name": "wswo-lagen",
                    "version": "2026.10.2",
                    "requires_dist": requirements,
                }
            }
        },
    )
    assert (
        compatibility.supports_waterlagen("wswo-lagen", "2026.10.2", version)
        == expected
    )
    assert seen == [url]


def test_waterlagen_advises_on_latest_and_missing_consumer(
    monkeypatch, tmp_path, capsys
):
    releases = {
        "2026.9.4": [_file("2026.9.4")],
        "2026.10.2": [_file("2026.10.2")],
        "2026.10.9": [_file("2026.10.9", yanked=True)],
        "2026.12.2rc1": [_file("2026.12.2rc1")],
    }
    absent = "https://pypi.org/pypi/afwateringseenheden/json"
    _mock_pypi(
        monkeypatch,
        {
            "https://pypi.org/pypi/waterlagen/json": {"releases": {}},
            "https://pypi.org/pypi/wswo-lagen/json": {"releases": releases},
            "https://pypi.org/pypi/wswo-lagen/2026.10.2/json": {
                "info": {
                    "name": "wswo-lagen",
                    "version": "2026.10.2",
                    "requires_dist": ["waterlagen>=2026.12.1,<=2026.12.1"],
                }
            },
            absent: HTTPError(absent, 404, "absent", None, None),
        },
    )
    compatibility.check_compatibility("waterlagen-v2026.12.2", tmp_path)
    output = capsys.readouterr().out
    assert (
        "wswo-lagen 2026.10.2 does not declare support for Waterlagen 2026.12.2"
        in output
    )
    assert "afwateringseenheden: no stable wheel on PyPI yet" in output


def test_new_stable_waterlagen_cannot_fill_a_gap_inside_an_earlier_band(
    monkeypatch, tmp_path
):
    seen = _mock_pypi(
        monkeypatch,
        {
            "https://pypi.org/pypi/waterlagen/json": {
                "releases": {
                    "2026.12.2": [_file("2026.12.2")],
                    "2027.1.1": [_file("2027.1.1", yanked=True)],
                }
            },
            "https://pypi.org/pypi/wswo-lagen/json": {
                "releases": {"2026.12.4rc1": [_file("2026.12.4rc1")]}
            },
            "https://pypi.org/pypi/wswo-lagen/2026.12.4rc1/json": {
                "info": {
                    "name": "wswo-lagen",
                    "version": "2026.12.4rc1",
                    "requires_dist": ["waterlagen>=2026.12.2,<=2026.12.4"],
                }
            },
            "https://pypi.org/pypi/afwateringseenheden/json": {"releases": {}},
        },
    )
    with pytest.raises(
        ValueError, match="already tested band of wswo-lagen 2026.12.4rc1"
    ):
        compatibility.check_compatibility("waterlagen-v2026.12.3", tmp_path)
    compatibility.check_compatibility("waterlagen-v2026.11.1", tmp_path)
    compatibility.check_compatibility("waterlagen-v2026.12.2", tmp_path)
    seen.clear()
    compatibility.check_compatibility("waterlagen-v2026.12.3rc1", tmp_path)
    assert "https://pypi.org/pypi/waterlagen/json" not in seen


def test_consumer_lookup_failure_is_advisory_for_new_waterlagen(
    monkeypatch, tmp_path, capsys
):
    _mock_pypi(
        monkeypatch,
        {
            "https://pypi.org/pypi/waterlagen/json": {"releases": {}},
            "https://pypi.org/pypi/wswo-lagen/json": URLError("unavailable"),
            "https://pypi.org/pypi/afwateringseenheden/json": {"releases": {}},
        },
    )
    compatibility.check_compatibility("waterlagen-v2026.12.2", tmp_path)
    assert (
        "wswo-lagen: compatibility could not be determined" in capsys.readouterr().out
    )


def test_stable_waterlagen_cannot_publish_without_checking_its_release_history(
    monkeypatch, tmp_path
):
    _mock_pypi(
        monkeypatch, {"https://pypi.org/pypi/waterlagen/json": URLError("unavailable")}
    )
    with pytest.raises(URLError, match="unavailable"):
        compatibility.check_compatibility("waterlagen-v2026.12.3", tmp_path)


def test_product_checks_all_available_stable_waterlagen_wheels_in_band(
    monkeypatch, tmp_path
):
    candidate = _candidate(tmp_path, "waterlagen>=2026.12.1,<=2026.12.5")
    releases = {
        version: [_file(version, yanked=version == "2026.12.4")]
        for version in (
            "2026.12.0",
            "2026.12.1",
            "2026.12.2",
            "2026.12.3rc1",
            "2026.12.4",
            "2026.12.5",
            "2027.1.1",
        )
    }
    expected = ["2026.12.1", "2026.12.2", "2026.12.4", "2026.12.5"]
    _mock_pypi(
        monkeypatch,
        {
            "https://pypi.org/pypi/waterlagen/json": {"releases": releases},
            **{_file(version)["url"]: version.encode() for version in expected},
        },
    )
    probed = []

    def probe(package, package_version, waterlagen_version, wheel, waterlagen):
        assert package == "wswo-lagen"
        assert package_version == "2026.12.3rc1"
        assert wheel != candidate
        assert wheel.read_bytes() == candidate.read_bytes()
        assert waterlagen.read_bytes() == waterlagen_version.encode()
        probed.append(waterlagen_version)

    monkeypatch.setattr(compatibility, "_probe_product", probe)
    compatibility.check_compatibility("wswo-lagen-v2026.12.3rc1", tmp_path)
    assert probed == expected


def test_product_requires_both_published_endpoints_before_any_probe(
    monkeypatch, tmp_path
):
    _candidate(tmp_path, "waterlagen>=2026.12.1,<=2026.12.2")
    seen = _mock_pypi(
        monkeypatch,
        {
            "https://pypi.org/pypi/waterlagen/json": {
                "releases": {"2026.12.1": [_file("2026.12.1")]}
            }
        },
    )
    with pytest.raises(ValueError, match="Publish stable Waterlagen 2026.12.2"):
        compatibility.check_compatibility("wswo-lagen-v2026.12.3rc1", tmp_path)
    assert seen == ["https://pypi.org/pypi/waterlagen/json"]


@pytest.mark.parametrize("package", compatibility.PRODUCT_ENVIRONMENTS)
@pytest.mark.parametrize("compatible", [True, False])
def test_product_rc_probes_only_the_explicit_rc(
    monkeypatch, tmp_path, package, compatible
):
    waterlagen_rc = "2026.12.3rc1"
    product_rc = "2026.12.4rc2"
    _candidate(
        tmp_path, f"waterlagen=={waterlagen_rc}", package=package, version=product_rc
    )
    chosen = _file(waterlagen_rc)
    _mock_pypi(
        monkeypatch,
        {
            "https://pypi.org/pypi/waterlagen/json": {
                "releases": {
                    waterlagen_rc: [chosen],
                    "2026.12.3rc2": [_file("2026.12.3rc2")],
                    "2026.12.3": [_file("2026.12.3")],
                }
            },
            chosen["url"]: waterlagen_rc.encode(),
        },
    )
    calls = []

    def probe(name, product_version, source_version, wheel, waterlagen):
        assert wheel.is_file()
        assert waterlagen.read_bytes() == waterlagen_rc.encode()
        calls.append((name, product_version, source_version))
        if not compatible:
            raise CalledProcessError(1, ["pixi", "run"])

    monkeypatch.setattr(compatibility, "_probe_product", probe)
    if compatible:
        compatibility.check_compatibility(f"{package}-v{product_rc}", tmp_path)
    else:
        with pytest.raises(CalledProcessError):
            compatibility.check_compatibility(f"{package}-v{product_rc}", tmp_path)
    assert calls == [(package, product_rc, waterlagen_rc)]


@pytest.mark.parametrize(
    ("product_version", "requirement"),
    [
        ("2026.12.3", "waterlagen==2026.12.2rc1"),
        ("2026.12.3.dev1", "waterlagen==2026.12.2rc1"),
        ("2026.12.3rc1", "waterlagen>=2026.12.2rc1,<=2026.12.2rc2"),
        ("2026.12.3rc1", "waterlagen==2026.12.2rc1; python_version >= '3.11'"),
    ],
)
def test_product_rejects_an_unsupported_rc_requirement(
    monkeypatch, tmp_path, product_version, requirement
):
    _candidate(tmp_path, requirement, version=product_version)
    seen = _mock_pypi(monkeypatch, {})
    with pytest.raises(ValueError, match="needs inclusive stable Waterlagen bounds"):
        compatibility.check_compatibility(f"wswo-lagen-v{product_version}", tmp_path)
    assert not seen


@pytest.mark.parametrize(
    "files",
    [[], [_file("2026.12.2rc1", yanked=True)], [_file("2026.12.2rc1", kind="sdist")]],
)
def test_product_rc_requires_the_selected_wheel_on_pypi(monkeypatch, tmp_path, files):
    _candidate(tmp_path, "waterlagen==2026.12.2rc1")
    url = "https://pypi.org/pypi/waterlagen/json"
    seen = _mock_pypi(monkeypatch, {url: {"releases": {"2026.12.2rc1": files}}})
    with pytest.raises(
        ValueError, match="Publish a non-yanked Waterlagen 2026.12.2rc1"
    ):
        compatibility.check_compatibility("wswo-lagen-v2026.12.3rc1", tmp_path)
    assert seen == [url]


def test_probe_manifest_uses_local_wheels_and_only_requested_product(tmp_path):
    manifest = compatibility._probe_manifest(
        "afwateringseenheden",
        tmp_path / "afwateringseenheden-2026.12.3-py3-none-any.whl",
        tmp_path / "waterlagen-2026.12.2-py3-none-any.whl",
    )
    assert (
        'afwateringseenheden = { path = "afwateringseenheden-2026.12.3-py3-none-any.whl" }'
        in manifest
    )
    assert 'waterlagen = { path = "waterlagen-2026.12.2-py3-none-any.whl" }' in manifest
    assert 'pcraster = "*"' in manifest
    assert "wswo-lagen" not in manifest
    assert "dependency-overrides" not in manifest


def test_wswo_probe_does_not_pin_dev_pyyaml(tmp_path):
    manifest = compatibility._probe_manifest(
        "wswo-lagen",
        tmp_path / "wswo_lagen-2026.12.3-py3-none-any.whl",
        tmp_path / "waterlagen-2026.12.2-py3-none-any.whl",
    )
    assert "pyyaml" not in manifest

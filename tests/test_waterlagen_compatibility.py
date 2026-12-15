from tools import check_waterlagen_compatibility as compatibility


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

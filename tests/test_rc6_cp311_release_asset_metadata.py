"""Synthetic official-looking release metadata only; no HTTP or runtime bytes."""
import copy
import hashlib
import json

import pytest


TAG = "3.11.18-40260280589"
FILE = "python-3.11.18-linux-24.04-x64.tar.gz"
API = "https://api.github.com/repos/actions/python-versions/releases"
PAGE = "https://github.com/actions/python-versions/releases"
DOWNLOAD = PAGE + "/download/" + TAG + "/" + FILE
STAMP = "2026-10-26T02:53:00Z"


def raw(row):
    return json.dumps(row, ensure_ascii=True, sort_keys=True).encode()


def objects():
    asset = {"id": 501, "name": FILE, "state": "uploaded", "size": 12345678,
             "digest": "sha256:" + "a"*64, "content_type": "application/gzip",
             "url": API + "/assets/501", "browser_download_url": DOWNLOAD,
             "created_at": STAMP, "updated_at": STAMP, "download_count": 10}
    other = {**asset, "id": 502, "name": "python-3.11.18-linux-26.04-x64.tar.gz",
             "url": API + "/assets/502", "browser_download_url": DOWNLOAD.replace("24.04", "26.04")}
    release = {"id": 11, "tag_name": TAG, "draft": False, "prerelease": False,
               "url": API + "/11", "assets_url": API + "/11/assets",
               "html_url": PAGE + "/tag/" + TAG, "created_at": STAMP, "published_at": STAMP,
               "assets": [other, copy.deepcopy(asset)], "immutable": False}
    return release, asset, copy.deepcopy(release), copy.deepcopy(asset)


def validate(rows, **delta):
    from scripts import rc6_cp311_release_asset_metadata as metadata
    names = ("release_before", "asset_before", "release_after", "asset_after")
    return metadata.validate_cp311_release_asset_metadata(**{
        **{k: raw(v) for k, v in zip(names, rows)}, "requested_asset_id": 501, **delta})


def test_exact_official_asset_metadata_projection_only():
    release, asset, after, asset_after = objects()
    # Download counters change on authenticated read; list order is irrelevant.
    after["assets"].reverse()
    asset_after["download_count"] = 999
    result = validate((release, asset, after, asset_after))
    assert result["status"] == "LOCAL_OFFICIAL_CP311_ASSET_METADATA_MATCH_ONLY"
    assert result["release_id"] == 11 and result["asset_id"] == 501
    assert result["name"] == FILE and result["tag_name"] == TAG
    assert result["download_url"] == DOWNLOAD
    assert result["size"] == 12345678 and result["digest"] == "sha256:" + "a"*64
    assert result["release_immutable_observed"] is False and result["listed_asset_count"] == 2
    assert result["metadata_sha256"]["asset_after"] == hashlib.sha256(raw(asset_after)).hexdigest()
    for flag in ("actual_github_observed", "asset_bytes_verified", "runtime_verified",
                 "manifest_source_authenticated", "tag_ref_authenticated", "inventory_complete_authenticated",
                 "physical_custody_certified", "release_authority", "automatic_go"):
        assert result[flag] is False


@pytest.mark.parametrize("mutation", [
    "wrong_tag", "draft", "prerelease", "release_id_bool", "asset_id_bool",
    "wrong_requested_id", "zero_size", "oversized", "size_bool", "digest_missing",
    "digest_zero", "digest_upper", "digest_type", "wrong_file", "wrong_download",
    "wrong_api", "wrong_release_url", "unuploaded", "duplicate_name", "duplicate_id",
    "asset_mismatch", "after_digest_drift", "after_size_drift", "inventory_drift",
    "immutable_unknown_type", "immutability_drift", "time_drift", "json_dup", "json_large",
])
def test_exact_metadata_denies_unknown_drift_or_ambiguity(mutation):
    from scripts import rc6_cp311_release_asset_metadata as metadata
    rel, asset, after, asset_after = objects()
    delta = {}
    if mutation == "wrong_tag":
        rel["tag_name"] = "3.11.18"
    elif mutation == "draft":
        rel["draft"] = True
    elif mutation == "prerelease":
        rel["prerelease"] = True
    elif mutation == "release_id_bool":
        rel["id"] = True
    elif mutation == "asset_id_bool":
        rel["assets"][1]["id"] = True
    elif mutation == "wrong_requested_id":
        delta["requested_asset_id"] = 502
    elif mutation == "zero_size":
        asset["size"] = 0
    elif mutation == "oversized":
        asset["size"] = metadata.MAX_ASSET_BYTES + 1
    elif mutation == "size_bool":
        asset["size"] = True
    elif mutation == "digest_missing":
        asset.pop("digest")
    elif mutation == "digest_zero":
        asset["digest"] = "sha256:" + "0"*64
    elif mutation == "digest_upper":
        asset["digest"] = "sha256:" + "A"*64
    elif mutation == "digest_type":
        asset["digest"] = 17
    elif mutation == "wrong_file":
        asset["name"] = "python-3.11.18-linux-26.04-x64.tar.gz"
    elif mutation == "wrong_download":
        asset["browser_download_url"] += "?unreviewed=1"
    elif mutation == "wrong_api":
        asset["url"] = "https://api.github.com/repos/foreign/python-versions/releases/assets/501"
    elif mutation == "wrong_release_url":
        rel["assets_url"] += "?unreviewed=1"
    elif mutation == "unuploaded":
        asset["state"] = "open"
    elif mutation == "duplicate_name":
        rel["assets"][0]["name"] = FILE
    elif mutation == "duplicate_id":
        rel["assets"][0]["id"] = 501
    elif mutation == "asset_mismatch":
        asset["digest"] = "sha256:" + "b"*64
    elif mutation == "after_digest_drift":
        after["assets"][1]["digest"] = asset_after["digest"] = "sha256:" + "b"*64
    elif mutation == "after_size_drift":
        after["assets"][1]["size"] = asset_after["size"] = 12345679
    elif mutation == "inventory_drift":
        after["assets"].pop(0)
    elif mutation == "immutable_unknown_type":
        rel["immutable"] = 0
    elif mutation == "immutability_drift":
        after["immutable"] = True
    elif mutation == "time_drift":
        after["assets"][1]["updated_at"] = asset_after["updated_at"] = "2026-10-26T02:54:00Z"
    elif mutation == "json_dup":
        delta["asset_before"] = raw(asset).replace(b'"digest":', b'"digest":"other","digest":')
    elif mutation == "json_large":
        delta["release_before"] = b" " * (metadata.MAX_METADATA_BYTES + 1)
    with pytest.raises(metadata.AssetMetadataHold):
        validate((rel, asset, after, asset_after), **delta)


def test_missing_immutable_is_not_inferred():
    rel, asset, after, asset_after = objects()
    rel.pop("immutable")
    after.pop("immutable")
    assert validate((rel, asset, after, asset_after))["release_immutable_observed"] is None


def test_observed_exact_cp311_parameterized_metadata_label_is_not_payload_authority():
    rel, asset, after, asset_after = objects()
    pin = {'id': 676813336, 'url': API + '/assets/676813336',
           'size': 92610561,
           'digest': 'sha256:099ef30fc27f0d7067a67be5a5fb7fd66154cfa1e4186c88f71c3a3070c81abc',
           'content_type': 'application/json; charset=utf-8'}
    for row in (rel['assets'][1], asset, after['assets'][1], asset_after):
        row.update(pin)
    out = validate((rel, asset, after, asset_after), requested_asset_id=676813336)
    assert out['asset_id'] == 676813336 and out['size'] == 92610561
    assert out['digest'] == pin['digest']
    assert out['asset_bytes_verified'] is False and out['runtime_verified'] is False
    assert out['release_authority'] is False


@pytest.mark.parametrize('mutation', [{'size':92610562}, {'digest':'sha256:'+'f'*64},
    {'content_type':'application/json; charset=latin-1'},
    {'content_type':'application/json; charset=utf-8\n'},
    {'content_type':'application/json; charset=utf-8; extra=1'}])
def test_parameterized_metadata_label_rejected_outside_observed_exact_pin(mutation):
    from scripts import rc6_cp311_release_asset_metadata as metadata
    rel, asset, after, asset_after = objects()
    pin = {'id': 676813336, 'url': API + '/assets/676813336',
           'size': 92610561,
           'digest': 'sha256:099ef30fc27f0d7067a67be5a5fb7fd66154cfa1e4186c88f71c3a3070c81abc',
           'content_type': 'application/json; charset=utf-8'}
    for row in (rel['assets'][1], asset, after['assets'][1], asset_after):
        row.update({**pin, **mutation})
    with pytest.raises(metadata.AssetMetadataHold):
        validate((rel, asset, after, asset_after), requested_asset_id=676813336)

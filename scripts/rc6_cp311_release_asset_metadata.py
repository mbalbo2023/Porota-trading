"""Pure comparison of the exact CP311 Ubuntu 24.04 public release asset rows.

No HTTP, artifact bytes, Python execution, approval, or authority. A caller
must acquire the exact REST responses independently and later verify the asset
bytes. An observation may be synthetic; this comparison cannot authenticate it.
"""
from __future__ import annotations

import hashlib
import json
import re

from scripts import rc6_r163_trusted_postrun_byte_audit as rest

EXPECTED_MANIFEST_COMMIT = "955bee08215d4a64ebeed41119915bb55c1af231"
EXPECTED_MANIFEST_BLOB = "da5c27bfed40eba9f756f8d76f547dc630820144"
TAG = "3.11.18-40260280589"
FILENAME = "python-3.11.18-linux-24.04-x64.tar.gz"
API = "https://api.github.com/repos/actions/python-versions/releases"
PAGE = "https://github.com/actions/python-versions/releases"
DOWNLOAD_URL = f"{PAGE}/download/{TAG}/{FILENAME}"
MAX_METADATA_BYTES = 512 * 1024
MAX_ASSET_BYTES = 512 * 1024 * 1024
MAX_RELEASE_ASSETS = 128
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
NAME = re.compile(r"[A-Za-z0-9_.+-]{1,255}\Z")
MIME = re.compile(r"[A-Za-z0-9.+-]{1,80}/[A-Za-z0-9.+-]{1,80}\Z")
# Authenticated public REST metadata has a parameterized label for this
# exact historical asset. This label is NOT the downloaded media type.
# Preserve the exact label and byte pin across all four observations.
OBSERVED_PARAMETERIZED_LABEL = (676813336, 92610561,
    "sha256:099ef30fc27f0d7067a67be5a5fb7fd66154cfa1e4186c88f71c3a3070c81abc",
    "application/json; charset=utf-8")



class AssetMetadataHold(ValueError):
    """Stable sanitized rejection: never echo raw JSON or remote URLs."""


def require(ok, code):
    if not ok:
        raise AssetMetadataHold("RC6_CP311_ASSET_METADATA_" + code)


def _id(value):
    return type(value) is int and 0 < value < 2**63


def _raw(value):
    require(type(value) is bytes and 0 < len(value) <= MAX_METADATA_BYTES, "BYTES_BOUND")
    row = rest.load_unique_json(value)
    require(type(row) is dict, "JSON_OBJECT")
    return row


def _time_window(row, first, last):
    a, b = row.get(first), row.get(last)
    require(rest._utc_timestamp(a, "TIMESTAMP") <= rest._utc_timestamp(b, "TIMESTAMP"), "TIMESTAMP")
    return {first: a, last: b}


def _asset(row, requested_id):
    require(type(row) is dict and _id(row.get("id")) and row["id"] == requested_id
            and row.get("name") == FILENAME and row.get("state") == "uploaded"
            and row.get("url") == f"{API}/assets/{requested_id}"
            and row.get("browser_download_url") == DOWNLOAD_URL, "ASSET_IDENTITY")
    size, digest, mime = row.get("size"), row.get("digest"), row.get("content_type")
    require(type(size) is int and 0 < size <= MAX_ASSET_BYTES
            and type(digest) is str and DIGEST.fullmatch(digest) is not None
            and digest != "sha256:" + "0"*64
            and type(mime) is str and (MIME.fullmatch(mime) is not None
                or (requested_id, size, digest, mime) == OBSERVED_PARAMETERIZED_LABEL),
            "ASSET_BYTES_PIN")
    return {"asset_id": requested_id, "name": FILENAME, "size": size, "digest": digest,
            "content_type": mime, **_time_window(row, "created_at", "updated_at")}


def _release(row, requested_id):
    release_id = row.get("id")
    require(_id(release_id) and row.get("tag_name") == TAG
            and row.get("draft") is False and row.get("prerelease") is False
            and row.get("url") == f"{API}/{release_id}"
            and row.get("assets_url") == f"{API}/{release_id}/assets"
            and row.get("html_url") == f"{PAGE}/tag/{TAG}", "RELEASE_IDENTITY")
    immutable = row.get("immutable")
    require("immutable" not in row or type(immutable) is bool, "IMMUTABILITY_FIELD")
    assets = row.get("assets")
    require(type(assets) is list and 0 < len(assets) <= MAX_RELEASE_ASSETS, "ASSET_INVENTORY")
    ids, names, inventory, target = set(), set(), [], []
    for item in assets:
        require(type(item) is dict and _id(item.get("id"))
                and type(item.get("name")) is str and NAME.fullmatch(item["name"]) is not None,
                "ASSET_INVENTORY")
        i, n = item["id"], item["name"]
        require(i not in ids and n not in names, "ASSET_DUPLICATE")
        ids.add(i)
        names.add(n)
        inventory.append([i, n])
        if n == FILENAME:
            target.append(item)
    require(len(target) == 1, "ASSET_EXACT_SELECTION")
    inventory_digest = hashlib.sha256(json.dumps(sorted(inventory), separators=(",", ":"),
                                                 ensure_ascii=True).encode()).hexdigest()
    return {"release_id": release_id, "tag_name": TAG, "release_immutable_observed": immutable,
            "asset_inventory_sha256": inventory_digest, "listed_asset_count": len(inventory),
            "release_timestamps": _time_window(row, "created_at", "published_at"),
            "target": _asset(target[0], requested_id)}


def validate_cp311_release_asset_metadata(*, release_before, asset_before, release_after,
                                          asset_after, requested_asset_id):
    """Compare bounded repeated release/asset JSON, ignoring mutable download counts.

    The fixed source-manifest coordinates are expectations, not re-observations.
    A match does not prove a protected upstream ref, immutable release,
    complete paginated inventory or that caller-supplied JSON came from
    GitHub; no asset bytes are handled here.
    """
    try:
        require(_id(requested_asset_id), "REQUESTED_ID")
        before = _release(_raw(release_before), requested_asset_id)
        first_asset = _asset(_raw(asset_before), requested_asset_id)
        require(before["target"] == first_asset, "LIST_ASSET_MISMATCH")
        after = _release(_raw(release_after), requested_asset_id)
        last_asset = _asset(_raw(asset_after), requested_asset_id)
        require(after["target"] == last_asset and before == after and first_asset == last_asset,
                "REOBSERVATION_DRIFT")
        return {"status": "LOCAL_OFFICIAL_CP311_ASSET_METADATA_MATCH_ONLY",
                "expected_manifest_commit": EXPECTED_MANIFEST_COMMIT,
                "expected_manifest_blob": EXPECTED_MANIFEST_BLOB,
                "release_id": before["release_id"], "tag_name": TAG,
                "release_immutable_observed": before["release_immutable_observed"],
                "asset_inventory_sha256": before["asset_inventory_sha256"],
                "listed_asset_count": before["listed_asset_count"],
                "metadata_sha256": {key: hashlib.sha256(raw).hexdigest() for key, raw in (
                    ("release_before", release_before), ("asset_before", asset_before),
                    ("release_after", release_after), ("asset_after", asset_after))},
                "asset_id": requested_asset_id, "name": FILENAME, "download_url": DOWNLOAD_URL,
                "size": first_asset["size"], "digest": first_asset["digest"],
                "trusted_provenance": "NO_VERIFICADO", "actual_github_observed": False,
                "manifest_source_authenticated": False, "tag_ref_authenticated": False,
                "inventory_complete_authenticated": False, "asset_bytes_verified": False,
                "runtime_verified": False, "physical_custody_certified": False, "release_authority": False, "automatic_go": False}
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as exc:
        if isinstance(exc, AssetMetadataHold):
            raise
        raise AssetMetadataHold("RC6_CP311_ASSET_METADATA_UNVERIFIED") from None

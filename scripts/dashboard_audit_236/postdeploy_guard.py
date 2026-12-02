"""Bind read-only audit work to the explicitly chosen Promote V2 physical receipt."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile
import zipfile

FOLDER = Path(__file__).resolve().parent
PREVIOUS = "c35734077f885e2bb6e020f7a18f454663b410f0"
PINS = ("deployment_sha", "source_sha", "source_tree", "image_id", "attempt")


def check_pin(data):
    patterns = {"artifact_id": r"[1-9][0-9]{0,18}", "zip_sha256": r"[0-9a-f]{64}",
                **dict.fromkeys(PINS[:3], r"[0-9a-f]{40}"), "image_id": r"sha256:[0-9a-f]{64}",
                "attempt": r"[1-9][0-9]*-[1-9][0-9]*"}
    if set(data) != set(patterns) or any(not isinstance(data[k], str) or not re.fullmatch(v, data[k])
                                         for k,v in patterns.items()) or data["deployment_sha"] == PREVIOUS:
        raise ValueError("POSTDEPLOY_PIN_UNRESOLVED")
    return data


def read_pin(path):
    return check_pin(json.loads(Path(path).read_text()))


def validate(receipt, pin):
    from scripts.porota_actions_host import validate_runtime_receipt
    from scripts.rc6_dashboard_playwright_postdeploy import coordinates
    expected = coordinates(receipt)
    validate_runtime_receipt(receipt, expected, 0)
    physical = receipt["deployment_phases"]["physical_installation"]
    if any(receipt.get(k) != pin[k] for k in PINS) or receipt.get("market_provider") != "IOL_REST" or (
            receipt.get("shadow_isolated") is not True or physical.get("state") != "DESPLEGADO"
            or not physical.get("observed_at")):
        raise ValueError("POSTDEPLOY_PHYSICAL_RECEIPT_MISMATCH")
    return expected


def unpack(archive, keep, pin, checkout):
    from scripts.porota_actions_host import decode_receipt
    if subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip() != pin["deployment_sha"]:
        raise ValueError("POSTDEPLOY_PRODUCT_SHA_MISMATCH")
    if subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD^{tree}"], text=True).strip() != pin["source_tree"]:
        raise ValueError("POSTDEPLOY_PRODUCT_TREE_MISMATCH")
    if archive_hash(archive) != pin["zip_sha256"]:
        raise ValueError("POSTDEPLOY_ARTIFACT_DIGEST_MISMATCH")
    raw = runtime_member(archive)
    validate(decode_receipt(raw), pin)
    keep.write_bytes(raw)


def archive_hash(archive):
    digest = sha256()
    with archive.open("rb") as stream:
        for chunk in iter(lambda:stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def runtime_member(archive):
    with zipfile.ZipFile(archive) as archive_file:
        files = [f for f in archive_file.infolist() if f.filename == "runtime.json"]
        if len(files) != 1 or files[0].file_size > 512 * 1024:
            raise ValueError("POSTDEPLOY_RUNTIME_MEMBER_INVALID")
        return archive_file.read(files[0])


def seal(archive, metadata, output):
    from scripts.porota_actions_host import decode_receipt
    receipt = decode_receipt(runtime_member(archive))
    info = json.loads(metadata.read_text())
    if (type(info.get("id")) is not int or info.get("expired") is not False
            or info.get("name") != "porota-runtime-" + receipt.get("attempt","")):
        raise ValueError("POSTDEPLOY_ARTIFACT_METADATA_MISMATCH")
    workflow_id = (info.get("workflow_run") or {}).get("id")
    if workflow_id is not None and str(workflow_id) != receipt["attempt"].split("-")[0]:
        raise ValueError("POSTDEPLOY_ARTIFACT_RUN_MISMATCH")
    archive_sha = archive_hash(archive)
    if info.get("digest") and info["digest"] != "sha256:" + archive_sha:
        raise ValueError("POSTDEPLOY_ARTIFACT_DIGEST_MISMATCH")
    sealed = check_pin({"artifact_id":str(info["id"]), "zip_sha256":archive_sha,
                        **{k:receipt[k] for k in PINS}})
    validate(receipt,sealed)
    with NamedTemporaryFile(mode="w",encoding="utf-8",dir=output.parent,delete=False) as tmp:
        tmp.write(json.dumps(sealed,indent=2)+"\n")
    Path(tmp.name).replace(output)
    print("POSTDEPLOY_PIN_SEALED")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("pin", "receipt", "seal"))
    parser.add_argument("--pin", type=Path, default=FOLDER/"postdeploy_pin.json")
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--metadata", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--checkout", type=Path)
    opts = parser.parse_args()
    if opts.command == "seal":
        if not opts.archive or not opts.metadata:
            parser.error("seal requires --archive and --metadata")
        seal(opts.archive,opts.metadata,opts.pin)
        raise SystemExit(0)
    pin = read_pin(opts.pin)
    if opts.command == "pin":
        for key in ("artifact_id","deployment_sha"):
            print(key + "=" + pin[key])
    else:
        unpack(opts.archive, opts.output, pin, opts.checkout)

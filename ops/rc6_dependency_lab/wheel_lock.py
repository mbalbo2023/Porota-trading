"""Hash-lock a wheel-only laboratory resolution, without importing packages."""
from email.parser import BytesParser
import hashlib
import json
from pathlib import Path
import re
import sys
import zipfile

APPROVED = {
    "quantlib": ("1.44.1", {
        "311": "b3e36b9e55c28dde04e305a21267fb16943484fad52df56763af6c33e0a36e7d",
        "312": "b3e36b9e55c28dde04e305a21267fb16943484fad52df56763af6c33e0a36e7d"}),
    "vollib": ("1.0.11", {
        "311": "ff165f17e8d26d1e2df402a8d2745424af7f4dee496f1a9b93a1fbffe0db9460",
        "312": "ff165f17e8d26d1e2df402a8d2745424af7f4dee496f1a9b93a1fbffe0db9460"}),
    "arch": ("9.0.0", {
        "311": "3cfc97ecfcf80edac37eae80e77011cf2d055ae3347b329bcdf12c26c51408aa",
        "312": "67dd3d8b8942a3016912f7ee21674fd87e1a4530c225e07c2105853856a7b22a"})}
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
SAFE_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+!-]*$")


def canonical(name):
    if not SAFE_NAME.fullmatch(name):
        raise ValueError("invalid project name")
    return re.sub(r"[-_.]+", "-", name).lower()


def wheel_entries(directory, declared, py_slot, approved=APPROVED):
    if py_slot not in {"311", "312"}:
        raise ValueError("unsupported Python laboratory slot")
    expected = {}
    for line in declared.read_text().splitlines():
        stripped=line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        name, sep, version = stripped.partition("==")
        if sep != "==" or not SAFE_VERSION.fullmatch(version) or canonical(name) in expected:
            raise ValueError("non-pinned direct requirement")
        expected[canonical(name)]=version
    result={}
    for path in sorted(directory.iterdir()):
        if not path.is_file() or path.is_symlink() or path.suffix != ".whl":
            raise ValueError("non-wheel entry in resolution")
        digest=hashlib.sha256(path.read_bytes()).hexdigest()
        with zipfile.ZipFile(path) as z:
            metadata=[n for n in z.namelist() if n.endswith(".dist-info/METADATA")]
            if len(metadata)!=1:
                raise ValueError("wheel metadata ambiguous")
            msg=BytesParser().parsebytes(z.read(metadata[0]))
            name=canonical(msg["Name"]); version=msg["Version"]
        if name in result or not SAFE_VERSION.fullmatch(version):
            raise ValueError("duplicate package or invalid version")
        if name in approved:
            wanted_version, hashes=approved[name]
            if version!=wanted_version or digest!=hashes[py_slot]:
                raise ValueError("unapproved direct alternative wheel hash")
        result[name]={"name":name,"version":version,"sha256":digest,"filename":path.name}
    if not set(approved)<=set(expected) or not set(expected)<=set(result):
        raise ValueError("declared packages missing from resolution")
    if any(result[name]["version"]!=version for name,version in expected.items()):
        raise ValueError("direct pin mismatch")
    return sorted(result.values(),key=lambda p:p["name"])


def main():
    wheels, declarations, py_slot, out=map(str,sys.argv[1:])
    entries=wheel_entries(Path(wheels),Path(declarations),py_slot)
    output=Path(out)
    output.mkdir(parents=True,exist_ok=True)
    (output/"wheel-manifest.json").write_text(json.dumps({"python_slot":py_slot,"packages":entries},indent=2,sort_keys=True)+"\n")
    (output/"requirements-resolved-hashes.txt").write_text("".join(
        f"{v['name']}=={v['version']} --hash=sha256:{v['sha256']}\n" for v in entries))


if __name__=="__main__": main()

"""Synthetic contract graphs only: never load a binary or certify custody."""
from copy import deepcopy
import hashlib
import json

import pytest


MAIN = "python/bin/python3.11"
PYLIB = "python/lib/libpython3.11.so.1.0"
EXT = "site/_native.cpython-311-x86_64-linux-gnu.so"
REL = "python/lib/python3.11/config/python.o"
LOADER = "/usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"
LIBC = "/usr/lib/x86_64-linux-gnu/libc.so.6"
LIBFFI = "/usr/lib/x86_64-linux-gnu/libffi.so.8"
INTERP = "/lib64/ld-linux-x86-64.so.2"
PREFIX = "/opt/hostedtoolcache/Python/3.11.18/x64/lib"
PROVIDER = b"synthetic independently pinned provider evidence"
H = {name: hashlib.sha256(name.encode()).hexdigest()
     for name in ("asset", "inventory", "wheel_lock")}
H["provider"] = hashlib.sha256(PROVIDER).hexdigest()


def canonical(doc):
    return json.dumps(doc, ensure_ascii=True, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def row(path, *, kind="ET_DYN", soname=None, needs=None, definitions=None,
        interpreter=None, runpath=None, rpath=None):
    return {"kind": kind, "format": "ELF64_LE_X86_64",
            "unsupported_loader_features": [], "sha256": sha(path.encode()), "size": 4096,
            "soname": soname, "needed": needs or {},
            "defined_versions": definitions or [], "interpreter": interpreter,
            "rpath": rpath or [], "runpath": runpath or []}


def need(path, *versions):
    return {"path": path, "versions": list(versions)}


def fixture():
    # Explicit direct and indirect edges; libc -> loader and libffi -> libc
    # must be checked, not just the main executable's libpython edge.
    approval = {
        "schema": "rc6.cp311-payload-abi-approval.v1",
        "pins": dict(H),
        "runner": {"label": "ubuntu-24.04", "image_os": "ubuntu24",
                   "image_version": "20261214.1.0", "arch": "x86_64"},
        "loader_path": LOADER,
        "objects": {
            MAIN: row(MAIN, interpreter=INTERP, runpath=[PREFIX],
                      needs={"libpython3.11.so.1.0": need(PYLIB),
                             "libc.so.6": need(LIBC, "GLIBC_2.34")}),
            PYLIB: row(PYLIB, soname="libpython3.11.so.1.0", runpath=[PREFIX],
                       needs={"libc.so.6": need(LIBC, "GLIBC_2.2.5")}),
            EXT: row(EXT, runpath=["$ORIGIN"],
                     needs={"libffi.so.8": need(LIBFFI, "LIBFFI_BASE_8.0")}),
            REL: row(REL, kind="ET_REL"),
            LOADER: row(LOADER, soname="ld-linux-x86-64.so.2",
                        definitions=["GLIBC_PRIVATE"]),
            LIBC: row(LIBC, soname="libc.so.6", interpreter=INTERP,
                      definitions=["GLIBC_2.2.5", "GLIBC_2.34"],
                      needs={"ld-linux-x86-64.so.2": need(LOADER, "GLIBC_PRIVATE")}),
            LIBFFI: row(LIBFFI, soname="libffi.so.8", definitions=["LIBFFI_BASE_8.0"],
                        needs={"libc.so.6": need(LIBC, "GLIBC_2.2.5")}),
        },
    }
    observed = deepcopy(approval)
    observed["schema"] = "rc6.cp311-payload-abi-observation.v1"
    return approval, observed


def verify(approval, observed, *, approval_pin=None, provider=PROVIDER, **pin_overrides):
    from scripts import rc6_cp311_payload_abi_contract as abi
    approval_bytes = canonical(approval) if type(approval) is dict else approval
    observation_bytes = canonical(observed) if type(observed) is dict else observed
    pins = {f"expected_{name}_sha256": value for name, value in H.items()}
    pins.update(pin_overrides)
    return abi.verify_payload_abi_contract(
        approval_bytes, observation_bytes, provider,
        expected_approval_sha256=sha(approval_bytes) if approval_pin is None else approval_pin,
        **pins,
    )


def test_exact_reviewed_graph_is_static_only_and_counts_transitive_edges():
    approval, observed = fixture()
    out = verify(approval, observed)
    assert out["state"] == "PINNED_STATIC_CONTRACT_MATCH_ONLY"
    assert out["object_count"] == 7
    assert out["private_dynamic_count"] == 3
    assert out["private_relocatable_count"] == 1
    assert out["provider_dynamic_count"] == 3
    assert out["needed_edge_count"] == 6
    assert out["version_requirement_count"] == 5
    assert out["approval_sha256"] == sha(canonical(approval))
    assert out["observation_sha256"] == sha(canonical(observed))
    for key in ("physical_custody_certified", "runtime_verified", "release_authority",
                "automatic_go", "artifact_admission", "runtime_authority"):
        assert out[key] is False
    assert out["dynamic_linkage"] == "NO_VERIFICADO"
    assert out["inventory_completeness"] == "NO_VERIFICADO"
    assert out["approval_authenticity"] == "NO_VERIFICADO"
    assert out["provider_authenticity"] == "NO_VERIFICADO"
    assert out["provider_receipt_digest_match"] is True
    assert out["artifact_bytes_verified"] is False
    assert out["decision"] == "HOLD"
    assert "/usr/lib" not in json.dumps(out)


@pytest.mark.parametrize("pin", ["asset", "inventory", "wheel_lock", "provider"])
def test_independently_supplied_input_pin_mismatch_is_hold(pin):
    approval, observed = fixture()
    with pytest.raises(ValueError, match="CONTROL_CP311_PAYLOAD_ABI_"):
        verify(approval, observed, **{f"expected_{pin}_sha256": "a" * 64})


def test_provider_receipt_bytes_and_approval_cannot_be_substituted():
    approval, observed = fixture()
    with pytest.raises(ValueError, match="CONTROL_CP311_PAYLOAD_ABI_"):
        verify(approval, observed, provider=b"other synthetic receipt")
    original = sha(canonical(approval))
    approval["runner"]["image_version"] = "20261215.1.0"
    observed["runner"]["image_version"] = "20261215.1.0"
    with pytest.raises(ValueError, match="CONTROL_CP311_PAYLOAD_ABI_"):
        verify(approval, observed, approval_pin=original)


@pytest.mark.parametrize("change", [
    lambda doc: doc["objects"].pop(EXT),
    lambda doc: doc["objects"].update({"site/unreviewed.so": row("untested")}),
    lambda doc: doc["objects"][LIBFFI].update(sha256="a" * 64),
    lambda doc: doc["objects"][LIBC]["defined_versions"].remove("GLIBC_2.34"),
    lambda doc: doc["runner"].update(label="ubuntu-26.04"),
    lambda doc: doc["objects"][EXT]["needed"]["libffi.so.8"].update(path=LIBC),
    lambda doc: doc["objects"][MAIN].update(runpath=["/usr/lib"]),
    lambda doc: doc["objects"][MAIN].update(interpreter="/tmp/evil"),
])
def test_observed_omissions_substitution_abi_drift_or_runner_drift_rejected(change):
    approval, observed = fixture()
    change(observed)
    with pytest.raises(ValueError, match="CONTROL_CP311_PAYLOAD_ABI_"):
        verify(approval, observed)


@pytest.mark.parametrize("change", [
    lambda doc: doc["objects"][LIBFFI]["needed"]["libc.so.6"].update(versions=["GLIBC_9.99"]),
    lambda doc: doc["objects"][LIBFFI]["needed"]["libc.so.6"].update(path=LOADER),
    lambda doc: doc["objects"][PYLIB]["needed"].update({"libsecret.so": need("/tmp/secret.so")}),
    lambda doc: doc["objects"].pop(LIBC),
    lambda doc: doc["objects"].update({"/usr/lib/x86_64-linux-gnu/undeclared.so":
                                       row("unreachable", soname="undeclared.so")}),
    lambda doc: doc["objects"].update({"site/libc.so.6": row("duplicate", soname="libc.so.6")}),
    lambda doc: doc["objects"][MAIN].update(interpreter="/lib64/other.so"),
    lambda doc: doc.update(loader_path=LIBC),
    lambda doc: doc["objects"][EXT].update(runpath=["$ORIGIN/../../escape"]),
    lambda doc: doc["objects"][EXT].update(rpath=[""]),
    lambda doc: doc["objects"][EXT].update(runpath=["/opt/foreign/lib"]),
    lambda doc: doc["objects"][EXT].update(runpath=["$ORIGIN", "$ORIGIN"]),
    lambda doc: doc["objects"][EXT].update(runpath=["$ORIGIN"], rpath=["$ORIGIN"]),
    lambda doc: doc["objects"][REL].update(needed={"libc.so.6": need(LIBC)}),
    lambda doc: doc["objects"][LIBC].update(soname=None),
    lambda doc: doc["objects"][MAIN].update(size=True),
    lambda doc: doc["objects"][MAIN].update(kind="ET_REL"),
    lambda doc: doc["objects"][MAIN].update(extra=True),
    lambda doc: doc["objects"].pop(PYLIB),
    lambda doc: doc["objects"][EXT]["needed"].update({"../libc.so.6": need(LIBC)}),
    lambda doc: doc["objects"][EXT]["needed"]["libffi.so.8"].update(versions=["LIBFFI_BASE_8.0"] * 2),
    lambda doc: doc["objects"][EXT]["needed"]["libffi.so.8"].update(versions=["LIBFFI_BASE_8.0\n"]),
])
def test_even_a_matching_independently_re_pinned_graph_must_be_structurally_closed(change):
    approval, _ = fixture()
    change(approval)
    observed = deepcopy(approval)
    observed["schema"] = "rc6.cp311-payload-abi-observation.v1"
    with pytest.raises(ValueError, match="CONTROL_CP311_PAYLOAD_ABI_"):
        verify(approval, observed)


def test_noncanonical_duplicate_and_overspecification_rejected():
    approval, observed = fixture()
    raw = canonical(approval)
    for malformed in (b" " + raw, raw.replace(b'"schema":', b'"schema":"duplicate","schema":', 1),
                      b'{"a":NaN}', b'[]'):
        with pytest.raises(ValueError, match="CONTROL_CP311_PAYLOAD_ABI_"):
            verify(malformed, observed)
    doc = deepcopy(observed)
    doc["release_authority"] = True
    with pytest.raises(ValueError, match="CONTROL_CP311_PAYLOAD_ABI_"):
        verify(approval, doc)


@pytest.mark.parametrize("observed_size", [4096.0, True])
def test_observation_must_match_exact_types_not_python_numeric_equality(observed_size):
    approval, observed = fixture()
    if observed_size is True:
        approval["objects"][MAIN]["size"] = 1
    observed["objects"][MAIN]["size"] = observed_size
    with pytest.raises(ValueError, match="CONTROL_CP311_PAYLOAD_ABI_"):
        verify(approval, observed)


@pytest.mark.parametrize("change", [
    lambda doc: doc["objects"][MAIN].pop("format"),
    lambda doc: doc["objects"][MAIN].update(format="ELF64_LE_AARCH64"),
    lambda doc: doc["objects"][LIBFFI].pop("unsupported_loader_features"),
    lambda doc: doc["objects"][LIBFFI].update(unsupported_loader_features=["DT_FILTER"]),
    lambda doc: doc["objects"][EXT].update(unsupported_loader_features=["DF_1_NODEFLIB"]),
])
def test_declared_format_and_unsupported_features_are_required_even_if_re_pinned(change):
    approval, _ = fixture()
    change(approval)
    observed = deepcopy(approval)
    observed["schema"] = "rc6.cp311-payload-abi-observation.v1"
    with pytest.raises(ValueError, match="CONTROL_CP311_PAYLOAD_ABI_"):
        verify(approval, observed)

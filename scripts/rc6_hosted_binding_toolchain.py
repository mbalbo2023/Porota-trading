"""Approved pre-secret exact Ubuntu package setup on an ephemeral runner."""
from pathlib import Path
import json
import stat

from scripts import rc6_hosted_toolchain_measurement as measurement

ROOT_BIN = Path("/usr/bin")
BWRAP = ROOT_BIN / "bwrap"
SSH_KEYGEN = ROOT_BIN / "ssh-keygen"


class ToolchainHold(ValueError):
    pass


def require(ok):
    if not ok:
        raise ToolchainHold("LOCAL_BINDING_TOOLCHAIN_UNVERIFIED")


def digest(value):
    return type(value) is str and measurement.HEX.fullmatch(value) is not None and value != "0"*64


def exact(row, keys):
    require(type(row) is dict and set(row) == set(keys))


def validate_package_pins(req):
    # Exact subset of a prior independently reviewed signed-package receipt.
    require(digest(req["ubuntu_keyring_sha256"]) and
            req["ubuntu_keyring_sha256"] == measurement.ANCHOR_KEY_SHA256)
    packages = req["toolchain_packages"]
    exact(packages, ("bubblewrap", "openssh-client"))
    for name, binary, pin, installed in (
            ("bubblewrap", "bwrap", req["namespace_tool_sha256"]["bwrap"], None),
            ("openssh-client", "ssh-keygen", req["ssh_keygen_sha256"], req["ssh_keygen_sha256"])):
        row = packages[name]
        exact(row, ("version", "architecture", "deb_sha256", "deb_size", "binaries"))
        require(type(row["version"]) is str and measurement.VERSION.fullmatch(row["version"])
                and row["architecture"] == "amd64" and digest(row["deb_sha256"])
                and type(row["deb_size"]) is int and 0 < row["deb_size"] <= measurement.MAX_DEB
                and digest(pin))
        exact(row["binaries"], (binary,))
        observed = row["binaries"][binary]
        exact(observed, ("archive_sha256", "installed_sha256"))
        require(observed == {"archive_sha256": pin, "installed_sha256": installed})


def root_tool(path, pin, *, expected_mode=None):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0
            and not info.st_mode & (stat.S_ISUID | stat.S_ISGID | 0o022)
            and info.st_mode & 0o111
            and (expected_mode is None or stat.S_IMODE(info.st_mode) == expected_mode))
    require(measurement.digest_file(path)[0] == pin)


def approved_binary(work, name, binary, row, cmd):
    """Acquire/extract a pinned .deb using already refreshed isolated APT."""
    require((name,binary) in {("bubblewrap","bwrap"),("openssh-client","ssh-keygen")})
    selector = f"{name}:amd64={row['version']}"
    expected = (row["deb_sha256"], row["deb_size"])
    require(measurement.package_metadata(cmd(["/usr/bin/apt-cache", "show", selector]),
                                         name, row["version"]) == expected)
    directory = work / name
    directory.mkdir(mode=0o700)
    cmd(["/usr/bin/apt-get", "download", selector], timeout=60, cwd=directory)
    members = list(directory.iterdir())
    require(len(members) == 1 and members[0].suffix == ".deb" and not members[0].is_symlink())
    deb = members[0]
    require(measurement.digest_file(deb) == expected)
    fields = measurement._records(cmd(["/usr/bin/dpkg-deb", "-f", str(deb),
                 "Package", "Version", "Architecture"]), ("Package", "Version", "Architecture"))
    require(fields == [{"Package": name, "Version": row["version"], "Architecture": "amd64"}])
    extracted = directory / "extracted"
    extracted.mkdir(mode=0o700)
    cmd(["/usr/bin/dpkg-deb", "-x", str(deb), str(extracted)], timeout=60)
    path = measurement._extracted_binary(extracted, binary)
    require(measurement.digest_file(path)[0] == row["binaries"][binary]["archive_sha256"])
    return path


def install_bwrap_if_absent(source, pin, cmd):
    """Fixed destination, root-owned mode 0755 only; never overwrite drift."""
    for directory in (Path("/usr"), ROOT_BIN):
        info = directory.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 0 and not info.st_mode & 0o022)
    try:
        BWRAP.lstat()
    except FileNotFoundError:
        require(measurement.digest_file(source)[0] == pin)
        # Private temp source, exact bytes. No maintainer script or APT
        # install. Root-owned file bytes and mode reverified before use.
        cmd(["/usr/bin/sudo", "-n", "/usr/bin/install", "-T", "-o", "root", "-g", "root",
             "-m", "0755", "--", str(source), str(BWRAP)], timeout=20)
    root_tool(BWRAP, pin, expected_mode=0o755)


def pinned_anchor(work, req):
    """Reject a runner keyring or a different anchor, even if readable."""
    require(req["ubuntu_keyring_sha256"] == measurement.ANCHOR_KEY_SHA256)
    keyring, receipt = measurement.prepare_pinned_anchor(work)
    expected = {"package":{"name":"ubuntu-keyring","version":measurement.ANCHOR_VERSION,
        "architecture":"all","url":measurement.ANCHOR_URL,"published_digest_url":measurement.ANCHOR_DIGEST_URL,
        "size":measurement.ANCHOR_DEB_SIZE,"sha256":measurement.ANCHOR_DEB_SHA256},
        "member":{"name":measurement.ANCHOR_MEMBER,"type":"REGULAR","uid":0,"gid":0,
        "mode_octal":"0644","size":measurement.ANCHOR_KEY_SIZE,"sha256":measurement.ANCHOR_KEY_SHA256},
        "runner_keyring_used":False}
    require(json.dumps(receipt,sort_keys=True,separators=(",",":"),allow_nan=False) ==
            json.dumps(expected,sort_keys=True,separators=(",",":"),allow_nan=False)
            and keyring == work / "ubuntu-pinned-archive-keyring.gpg")
    require(measurement.digest_file(keyring, maximum=4*1024*1024)
            == (measurement.ANCHOR_KEY_SHA256, measurement.ANCHOR_KEY_SIZE))
    return keyring


def prepare(req, work):
    """Called only by the approved local-binding isolation before values."""
    validate_package_pins(req)
    measurement.gate_host(work, {"source_sha": req["main_sha"]})
    keyring = pinned_anchor(work, req)
    expected_keyring = (measurement.ANCHOR_KEY_SHA256, measurement.ANCHOR_KEY_SIZE)
    measurement.isolated_apt(work, keyring)
    clean = measurement.clean_env(work)
    def cmd(argv, *, timeout=30, cwd=work):
        return measurement._run(argv, cwd=cwd, env=clean, timeout=timeout)
    cmd(["/usr/bin/apt-get", "update"], timeout=180)
    packages = req["toolchain_packages"]
    # Prior observation verified installed openssh-client. This runner must
    # match that version and both signed/existing bytes, never replace it.
    fields = cmd(["/usr/bin/dpkg-query", "-W", "-f=${Status}\\t${Architecture}\\t${Version}",
                  "openssh-client"]).strip().split("\t")
    require(fields == ["install ok installed", "amd64", packages["openssh-client"]["version"]])
    approved_binary(work, "openssh-client", "ssh-keygen", packages["openssh-client"], cmd)
    root_tool(SSH_KEYGEN, req["ssh_keygen_sha256"])
    bwrap = approved_binary(work, "bubblewrap", "bwrap", packages["bubblewrap"], cmd)
    require(measurement.digest_file(keyring, maximum=4*1024*1024) == expected_keyring)
    install_bwrap_if_absent(bwrap, req["namespace_tool_sha256"]["bwrap"], cmd)
    root_tool(SSH_KEYGEN, req["ssh_keygen_sha256"])
    require(measurement.digest_file(keyring, maximum=4*1024*1024) == expected_keyring)

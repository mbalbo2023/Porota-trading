"""Protected-main synthetic one-edge attested public-key canary, HOLD ONLY.

Real cryptographic verification is delegated to the exact provider-pinned gh
executable and its official Sigstore trust-root verification. Parsing verified
CLI fields is NOT a verifier. No private control/candidate bytes, no actual
control partitions, no release/guest route, and no numeric job certificate.
Public X25519 possession proof is over a fixed synthetic context only; it is
NOT encrypted private evidence or independent physical custody.

This is source proposal: runner availability, exact certificate projection,
reusable job names, provider bytes, attestation permission and API compatibility
must still be observed on an independently reviewed protected activation.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import selectors
import signal
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
import zlib

from scripts import rc6_dual_suite_plan as dual
from scripts import rc6_r163_trusted_postrun_byte_audit as rest

REPO = dual.REPO
REPO_ID = 1338680554
OWNER, OWNER_ID = "mbalbo2023", 151845499
WORKFLOW_PATH = ".github/workflows/rc6-synthetic-attested-key-handshake-readonly.yml"
WORKFLOW_NAME = "RC6 synthetic attested public key handshake (HOLD)"
ROLE_PATHS = {r:f".github/workflows/rc6-synthetic-attested-key-{r}.yml" for r in ("recipient","producer")}
ROLE_NAMES = {"recipient":"Recipient / Recipient fixture", "producer":"Producer / Producer fixture"}
FILENAMES = {"key":"recipient-key.json","proof":"producer-proof.json"}
UPLOAD_STEPS = {"key":"Upload only immutable recipient public fixture",
                "proof":"Upload only immutable producer public fixture"}
ATTEST_STEPS = {"key":"Attest exact recipient public fixture",
                "proof":"Attest exact producer public fixture"}
CHECKOUT_ACTION = "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683"
ATTEST_ACTION = "actions/attest@59d89421af93a897026c735860bf21b6eb4f7b26" # official v4.1.0
UPLOAD_ACTION = "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02"
ROLE_PERMISSIONS = {"contents":"read","actions":"read","id-token":"write","attestations":"write"}
IMAGE_VERSION = "20261214.36.1"
# Exact independently obtained provider SPDX member rows from image release
# ubuntu26/20261214.36, asset 900969066, ZIP SHA256
# c43cc5031dc9d5f5e3e69f3755e50eb41808a0f3a56819c18d5855039c23235c.
# File identity only; provider distribution and full process custody are not
# inferred from file hashes or local package metadata.
TOOLS = {
    "/usr/bin/python3.14":"be9a2a5eada8c89c1c399fdfb8397179e877c20d8db0739c802f726d4d0e69fd",
    "/usr/bin/git":"8fb7c4c2a0e5ec847626098c2a375ff01d6a9e5f81352e3ae56f30b41ec850cd",
    "/usr/bin/gh":"65e098a13a11574c11336202c5fb2bf7dea32988af63786a9f70ce9e12ac7514",
    "/usr/bin/openssl":"74c01ffc59480036fe7f3b0a423ba39f93fe68104a9ee4b24e301acc4d65cb91",
    "/usr/lib/x86_64-linux-gnu/libcrypto.so.3":"688cc367d43cd2839cd65800a7b9205a83a43fc694652a29398879f02716d5ff",
    "/usr/lib/x86_64-linux-gnu/libssl.so.3":"ad9b6ac58e10b587062acfb1119dae87cf81cbdd069a8256f020cf87cd40ae3a",
}
HELPER_PATH="scripts/rc6_control_attested_key_canary.py"
DEPENDENCIES={
    "scripts/rc6_dual_suite_plan.py":"9f906591bba956ef089b3ce78a4af5dbcea75baee7912f932406f8be4b97fe4b",
    "scripts/rc6_r163_trusted_postrun_byte_audit.py":"dbb155348c00288c5d634ced26782d23fa60fc03fb55e35feac2ae0fe24c3ebe",
} # exact reviewed base bytes, shell prechecks before importing these modules
SOURCE_ENV = {WORKFLOW_PATH:"RC6_CALLER_SHA256",ROLE_PATHS["recipient"]:"RC6_RECIPIENT_SHA256",
              ROLE_PATHS["producer"]:"RC6_PRODUCER_SHA256",HELPER_PATH:"RC6_HELPER_SHA256"}
DER_PREFIX=bytes.fromhex("302a300506032b656e032100") # RFC 8410 X25519 SPKI
SCHEMA="rc6.synthetic-attested-key-canary.v1"
PURPOSE="PUBLIC_SYNTHETIC_X25519_POSSESSION_ONLY"
MAX_ZIP=64*1024
MAX_SUBJECT=4096
MAX_CLI=1024*1024
POLL_SECONDS=180
CLEAN_ENV={"PATH":"/usr/bin:/bin","LC_ALL":"C.UTF-8"}
DENIED={"release_authority":False,"artifact_admission":False,"runtime_authority":False,
        "automatic_go":False,"physical_custody_certified":False,"numeric_job_certificate_verified":False,
        "artifact_uploader_job_verified":False,"candidate_execution_verified":False,
        "provider_distribution_custody":"NO_VERIFICADO","production_namespace_verified":False}


class Hold(ValueError):
    """Stable reason only; no private key/command output/token or raw path."""


def require(condition, reason):
    if not condition:
        raise Hold(reason)


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _hex(v,n):
    return type(v) is str and re.fullmatch("[0-9a-f]{%d}"%n,v) is not None and any(x!="0" for x in v)


def _id(v):
    return type(v) is int and 0<v<2**63


def _exact(v,keys):
    return type(v) is dict and set(v)==set(keys)


def _same(a,b):
    return sha(canonical(a))==sha(canonical(b))


def _time(value):
    return rest._utc_timestamp(value,"CANARY_TIMESTAMP")


def _cert_time(value):
    require(type(value) is str and len(value)<=64,"CERT_TIMESTAMP")
    parsed=datetime.fromisoformat(value.replace("Z","+00:00"))
    require(parsed.tzinfo is not None and parsed.utcoffset() is not None,"CERT_TIMESTAMP")
    return parsed


def _parse(raw):
    require(type(raw) is bytes and 0<len(raw)<=MAX_SUBJECT,"SUBJECT_SIZE")
    try:
        value=rest.load_unique_json(raw)
        require(type(value) is dict and canonical(value)==raw,"SUBJECT_CANONICAL")
        return value
    except (rest.PostrunEvidenceRed,ValueError,TypeError):
        raise Hold("SUBJECT_CANONICAL") from None


def _public(v):
    require(type(v) is bytes and len(v)==44 and v.startswith(DER_PREFIX) and any(v[len(DER_PREFIX):]),"PUBLIC_KEY")
    return v


def _context_fields(ctx):
    return {"schema":SCHEMA,"purpose":PURPOSE,"repository":REPO,"repository_id":REPO_ID,
            "run_id":ctx["run_id"],"run_attempt":1,"main_sha":ctx["main_sha"],"main_tree_sha":ctx["main_tree_sha"],
            "recipient_job_id":ctx["role_job_ids"]["recipient"],"producer_job_id":ctx["role_job_ids"]["producer"]}


def key_document(ctx,public,nonce):
    require(type(nonce) is bytes and len(nonce)==16 and any(nonce),"CHALLENGE")
    return canonical({**_context_fields(ctx),"kind":"KEY","recipient_public_der":_public(public).hex(),
                      "challenge_nonce":nonce.hex()})


def parse_key(raw,ctx):
    value=_parse(raw)
    fields={**_context_fields(ctx),"kind":"KEY"}
    require(_exact(value,set(fields)|{"recipient_public_der","challenge_nonce"})
            and all(_same(value[k],v) for k,v in fields.items())
            and _hex(value["recipient_public_der"],88) and _hex(value["challenge_nonce"],32),"KEY_BINDING")
    _public(bytes.fromhex(value["recipient_public_der"]))
    return value


def _proof_fields(ctx,key,key_raw,producer):
    require(_public(producer).hex()!=key["recipient_public_der"],"DISTINCT_KEYS")
    return {**_context_fields(ctx),"kind":"PROOF","recipient_key_sha256":sha(key_raw),
            "recipient_public_der":key["recipient_public_der"],"producer_public_der":producer.hex(),
            "challenge_nonce":key["challenge_nonce"]}


def _tag(fields,shared):
    require(type(shared) is bytes and len(shared)==32 and any(shared),"SHARED_SECRET")
    # Derive a domain-separated possession proof over public synthetic data;
    # this is intentionally NOT an AEAD/private control evidence channel.
    derived=hmac.new(shared,b"rc6-public-fixture-possession-v1\0",hashlib.sha256).digest()
    return hmac.new(derived,canonical(fields),hashlib.sha256).hexdigest()


def proof_document(ctx,key,key_raw,producer,shared):
    fields=_proof_fields(ctx,key,key_raw,producer)
    return canonical({**fields,"fixture_hmac":_tag(fields,shared)})


def parse_proof(raw,ctx,key,key_raw):
    value=_parse(raw)
    require(_hex(value.get("producer_public_der"),88),"PROOF_KEY")
    fields=_proof_fields(ctx,key,key_raw,bytes.fromhex(value["producer_public_der"]))
    require(_exact(value,set(fields)|{"fixture_hmac"})
            and all(_same(value[k],v) for k,v in fields.items()) and _hex(value["fixture_hmac"],64),"PROOF_BINDING")
    return value,fields


def check_proof(raw,ctx,key,key_raw,shared):
    value,fields=parse_proof(raw,ctx,key,key_raw)
    require(hmac.compare_digest(value["fixture_hmac"],_tag(fields,shared)),"FIXTURE_POSSESSION_MISMATCH")


def check_verified_cli_fields(output,ctx,role,kind,raw,window):
    """Check documented cert fields only AFTER pinned gh succeeds. No crypto here."""
    try:
        require(type(output) is bytes and len(output)<=MAX_CLI,"CLI_OUTPUT")
        rows=rest.load_unique_json(output)
        require(type(rows) is list and len(rows)==1 and type(rows[0]) is dict
                and type(rows[0].get("attestation")) is dict,"VERIFIED_ATTESTATION_SET")
        row=rows[0]["verificationResult"]
        cert=row["signature"]["certificate"]
        signer=f"https://github.com/{REPO}/{ROLE_PATHS[role]}"
        signer_uris={signer+"@refs/heads/main",signer+"@"+ctx["main_sha"]}
        caller=f"https://github.com/{REPO}/{WORKFLOW_PATH}@refs/heads/main"
        fields={"issuer":"https://token.actions.githubusercontent.com","buildSignerDigest":ctx["main_sha"],
                "buildConfigURI":caller,"buildConfigDigest":ctx["main_sha"],"buildTrigger":"workflow_dispatch",
                "runnerEnvironment":"github-hosted","sourceRepositoryURI":f"https://github.com/{REPO}",
                "sourceRepositoryIdentifier":str(REPO_ID),"sourceRepositoryDigest":ctx["main_sha"],
                "sourceRepositoryOwnerURI":f"https://github.com/{OWNER}",
                "sourceRepositoryOwnerIdentifier":str(OWNER_ID),
                "sourceRepositoryRef":"refs/heads/main",
                "runInvocationURI":f"https://github.com/{REPO}/actions/runs/{ctx['run_id']}/attempts/1"}
        # sigstore-go v1.4.1 Summary emits SAN as a string, not URI object.
        require(type(cert) is dict and all(type(cert.get(k)) is str and cert[k]==v for k,v in fields.items())
                and cert.get("buildSignerURI") in signer_uris
                and type(cert.get("subjectAlternativeName")) is str
                and cert["subjectAlternativeName"]==cert["buildSignerURI"],"CERT_ROLE_RUN_SOURCE")
        stamps=row["verifiedTimestamps"]
        lo,hi=map(_time,window)
        require(type(stamps) is list and 1<=len(stamps)<=8
                and all(type(s) is dict and lo<=_cert_time(s["timestamp"])<=hi for s in stamps),"CERT_TIMESTAMP")
        statement=row["statement"]
        require(type(statement) is dict and statement.get("predicateType")=="https://slsa.dev/provenance/v1"
                and type(statement.get("subject")) is list and len(statement["subject"])==1,"ATTESTED_SUBJECT")
        subject=statement["subject"][0]
        require(type(subject) is dict and subject.get("name")==FILENAMES[kind]
                and _exact(subject.get("digest"),{"sha256"})
                and subject["digest"]["sha256"]==sha(raw),"ATTESTED_SUBJECT")
        # Deliberately ignore user-controllable predicate as a trust source.
    except Hold:raise
    except (rest.PostrunEvidenceRed,ValueError,KeyError,TypeError,AttributeError,OverflowError):
        raise Hold("VERIFIED_CLI_FIELDS_UNAVAILABLE") from None


def check_attestation_listing(raw):
    """CLI --paginate --slurp yields a complete bounded list; one row only."""
    try:
        require(type(raw) is bytes and 0<len(raw)<=MAX_CLI,"ATTESTATION_LIST")
        pages=rest.load_unique_json(raw)
        require(type(pages) is list and len(pages)==1 and type(pages[0]) is dict,"ATTESTATION_LIST")
        rows=pages[0].get("attestations")
        require(type(rows) is list and len(rows)==1 and type(rows[0]) is dict
                and type(rows[0].get("repository_id")) is int and rows[0]["repository_id"]==REPO_ID,"ATTESTATION_LIST")
    except Hold:raise
    except (rest.PostrunEvidenceRed,ValueError,TypeError):
        raise Hold("ATTESTATION_LIST") from None


def read_zip(raw,name,size,digest):
    """Reuse R163 exact ZIP framing and expansion guard; no paths extracted."""
    try:
        require(type(raw) is bytes and 0<len(raw)==size<=MAX_ZIP and sha(raw)==digest,"ZIP_DIGEST")
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members=archive.infolist()
            require(len(members)==1,"ZIP_MEMBER")
            item=members[0]
            require(item.filename==name and not item.is_dir()
                    and stat.S_IFMT(item.external_attr>>16) in (0,stat.S_IFREG)
                    and not item.flag_bits&1 and item.compress_type in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED)
                    and 0<item.file_size<=MAX_SUBJECT and 0<item.compress_size<=MAX_ZIP
                    and item.file_size<=rest.MAX_ZIP_EXPANSION_RATIO*item.compress_size,"ZIP_MEMBER")
            spans=rest._strict_zip32_envelope(raw,archive,members)
            if item.compress_type==zipfile.ZIP_DEFLATED:
                rest._deflate_consumes_exact_zip_bytes(raw,*spans[item.filename],item.file_size)
            else:require(item.compress_size==item.file_size,"ZIP_MEMBER")
            return archive.read(item)
    except Hold:raise
    except (rest.PostrunEvidenceRed,zipfile.BadZipFile,OSError,RuntimeError,zlib.error):
        raise Hold("ZIP_REJECTED") from None


def poll_ready(observe,*,seconds=POLL_SECONDS,clock=time.monotonic,sleep=time.sleep):
    require(type(seconds) is int and 0<seconds<=POLL_SECONDS,"POLL_BUDGET")
    end=clock()+seconds
    # Bound iterations and check wall clock between observations. An in-flight
    # REST request has its own timeout; this is not a strict total deadline.
    # The reviewed job timeout is the outer bound. Rejections abort.
    for _ in range(1+seconds):
        if clock()>=end:break
        got=observe()
        if got is not None:
            require(clock()<end,"WAIT_EXPIRED")
            return got
        sleep(min(2,max(0,end-clock())))
    raise Hold("WAIT_EXPIRED")


def _tool_bytes():
    for name,expected in TOOLS.items():
        path=Path(name)
        info=path.lstat()
        require(path.resolve(strict=True)==path and stat.S_ISREG(info.st_mode) and info.st_uid==0
                and not info.st_mode&0o022 and 0<info.st_size<=128*1024*1024,"PROVIDER_FILE")
        with path.open("rb") as stream:
            require(hashlib.file_digest(stream,"sha256").hexdigest()==expected,"PROVIDER_FILE_PIN")


def _command(argv,*,env=None,timeout=30,max_bytes=MAX_CLI):
    """Fixed caller argv, bounded stdout and time; stderr never exported."""
    require(type(argv) is list and argv and argv[0] in ("/usr/bin/gh","/usr/bin/openssl","/usr/bin/git")
            and 0<timeout<=60 and 0<max_bytes<=MAX_CLI,"COMMAND")
    proc=subprocess.Popen(argv,env=dict(CLEAN_ENV) if env is None else env,cwd="/",
        stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
        close_fds=True,start_new_session=True)
    out=bytearray(); end=time.monotonic()+timeout
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout,selectors.EVENT_READ)
            while sel.get_map():
                left=end-time.monotonic();require(left>0,"COMMAND_TIMEOUT")
                for key,_ in sel.select(min(left,0.1)):
                    chunk=os.read(key.fd,min(65536,max_bytes+1-len(out)))
                    if not chunk:sel.unregister(key.fileobj);continue
                    out.extend(chunk);require(len(out)<=max_bytes,"COMMAND_OUTPUT_BOUND")
        require(proc.wait(timeout=max(0.01,end-time.monotonic()))==0,"COMMAND_RED")
        return bytes(out)
    except BaseException:
        if proc.poll() is None:
            try:os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError:pass
        try:proc.wait(timeout=5)
        except subprocess.TimeoutExpired:pass
        raise
    finally:proc.stdout.close()


def _gh_env(token,temp):
    require(type(token) is str and 0<len(token)<=4096 and not any(c.isspace() for c in token),"REST_TOKEN")
    # The builtin workflow token has actions/contents read and attestation
    # write in its job (needed by the pinned signing action); this helper
    # uses it for authenticated GET and verification only,
    # never to openssl or git; gh never writes its output into logs.
    return {**CLEAN_ENV,"GH_TOKEN":token,"GH_CONFIG_DIR":str(temp),"GH_PROMPT_DISABLED":"1",
            "GH_NO_UPDATE_NOTIFIER":"1","GH_NO_EXTENSION_UPDATE_NOTIFIER":"1",
            "GH_HOST":"github.com","HOME":str(temp),"XDG_CONFIG_HOME":str(temp),"XDG_CACHE_HOME":str(temp)}


def verify_attestation(subject,ctx,role,kind,raw,window,token,temp):
    # Exact observed public file rechecked locally before and after real GH
    # verification. CLI security policy uses cert identity, not predicate.
    _tool_bytes()
    require(_read_file(subject,MAX_SUBJECT)==raw,"SUBJECT_DRIFT")
    # Only an independent listing cardinality observation; REST listing does
    # not prove which bundle gh verified or stability of the listing row.
    # Do not fetch or log signed bundle URLs ourselves.
    endpoint=f"/repos/{REPO}/attestations/sha256:{sha(raw)}?per_page=100"
    ls=["/usr/bin/gh","api","--method","GET","--paginate","--slurp",endpoint]
    args=["/usr/bin/gh","attestation","verify",str(subject),"--repo",REPO,
          "--signer-workflow",REPO+"/"+ROLE_PATHS[role],"--signer-digest",ctx["main_sha"],
          "--source-digest",ctx["main_sha"],"--source-ref","refs/heads/main",
          "--cert-oidc-issuer","https://token.actions.githubusercontent.com",
          "--deny-self-hosted-runners","--predicate-type","https://slsa.dev/provenance/v1",
          "--limit","2","--format","json"]
    with tempfile.TemporaryDirectory(prefix="gh-config-",dir=temp) as config:
        env=_gh_env(token,config)
        check_attestation_listing(_command(ls,env=env))
        output=_command(args,env=env,timeout=60)
        check_verified_cli_fields(output,ctx,role,kind,raw,window)
        check_attestation_listing(_command(ls,env=env))
    require(_read_file(subject,MAX_SUBJECT)==raw,"SUBJECT_DRIFT")
    _tool_bytes()


def _file_shape(path,maximum):
    info=path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid() and info.st_nlink==1
            and stat.S_IMODE(info.st_mode)==0o600 and 0<info.st_size<=maximum,"PRIVATE_FILE")
    return info.st_size


def _read_file(path,maximum):
    size=_file_shape(path,maximum)
    with path.open("rb") as f:raw=f.read(maximum+1)
    require(len(raw)==size,"PRIVATE_FILE")
    return raw


def _write_file(path,raw):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"wb") as stream:require(stream.write(raw)==len(raw),"PRIVATE_WRITE")


def _root(env,role,*,create=False):
    parent=Path(env["RUNNER_TEMP"])
    require(parent.is_absolute() and parent.resolve(strict=True)==parent
            and parent.is_dir() and parent.stat().st_uid==os.getuid(),"PRIVATE_PARENT")
    root=parent/("rc6-attested-key-"+role)
    if create:root.mkdir(mode=0o700)
    info=root.lstat()
    require(stat.S_ISDIR(info.st_mode) and root.resolve(strict=True)==root
            and info.st_uid==os.getuid() and stat.S_IMODE(info.st_mode)==0o700,"PRIVATE_ROOT")
    return root


def _gen(root):
    private=root/"private.pem"
    require(not private.exists() and not private.is_symlink(),"PRIVATE_KEY_PATH")
    _tool_bytes()
    _command(["/usr/bin/openssl","genpkey","-algorithm","X25519","-out",str(private)],max_bytes=1024)
    _file_shape(private,4096)
    raw=_command(["/usr/bin/openssl","pkey","-in",str(private),"-pubout","-outform","DER"],max_bytes=128)
    return _public(raw)


def _shared(root,peer):
    _public(peer); _tool_bytes()
    peer_path=root/"peer.der"; _write_file(peer_path,peer)
    private=root/"private.pem"; _file_shape(private,4096)
    shared=_command(["/usr/bin/openssl","pkeyutl","-derive","-inkey",str(private),
                     "-peerkey",str(peer_path),"-peerform","DER"],max_bytes=64)
    require(len(shared)==32 and any(shared),"SHARED_SECRET")
    return shared


def _context_env(env,role):
    exact={"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted","RUNNER_OS":"Linux","RUNNER_ARCH":"X64",
           "GITHUB_REPOSITORY":REPO,"GITHUB_REPOSITORY_ID":str(REPO_ID),"GITHUB_REF":"refs/heads/main",
           "GITHUB_REF_PROTECTED":"true","GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_ACTOR":OWNER,
           "GITHUB_ACTOR_ID":str(OWNER_ID),"GITHUB_TRIGGERING_ACTOR":OWNER,"GITHUB_RUN_ATTEMPT":"1",
           "GITHUB_WORKFLOW_REF":REPO+"/"+WORKFLOW_PATH+"@refs/heads/main","GITHUB_JOB":role,
           "ImageOS":"ubuntu26","ImageVersion":IMAGE_VERSION}
    require(all(env.get(k)==v for k,v in exact.items()) and os.getuid()==os.geteuid()!=0
            and os.getgid()==os.getegid()!=0 and 0 not in os.getgroups(),"CONTEXT")
    expected=env.get("RC6_EXPECTED_SHA")
    require(_hex(expected,40) and env.get("GITHUB_SHA")==env.get("GITHUB_WORKFLOW_SHA")==expected
            and all(_hex(env.get(k),64) for k in SOURCE_ENV.values()),"SOURCE_PIN")
    require(re.fullmatch(r"[1-9][0-9]{0,18}",env.get("GITHUB_RUN_ID","")) is not None
            and re.fullmatch(r"[1-9][0-9]{0,18}",env.get("RC6_WORKFLOW_ID","")) is not None,"RUN_ID")
    run_id,wf=int(env["GITHUB_RUN_ID"]),int(env["RC6_WORKFLOW_ID"])
    require(_id(run_id) and _id(wf),"RUN_ID")
    return {"run_id":run_id,"run_attempt":1,"main_sha":expected,"workflow_id":wf}


class DirectREST(rest.GitHubReadOnlyREST):
    """R163 transport and allowlist, with no ambient proxy or CA override."""
    def __init__(self, token):
        super().__init__(token)
        # Explicit TLS trust-store path, no caller SSL_CERT_FILE/SSL_CERT_DIR,
        # no ambient forward proxy, and R163 deny-redirect behavior. A signed
        # artifact download can only use R163's explicit allowlisted redirect
        # with no bearer. Provider CA integrity/custody remains unverified.
        ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cafile="/etc/ssl/certs/ca-certificates.crt")
        self._opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),
                    rest._NoRedirect(),urllib.request.HTTPSHandler(context=ctx))


def _repo_prefix():return "/repos/"+REPO


def _paths(ctx):
    run=f"{_repo_prefix()}/actions/runs/{ctx['run_id']}"
    return run,run+"/attempts/1",run+"/attempts/1/jobs?per_page=100",run+"/artifacts?per_page=100"


def _run_context(client,ctx,*,env=None):
    prefix=_repo_prefix();run,attempt,_,_=_paths(ctx)
    ref=client.get_json(prefix+"/git/ref/heads/main")
    require(type(ref.get("object")) is dict and ref.get("ref")=="refs/heads/main"
            and ref["object"].get("type")=="commit" and ref["object"].get("sha")==ctx["main_sha"],"MAIN_DRIFT")
    run_rows=[]
    for path in (run,attempt):
        row=client.get_json(path)
        run_rows.append(row)
        require(_id(row.get("id")) and row["id"]==ctx["run_id"]
                and type(row.get("run_attempt")) is int and row["run_attempt"]==1
                and _id(row.get("workflow_id")) and row["workflow_id"]==ctx["workflow_id"]
                and row.get("head_sha")==ctx["main_sha"] and row.get("head_branch")=="main"
                and row.get("event")=="workflow_dispatch" and row.get("name")==WORKFLOW_NAME
                and rest._workflow_path_exact(row.get("path"),WORKFLOW_PATH,branch="main",sha=ctx["main_sha"])
                and row.get("status")=="in_progress" and "conclusion" in row and row["conclusion"] is None
                and all(type(row.get(k)) is dict and row[k].get("full_name")==REPO
                        and type(row[k].get("id")) is int and row[k]["id"]==REPO_ID
                        for k in ("repository","head_repository"))
                and all(type(row.get(k)) is dict and row[k].get("login")==OWNER
                        and type(row[k].get("id")) is int and row[k]["id"]==OWNER_ID
                        for k in ("actor","triggering_actor")),"RUN_IDENTITY")
    # Both current run pointer and attempt metadata must describe the
    # same first execution; in-progress updated_at is not a finish clock.
    top,first=run_rows
    require(_time(top["created_at"])<=_time(first["run_started_at"])
            <=_time(first["updated_at"]),"ATTEMPT_WINDOW")
    if env is not None:
        wf=client.get_json(prefix+f"/actions/workflows/{ctx['workflow_id']}")
        require(_id(wf.get("id")) and wf["id"]==ctx["workflow_id"] and wf.get("path")==WORKFLOW_PATH
                and wf.get("name")==WORKFLOW_NAME and wf.get("state")=="active","WORKFLOW_IDENTITY")
        git=client.get_json(prefix+"/git/commits/"+ctx["main_sha"])
        require(git.get("sha")==ctx["main_sha"] and type(git.get("tree")) is dict
                and _hex(git["tree"].get("sha"),40),"SOURCE_TREE")
        ctx["main_tree_sha"]=git["tree"]["sha"]
        root=Path(__file__).resolve().parents[1]
        root_arg=str(root)
        require(_command(["/usr/bin/git","--no-optional-locks","-C",root_arg,"rev-parse","HEAD"],max_bytes=128).strip().decode()==ctx["main_sha"]
                and _command(["/usr/bin/git","--no-optional-locks","-C",root_arg,"rev-parse","HEAD^{tree}"],max_bytes=128).strip().decode()==ctx["main_tree_sha"],"CHECKOUT")
        for path,pin_name in SOURCE_ENV.items():
            row=client.get_json(prefix+"/contents/"+path+"?ref="+ctx["main_sha"])
            raw=dual._contents_bytes(row,path)
            require(sha(raw)==env[pin_name] and (root/path).read_bytes()==raw,"SOURCE_BYTES")
        # Existing R163/dual helpers are reviewed by the exact source commit,
        # not additional operator-supplied pins; check their local bytes
        # against provider-pinned git object plumbing before continuing.
        for path,expected in DEPENDENCIES.items():
            raw=_command(["/usr/bin/git","--no-optional-locks","-C",root_arg,"cat-file","blob",
                          ctx["main_sha"]+":"+path])
            require(0<len(raw)<=MAX_CLI and sha(raw)==expected and (root/path).read_bytes()==raw,"DEPENDENCY_BYTES")


def _jobs(client,ctx):
    data=client.get_json(_paths(ctx)[2]);rows=data.get("jobs")
    require(type(rows) is list and type(data.get("total_count")) is int
            and data["total_count"]==len(rows) and 1<=len(rows)<=3,"JOB_SET")
    by={}
    allowed={**ROLE_NAMES,"summary":"Summary HOLD"}
    for row in rows:
        require(type(row) is dict and row.get("name") in allowed.values() and row["name"] not in by
                and _id(row.get("id")) and _id(row.get("run_id")) and row["run_id"]==ctx["run_id"]
                and type(row.get("run_attempt")) is int and row["run_attempt"]==1
                and row.get("head_sha")==ctx["main_sha"] and "conclusion" in row,"JOB_IDENTITY")
        by[row["name"]]=row
    require(len({j["id"] for j in by.values()})==len(by),"JOB_IDENTITY")
    return {role:by[name] for role,name in allowed.items() if name in by}


def _bind_job_ids(client,ctx,role):
    def observe():
        rows=_jobs(client,ctx)
        current=rows.get(role)
        require(current is not None and current.get("status")=="in_progress" and current.get("conclusion") is None,"CURRENT_ROLE")
        if not set(ROLE_NAMES)<=set(rows):return None
        require(all(row.get("status") in ("queued","in_progress") and row.get("conclusion") is None
                    for k,row in rows.items() if k in ROLE_NAMES),"INITIAL_ROLE_STATE")
        return {r:rows[r]["id"] for r in ROLE_NAMES}
    ctx["role_job_ids"]=poll_ready(observe)


def _artifact_name(ctx,kind):
    return f"rc6-synthetic-attested-{kind}-{ctx['run_id']}-1"


def _active_processing(row, name):
    steps=row.get("steps")
    require(type(steps) is list and len(steps)<=100,"STEP_SET")
    found=[s for s in steps if type(s) is dict and s.get("name")==name]
    require(len(found)<=1,"STEP_SET")
    if not found or found[0].get("status") in ("queued","pending"):return None
    step=found[0]
    require(step.get("status")=="in_progress" and step.get("conclusion") is None
            and _id(step.get("number")) and _time(row["started_at"])<=_time(step["started_at"]),
            "PROCESSING_WINDOW")
    return {k:step[k] for k in ("name","number","started_at")}


def _ready_artifact(client,ctx,kind):
    producer="recipient" if kind=="key" else "producer"
    receiver="producer" if kind=="key" else "recipient"
    rows=_jobs(client,ctx)
    for r in ROLE_NAMES:
        require(r in rows and rows[r]["id"]==ctx["role_job_ids"][r],"ROLE_JOB_DRIFT")
    sender,receiving=rows[producer],rows[receiver]
    require(receiving.get("status")=="in_progress" and receiving.get("conclusion") is None,"CURRENT_ROLE")
    require(sender.get("conclusion") in (None,"success"),"PREDECESSOR_RED")
    # Key sender must remain alive while producer proves possession. For
    # proof receive, do not open anything before producer completed success.
    if kind=="key":
        require(sender.get("status")=="in_progress" and sender.get("conclusion") is None,"KEY_SENDER_NOT_LIVE")
    elif sender.get("status")!="completed":return None
    else:require(sender.get("conclusion")=="success","PREDECESSOR_RED")
    consume_name="Verify producer attestation and fixture possession"
    receiving_proc=_active_processing(receiving,"Prepare public producer fixture" if kind=="key" else consume_name)
    if receiving_proc is None:return None
    # The recipient must remain in its own consumption step while the
    # producer opens the public key. Job start alone is not overlap proof.
    sender_proc=_active_processing(sender,consume_name) if kind=="key" else None
    if kind=="key" and sender_proc is None:return None
    steps=sender.get("steps")
    require(type(steps) is list and len(steps)<=100,"STEP_SET")
    matched=[]
    for name in (ATTEST_STEPS[kind],UPLOAD_STEPS[kind]):
        found=[s for s in steps if type(s) is dict and s.get("name")==name]
        require(len(found)<=1,"STEP_SET")
        if not found or found[0].get("status")!="completed":return None
        step=found[0]
        require(step.get("conclusion")=="success" and _id(step.get("number")),"PUBLISH_RED")
        require(_time(step["started_at"])<=_time(step["completed_at"]),"STEP_WINDOW")
        matched.append(step)
    a,u=matched
    require(a["number"]<u["number"] and _time(sender["started_at"])<=_time(a["started_at"])
            and _time(a["completed_at"])<=_time(u["started_at"]),"PUBLISH_ORDER")
    listing=client.get_json(_paths(ctx)[3]);artifacts=listing.get("artifacts")
    require(type(artifacts) is list and type(listing.get("total_count")) is int
            and listing["total_count"]==len(artifacts)<=2,"ARTIFACT_SET")
    allowed={_artifact_name(ctx,k) for k in FILENAMES}
    require(all(type(r) is dict and _id(r.get("id")) and r.get("name") in allowed for r in artifacts)
            and len({r["id"] for r in artifacts})==len(artifacts)
            and len({r["name"] for r in artifacts})==len(artifacts),"ARTIFACT_SET")
    name=_artifact_name(ctx,kind)
    chosen=[r for r in artifacts if r["name"]==name]
    if not chosen:return None
    item=chosen[0]; detail=client.get_json(_repo_prefix()+f"/actions/artifacts/{item['id']}")
    fields=("id","name","expired","size_in_bytes","digest","workflow_run","created_at","updated_at")
    require(all(k in item and k in detail and _same(item[k],detail[k]) for k in fields)
            and type(item.get("workflow_run")) is dict
            and type(item["workflow_run"].get("id")) is int and item["workflow_run"]["id"]==ctx["run_id"]
            and item["workflow_run"].get("head_sha")==ctx["main_sha"],"ARTIFACT_PROJECTION")
    # Additional REST run projection fields, when supplied, cannot conflict.
    link=item["workflow_run"]
    for field,expected in (("repository_id",REPO_ID),("head_repository_id",REPO_ID),("head_branch","main")):
        if field in link:require(_same(link[field],expected),"ARTIFACT_PROJECTION")
    window=(sender["started_at"],u["completed_at"])
    identity=rest._artifact_identity(listing,detail,name=name,sha=ctx["main_sha"],run_id=ctx["run_id"],
                                    attempt_window=tuple(map(_time,window)))
    require(0<identity[2]<=MAX_ZIP,"ZIP_SIZE")
    # Cert timestamp must be in its own role attestation window, not an
    # unrelated overlapping job or user predicate. Immutable rows rechecked.
    cert_window=(a["started_at"],a["completed_at"])
    if sender_proc is not None:
        require(u["number"]<sender_proc["number"] and _time(u["completed_at"])<=_time(sender_proc["started_at"]),
                "PROCESSING_ORDER")
    return identity,cert_window,{k:detail[k] for k in fields},(a,u,receiving_proc,sender_proc)


def acquire(client,ctx,kind,root,token):
    got=poll_ready(lambda:_ready_artifact(client,ctx,kind))
    (artifact_id,digest,size),window,projection,steps=got
    with tempfile.TemporaryFile(mode="w+b",dir=root) as f:
        client.download_zip_into(artifact_id,f,expected_size=size,max_bytes=MAX_ZIP,max_seconds=30)
        f.seek(0);raw=read_zip(f.read(MAX_ZIP+1),FILENAMES[kind],size,digest)
    peer=root/("received-"+FILENAMES[kind]); _write_file(peer,raw)
    verify_attestation(peer,ctx,"recipient" if kind=="key" else "producer",kind,raw,window,token,root)
    _run_context(client,ctx)
    after=_ready_artifact(client,ctx,kind)
    require(after is not None and _same(after,got),"ARTIFACT_OR_ROLE_DRIFT")
    return raw,{"artifact_id":artifact_id,"zip_sha256":digest,"zip_size":size,
                "subject_sha256":sha(raw),"attestation_step_window":list(window),
                "signer_workflow":ROLE_PATHS["recipient" if kind=="key" else "producer"],
                "run_invocation_uri":f"https://github.com/{REPO}/actions/runs/{ctx['run_id']}/attempts/1",
                "role_job_ids":ctx["role_job_ids"],"processing_steps":list(steps[2:])}


def _output(env,raw):
    # Public digest only; no raw payload, no keys, no shared secret, no token.
    path=Path(env["GITHUB_OUTPUT"])
    require(path.is_absolute() and path.resolve(strict=True)==path and path.is_file()
            and path.stat().st_uid==os.getuid(),"OUTPUT_PATH")
    with path.open("a",encoding="ascii") as f:f.write("subject_sha256="+sha(raw)+"\n")


def cleanup(env,role):
    parent=Path(env["RUNNER_TEMP"])
    root=parent/("rc6-attested-key-"+role)
    if not root.exists() and not root.is_symlink():return
    root=_root(env,role)
    # No recursive deletion and no user-provided path. gh may create local
    # public config/cache; it is scoped to a separate exact private directory
    # and never uploaded. Fail closed if unexpected files prevent cleanup.
    allowed={"private.pem","peer.der","recipient-key.json","producer-proof.json",
             "received-recipient-key.json","received-producer-proof.json"}
    for name in allowed:
        path=root/name
        if path.exists() or path.is_symlink():
            info=path.lstat()
            require(stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid() and info.st_nlink==1,"CLEANUP_FILE")
            path.unlink()
    require(not list(root.iterdir()),"CLEANUP_UNEXPECTED")
    root.rmdir()


def main(argv=None,env=None):
    os.umask(0o077)
    args=sys.argv[1:] if argv is None else argv
    env=dict(os.environ) if env is None else env
    try:
        require(len(args)==2 and args[0] in ("recipient","producer")
                and args[1] in ("prepare","consume","cleanup"),"COMMAND")
        role,verb=args
        ctx=_context_env(env,role)
        if verb=="cleanup":
            cleanup(env,role);return 0
        _tool_bytes();token=env.get("GH_TOKEN","")
        client=DirectREST(token)
        _run_context(client,ctx,env=env)
        # Each role's own numeric job IDs are observed separately via REST,
        # never assumed certificate claims. Consumer resumes after producer
        # completed, so use the exact same IDs in verified manifest/context.
        if role=="recipient" and verb=="consume":
            rows=_jobs(client,ctx)
            require(set(ROLE_NAMES)<=set(rows),"JOB_SET")
            ctx["role_job_ids"]={r:rows[r]["id"] for r in ROLE_NAMES}
            root=_root(env,role)
            key_raw=_read_file(root/FILENAMES["key"],MAX_SUBJECT);key=parse_key(key_raw,ctx)
            proof,receipt=acquire(client,ctx,"proof",root,token)
            value,_=parse_proof(proof,ctx,key,key_raw)
            check_proof(proof,ctx,key,key_raw,_shared(root,bytes.fromhex(value["producer_public_der"])))
            print(json.dumps({"schema":SCHEMA,"state":"SYNTHETIC_ATTESTED_PUBLIC_FIXTURE_POSSESSION_OBSERVED_ONLY",
                "run_id":ctx["run_id"],"run_attempt":1,"source_sha":ctx["main_sha"],"source_tree":ctx["main_tree_sha"],
                "role_signer_proof_verified":True,"fixture_possession_observed":True,
                "recipient_key_sha256":sha(key_raw),"verified_producer_public_receipt":receipt,**DENIED},sort_keys=True))
            return 0
        require(verb=="prepare","COMMAND")
        _bind_job_ids(client,ctx,role);root=_root(env,role,create=True)
        if role=="recipient":
            raw=key_document(ctx,_gen(root),os.urandom(16));kind="key"
        else:
            key_raw,receipt=acquire(client,ctx,"key",root,token);key=parse_key(key_raw,ctx)
            producer_public=_gen(root)
            raw=proof_document(ctx,key,key_raw,producer_public,
                               _shared(root,bytes.fromhex(key["recipient_public_der"])));kind="proof"
            # Producer no longer needs private material; never archive it.
            (root/"private.pem").unlink();(root/"peer.der").unlink()
            print(json.dumps({"schema":SCHEMA,"state":"SYNTHETIC_RECIPIENT_PUBLIC_KEY_ATTESTATION_VERIFIED_ONLY",
                "run_id":ctx["run_id"],"run_attempt":1,"source_sha":ctx["main_sha"],
                "source_tree":ctx["main_tree_sha"],"verified_recipient_public_receipt":receipt,**DENIED},sort_keys=True))
        _write_file(root/FILENAMES[kind],raw);_output(env,raw);return 0
    except Exception as error:
        reason=str(error) if isinstance(error,Hold) and re.fullmatch("[A-Z0-9_]+",str(error)) else "OBSERVATION_UNAVAILABLE"
        print(json.dumps({"schema":SCHEMA,"state":"SYNTHETIC_ATTESTED_KEY_CANARY_HOLD",
                          "reason":reason,**DENIED},sort_keys=True))
        return 79


if __name__=="__main__":
    raise SystemExit(main())

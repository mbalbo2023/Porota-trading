"""One-run protected-main observation of the manually staged production key.

Never enrolls/revokes keys, reads legacy credentials, mutates host/runtime,
or emits a formal rotation phase/GO. The owner receipt is a report of the
manual stage, not evidence that it physically happened. Only a strict new-key
SSH handshake and conventional authorized_keys inventory are observed here.
The metadata and probe steps may complete; the terminal report always HOLD.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import porota_actions_host as transport
from scripts import rc6_host_credential_rotation as rotation
from scripts import rc6_rotation_guest_inventory as guest
from scripts import rc6_rotation_local_binding as binding
from scripts import rc6_rotation_metadata_observer as metadata
from scripts import rc6_rotation_security_precheck as precheck
from scripts.rc6_genesis_launcher_authority import host_identity_sha256

REPO = metadata.REPO
WORKFLOW_PATH = ".github/workflows/rc6-security-new-key-probe-readonly.yml"
WORKFLOW_NAME = "RC6 security new production key probe only (HOLD)"
WORKFLOW_REF = f"{REPO}/{WORKFLOW_PATH}@refs/heads/main"
MANUAL_RECEIPT = 8149461233
MANUAL_RECEIPT_SHA256 = "1c57148df321bea689dbe47df8e900149bb2bfab7821c863d715df6d78248c54"
MANUAL_RECEIPT_UPDATED = "2026-12-28T11:58:06Z"
# Owner-provided fingerprint of newly staged key, not secret material.
NEW_FINGERPRINT = "d6635e6bbcbc1c89daf6bba99611793c5bf8a1c5884bb9a9192d0c9c5c1b5d1e"
MUTEX = "rc6-unified-paper-deploy"
HOST_SCOPE = "RC6_NEW_PRODUCTION_KEY_READ_ONLY_PROBE"
LEASE_INPUT = "RC6_NEW_PROBE_LEASE_COMMENT_ID"
METADATA_INPUT = "RC6_NEW_PROBE_METADATA_JSON"
RESULT_INPUT = "RC6_NEW_PROBE_RESULT_JSON"
META_SCHEMA = "rc6.rotation.new-key-probe-metadata.v1"
OBS_SCHEMA = "rc6.rotation.manual-stage-new-key-observation.v2"
MAX_RESULT = 16384
HOLD = 79
ENV_PATH = "/environments/production"
POLICY_PATH = ENV_PATH + "/deployment-branch-policies?per_page=100&page=1"
SECRET_MAP = {
    "DO_HOST": "RC6_PRODUCTION_HOST",
    "DO_USER": "RC6_PRODUCTION_USER",
    "DO_SSH_KEY": "RC6_PRODUCTION_SSH_KEY",
    "DO_KNOWN_HOSTS": "RC6_PRODUCTION_KNOWN_HOSTS",
    "RC6_EXPECTED_DO_ID": "RC6_PRODUCTION_EXPECTED_DO_ID",
    "RC6_EXPECTED_DO_REGION": "RC6_PRODUCTION_EXPECTED_DO_REGION",
}
# Exact owner-authored historical format exceptions observed from the complete
# #980 ledger (2,002 comments, pages 1-20 full, page 21 terminal). Never
# infer release from age, a later unrelated role, or an expired undated lease.
# The transfer/release/continuation wording predates the strict lease format.
HISTORICAL_COMPAT = {
    7206321756: ("e35852233b72223bed66238ec62367f7eb4db53031103efaea78e5db16d004ed",
                 (("RC6_IOL_PAPER_RELEASE_20261126","RELEASED"),)),
    7289294928: ("7bbb009ce5695bb6d6e7cff688182df7e2ccf219641104e93a296c2d3d513966",
                 (("RC6_MULTI_INSTRUMENT_REPLAY_EOD_VISUAL_20261126","RELEASED"),)),
    7970356912: ("1cf8dde8f061e9f9efb2dde300572e0134db17e951afd1b1ecbc4970e0bb6ea9",
                 (("RC6_305_CIERRE_20261216","RELEASED"),)),
    # WRITE_OWNER with continuation of the separately recorded DEPLOY_OWNER,
    # explicitly not a newly declared independent global lease.
    7569151016: ("d504381518d0beeadc05215bed74e0f424296eee217c64ab13a68ca8ffe9b35b", ()),
    7608075660: ("ba5e02cccc0d9e8ecd3fab9ed05bb1dcad8de57c46658708ca0ece2621ece08b",
                 (("RC6_MARKET_PUBLICATION_STORAGE_20261210","SUPERSEDED"),
                  ("RC6_DASHBOARD_TEXT_READ_20261210","ACTIVE"))),
    7608871003: ("fa991680d562231b05855d2359c323488c86dbd0593941e3a4f3e7b753a5ff36",
                 (("RC6_DASHBOARD_TEXT_READ_20261210","RELEASED"),)),
    7631862434: ("fb2752256dc655d037dc511b77e9c7fd139df28fed0c2a7ac6e8596bab3be088",
                 (("RC6_RUEDA_PATRIMONIO_FCI_20261211","RELEASED"),)),
}
DEPLOY_ROLE_FORMS = {"DEPLOY_OWNER","WRITE_OWNER / DEPLOY_OWNER","DEPLOY_OWNER / WRITE_OWNER",
                     "WRITE_OWNER / DEPLOY_OWNER (both released for this workstream)",
                     "historical DEPLOY_OWNER/WRITE_OWNER"}
NON_DEPLOY_ROLE_FORMS = {"WRITE_OWNER (only isolated branch, not DEPLOY_OWNER)",
                         "WRITE_OWNER (no DEPLOY_OWNER)"}
NO_AUTHORITY = {
    "formal_rotation_receipt": False, "legacy_key_identity_certified": False,
    "effective_sshd_policy": "NO_VERIFICADO", "cross_account_key_exclusivity": "NO_VERIFICADO",
    "prior_sessions": "NO_VERIFICADO", "legacy_routes_quiescence": "NO_VERIFICADO",
    "environment_secret_scope": "NO_VERIFICADO", "physical_custody_certified": False,
    "mutation_authority": False, "rotation_authority": False,
    "runtime_authority": False, "release_authority": False, "automatic_go": False,
}


class ProbeHold(ValueError):
    """Fixed error only; no raw SSH, REST or credential data."""


def require(ok):
    if not ok:
        raise ProbeHold("NEW_PRODUCTION_KEY_PROBE_UNVERIFIED")


def utc_now():
    return datetime.now(timezone.utc)


def canonical(value):
    return binding.canonical(value)


def digest(value):
    return rotation.canonical_digest(value)


def no_credentials(env):
    require(not any(name in env for name in
        rotation.LEGACY_REPOSITORY_NAMES | rotation.PRODUCTION_NAMES | {rotation.TEMP_TOKEN_NAME}))


def context(env):
    expected = {
        "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": REPO,
        "GITHUB_REPOSITORY_ID": str(metadata.REPO_ID), "GITHUB_ACTOR": metadata.OWNER,
        "GITHUB_ACTOR_ID": str(metadata.OWNER_ID), "GITHUB_TRIGGERING_ACTOR": metadata.OWNER,
        "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
        "GITHUB_REF_PROTECTED": "true", "RUNNER_ENVIRONMENT": "github-hosted",
        "GITHUB_WORKFLOW_REF": WORKFLOW_REF, "GITHUB_RUN_ATTEMPT": "1",
    }
    require(all(env.get(k) == v for k,v in expected.items()))
    sha = env.get("GITHUB_SHA")
    require(metadata.sha_valid(sha) and env.get("GITHUB_WORKFLOW_SHA") == sha)
    values = [env.get(k) for k in ("GITHUB_RUN_ID", "GITHUB_RUN_NUMBER", LEASE_INPUT)]
    require(all(type(v) is str and metadata.DECIMAL.fullmatch(v) for v in values))
    run, number, lease = map(int, values)
    require(lease != MANUAL_RECEIPT)
    return sha, run, number, lease


def checkout(sha, root=ROOT):
    def git(*args):
        result = subprocess.run(["/usr/bin/git", *args], cwd=root, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=10, env={"PATH":"/usr/bin:/bin","LC_ALL":"C",
            "GIT_CONFIG_NOSYSTEM":"1","GIT_CONFIG_GLOBAL":"/dev/null"})
        require(result.returncode == 0 and len(result.stdout)<=metadata.MAX_JSON)
        return result.stdout
    require(git("rev-parse","HEAD") == (sha+"\n").encode("ascii")
            and git("status","--porcelain","--untracked-files=all","--ignored=matching") == b"")
    tree = git("rev-parse","HEAD^{tree}").decode("ascii").strip()
    require(metadata.sha_valid(tree))
    raw = git("show","HEAD:"+WORKFLOW_PATH)
    workflow = root/WORKFLOW_PATH
    require(workflow.is_file() and not workflow.is_symlink() and workflow.read_bytes()==raw)
    names = git("config","--local","--no-includes","--name-only","--list").decode().lower().splitlines()
    require(not any(k.startswith(("http.","credential.","url.","include.","includeif.","core.sshcommand")) for k in names))
    return tree, hashlib.sha256(raw).hexdigest()


class ProbeREST(metadata.ReadOnlyREST):
    """Fixed read-only metadata endpoints plus bounded issue-ledger pages."""
    def __init__(self, token, run_id, lease):
        super().__init__(token, run_id)
        self._paths = {"", "/branches/main", f"/actions/runs/{run_id}/attempts/1",
            f"/actions/workflows/{Path(WORKFLOW_PATH).name}", ENV_PATH, POLICY_PATH,
            f"/issues/comments/{MANUAL_RECEIPT}", f"/issues/comments/{lease}"}

    def ledger(self):
        rows = []
        for page in range(1,31):
            url = metadata.API+f"/issues/980/comments?per_page=100&page={page}"
            request = urllib.request.Request(url, method="GET", headers={
                "Authorization":"Bearer "+self._token,"Accept":"application/vnd.github+json",
                "X-GitHub-Api-Version":"2022-11-28","User-Agent":"rc6-new-key-probe-readonly"})
            with self._opener.open(request, timeout=10) as response:
                require(response.status == 200 and response.geturl()==url)
                raw=response.read(6*1024*1024+1)
            require(0<len(raw)<=6*1024*1024)
            batch=json.loads(raw,object_pairs_hook=metadata.object_pairs,parse_constant=lambda _: require(False))
            require(type(batch) is list and len(batch)<=100)
            rows.extend(batch)
            if len(batch)<100:
                return rows
        raise ProbeHold("NEW_PRODUCTION_KEY_LEDGER_INCOMPLETE")


def issue_comment(row, comment_id):
    require(type(row) is dict and type(row.get("id")) is int and row["id"]==comment_id
            and row.get("issue_url")==f"https://api.github.com/repos/{REPO}/issues/980"
            and row.get("html_url")==f"https://github.com/{REPO}/issues/980#issuecomment-{comment_id}"
            and metadata.actor_matches(row.get("user")) and row.get("author_association")=="OWNER"
            and type(row.get("body")) is str and 0<len(row["body"])<=metadata.MAX_JSON)
    return row["body"]


def verify_manual(row):
    body=issue_comment(row,MANUAL_RECEIPT)
    require(hashlib.sha256(body.encode()).hexdigest()==MANUAL_RECEIPT_SHA256
            and row.get("updated_at")==MANUAL_RECEIPT_UPDATED)


def field(body,key):
    values=re.findall(r"^"+re.escape(key)+r": *([^\n]+)$",body,re.M)
    require(len(values)==1 and bool(values[0].strip()))
    return values[0].strip()


def deploy_owner_decisions(rows):
    """Normalize only observed role forms and exact historical receipt bytes."""
    latest={}; seen=set()
    for item in rows:
        require(type(item) is dict and metadata.positive(item.get("id")) and item["id"] not in seen)
        cid=item["id"];seen.add(cid)
        if cid in HISTORICAL_COMPAT:
            text=issue_comment(item,cid)
            expected,decisions=HISTORICAL_COMPAT[cid]
            require(hashlib.sha256(text.encode()).hexdigest()==expected)
        else:
            text=item.get("body")
            if not metadata.actor_matches(item.get("user")) or type(text) is not str:
                continue
            roles=re.findall(r"^Ownership role: *([^\n]+)$",text,re.M)
            if not any("DEPLOY_OWNER" in role for role in roles):
                continue
            require(len(roles)==1)
            role=roles[0].strip()
            if role in NON_DEPLOY_ROLE_FORMS:
                continue
            require(role in DEPLOY_ROLE_FORMS)
            statuses=re.findall(r"^Ownership status: *([^\n]+)$",text,re.M)
            streams=re.findall(r"^Workstream(?: ID)?: *([^\n]+)$",text,re.M)
            require(len(statuses)==len(streams)==1 and bool(streams[0].strip()))
            status=statuses[0].strip()
            require(status in {"ACTIVE","RELEASED","SUPERSEDED"}
                    and (role not in {"WRITE_OWNER / DEPLOY_OWNER (both released for this workstream)",
                                      "historical DEPLOY_OWNER/WRITE_OWNER"} or status=="RELEASED"))
            decisions=((streams[0].strip(),status),)
        for workstream,status in decisions:
            if workstream not in latest or cid>latest[workstream][0]:
                latest[workstream]=(cid,status)
    return latest


def verify_lease(row, rows, sha, number, lease, now):
    body=issue_comment(row,lease)
    stream=field(body,"Workstream ID")
    require(re.fullmatch(r"RC6_323_NEW_PRODUCTION_KEY_PROBE_[A-Za-z0-9_-]{1,48}",stream)
            and field(body,"Ownership status")=="ACTIVE" and field(body,"Ownership role")=="DEPLOY_OWNER"
            and field(body,"Work branch")=="main" and field(body,"Base SHA")==sha
            and field(body,"Run number")==str(number) and field(body,"Host scope")==HOST_SCOPE)
    created, updated, expires=map(rotation.timestamp,(row["created_at"],row["updated_at"],field(body,"Expires")))
    require(created==updated and created<=now<expires and 0<(expires-created).total_seconds()<=1800)
    require(type(rows) is list and len(rows)<=3000)
    latest=deploy_owner_decisions(rows)
    found=False
    for item in rows:
        if item["id"]==lease:
            require(all(item.get(k)==row.get(k) for k in
                        ("body","created_at","updated_at","html_url","issue_url","author_association"))
                    and metadata.actor_matches(item.get("user")))
            found=True
    require(found and latest.get(stream)==(lease,"ACTIVE")
            and not any(k!=stream and v[1]=="ACTIVE" for k,v in latest.items()))
    return {"lease_comment_id":lease,"lease_sha256":hashlib.sha256(body.encode()).hexdigest(),
            "lease_created_at_utc":row["created_at"],"lease_expires_at_utc":field(body,"Expires")}


def verify_run(row,sha,run_id,number,lease,now):
    require(type(row.get("id")) is int and row["id"]==run_id
            and type(row.get("run_number")) is int and row["run_number"]==number
            and type(row.get("run_attempt")) is int and row["run_attempt"]==1
            and row.get("name")==WORKFLOW_NAME and metadata.positive(row.get("workflow_id"))
            and row.get("head_sha")==sha and row.get("head_branch")=="main"
            and row.get("event")=="workflow_dispatch" and row.get("status")=="in_progress"
            and row.get("conclusion") is None
            and row.get("path") in {WORKFLOW_PATH,WORKFLOW_PATH+"@refs/heads/main",WORKFLOW_PATH+"@main",WORKFLOW_PATH+"@"+sha}
            and metadata.repo_matches(row.get("repository")) and metadata.repo_matches(row.get("head_repository"))
            and metadata.actor_matches(row.get("actor")) and metadata.actor_matches(row.get("triggering_actor")))
    start,created=rotation.timestamp(row["run_started_at"]),rotation.timestamp(row["created_at"])
    require(rotation.timestamp(lease["lease_created_at_utc"])<=created<=start<=now
            <rotation.timestamp(lease["lease_expires_at_utc"]))
    return {"workflow_id":row["workflow_id"],"run_created_at_utc":row["created_at"],
            "run_started_at_utc":row["run_started_at"]}


def verify_environment(client):
    env=client.get(ENV_PATH)
    require(env.get("name")=="production" and metadata.positive(env.get("id"))
            and digest(env.get("deployment_branch_policy"))==digest({"protected_branches":False,"custom_branch_policies":True}))
    policies=client.get(POLICY_PATH); rows=policies.get("branch_policies")
    require(type(policies.get("total_count")) is int and policies["total_count"]==1
            and type(rows) is list and len(rows)==1 and type(rows[0]) is dict
            and rows[0].get("type")=="branch" and rows[0].get("name")=="main"
            and metadata.positive(rows[0].get("id")))
    # No claim about an unobserved admin bypass field, permissions or
    # repository aliases. This is only the one read-only root selector.
    return {"environment_id":env["id"],"branch_policy_id":rows[0]["id"],
            "environment_main_selector_observed":True}


def metadata_envelope(env,client,*,now=None):
    no_credentials(env)
    sha,run_id,number,lease_id=context(env)
    tree,workflow_sha=checkout(sha)
    pin=binding.provider_pin()
    verify_manual(client.get(f"/issues/comments/{MANUAL_RECEIPT}"))
    supplied_now=now
    now=utc_now() if now is None else now
    row=client.get(f"/issues/comments/{lease_id}")
    lease=verify_lease(row,client.ledger(),sha,number,lease_id,now)
    run=verify_run(client.get(f"/actions/runs/{run_id}/attempts/1"),sha,run_id,number,lease,now)
    repo=client.get("")
    require(metadata.repo_matches(repo) and metadata.actor_matches(repo.get("owner")) and repo.get("default_branch")=="main")
    workflow=client.get(f"/actions/workflows/{Path(WORKFLOW_PATH).name}")
    require(workflow.get("id")==run["workflow_id"] and workflow.get("path")==WORKFLOW_PATH
            and workflow.get("name")==WORKFLOW_NAME and workflow.get("state")=="active")
    require(metadata.branch_sha(client.get("/branches/main"),"main",True)==sha)
    environment=verify_environment(client)
    # Final named lease recheck; terminal report reacquires the full ledger.
    repeat=client.get(f"/issues/comments/{lease_id}")
    require(issue_comment(repeat,lease_id)==row["body"]
            and repeat.get("created_at")==row.get("created_at") and repeat.get("updated_at")==row.get("updated_at")
            and (utc_now() if supplied_now is None else supplied_now)<rotation.timestamp(lease["lease_expires_at_utc"]))
    return {"schema":META_SCHEMA,"run_id":run_id,"run_number":number,"run_attempt":1,
            "main_sha":sha,"main_tree_sha":tree,"workflow_sha256":workflow_sha,**run,**lease,**environment,
            "manual_receipt_id":MANUAL_RECEIPT,"manual_receipt_sha256":MANUAL_RECEIPT_SHA256,
            "provider_pin_sha256":digest(pin),"new_key_fingerprint_sha256":NEW_FINGERPRINT}


def verified_metadata(env,*,now=None):
    value=binding.parse_object(env.get(METADATA_INPUT),MAX_RESULT)
    sha,run_id,number,lease=context(env)
    tree,wf=checkout(sha)
    expected={"schema":META_SCHEMA,"run_id":run_id,"run_number":number,"run_attempt":1,
        "main_sha":sha,"main_tree_sha":tree,"workflow_sha256":wf,"lease_comment_id":lease,
        "environment_main_selector_observed":True,"manual_receipt_id":MANUAL_RECEIPT,
        "manual_receipt_sha256":MANUAL_RECEIPT_SHA256,"provider_pin_sha256":binding.PROVIDER_PIN_SHA256,
        "new_key_fingerprint_sha256":NEW_FINGERPRINT}
    additional={"workflow_id","environment_id","branch_policy_id","lease_sha256","lease_created_at_utc",
                "lease_expires_at_utc","run_created_at_utc","run_started_at_utc"}
    require(set(value)==set(expected)|additional and digest({k:value[k] for k in expected})==digest(expected)
            and all(metadata.positive(value[k]) for k in ("workflow_id","environment_id","branch_policy_id"))
            and rotation.hex_digest(value["lease_sha256"]))
    now=utc_now() if now is None else now
    a,c,s,e=map(rotation.timestamp,(value["lease_created_at_utc"],value["run_created_at_utc"],
                                  value["run_started_at_utc"],value["lease_expires_at_utc"]))
    require(a<=c<=s<=now<e and 0<(e-a).total_seconds()<=1800)
    return value


def production_values(env):
    require(not any(name in env for name in rotation.LEGACY_REPOSITORY_NAMES | {rotation.TEMP_TOKEN_NAME,"GH_TOKEN","GITHUB_TOKEN"})
            and all(type(env.get(name)) is str and bool(env[name]) for name in SECRET_MAP.values()))
    values={key:env[name] for key,name in SECRET_MAP.items()}
    pin=binding.provider_pin()
    host,user,_,_=transport.connection_values(values)
    require(str(ipaddress.IPv4Address(host))==host and user=="porotaadmin"
            and hashlib.sha256(host.encode("ascii")).hexdigest()==pin["public_ipv4_sha256"]
            and values["RC6_EXPECTED_DO_ID"]==str(pin["droplet_id"])
            and values["RC6_EXPECTED_DO_REGION"]==pin["region"])
    return values,pin


def observe(env,*,now=None):
    data=verified_metadata(env,now=now)
    values,pin=production_values(env)
    target=host_identity_sha256(values)
    # Sole expected new fingerprint, fixed host/account/region, no password,
    # agent, implicit host keys, old credential or remote staging.
    with transport.connection(values,expected_key_fingerprint=NEW_FINGERPRINT) as (ssh,_,_):
        response=transport.ssh_run(ssh,["/usr/bin/python3","-I","-B","-",
            values["RC6_EXPECTED_DO_ID"],values["RC6_EXPECTED_DO_REGION"]],
            data=precheck.guest_payload(),timeout=20)
        require(response.returncode==0 and type(response.stdout) is bytes and 0<len(response.stdout)<=32768)
        host=transport.decode_receipt(response.stdout)
    observed=utc_now() if now is None else now
    require(observed<rotation.timestamp(data["lease_expires_at_utc"]))
    rotation.exact_keys(host,{"schema","host_account","host_account_uid","authorized_keys_file_sha256","authorizations"})
    require(host["schema"]==guest.SCHEMA and host["host_account"]=="porotaadmin"
            and type(host["host_account_uid"]) is int and host["host_account_uid"]==1000
            and rotation.hex_digest(host["authorized_keys_file_sha256"]))
    rows=rotation.inventory(host["authorizations"])
    fps={r["fingerprint_sha256"] for r in rows}
    old=pin["provider_key_fingerprint_sha256"]
    require(old!=NEW_FINGERPRINT and {old,NEW_FINGERPRINT}<=fps)
    result={"schema":OBS_SCHEMA,"state":"NEW_KEY_SSH_INVENTORY_OBSERVATION_MATCHED_HOLD",
        "metadata_sha256":digest(data),"host_identity_sha256":target,
        "new_key_fingerprint_sha256":NEW_FINGERPRINT,"provider_key_fingerprint_sha256":old,
        "host_account_matches_expected":True,"host_account_uid":1000,"key_auth_only":True,"read_only":True,
        "new_key_authentication_observed":True,"new_and_provider_key_present":True,
        "authorized_keys_inventory_sha256":digest(rows),"authorized_keys_file_sha256":host["authorized_keys_file_sha256"],
        "authorization_count":len(rows),"observed_at_utc":observed.strftime("%Y-%m-%dT%H:%M:%SZ"),**NO_AUTHORITY}
    # Job outputs crossing the production environment boundary are evidence,
    # not secrets. Emit only typed equality and digests. Never attempt to
    # escape or bypass GitHub's secret masker. Reject accidental raw overlap.
    require(not any(value in canonical(result) for value in values.values()))
    return result


def report(env,client,*,now=None):
    no_credentials(env)
    previous=verified_metadata(env,now=now)
    require(digest(metadata_envelope(env,client,now=now))==digest(previous))
    result=binding.parse_object(env.get(RESULT_INPUT),MAX_RESULT)
    fixed={"schema":OBS_SCHEMA,"state":"NEW_KEY_SSH_INVENTORY_OBSERVATION_MATCHED_HOLD",
        "metadata_sha256":digest(previous),"new_key_fingerprint_sha256":NEW_FINGERPRINT,
        "provider_key_fingerprint_sha256":binding.provider_pin()["provider_key_fingerprint_sha256"],
        "host_account_matches_expected":True,"host_account_uid":1000,"key_auth_only":True,"read_only":True,
        "new_key_authentication_observed":True,"new_and_provider_key_present":True,**NO_AUTHORITY}
    digests={"host_identity_sha256","authorized_keys_inventory_sha256","authorized_keys_file_sha256"}
    require(set(result)==set(fixed)|digests|{"authorization_count","observed_at_utc"}
            and digest({k:result[k] for k in fixed})==digest(fixed)
            and all(rotation.hex_digest(result[k]) for k in digests)
            and type(result["authorization_count"]) is int and 2<=result["authorization_count"]<=64)
    observed=rotation.timestamp(result["observed_at_utc"])
    now=utc_now() if now is None else now
    require(rotation.timestamp(previous["run_started_at_utc"])<=observed<=now
            <rotation.timestamp(previous["lease_expires_at_utc"]))
    return {**result,"run_id":previous["run_id"],"run_number":previous["run_number"],"run_attempt":1,
            "main_sha":previous["main_sha"],"main_tree_sha":previous["main_tree_sha"],
            "lease_comment_id":previous["lease_comment_id"],"manual_receipt_id":MANUAL_RECEIPT,
            "workflow_sha256":previous["workflow_sha256"],"probe_result_sha256":digest(result),
            "admin_bypass": "NO_VERIFICADO","independent_receipt_custody":"NO_VERIFICADO"}


def output(env,name,value):
    require(name in {"metadata_json","probe_json"} and 0<len(value)<=MAX_RESULT
            and "\n" not in value and "\r" not in value)
    with open(env["GITHUB_OUTPUT"],"a",encoding="ascii") as stream:
        stream.write(f"{name}={value}\n")


def main(argv=None,env=None):
    argv=sys.argv[1:] if argv is None else argv
    env=os.environ if env is None else env
    try:
        require(argv in (["metadata"],["refresh"],["probe"],["report"]))
        if argv==["probe"]:
            output(env,"probe_json",canonical(observe(env)))
            return 0
        no_credentials(env)
        _,run,_,lease=context(env)
        client=ProbeREST(env.get("GH_TOKEN"),run,lease)
        if argv in (["metadata"], ["refresh"]):
            current = metadata_envelope(env,client)
            if argv == ["refresh"]:
                require(digest(current) == digest(verified_metadata(env)))
            else:
                require(METADATA_INPUT not in env)
            output(env,"metadata_json",canonical(current))
            return 0
        print(canonical(report(env,client)))
    except Exception:
        print(canonical({"schema":OBS_SCHEMA,"state":"BLOQUEADO","reason":"NEW_PRODUCTION_KEY_PROBE_UNVERIFIED",**NO_AUTHORITY}))
    return HOLD


if __name__=="__main__":
    raise SystemExit(main())

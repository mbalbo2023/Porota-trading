"""Exact inverse for source-only CI and one non-authorizing observation job.
No new workflow, release or admission privilege. Recover previous route and
old V3 workflow semantics and bytes exactly, never repin historical evidence.
"""
from copy import deepcopy
import hashlib,json

class Hold(ValueError):pass

def need(ok,code):
    if not ok:raise Hold("A14_CI_SOURCE_TRANSITION_"+code)

def digest(raw):return hashlib.sha256(raw).hexdigest()
def semantic(value):return digest(json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode("ascii"))

OLD_RAW="832537daead07ffbbf8c8fd084ad86181474bd8738a24d6608625ba203d6eb18"
SOURCE_ROUTE_RAW="c74dc9437fdd32e44eb4f22a580fab5e01852a0e10ea68f5b8608369f4aec864"
NEW_RAW="b87ac105a9c038feafc8eae28ffb75b64cdc9eb5262022d73c2df3af7630a4e5"
SUPPLEMENT_JOB="a14-provisioner-history"
LEGACY_DIAGNOSTIC_SOURCE="c5d37e95ca89a77c6171a21d4e50ea40492c9647"
LEGACY_DIAGNOSTIC_JOBS=("ancestor-boundary-v3-product-route-diagnostic","ancestor-boundary-v3-control-route-diagnostic")
LEGACY_APPLICABILITY_SUFFIX=" && github.event.pull_request.head.sha == '"+LEGACY_DIAGNOSTIC_SOURCE+"'"
SUPPLEMENT_RAW="7ef37240edc1398b9811e27103b0b76f996bf6ea59a0c0baf78772185229f228"
OLD_SEM="6966438fbba98ae478b41e3b2548872c241da2a31a20d79fd6950e5741ddcd87"
SOURCE_ROUTE_SEM="f6dd978cdf9a11030727e0e13011bdbc64f1d4da91a5f2020bdfd2c78d6a591a"
NEW_SEM="c86b14bf659caf37e09677abcccb0301f05bd1a3a94104f118d76349b67be4dc"

# Exact line offsets and byte spans in the fixed current source, reviewed
# against StageZI. Old V3 source bytes are preserved by inverse.
HUNKS=((89, 92, b'    permissions:\n      contents: read\n      actions: read\n', b''), (131, 142, b'\n      - name: Acquire exact authenticated historical product source evidence\n        shell: bash\n        timeout-minutes: 5\n        env:\n          RC6_A14_PRIOR_TOKEN: ${{ github.token }}\n        run: |\n          set -Eeuo pipefail\n          umask 077\n          test "$(sha256sum scripts/rc6_a14_prior_acquisition.py | cut -d\' \' -f1)" = "5ff19fb4275aa0b8f4bac11ec251402b4e4a584af41b275a3cba891b505e10d4"\n          python -I -S scripts/rc6_a14_prior_acquisition.py product\n', b''), (253, 256, b'          # Copy only the already authenticated sanitized projection before dropping privileges.\n          install -m 0600 "$RUNNER_TEMP/rc6-a14-prior-product.json" "$scratch/a14-prior-product.json"\n          rm -- "$RUNNER_TEMP/rc6-a14-prior-product.json"\n', b''), (314, 315, b'          launch offline "$vpy" -B -m scripts.rc6_ci_source_product --repo "$repo" --source-sha "$sha" --source-tree-sha "$tree" --a14-prior-evidence "$scratch/a14-prior-product.json"\n', b'          launch offline "$vpy" -B -m scripts.rc6_ci_source_product --repo "$repo" --source-sha "$sha" --source-tree-sha "$tree"\n'), (321, 325, b'    timeout-minutes: 15\n    permissions:\n      contents: read\n      actions: read\n', b'    timeout-minutes: 10\n'), (371, 382, b'      - name: Acquire exact authenticated historical control source evidence\n        shell: bash\n        timeout-minutes: 5\n        env:\n          RC6_A14_PRIOR_TOKEN: ${{ github.token }}\n        run: |\n          set -Eeuo pipefail\n          umask 077\n          test "$(sha256sum scripts/rc6_a14_prior_acquisition.py | cut -d\' \' -f1)" = "5ff19fb4275aa0b8f4bac11ec251402b4e4a584af41b275a3cba891b505e10d4"\n          python -I -S scripts/rc6_a14_prior_acquisition.py control\n\n', b''), (399, 400, b'          RC6_A14_PRIOR_EVIDENCE: ${{ runner.temp }}/rc6-a14-prior-control.json\n', b''))

def project_raw(raw):
    raw=project_observation_raw(raw)
    first=b"  "+SUPPLEMENT_JOB.encode("ascii")+b":\n"
    last=b"  application:\n"
    need(raw.count(first)==raw.count(last)==1 and raw.index(first)<raw.index(last),"SUPPLEMENT_JOB")
    left=raw.index(first); right=raw.index(last)
    need(digest(raw[left:right])==SUPPLEMENT_RAW,"SUPPLEMENT_RAW")
    raw=raw[:left]+raw[right:]
    suffix=LEGACY_APPLICABILITY_SUFFIX.encode("ascii")
    for job in LEGACY_DIAGNOSTIC_JOBS:
        marker=b"  "+job.encode("ascii")+b":\n"
        need(raw.count(marker)==1,"LEGACY_JOB")
        left=raw.index(marker); right=raw.index(b"\n    runs-on:",left)
        head=raw[left:right]
        need(head.count(suffix)==1,"LEGACY_APPLICABILITY")
        raw=raw[:left]+head.replace(suffix,b"",1)+raw[right:]
    need(digest(raw)==SOURCE_ROUTE_RAW,"SOURCE_ROUTE_PREDECESSOR")
    lines=raw.splitlines(keepends=True)
    for start,end,after,before in reversed(HUNKS):
        need(b"".join(lines[start:end])==after,"HUNK")
        lines[start:end]=before.splitlines(keepends=True)
    prior=b"".join(lines)
    need(digest(prior)==OLD_RAW,"PREDECESSOR_RAW")
    return prior

def project_semantic(value):
    value=project_observation_semantic(value)
    old=deepcopy(value)
    jobs=old["jobs"]
    need(SUPPLEMENT_JOB in jobs and SUPPLEMENT_JOB not in jobs["application"]["needs"],"SUPPLEMENT_NON_AUTHORIZING")
    del jobs[SUPPLEMENT_JOB]
    for name in LEGACY_DIAGNOSTIC_JOBS:
        gate=jobs[name]["if"]
        need(gate.count(LEGACY_APPLICABILITY_SUFFIX)==1,"LEGACY_APPLICABILITY")
        jobs[name]["if"]=gate.replace(LEGACY_APPLICABILITY_SUFFIX,"",1)
    need(semantic(old)==SOURCE_ROUTE_SEM,"SOURCE_ROUTE_PREDECESSOR")
    for role in ("product","control"):
        job=jobs[role+"-source"]
        need(job.pop("permissions")=={"contents":"read","actions":"read"},"PERMISSIONS")
        label="Acquire exact authenticated historical "+role+" source evidence"
        steps=job["steps"];match=[i for i,s in enumerate(steps) if s["name"]==label]
        need(len(match)==1,"ACQUISITION_STEP")
        del steps[match[0]]
    control=jobs["control-source"]
    need(control["timeout-minutes"]==15,"TIMEOUT")
    control["timeout-minutes"]=10
    match=[s for s in control["steps"] if s["name"]=="Run discovered control-plane tests"]
    need(len(match)==1 and match[0]["env"].pop("RC6_A14_PRIOR_EVIDENCE")=="${{ runner.temp }}/rc6-a14-prior-control.json","CONTROL_INPUT")
    product=jobs["product-source"]
    match=[s for s in product["steps"] if s["name"]=="Execute exact source product quorum in isolated hosted runner"]
    need(len(match)==1,"PRODUCT_INPUT")
    run=match[0]["run"]
    extra='# Copy only the already authenticated sanitized projection before dropping privileges.\ninstall -m 0600 "$RUNNER_TEMP/rc6-a14-prior-product.json" "$scratch/a14-prior-product.json"\nrm -- "$RUNNER_TEMP/rc6-a14-prior-product.json"\n'
    # YAML removes the 10-character indentation in the multiline script.
    extra="\n".join(line.removeprefix("          ") for line in extra.split("\n"))
    arg=' --a14-prior-evidence "$scratch/a14-prior-product.json"'
    need(run.count(extra)==run.count(arg)==1,"PRODUCT_COMMAND")
    match[0]["run"]=run.replace(extra,"",1).replace(arg,"",1)
    need(semantic(old)==OLD_SEM,"PREDECESSOR_SEMANTIC")
    return old

# Successor of the independently acquired exact supplemental observer. The
# original observation-only workflow and both earlier inverses remain exact.
OBSERVATION_RAW='861b5f770820206dc9ffb86115ab1b41415578a7477d891a3588cdba9ec3d31d'
OBSERVATION_SEM='35976c861303be11001be9b5de9c6f7a3ef21dfd1cca6e0146f39bd60f552839'
SEALED_PRODUCER='897f0ca063ce0384973bc192510256cbe8e65ada'
SEALED_PRODUCER_SUFFIX=" && github.event.pull_request.head.sha == '897f0ca063ce0384973bc192510256cbe8e65ada'"
ACQUIRE_SUPPLEMENT_RAW=b'\n      - name: Acquire exact supplemental provisioner archive only\n        shell: bash\n        timeout-minutes: 5\n        env:\n          RC6_A14_SUPPLEMENT_TOKEN: ${{ github.token }}\n        run: |\n          set -Eeuo pipefail\n          umask 077\n          test "$(sha256sum scripts/rc6_a14_provisioner_acquisition.py | cut -d\' \' -f1)" = "df3f40d61d3f963e394aad470022b9af15da8e1eab34f35dea4ef25733917d13"\n          python -I -S scripts/rc6_a14_provisioner_acquisition.py\n'
COPY_SUPPLEMENT_RAW=b'          install -m 0600 "$RUNNER_TEMP/rc6-a14-prior-provisioner-supplement.json" "$scratch/a14-provisioner-supplement.json"\n          rm -- "$RUNNER_TEMP/rc6-a14-prior-provisioner-supplement.json"\n'
ACQUIRE_SUPPLEMENT_STEP={'name': 'Acquire exact supplemental provisioner archive only', 'shell': 'bash', 'timeout-minutes': 5, 'env': {'RC6_A14_SUPPLEMENT_TOKEN': '${{ github.token }}'}, 'run': 'set -Eeuo pipefail\numask 077\ntest "$(sha256sum scripts/rc6_a14_provisioner_acquisition.py | cut -d\' \' -f1)" = "df3f40d61d3f963e394aad470022b9af15da8e1eab34f35dea4ef25733917d13"\npython -I -S scripts/rc6_a14_provisioner_acquisition.py\n'}
COPY_SUPPLEMENT_SEM='install -m 0600 "$RUNNER_TEMP/rc6-a14-prior-provisioner-supplement.json" "$scratch/a14-provisioner-supplement.json"\nrm -- "$RUNNER_TEMP/rc6-a14-prior-provisioner-supplement.json"\n'

def project_observation_raw(raw):
    need(type(raw) is bytes and digest(raw)==NEW_RAW,"CURRENT_RAW")
    for extra in (ACQUIRE_SUPPLEMENT_RAW,COPY_SUPPLEMENT_RAW):
        need(raw.count(extra)==1,"SUPPLEMENT_ACQUISITION_RAW")
        raw=raw.replace(extra,b"",1)
    marker=b"  "+SUPPLEMENT_JOB.encode("ascii")+b":\n"
    left=raw.index(marker);right=raw.index(b"\n    runs-on:",left)
    gate=raw[left:right];suffix=SEALED_PRODUCER_SUFFIX.encode("ascii")
    need(gate.count(suffix)==1,"SEALED_PRODUCER_APPLICABILITY")
    raw=raw[:left]+gate.replace(suffix,b"",1)+raw[right:]
    need(digest(raw)==OBSERVATION_RAW,"OBSERVATION_PREDECESSOR")
    return raw

def project_observation_semantic(value):
    need(type(value) is dict and semantic(value)==NEW_SEM,"CURRENT_SEMANTIC")
    old=deepcopy(value)
    jobs=old["jobs"];steps=jobs["product-source"]["steps"]
    matches=[i for i,step in enumerate(steps) if step.get("name")==ACQUIRE_SUPPLEMENT_STEP["name"]]
    need(len(matches)==1 and steps[matches[0]]==ACQUIRE_SUPPLEMENT_STEP,"SUPPLEMENT_ACQUISITION_STEP")
    del steps[matches[0]]
    execute=[step for step in steps if step.get("name")=="Execute exact source product quorum in isolated hosted runner"]
    need(len(execute)==1 and execute[0]["run"].count(COPY_SUPPLEMENT_SEM)==1,"SUPPLEMENT_COPY")
    execute[0]["run"]=execute[0]["run"].replace(COPY_SUPPLEMENT_SEM,"",1)
    gate=jobs[SUPPLEMENT_JOB]["if"]
    need(gate.count(SEALED_PRODUCER_SUFFIX)==1,"SEALED_PRODUCER_APPLICABILITY")
    jobs[SUPPLEMENT_JOB]["if"]=gate.replace(SEALED_PRODUCER_SUFFIX,"",1)
    need(semantic(old)==OBSERVATION_SEM,"OBSERVATION_PREDECESSOR")
    return old

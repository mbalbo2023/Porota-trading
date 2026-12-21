#!/usr/bin/env bash
set -Eeuo pipefail
umask 022
# The diagnostic workflow places trusted exact source and scripts on the runner.
source_dir="$1"
lab_dir="$2"
output="$3"
base="$4"
expected_python="$5"
profile="$6"
[[ "$profile" == locked || "$profile" == numeric-modern ]]
image_id=''
abi_compiler='python:3.11-bookworm@sha256:5887f265d8d44d8b4734d3658b21d668edf5aaf92e4945bc0c984afbfab105d3'
case "$expected_python" in
  3.11) compiler='python:3.11.16-bookworm@sha256:00f0ecbf74ff8f915020d5a40c4bc6a83f46cd7b83f47db51c7e204f0d8a3ec2' ;;
  3.12.16) compiler='python:3.12.16-trixie@sha256:44085b551578963fb7c40f6ed85800e374e9841ba873dfc7855ed2e7ba62fbff' ;;
  *) echo 'Only the exact baseline and compatible Python3.12.16 are admitted in v3' >&2;exit 2 ;;
esac
mkdir -p "$output"/{scratch,headers}
output="$(realpath "$output")"; source_dir="$(realpath "$source_dir")"; lab_dir="$(realpath "$lab_dir")"
[[ "$base" =~ ^python:3\.[0-9]+([.][0-9]+)?-slim(-trixie)?@sha256:[a-f0-9]{64}$ ]]
test "$(git -C "$source_dir" rev-parse HEAD)" = 130c0466bf11fbbcb1eb281c1dc8a144b5f89646
test "$(git -C "$source_dir" rev-parse 'HEAD^{tree}')" = 48cdd90ef2b0688b22ae21eb9580ea2dbd683743
test "$(git -C "$source_dir" hash-object Dockerfile)" = 306f85cfc9f18ebb6ff9c823b0aebb6571e0bf22
test "$(git -C "$source_dir" hash-object requirements.lock.txt)" = 3eb0ae11e547449cd5f48492328da8ba81119a38
test "$(git -C "$source_dir" hash-object rc6_shadow_runtime/_rc6_json_bound.c)" = 7454a1dca701b0c3c18f1b9f18792d3619aa6d4e
# Pin the known artifact identities; there is no mutable tag fallback.
docker pull --platform linux/amd64 "$base"
docker pull --platform linux/amd64 "$compiler"
if [[ "$compiler" != "$abi_compiler" ]]; then docker pull --platform linux/amd64 "$abi_compiler"; fi
docker image inspect --format '{{.Id}}' "$compiler" > "$output/compiler-image-id.txt"
[[ "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$compiler")" == linux/amd64 ]]
[[ "$(cat "$output/compiler-image-id.txt")" =~ ^sha256:[a-f0-9]{64}$ ]]
image_id=$(docker image inspect --format '{{.Id}}' "$base")
[[ "$image_id" =~ ^sha256:[a-f0-9]{64}$ ]]
[[ "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$base")" == linux/amd64 ]]
printf '%s\n' "$image_id" > "$output/base-image-id.txt"
common=(--rm --platform linux/amd64 --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges --cpus=2 --memory=2g --memory-swap=2g --pids-limit=256
 --mount "type=bind,src=$source_dir,dst=/source,readonly"
 --mount "type=bind,src=$lab_dir,dst=/lab,readonly"
 --mount "type=bind,src=$output,dst=/evidence"
 -e HOME=/tmp -e PYTHONHASHSEED=0 -e PYTHONDONTWRITEBYTECODE=1 -e PIP_DISABLE_PIP_VERSION_CHECK=1 -e PIP_CONFIG_FILE=/dev/null
 -e OMP_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 -e MKL_NUM_THREADS=1 -e TZ=UTC
 -e "RC6_DEP_LAB_PROFILE=$profile" -e POROTA_MODE=PRODUCTION_PAPER -e POROTA_EXECUTION_MODE=SIMULATION)
python_observed="$(docker run "${common[@]}" --network none "$base" python -c 'import sys; print(sys.version.split()[0])')"
if [[ "$expected_python" == 3.11 ]]; then [[ "$python_observed" == 3.11.16 ]]; else [[ "$python_observed" == "$expected_python" ]]; fi
printf '%s\n' "$python_observed" > "$output/python-version.txt"
# C extension wheels built by same Python version; compiler never runs on
# Droplet. If compiler version or SOABI differs, stop and report, no fallback.
compiler_python="$(docker run "${common[@]}" --network none "$compiler" python -c 'import sys; print(sys.version.split()[0])')"
printf '%s\n' "$compiler_python" > "$output/compiler-python-version.txt"
test "$compiler_python" = "$python_observed"
base_abi="$(docker run "${common[@]}" --network none "$base" python -c 'import sysconfig; print(sysconfig.get_config_var("SOABI"))')"
compiler_abi="$(docker run "${common[@]}" --network none "$compiler" python -c 'import sysconfig; print(sysconfig.get_config_var("SOABI"))')"
test "$base_abi" = "$compiler_abi"
printf '%s\n' "$base_abi" > "$output/python-soabi.txt"
# Compile exact native code against exact target headers; compiler is existing pinned build stage.
header_path="$(docker run "${common[@]}" --network none "$base" python -c 'import sysconfig; print(sysconfig.get_path("include"))')"
[[ "$header_path" =~ ^/usr/local/include/python3\.[0-9]+$ ]]
container_id="$(docker create --platform linux/amd64 "$base" true)"
trap 'docker rm "$container_id" >/dev/null 2>&1 || true' EXIT
docker cp "$container_id:$header_path/." "$output/headers/"
docker rm "$container_id" >/dev/null
trap - EXIT
# Stage records survive each individually bounded failure. A failed ABI must not
# prevent reporting the wheel matrix, and a failed wheel matrix must not imply ABI fail.
abi_rc=0
docker run "${common[@]}" --network none "$abi_compiler" sh -ec '
 cc -O3 -DNDEBUG -nostdlib -Wall -Wextra -Werror=implicit-function-declaration -shared -fPIC \
    -I/evidence/headers /source/rc6_shadow_runtime/_rc6_json_bound.c -o /evidence/_rc6_json_bound.so
 readelf -d /evidence/_rc6_json_bound.so >/evidence/needed.txt
 readelf --version-info /evidence/_rc6_json_bound.so >/evidence/versions.txt
 readelf --dyn-syms --wide /evidence/_rc6_json_bound.so >/evidence/symbols.txt
 python -c "from pathlib import Path; p=Path(\"/evidence\"); assert \"NEEDED\" not in (p/\"needed.txt\").read_text(); assert \"GLIBC_\" not in (p/\"versions.txt\").read_text(); names=[r.split()[7] for r in (p/\"symbols.txt\").read_text().splitlines() if len(r.split())>=8 and r.split()[6]==\"UND\"]; assert names and all(n.startswith((\"Py\",\"_Py\")) for n in names)"
' > "$output/abi-compile.log" 2>&1 || abi_rc=$?
if [[ "$abi_rc" -eq 0 ]]; then
 docker run "${common[@]}" --network none "$base" python /lab/python_migration_probe.py abi > "$output/abi-smoke.log" 2>&1 || abi_rc=$?
fi
printf '%s\n' "$abi_rc" > "$output/abi-rc.txt"
wheel_rc=0
# ONLY this stage can reach official package registry. No checkout credential,
# GitHub token, provider credentials or runtime data are injected.
docker run "${common[@]}" --network bridge "$base" python /lab/python_migration_probe.py inventory >"$output/wheel-matrix.log" 2>&1 || wheel_rc=$?
printf '%s\n' "$wheel_rc" > "$output/wheel-rc.txt"
build_rc=99
install_rc=99
test_rc=99
parity_rc=99
if [[ "$wheel_rc" -eq 0 && "$abi_rc" -eq 0 ]]; then
 build_rc=0
 docker run "${common[@]}" --network none -e RC6_COMPILER_BUILD=1 "$compiler" python /lab/python_migration_probe.py build > "$output/build.log" 2>&1 || build_rc=$?
fi
printf '%s\n' "$build_rc" > "$output/build-rc.txt"
if [[ "$build_rc" -eq 0 ]]; then
 install_rc=0
 docker run "${common[@]}" --network none "$base" python /lab/python_migration_probe.py install > "$output/install.log" 2>&1 || install_rc=$?
fi
printf '%s\n' "$install_rc" > "$output/install-rc.txt"
if [[ "$install_rc" -eq 0 ]]; then
 # Self-contained scratch copy (no .git credentials or host files) so tests
 # import the newly built extension instead of silently accepting a fallback.
 git -C "$source_dir" archive HEAD | tar -x -C "$output/scratch"
 cp "$output/_rc6_json_bound.so" "$output/scratch/rc6_shadow_runtime/_rc6_json_bound.so"
 test_rc=0
 docker run "${common[@]}" --network none -w /evidence/scratch "$base" /evidence/runtime-venv/bin/python -c 'from rc6_shadow_runtime import persistence; assert persistence._native_json_bound is not None, "NATIVE_FALLBACK_FORBIDDEN"' > "$output/native-import.log" 2>&1 || test_rc=$?
 if [[ "$test_rc" -eq 0 ]]; then
 docker run "${common[@]}" --network none -w /evidence/scratch "$base" \
   /evidence/runtime-venv/bin/python -m pytest -q -p no:cacheprovider --disable-warnings --maxfail=1 \
   tests/test_economics_costs.py tests/test_rc6_paper_preopen_gate.py \
   tests/test_rc6_a230_runtime_financial_authority.py tests/test_rc6_302_scalping_decision_replay.py \
   tests/test_rc6_shadow_runtime_wiring.py tests/test_rc6_shadow_entry_signals.py \
   tests/test_rc6_shadow_lab_runtime.py tests/test_rc6_iol_shadow_runtime.py \
   tests/test_ppi_documented_contract_v17.py tests/test_rc6_a602_ppi_contract_import_identity.py \
   tests/test_ppi_production_auth_metadata.py tests/test_rc6_ppi_native_request_receipt.py \
   > "$output/test.log" 2>&1 || test_rc=$?
 fi
 parity_rc=0
 docker run "${common[@]}" --network none -w /evidence/scratch -e PYTHONPATH=/evidence/scratch "$base" \
   /evidence/runtime-venv/bin/python /lab/python_migration_probe.py exercise > "$output/parity.log" 2>&1 || parity_rc=$?
fi
printf '%s\n' "$test_rc" > "$output/test-rc.txt"
printf '%s\n' "$parity_rc" > "$output/parity-rc.txt"
printf 'RC6_PYTHON_LAB version=%s abi=%s wheel=%s build=%s install=%s tests=%s parity=%s (offhost only)\n' "$python_observed" "$abi_rc" "$wheel_rc" "$build_rc" "$install_rc" "$test_rc" "$parity_rc"
# A diagnostic job preserves findings; only qualification aggregator declares
# candidate status. Do not promote from a success of this script.

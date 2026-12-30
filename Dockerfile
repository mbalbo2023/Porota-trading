# ============================================================================
# Dockerfile - Porota Trading v16.2
# ============================================================================
# Compile the sizing predicate and bounded non-executable audit input codec.
# Actual canonical audit content remains encoded by
# stdlib JSON, and the final runtime base is pinned to the off-host qualified Python version.
FROM python:3.12.16-slim-trixie@sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd AS rc6-python-headers
FROM python:3.11-bookworm@sha256:5887f265d8d44d8b4734d3658b21d668edf5aaf92e4945bc0c984afbfab105d3 AS rc6-json-bound-build
COPY --from=rc6-python-headers /usr/local/include/python3.12/ /frozen-python-headers/
COPY _rc6_json_bound.c /src/_rc6_json_bound.c
RUN mkdir -p /out \
    && cc -O3 -DNDEBUG -nostdlib -Wall -Wextra -shared -fPIC \
       -I/frozen-python-headers /src/_rc6_json_bound.c -o /out/_rc6_json_bound.so \
    && readelf -d /out/_rc6_json_bound.so > /out/needed.txt \
    && readelf --version-info /out/_rc6_json_bound.so > /out/versions.txt \
    && readelf --dyn-syms --wide /out/_rc6_json_bound.so > /out/symbols.txt
RUN python - <<'PY'
from pathlib import Path
assert "NEEDED" not in Path("/out/needed.txt").read_text(), "NATIVE_BOUND_LIBRARY_DEPENDENCY"
assert "GLIBC_" not in Path("/out/versions.txt").read_text(), "NATIVE_BOUND_GLIBC_DEPENDENCY"
rows=Path("/out/symbols.txt").read_text().splitlines()
names=[row.split()[7] for row in rows if len(row.split())>=8 and row.split()[6]=="UND"]
assert names and all(name.startswith(("Py","_Py")) for name in names), "NATIVE_BOUND_NON_CPYTHON_API"
PY

# Stage 1: fetch only the 139 retained operational package artifacts and the
# exact build wheel, verifying bytes against the frozen candidate manifest.
# Stage 2: build the only two approved operational sdists without network, with the
# identical Python patch, platform and full compiler used by the V3 trial.
FROM python:3.12.16-trixie@sha256:44085b551578963fb7c40f6ed85800e374e9841ba873dfc7855ed2e7ba62fbff AS rc6-dependencies-wheelhouse
WORKDIR /app
COPY requirements.lock.txt requirements.lock.cp312-linux-amd64.json ./
COPY scripts/porota_dependency_wheelhouse.py scripts/
RUN python -B scripts/porota_dependency_wheelhouse.py download
RUN --network=none python -B scripts/porota_dependency_wheelhouse.py build

# Install verified built wheels only into the same slim base as runtime.
# This preserves the slim interpreter and avoids copying compiler libraries.
FROM python:3.12.16-slim-trixie@sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd AS rc6-dependencies-build
WORKDIR /app
COPY requirements.txt requirements.lock.txt ./
COPY scripts/porota_dependency_wheelhouse.py scripts/
COPY --from=rc6-dependencies-wheelhouse /tmp/rc6-wheelhouse/wheels /tmp/rc6-wheelhouse/wheels
COPY --from=rc6-dependencies-wheelhouse /tmp/rc6-wheelhouse/hashed.lock /tmp/rc6-wheelhouse/hashed.lock
# Build tooling is not admitted to the runtime lock.
RUN --network=none pip uninstall --yes wheel setuptools
RUN --network=none pip install --no-index --no-deps --require-hashes --no-compile --no-cache-dir -r /tmp/rc6-wheelhouse/hashed.lock -c requirements.lock.txt \
    && pip check \
    && python -B scripts/porota_dependency_wheelhouse.py verify \
    && rm -rf /tmp/rc6-wheelhouse \
    && find /usr/local/lib/python3.12/site-packages /usr/local/bin \
       -type d -name __pycache__ -prune -exec rm -rf {} + \
    && find /usr/local/lib/python3.12/site-packages /usr/local/bin \
       -type f -name '*.pyc' -delete

FROM python:3.12.16-slim-trixie@sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd
# Existing scheduler jobs require GNU timeout; enforce in the immutable release image.
RUN /usr/bin/timeout --version | grep -q "GNU coreutils" && /usr/bin/timeout --signal=TERM --kill-after=2s 1s /bin/true

# Code and artifact provenance tests run in this exact image; Git is required
# by their real checkout fixtures. Native ABI checks also require readelf.
# The governed synthetic Ed25519 provider binding test uses ssh-keygen; the
# client package supplies that local tool, not an SSH server or active service.
# Neither a compiler nor a second test-only image is needed at runtime.
RUN apt-get update && apt-get install -y --no-install-recommends binutils git openssh-client \
    && rm -rf /var/lib/apt/lists/*

# No escribir bytecode en la capa del contenedor. Las caches descargables van
# a un volumen persistente y los temporales a tmpfs desde Docker Compose.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    XDG_CACHE_HOME=/home/botuser/.cache \
    MPLCONFIGDIR=/tmp/matplotlib

WORKDIR /app

# Copy the exact installed environment in one final layer. No apt/compiler
# layer or pip-generated __pycache__ survives in the frozen runtime image.
# Replace rather than overlay any bootstrap distributions in the pinned base.
RUN rm -rf /usr/local/lib/python3.12/site-packages && mkdir -p /usr/local/lib/python3.12/site-packages
COPY --from=rc6-dependencies-build /usr/local/lib/python3.12/site-packages/ /usr/local/lib/python3.12/site-packages/
COPY --from=rc6-dependencies-build /usr/local/bin/ /usr/local/bin/
RUN python -B - <<'PY'
from pathlib import Path
import shutil
import importlib.metadata
import importlib.util
import sys, sysconfig
assert sys.version_info[:3] == (3, 12, 16), 'RUNTIME_PYTHON_VERSION_MISMATCH'
assert sysconfig.get_config_var('SOABI') == 'cpython-312-x86_64-linux-gnu', 'RUNTIME_SOABI_MISMATCH'
assert shutil.which('gcc') is None, 'RUNTIME_COMPILER_PRESENT'
assert shutil.which('readelf') is not None, 'NATIVE_ABI_INSPECTOR_MISSING'
assert shutil.which('ssh-keygen') == '/usr/bin/ssh-keygen', 'EXACT_IMAGE_LOCAL_KEYGEN_MISSING'
assert not Path('/usr/sbin/sshd').exists(), 'EXACT_IMAGE_SSH_SERVER_PRESENT'
root = Path('/usr/local/lib/python3.12/site-packages')
assert not any(root.rglob('*.pyc')), 'RUNTIME_BYTECODE_PRESENT'
for package in ('chromadb', 'numpy', 'pandas', 'scipy', 'pytest'):
    assert importlib.metadata.version(package), 'LOCKED_RUNTIME_PACKAGE_MISSING:'+package
# The old transport is deliberately absent, not merely disabled by config.
for package, module in (('ppi-client', 'ppi_client'), ('signalrcoreppi', 'signalrcore'), ('requests-toolbelt', 'requests_toolbelt')):
    try:
        importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        pass
    else:
        raise AssertionError('RETIRED_PROVIDER_DISTRIBUTION_PRESENT:' + package)
    assert importlib.util.find_spec(module) is None, 'RETIRED_PROVIDER_IMPORTABLE:' + module
PY

# Keep candidate-specific identity below the invariant runtime dependency
# layers: source-only changes must not invalidate their cache keys. Identity
# remains embedded in the immutable image and its final runtime environment.
ARG POROTA_BUILD_SHA=""
ARG POROTA_CANDIDATE_TREE_SHA=""
ENV POROTA_BUILD_SHA=${POROTA_BUILD_SHA} \
    POROTA_CANDIDATE_TREE_SHA=${POROTA_CANDIDATE_TREE_SHA}

# El .dockerignore (nuevo en v16.2) impide que este COPY meta archivos de
# entorno, la base de datos o el indice vectorial dentro de la imagen.
COPY --chown=1000:1000 . .
RUN --network=none python -B scripts/porota_dependency_wheelhouse.py verify && pip check
COPY --chown=1000:1000 --from=rc6-json-bound-build /out/_rc6_json_bound.so /app/_rc6_json_bound.so
RUN python -c 'import rc6_json_codec as codec; n=codec._native_json_bound; assert n is not None, "NATIVE_JSON_BOUND_REQUIRED"; assert n.is_small({"actual":1}, codec.FrozenJSONDict) is True and n.is_small(list(range(300)), codec.FrozenJSONDict) is False, "NATIVE_JSON_BOUND_CONTRACT"; assert codec.streamed_digest({"actual":1}) == __import__("hashlib").sha256(b"{\"actual\":1}").hexdigest(), "CANONICAL_JSON_CONTRACT"'

# Explicit provenance checks without a second payload copy per source.
# BuildKit exposes the same .dockerignore-filtered checkout read-only for this
# instruction only. Compare the installed bytes against that candidate, not a
# manifest manufactured from the installed files themselves.
RUN --network=none --mount=type=bind,source=.,target=/rc6-candidate-source,ro python -B - <<'PY'
from hashlib import sha256
from pathlib import Path
import stat

REQUIRED_CONTEXT_PAYLOADS = (
    "requirements.txt", "requirements.lock.txt",
    "docs/evidence/rc6-fi-paper-sale-sources.json",
    "bg_paper_dashboard.py", "rc6_trader_dashboard/routes.py", "da_dashboard_ux_hf6.py",
    "rc6_annual_instrument_analysis.py",
    "cr_pending_settlement_diagnostics_hf6.py", "eq_dashboard_table_layout_rc6.py",
    "rc6_dashboard_responsive_ux.py", "rc6_family_readiness.py", "o_dashboard.py",
    "cf_intraday_scalping.py",
)

def verify_context_payloads(runtime, candidate, *, owner=(1000, 1000)):
    for relative in REQUIRED_CONTEXT_PAYLOADS:
        actual, expected = runtime / relative, candidate / relative
        for path in (actual, expected):
            if path.resolve() != path or not stat.S_ISREG(path.lstat().st_mode):
                raise ValueError("CONTEXT_PAYLOAD_ALIAS:" + relative)
        info = actual.stat()
        if (info.st_uid, info.st_gid) != owner:
            raise ValueError("CONTEXT_PAYLOAD_OWNERSHIP:" + relative)
        if info.st_size != expected.stat().st_size or sha256(actual.read_bytes()).digest() != sha256(expected.read_bytes()).digest():
            raise ValueError("CONTEXT_PAYLOAD_BYTES_CHANGED:" + relative)

if __name__ == "__main__":
    verify_context_payloads(Path("/app"), Path("/rc6-candidate-source"))
PY

# El bot corre como usuario sin privilegios. Los directorios persistentes se
# crean y se ceden ANTES de cambiar de usuario: si se montan volumenes sobre
# ellos, el UID 1000 ya es el duenio y puede escribir.
# Source files already have the final numeric ownership at COPY, so a second
# recursive ownership layer would needlessly copy all their payload bytes.
# Change only directories created by WORKDIR/mkdir (if needed), then verify
# every file and directory, including symlink ownership, without following links.
RUN groupadd -g 1000 botuser && useradd -m -u 1000 -g 1000 botuser \
    && test "$(id -u botuser):$(id -g botuser)" = "1000:1000" \
    && mkdir -p /app/data /app/data/logs /app/data/backups /app/data/proposals /app/sre_vector_db \
       /home/botuser/.cache /home/botuser/.config \
    && chown -R botuser:botuser /home/botuser \
    && find -P /app -xdev -type d \( ! -uid 1000 -o ! -gid 1000 \) \
       -exec chown --no-dereference 1000:1000 {} + \
    && bad="$(find -P /app -xdev \( ! -uid 1000 -o ! -gid 1000 \) -print -quit)" \
    && test -z "$bad"
USER botuser

# Healthcheck sin curl y contra el puerto real configurado.
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD python -c "import os,urllib.request,sys; p=os.getenv('DASHBOARD_PORT','8000'); sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{p}/health', timeout=5).status==200 else 1)" || exit 1

CMD ["python", "entrypoint.py"]

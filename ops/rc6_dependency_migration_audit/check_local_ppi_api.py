"""Offline import/API/metadata check; NEVER instantiate PPI or call a provider."""
import importlib
import importlib.metadata as md
import json
from pathlib import Path
import socket
import sys
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT=Path(__file__).resolve().parents[2]
lock={}
for line in (ROOT/"repo_rc6"/"requirements.lock.txt").read_text().splitlines():
    if line and not line.startswith("#"):
        name,sep,version=line.partition("==")
        if sep!="==":raise ValueError("non-exact product lock")
        lock[canonicalize_name(name)]=version

def deny(*args,**kwargs):
    raise RuntimeError("NETWORK_FORBIDDEN_LOCAL_IMPORT_ONLY")
socket.create_connection=deny
socket.socket.connect=deny
socket.getaddrinfo=deny
packages={}
for name in ("ppi-client","signalrcoreppi","websocket-client","msgpack","websockets","requests"):
    dist=md.distribution(name)
    requirements=[]
    for item in dist.requires or ():
        req=Requirement(item)
        if req.marker and not req.marker.evaluate({"extra":""}):continue
        actual=lock.get(canonicalize_name(req.name))
        requirements.append({"dependency":req.name,"specifier":str(req.specifier),
                             "product_lock_version":actual,
                             "satisfied_by_product_lock":actual is not None and req.specifier.contains(actual,prereleases=True)})
    packages[name]={"local_version":dist.version,"product_lock_version":lock[name],
                    "requires_python":dist.metadata.get("Requires-Python"),
                    "metadata_requirements":requirements}
api={
 "ppi_client.ppi":["PPI"],"ppi_client.models.instrument":["Instrument"],
 "ppi_client.models.estimate_bonds":["EstimateBonds"],"ppi_client.api.constants":["ACCOUNTDATA_TYPE_ORDER_NOTIFICATION"],
 "signalrcore.hub_connection_builder":["HubConnectionBuilder"],"websocket":["WebSocketApp","WebSocket"],
 "websockets.sync.client":["connect"],"websockets.exceptions":["InvalidStatus","WebSocketException"]}
checks={}
for module,attrs in api.items():
    mod=importlib.import_module(module)
    checks[module]={a:hasattr(mod,a) for a in attrs}
    if not all(checks[module].values()): raise ValueError("OFFLINE_API_ATTR_MISSING")
if not all(r["satisfied_by_product_lock"] for p in packages.values() for r in p["metadata_requirements"]):
    raise ValueError("PRODUCT_LOCK_CONTRADICTION")
print(json.dumps({"scope":"LOCAL_API_IMPORT_AND_DEPENDENCY_METADATA_ONLY_NO_PROVIDER_CONNECTION_OR_CLIENT_INSTANTIATION",
                  "runtime_local":sys.version.split()[0],"packages":packages,"apis":checks,
                  "product_full_dependency_resolution":"NOT_VERIFIED_NO_FULL_LOCK_WHEELHOUSE"},indent=2,sort_keys=True))

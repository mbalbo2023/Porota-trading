"""Strict sanitized Promote6 namespace metadata wire; no host authority."""
import json
from scripts import rc6_fci_promote6_namespace_host as host
from scripts import rc6_fci_promote6_installed_source_stage as installer
from scripts import rc6_fci_namespace_transport as old_transport
from scripts import rc6_fci_namespace_probe as probe
from scripts import rc6_managed_release as managed

MAX_WIRE=16384
class WireHold(ValueError):pass

def need(ok):
    if not ok:raise WireHold("FCI_PROMOTE6_WIRE_UNVERIFIED")

def fixed(value,expected):
    need(type(value) is dict and set(value)==set(expected)
         and all(type(value[k]) is type(v) and value[k]==v for k,v in expected.items()))

def canonical(x):
    return json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False).encode()

def decode_wire(raw,returncode):
    try:
        need(type(raw) is bytes and 0<len(raw)<=MAX_WIRE and type(returncode) is int and returncode in (0,2))
        def pairs(items):
            r={}
            for k,v in items:need(k not in r);r[k]=v
            return r
        def reject(_):raise WireHold("FCI_PROMOTE6_WIRE_UNVERIFIED")
        x=json.loads(raw,object_pairs_hook=pairs,parse_constant=reject)
        need(type(x) is dict and canonical(x)==raw)
        if returncode==2:
            name=x.get("stage")
            need(type(name) is str and name in host.HOST_STAGES)
            sub=x.get("installed_substage")
            if name in ("INSTALLED_SOURCE","SOURCE_REVERIFY"):
                need(type(sub) is str and sub in installer.STAGES)
            else:need("installed_substage" not in x)
            fixed(x,host.host_hold(name,sub))
            return x
        expected={"schema":host.SUCCESS_SCHEMA,"role":host.ROLE,**host.ORIGINAL,
                  "current_binding":"OBSERVED_EXACT_PHYSICAL_PAPER_ZERO_PAUSE",
                  "real_orders_sent":0,"historical_integral_audit":"BLOQUEADO","canonical_data_bind_verified":True}
        extra={"fci_namespace","file_metadata","window_start","window_end","disk_metadata"}
        need(set(x)==set(expected)|extra)
        fixed({k:x[k] for k in expected},expected)
        begin,end=managed._timestamp(x["window_start"]),managed._timestamp(x["window_end"])
        need(0<=(end-begin).total_seconds()<=150)
        # Only the immutable metadata decoder, not its former authority/proof/transport.
        # The outer binding coordinates above are exact Promote6 and cannot be replaced.
        from scripts import rc6_fci_namespace_admission as old_admission
        projection={"schema":"rc6.fci-diagnostic-host-wire.v1",
             "original_promotion_run_id":old_admission.RUN,"runtime_receipt_sha256":old_admission.RUNTIME_DIGEST,
             "source_sha":old_admission.SOURCE,"source_tree":old_admission.TREE,
             "historical_host_procedure":"BLOQUEADO","current_binding":x["current_binding"],
             "physical_sidecar_changes":"NO_VERIFICADO","server_enforced_read_only":False,
             "real_orders_sent":0,"refresh_authority":False,"archive_authority":False,
             "mutation_authority":False,"automatic_go":False,"receipt":x["fci_namespace"]}
        need(old_transport.decode_wire(canonical(projection))==projection)
        rows=x["file_metadata"];need(type(rows) is dict and set(rows)==set(probe.FILES)|set(probe.LEGACY_FILES))
        for name,row in rows.items():
            present=x["fci_namespace"]["files"][name]["present"]
            need(type(row) is dict and set(row)=={"present","logical_bytes","allocated_bytes","same_device_as_root"}
                 and row["present"] is present)
            if present:
                need(type(row["same_device_as_root"]) is bool and type(row["logical_bytes"]) is int
                     and 0<=row["logical_bytes"]<=2**63-1 and type(row["allocated_bytes"]) is int
                     and 0<=row["allocated_bytes"]<=2**63-1 and row["allocated_bytes"]%512==0)
            else:need(row["logical_bytes"] is row["allocated_bytes"] is row["same_device_as_root"] is None)
        disk=x["disk_metadata"];need(type(disk) is dict and set(disk)=={"before","after"})
        fields={"device","block_unit_bytes","total_bytes","free_bytes","available_bytes",
                "total_inodes","free_inodes","available_inodes"}
        for cut in disk.values():
            need(type(cut) is dict and set(cut)=={"application_root","writer_root"})
            for row in cut.values():
                need(type(row) is dict and set(row)==fields and all(type(v) is int and 0<=v<=2**63-1 for v in row.values())
                     and 1<=row["block_unit_bytes"]<=2**20 and row["available_bytes"]<=row["free_bytes"]<=row["total_bytes"]
                     and all(row[k]%row["block_unit_bytes"]==0 for k in ("total_bytes","free_bytes","available_bytes"))
                     and row["available_inodes"]<=row["free_inodes"]<=row["total_inodes"])
        need(all(disk["before"][n][k]==disk["after"][n][k] for n in disk["before"]
                for k in ("device","block_unit_bytes","total_bytes","total_inodes")))
        return x
    except (ValueError,TypeError,KeyError,AttributeError,UnicodeError,OverflowError,RecursionError):
        raise WireHold("FCI_PROMOTE6_WIRE_UNVERIFIED") from None

"""Fixed launcher HOLD metadata, never a host or runtime receipt."""
import re

SCHEMA="rc6.fci-diagnostic-launcher-hold.v2"
ROLE="EXACT_FAILED_PHYSICAL_FCI_NAMESPACE_METADATA_ONLY_V2"
STAGES=frozenset({"RUNNER_CONTEXT","SOURCE_AUTHORITY","ORIGINAL_AND_LEASE_ADMISSION",
                  "PRIVATE_PROOF","CREDENTIAL_SCOPE","FIXED_TRANSPORT","WIRE_VALIDATION",
                  "RECEIPT_ARTIFACT"})
FALSE_FIELDS={"release_authority","mutation_authority","integral_audit_authority",
              "automatic_go","rearm_authority","provider_authority",
              "archive_authority","deletion_authority","refresh_authority",
              "server_enforced_read_only"}
class Hold(ValueError):pass

def need(ok):
    if not ok:raise Hold("FCI_NAMESPACE_V2_LAUNCHER_HOLD_INVALID")

def receipt(stage,run_id,source_sha,source_tree):
    need(type(stage) is str and stage in STAGES and type(run_id) is int and 0<run_id<10**19
         and all(type(v) is str and re.fullmatch(r"[0-9a-f]{40}",v) and v!="0"*40
                 for v in (source_sha,source_tree)))
    return {"schema":SCHEMA,"role":ROLE,"state":"HOLD","stage":stage,
            "control_run_id":run_id,"control_source_sha":source_sha,"control_source_tree":source_tree,
            "historical_host_procedure":"BLOQUEADO","historical_integral_audit":"BLOQUEADO",
            "current_runtime_state":"NO_VERIFICADO","current_binding":"NO_VERIFICADO",
            "real_orders_sent":None,"current_pause":"NO_VERIFICADO",**dict.fromkeys(FALSE_FIELDS,False)}

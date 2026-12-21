"""Pure deterministic test against candidate producer, no deployed data."""
import copy
import gzip
import hashlib
import io
import json
import time
from rc6_shadow_runtime.entry_signals import _cohorts
from semantic_shadow_witness import comparison,read_field,Gap

at="2026-12-18T17:00:00+00:00"
inp=dict(strategy_id="S",identity=["T","ACCIONES","A-24HS","ARS","BYMA"],decision_at=at,features={"regime":"R"},strategy_version="VER",native_configuration_fingerprint="F",registry_sha256="G")
def case(gross,net,accepted,basis):
    label=dict(status="MEDIDO",horizon_seconds=300,gross_forward_return=str(gross),native_market_input_sha256="M",
         economic_sensitivity=dict(status="MODELED_PAPER_SENSITIVITY",net_return=str(net),cost_basis=basis),mfe_observed="0.2",mae_observed="-0.1",path_censored=True)
    return dict(input=inp,labels=[label],variants={"V":{"decision":dict(score="0.6",status="EVALUATED",accepted=accepted)}})
cases=[case(1,-1,True,"FROZEN_VERSIONED_PAPER_COST_CONTRACT"),case(1,1,False,"LEGACY_GENERIC_FAMILY_SENSITIVITY"),case(-1,-1,True,"LEGACY_GENERIC_FAMILY_SENSITIVITY")]
rows=_cohorts(cases)
full=dict(as_of=at,registered=3,native_decisions_observed=3,source_read_truncated=False,schema="rc6.runtime-entry-signals.v1",
 mode="SHADOW",real_orders_sent=0,real_routes="NOT_CALLED",provider_requests=0,entry_authority=False,source_database_effect="READ_ONLY",
 sample_is_independent=False,economic_edge_validated=False,experiments=cases,cohorts=rows)
keys=("strategy_id","variant","family","currency","observations","horizon_seconds","entry_hour_art","regime","native_strategy_version",
      "native_configuration_fingerprint","candidate_labels","net_economic_observations","net_candidate_labels","net_cost_basis_counts","net_candidate_cost_basis_counts","auc_gross","auc_modeled_net","registry_sha256")
hot=dict(as_of=at,registered=3,native_decisions_observed=3,source_read_truncated=False,cohort_total=1,cohorts=[{k:rows[0][k] for k in keys}])
result=comparison(full,hot)
assert result["status"]=="OBSERVED"
top=result["visible_hot_page"][0]
assert (top["gross_positive"],top["gross_denominator"],top["candidate_gross_positive"],top["candidate_gross_denominator"],
        top["modeled_net_positive"],top["modeled_net_denominator"],top["candidate_net_positive"],top["candidate_net_denominator"]) == (2,3,1,2,1,3,0,2)
assert top["path_censored"]==3
assert top["net_cost_basis_counts"]=={"FROZEN_VERSIONED_PAPER_COST_CONTRACT":1,"LEGACY_GENERIC_FAMILY_SENSITIVITY":2}
assert top["net_candidate_cost_basis_counts"]=={"FROZEN_VERSIONED_PAPER_COST_CONTRACT":1,"LEGACY_GENERIC_FAMILY_SENSITIVITY":1}
raw=json.dumps({"begin":"x"*131000,"entry_signal_lab":full,"tail":"z"*262000},sort_keys=True,separators=(",",":")).encode()
rec={"raw_bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest()}
assert read_field(io.BytesIO(gzip.compress(raw)),rec,time.monotonic()+5)==full
bad=copy.deepcopy(full);bad["cohorts"][0]["hit_rate_modeled_net"]=0.8
try:comparison(bad,hot)
except Gap as e: assert str(e)=="COHORT_RATE_CONTRADICTION"
else:raise AssertionError("wrong rate accepted")
for wrong,deadline,message in (({**rec,"sha256":"0"*64},time.monotonic()+5,"COLD_RAW_HASH"),
                               (rec,time.monotonic()-1,"COLD_TIME_BOUND")):
    try:read_field(io.BytesIO(gzip.compress(raw)),wrong,deadline)
    except Gap as e: assert str(e)==message
    else:raise AssertionError("wrong digest or deadline accepted")
print("SHADOW_COLD_FIXTURE_PASS",len(raw),top["candidate_net_denominator"])

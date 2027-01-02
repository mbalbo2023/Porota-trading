"""Template, not standalone host entrypoint: exact source bytes prepended by adapter.

Both identity and metadata execute in one SSH process, without sudo or
remote file staging. Expected selectors are not printed or included in receipt.
"""
import base64
import hashlib
import json
import re
import sys
import types

WIRE_SCHEMA="rc6.account-stage-wire.v1"
MAX_WIRE=65536
IDENTITY_PIN="b5be41ce88e21f9b11c2d130385a148159c90609ca8a58dd71b320926bfa0ccc"
PAYLOAD_PIN="7e4ddc14249389884df93f7ca62603e46d8ebcbc5e7cd5016e240954e8d15830"

def verified_module(encoded,pin,name):
    raw=base64.b64decode(encoded,validate=True)
    if hashlib.sha256(raw).hexdigest()!=pin:
        raise ValueError("SOURCE_PIN")
    mod=types.ModuleType(name)
    exec(compile(raw,"<fixed-account-observation>","exec"),mod.__dict__)
    return mod

def wire(identity_verified,probe,reason):
    return {"schema":WIRE_SCHEMA,"identity_verified":identity_verified,"identity_sha256":IDENTITY_PIN,
            "payload_sha256":PAYLOAD_PIN,"probe":probe,"reason":reason}

def execute(arguments):
    # No arbitrary operation, path, Python options, or SQL accepted.
    if (len(arguments)!=4 or arguments[0]!="--expected-id" or arguments[2]!="--expected-region"
        or not re.fullmatch(r"[1-9][0-9]{5,19}",arguments[1])
        or not re.fullmatch(r"[a-z]{2,12}[0-9]{1,2}",arguments[3])):
        return wire(False,None,"SELECTORS_UNVERIFIED"),2
    try:
        identity=verified_module(IDENTITY_B64,IDENTITY_PIN,"_rc6_pinned_identity")
        identity.verify_fixed_account()
        identity.verify(arguments[1],arguments[3])
    except Exception:
        return wire(False,None,"IDENTITY_UNVERIFIED"),2
    try:
        payload=verified_module(PAYLOAD_B64,PAYLOAD_PIN,"_rc6_pinned_stage")
        observed=payload.validate_receipt(payload.observe_fixed_account())
    except Exception:
        return wire(True,None,"PAYLOAD_UNVERIFIED"),2
    if observed["state"]=="HOLD":
        return wire(True,observed,"PROBE_HOLD"),2
    return wire(True,observed,"DIAGNOSTIC_ONLY"),0

def main():
    value,code=execute(sys.argv[1:])
    raw=json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False).encode("ascii")+b"\n"
    if len(raw)>MAX_WIRE:
        value=wire(value["identity_verified"],None,"WIRE_BOUND")
        raw=json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False).encode("ascii")+b"\n"
        code=2
    sys.stdout.buffer.write(raw)
    return code

if __name__=="__main__":
    raise SystemExit(main())

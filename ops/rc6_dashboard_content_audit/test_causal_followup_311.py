import subprocess,sys
from pathlib import Path
root=Path(__file__).parent
for f in ("test_exit_causal_followup_311.py","test_scanner_causal_followup_311.py","test_semantic_audit_status.py"):
    subprocess.run([sys.executable,"-B",str(root/f)],check=True)

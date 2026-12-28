# RC6 #323 — neutral factual fixed-income capacity receipt

Error: the native PAPER reviewed-lot rejection still emitted a mode label and
field belonging to the withdrawn execution component. Source evidence:
2b3d2e437a, be_paper_engine.py and rc6_debt_capacity_facts.py. The captured
data are facts of the original veto; they do not contain evaluated profiles.
No other tracked production reader of this marker was found.

RCA: the earlier retirement removed the replay engine but left its capture
wire label in PAPER's native gate. Reusing the original schema for a different
meaning would also make immutable signed receipts ambiguous.

Fix: issue a v2 factual marker with one native capture key, no entry authority,
no decision effect, no hypothetical quantity, and explicit postclose-only
scope. Keep the original PAPER veto, existing immutable locator and digest
transaction; never update dated v1 rows. No new evaluator, provider access or
scheduler. The facts are not a published counterfactual result.

Guard/test: the existing native rejected-lot assertions follow the new
receipt schema; new SQLite-only test verifies the marker fields, first-capture
hash immutability and rejection of an approved decision. Native gateway cases
remain mandatory on a socket-capable executor. No host verification.

Lesson: where a retired execution label leaks into a native receipt, preserve
the original signed evidence; version the future wire contract rather than
relabeling existing rows or inventing a computed result.

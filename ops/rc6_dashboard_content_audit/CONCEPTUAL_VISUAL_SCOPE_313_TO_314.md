# Scope of expert-trader visible review: #313 baseline, #314 candidate guards

Baseline typed receipt `menus.json` + `families.json` (source SHA
`6c263a3120b958101cebf12ae6925ed6e1adbe08`, source tree
`a41a1b5d0b354a46dec015420d567a0014755863`) enumerated 81 surfaces.
67 were VISIBLE_TEXT_PARITY_ONLY, 11 SQL_BRACKET, one COLD_WITNESS,
one VISIBLE_TEXT_ARITHMETIC, one VISIBLE_TEXT_STRUCTURE. The following
matrix covers the 67 without independent source comparison, not the
already qualified SQL/COLD subscopes. Counts are the desktop visible
audit denominator, not statistical or business-source verification.

| Desk | Surfaces | Opened details | Public disclosures | Numeric comparisons |
|---|---:|---:|---:|---:|
| En Vivo | 4 | 21 | 10 | 0 |
| Trading | 6 | 62 | 0 | 0 |
| Universo | 4 | 4 | 20 | 0 |
| Instrumentos | 5 | 45 | 0 | 0 |
| Riesgo | 7 | 25 | 0 | 212 |
| Analítica other than Aprendizaje | 4 | 37 | 1 | 0 |
| Aprendizaje | 8 | 97 | 3 | 0 |
| Sistema and aliases | 12 | 132 | 0 | 0 |
| Cartera | 2 | 0 | 76 | 0 |
| Motores SHADOW | 5 | 45 | 5 | 104 |
| Fuentes por familia | 10 | 0 | 0 | 0 |
| Total | 67 | 468 | 115 | 316 |

Tablet likewise opened 468 details and 115 public disclosures; numeric
comparisons were 260. Independently checked primary-source numerical
truth is not established by these counts. In particular, neither a
visible label with a value nor a same-source link/row comparison
constitutes SQL/provider parity. Fifty-eight surfaces had no numeric
comparison in either layout.

Candidate conceptual guards are deliberately VISIBLE_TEXT_STRUCTURE:
- Contract/evidence purpose and exact selection/cross-link; no selection
  or receipt sample is reported as such. A valid digest does not imply
  an entry or a verified market observation.
- History/annual series exact symbol/family/market/currency/settlement/
  base/adjustment links versus visible dialogs; unqualified/reference
  rows and missing samples are not exact-key comparisons.
- Fixed-income links must include all three SHADOW model families.
- Portfolio family buttons distinguish the shared Equity Spot and
  Derivatives desks from family-specific SHADOW models. Their presence
  does not validate portfolio return or capital availability.

No change to SQL scope/denominator here; independent ledger, canonical
history, provider and model-result comparisons need their respective
read-only synchronized source witnesses. Existing historical source
records and comparison/campaign publications are not current fills or
forecast edge. Runtime confirmation of this candidate's new guards
remains NO_VERIFICADO until the exact installed artifact is audited.

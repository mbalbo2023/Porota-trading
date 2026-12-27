# Contrato de evidencia por instrumento

Scope: [índice de autoridad y vigencia](ACTIVE_DOCUMENTATION.md).

Referencia técnica de identidad y procedencia. Las instrucciones de trabajo
están en [AGENTS.md](../AGENTS.md); este documento no acredita readiness ni
establece pasos de despliegue adicionales.

La nomenclatura de estados PPI que sigue pertenece al contrato HF6 histórico
y se conserva para interpretar sus recibos, sin redefinir los flags ni exigir
soporte de un proveedor retirado. La autoridad operativa actual es IOL REST,
según AGENTS y el runbook. Los requisitos generales de procedencia financiera
y evidencia de cauciones siguen siendo válidos.

Every financial field used to make a PAPER instrument operable must retain provider, field, and timestamp provenance. Search results or ticker parsing do not constitute a financial contract. Unsupported or undocumented fields remain fail-closed.

Status ownership:
- POROTA: documented/provider data exists but the adapter/collector is missing.
- PPI_SUPPORT: PPI declares/supports a family but the documented API does not expose the required contract semantics or discovery route.
- PPI_SUPPORT_OR_VERIFIED_ROFEX_SOURCE: futures may be completed only by explicit provider-backed contract/margin data; hardcoded reference tables are never execution inputs.

Caucion cash sweep is a PAPER treasury policy only. It remains HOLD until a provider-backed placing offer supplies identity, currency, term, rate, side, available principal, minimum/step, day-count basis, maturity, quote time and explicit total costs. Only settled free cash after reserves may be allocated; no borrowing or taker cauciones.

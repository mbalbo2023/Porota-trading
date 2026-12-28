# #323 — Worker resource receipt, OFFHOST fix-forward

Base: `892c736`. Existing container role receipt was considered complete
with only aggregate cgroup memory and CPU, even if no exact controller
child had been sampled. The RED regression demonstrated this false pass.

The existing bounded rootless container probe now observes each of the
eight roles returned by `controller_roles('IOL_REST', paper_only=True)`.
It checks the controller receipt schema, source/tree/provider, fresh
exact roles and unique live PIDs. It reads bounded /proc/<pid>/stat,
status, and stat again (no command line/environment reads or output).
The expected verified observer controller runs directly as container PID1;
workers must be its direct children. The two stat samples must agree on
PID, parent and kernel start ticks. Estimated start UTC (kernel boot clock
and SC_CLK_TCK, tolerance 2 seconds) must agree with the controller's
Popen timestamp, to reject pre-observation PID recycling. Sampling at both
ends rechecks the controller generation, process identity, CPU ticks and
VmRSS. It reports exact integer RSS bytes and CPU ticks, bounded elapsed
monotonic time, mean CPU cores over that window and RSS delta. These are
point/bounded interval telemetry, not descendant totals, rate/SLA or
trade-readiness evidence. CPU at zero is legitimate.

The existing consumer `role_resource_metrics_complete` recomputes deltas
and checks every exact child against both fresh controller receipts,
sample duration, numeric bounds and Linux direct parent. The existing
integral promotion consumer therefore rejects absent, exited/reused,
duplicate, stale or incoherent child evidence; no host-script/guard/policy
changes. Source-only closed market is **not** permission to lose live
controller children: the present supervisor keeps all eight alive across
market phases. On a verified calendar CLOSED at both endpoints, a separate
`NOT_APPLICABLE_CLOSED_WINDOW` labels operational performance only, not
resource evidence. The consumer rechecks both phase clocks against the
audited calendar; unknown calendar or nonclosed phase remains NO_VERIFICADO.
The encompassing operational-window state stays NO_VERIFICADO, even with
all eight resource rows observed. No deployment, process mutation,
credential access, network or droplet action was performed. Actual Docker
sampling, load/cadence through market/open windows and end-to-end runtime
remain NO_VERIFICADO. If a future supervisor runs legitimate intermittently
absent children, its exact schedule must be evidenced before adding a
not-due exception; absence alone never certifies CPU/RSS.

## Evidence (OFFHOST only)

- RED: missing worker evidence admitted by old consumer, 1 failed; SHA256 XML `85aea3243b73dd78f0e91d07ccd930fd2148ab949ce3a44a53f5a28882c9fb80`.
- GREEN: focal 31 passed; SHA256 XML `c5c881eded240d7e0b58ca7a1bb1035935ab4feae99026d37e6e5d8fcf04ab54`.
- Final focal: 32 passed; actual audit consumer closed valid/missing blocked; SHA256 XML `a2b9e3b63e9bafdb4df1ca9da26ac1a3d32fb6404d4f63cccf1cd4427edae967`.

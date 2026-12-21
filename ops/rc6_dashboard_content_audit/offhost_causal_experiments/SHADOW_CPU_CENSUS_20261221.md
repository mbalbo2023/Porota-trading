# Offhost Shadow CPU experiment, 21 Dec 2026

Not a production change or deploy candidate. Exact source #311 988225493b3f8034341e43f56efb9892cb4796ae.
- Family routing blob 0d8a22a668f652e537fb5ee95542998ad56d6ab4 -> 26a0d95adabc4813f71ce1886ec445ef1ff8d519. Synthetic full-report hash equal, 6000 instruments, median .5691 -> .4506 s CPU. No cadence/freshness/authority changes.
- Lab checkpoint blob feab1e92b12aba488f456678c3d2f184ca8b2590 -> 8930e041912815d9f6a5d6f18d901b07803a9843. Same canonical digest and bytes; synthetic 1.24 MB/3200 history rows .0517 -> .0353 s, peak 6.899 -> 6.900 MiB. Keep full cold/hash and role-composition integrity. 
- Combined targeted suite 40/40 PASS, RED detects duplicate work. Artifact physical baseline 17478742441: main hot + cold attribution, cannot extrapolate synthetic gains to 6.159s/5.052s. Current 130c0466 candidate untouched since those gains do not yet establish physical saturation RCA. If same regime shows material residual after mandatory deploy and audit, use exact-match regression and new gate only.
- No resize, no cost changes, no policy/gate/EXIT relaxation, no new scheduled automation.

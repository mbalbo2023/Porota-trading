# RC6 — A138 shallow-history diagnostic

The exact historical control policy was unavailable as a local Git object
(`dd22a1b0761cc4f231813edb6b502d1dd21bb8de`). The authenticated GitHub
file read returned exact blob `46acf8af9d367bd6470941fb6808ee27f975e2e1`,
matching the preexisting SHA256
`dbfbe7d7036075bef0cc39eb546093ce1a879b454994c87543726835cf80066e`.
Preserve those bytes in a QA-only archival fixture. Verify both the SHA256
and Git blob identity before use; never infer historical content from the
current policy nor treat this synthetic replay as runtime evidence. The
original test's 44/2/35 control assertions remain intact.

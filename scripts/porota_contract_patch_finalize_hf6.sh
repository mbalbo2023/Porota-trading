#!/usr/bin/env bash
# Historical HF6 entrypoint retired by the current IOL_REST policy.
# Original source and its historical contract remain at Git SHA 9c763a93659d5dd8e11d33af1f7f40ca71ae5251.
# Do not fetch, inspect host, decrypt credentials, install or invoke the collector.
printf '%s\n' 'POROTA_PPI_HISTORICAL_ENTRYPOINT=RETIRED|automatic_go=NO' >&2
exit 2

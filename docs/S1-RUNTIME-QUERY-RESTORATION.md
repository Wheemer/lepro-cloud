# Runtime-dependent S1 query restoration

The published v0.2.11-2 and v0.2.13-12 ZIP code matches its respective Git tag.
Their packaged key resources are unchanged. Artifact drift is not the mismatch
found here.

The working coordinator's `_state_query_datapoints` merges the series list,
selected scene datapoints, effect-family requirements and native palette
requirements. It separates optional d6/d53 GETs from the normal status GET.
The partial restoration used only the fixed series list and always added a
length GET. That loses the separate d6 GET when a valid loaded scene selects
d6 or the runtime effect family is smartbulb.

Restore the original construction and optional-GET ordering for S1. Other
products keep their current query policy. Security protections and later
capture/UI features remain. Safe query-context diagnostics report only the
known effect-family enum and optional datapoint names, not scene values or IDs.

## Verification

The independent comparison executes the old release source and both the
failing -12 release and the correction with identical metadata. On S1-5 and
S1-30, both `smartbulb_family` and `d6_favourite` cases show:

- -12: normal status GET, d53 GET, power search.
- -2 and correction: normal status GET, d6 GET, d53 GET, power search.

Exact serialized requests and recovery sequences are retained in the
old-source-generated `tests/fixtures/s1-runtime-legacy-wire.json`. The four
regressions cover startup, retries, command readback and reconnect, alongside
the existing baseline comparisons.

This is a confirmed source-level restoration gap, not a reproduction of
Jonathan's missing power replies. His log reports zero cloud scene records
and does not expose the runtime effect-family input. If his family is
striplight with no selected d6 scene, these requests are unchanged. Do not
claim this identifies his root cause or publish it as a confirmed repair.

All work is offline on server. No live HA, phone, vendor account, public reply
or release was used.

Final server checks: 941 unit tests, Ruff, compilation, exact old-source
comparisons and ZIP build/verification passed. The real-broker startup and
reconnect check passed with sixteen mixed-product fixtures across two clients.
The task broker/proxy were removed after testing.

## Second review: full startup

The comparison was extended beyond pre-populated coordinator fixtures.
`scripts/compare_s1_startup.py` starts from the actual v0.2.11-2 ZIP, fake
REST responses and a separately started loopback mutual-TLS broker/proxy.
It calls real `async_start`, including login, profile, home/device discovery,
product configuration, scene loading, certificate resolution and Paho startup.

This caught another difference: the old public product-configuration fetch
sent no headers, while current code authenticated it. The anonymous fetch
has now been restored and covered by a regression test. No claim is made
that the server returns different data because of those headers.

After correction, the entire REST request trace, device/configuration output
and MQTT request trace matched -2 in default, smartbulb-family and d6-favourite
cases. Each case had ten REST requests. Default metadata produced six MQTT
requests for the two strips; each conditional case produced eight. Both model
fixtures became available in each run.

The full unit suite passes (942 tests), including the anonymous public-fetch
regression. This still uses controlled REST responses and simulated strips,
not Lepro's account backend or Jonathan's hardware. Physical recovery remains
unconfirmed. No reply or release was made.

## Original-source selection

The final restoration routes S1 query construction and publishing through the
original v0.2.11-2 functions and their frozen protocol tables, rather than a
reconstruction. Source-AST regressions check both functions and constants.
The final unit suite passes with 943 tests. See `S1-BASELINE-SOURCE.md`.

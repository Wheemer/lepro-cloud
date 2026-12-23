# Original working S1 query source

The baseline is the published v0.2.11-2 `lepro_cloud.zip`, not an inferred APK
request. Its client/protocol sources were checked byte-for-byte against the
v0.2.11-2 Git tag. Published ZIP SHA-256: `b739c519ed594fe0f0064eaec1e85a6d14a23c751cbd9a7d2c42e2530303b891`.

`legacy_s1_queries.py` contains the original `state_datapoints_for_series`,
`_state_query_datapoints` and `_publish_state_query` functions, copied from
that release. S1 calls these original functions instead of a reimplementation.
Other product query policies are unchanged.

The regression fixture contains the original function ASTs and the protocol
constants they use, also copied into the baseline module rather than imported
from later protocol tables. Tests compare them to the deployed source and fail
if their semantics drift. Capabilities, catalogue, device and scene helper
resources were also unchanged between the published baseline and -12.

The coordinator retains its validated TLS/endpoint/certificate boundary and
safe diagnostics. Its optional-read helper adds receipt counters around the
same original payload. S1 startup ordering, callbacks, response dispatch and
later capture safeguards are covered by the independent wire/lifecycle tests.
This is not a claim that every coordinator line is identical to -2.

The full-startup comparison executes the original ZIP and current code with
controlled REST responses through real Paho and a local mutual-TLS broker.
It compares login, profile, discovery, public configuration, scene requests,
resolved device/configuration data and MQTT request sequences. Default,
smartbulb-family and d6-scene cases match. The public configuration request is
anonymous as in the baseline.

These checks establish source provenance and offline equivalence for those
inputs. They do not establish why Jonathan's physical devices fail or guarantee
that they reconnect. No live HA, account, phone, reply or release was used.

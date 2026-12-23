# S1 communication restoration from v0.2.11-2

## Scope

S1-5 and S1-30 use the communication sequence executed by released
`v0.2.11-2`, which Jonathan repeatedly reported working. This is an explicit
legacy compatibility path, not a claim that the Android connection pool uses
this sequence. Other products keep their existing protocol behavior.

Restored for S1:

- Four individual subscriptions in the original order: `rpt`, `getr`, `setr`,
  `dsr/app/getr`. Wait for all four grants before reading; no early pool timer
  or optional wildcard subscription.
- Identified normal GET for `online,d1,d2,d3,d4,d5,d50,d52`, followed by an
  identified single `d53` GET, then the raw `d1` search probe. Normal GET JSON
  spacing matches the working release. SET commands retain its compact JSON.
- Initial retries at 20 and 40 seconds, missing-grant reconnect, command ACK
  readback, command-timeout readback and unavailable/quiet-device maintenance.
- Legacy status inference for S1 replies on both `getr` and `dsr/app/getr`.
  A length-only reply still does not establish power or availability. Remove
  the later automatic full-page search after an S1 offline report.
- Default Paho connection timeout (five seconds with tested Paho 2.1.0) and
  reconnect backoff of 2–300 seconds on a connection carrying S1 devices.
  Mixed devices on the same connection share those connection-level settings;
  other connections retain the existing 10-second timeout and 1–30 backoff.

## Deliberately retained changes

HTTPS certificate routing and redirect restrictions, broker/hostname/port
validation, credential isolation, diagnostics redaction and startup token retry
remain. TLS 1.2 remains enforced: restoring the old `PROTOCOL_TLS_CLIENT`
argument verbatim allowed obsolete TLS versions in Paho's generated context.
Certificate verification and hostname checking remain enabled.

Later saved-effect controls, designer, readiness workflow and capture coherence
checks remain. Captures are separate from startup reads; cached pattern or
brightness is cleared on reconnect so an old brightness cannot be saved with a
new pattern. Entry-level connection pools and their lifecycle guards remain.

## Evidence and tests

`scripts/compare_s1_legacy.py` loads the complete old component directly from the
local `v0.2.11-2` Git object, executes both implementations with fixed random IDs,
and compares subscriptions, exact payload bytes, retry timers, ACK/timeout
recovery, unavailable maintenance, search response handling, commands and
reconnect for both S1 models. Its old-source output is the independent fixture
in `tests/fixtures/s1-v0.2.11-2-wire.json`; normal unit tests do not require Git.

A real Paho/Mosquitto test on server used mutual TLS, delayed subscription grants,
non-retained replies and reconnect. Both S1 fixtures and four other product
fixtures became available with the restored code and the working release.
A separate run exercised actual `_start_mqtt`, sixteen product fixtures across
two connections, delayed power replies, reconnect and TLS verification checks.
All sixteen recovered. The task broker and TLS proxy were removed afterward.

Final server checks: 930 unit tests, both designer JavaScript tests, Ruff,
Python compilation, APK source-contract verification, ZIP build/verification
and diff whitespace checks passed. No Home Assistant instance was started.

These are offline protocol fixtures, not Jonathan's firmware or Lepro's broker.
They verify restoration and lifecycle behavior; they do not establish which
removed change caused his broker to return zero replies, nor confirm recovery
on his physical strips. No live Home Assistant, phone, account, public comment
or release was used for this work.

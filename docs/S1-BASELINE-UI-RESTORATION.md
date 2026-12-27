# Baseline communication with the current saved-effect UI

This change restores `client.py`, `protocol.py`, and `const.py` byte for byte
from v0.2.11-2 (`fbcb378ef866ba78c10a12ac5c4f7038d0e29d01`). It restores
the connection setup, subscriptions, query serialization, response handling,
retries, certificate loading and lifecycle together, rather than selecting
individual query functions from that version.

The later explicit TLS minimum and custom SSLContext setup are absent. The
baseline Paho TLS setup still requires certificate verification and hostname
checking. Later broker/certificate-reference restrictions, routing changes,
MQTT pool and diagnostic summaries are also removed by this literal runtime
restoration; they are not silently retained as baseline-equivalent changes.
This is a global client restoration, not an S1-only transport patch.

The device-page Play saved effect button and Effect ready to save indicator,
saved-effect descriptions and workflow instructions remain. Playback delegates
to the baseline light Effect path. Capture pairing and brightness commands
remain baseline; UI restoration does not add another startup request. The
manifest version/categories, CI dependencies, changelog, published release
notes and prior audit evidence remain current. Historical audit reports
describe their original commits, not a guarantee about this restored runtime.

Server unit tests cover saved-effect playback, selection/deletion, readiness
for both S1 models and rejection of stale pattern/brightness pairs. Passing
these tests does not establish that either physical strip will reconnect.
No live Home Assistant, phone, Lepro account or physical light was used.

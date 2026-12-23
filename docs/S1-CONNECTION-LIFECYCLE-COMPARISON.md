# Remaining connection and lifecycle differences after v0.2.13-10

Jonathan's -10 log has nine reads/sends per strip. S1-30 returns only the
separate d53 reads; S1-5 returns none. Thus the previous request-fixture match
was insufficient. No physical recovery is established by this work.

## Restored in this change

- The final S1 SUBACK callback sends the normal GET, optional length GET and
  power search immediately on Paho's thread, as -2 did. It no longer queues
  those publishes behind an HA-loop turn. The -10 log shows the final grant
  at 12:53:41.398 and the first publish at 12:53:41.784; this verifies the
  scheduling difference, not that this delay caused the missing reports.
- The initial S1 read is allowed before HA processes transport=True. Network
  callbacks track actual disconnect/reconnect synchronously, so late grants
  after disconnect cannot send and an old HA-loop disconnect update cannot
  invalidate a new network session. State application stays on HA's loop.
- Connection REST requests again use -2's 1.0.9.269 Home Assistant profile and
  send both Authorization and token headers to the API. Scene-list requests
  retain their separate Android profile. Because authentication precedes
  product discovery, these REST headers are account-wide, not S1-only.
- Absolute certificate URLs keep the validated profile-provided destination;
  the initial request no longer substitutes the active regional hostname.
  Relative references still resolve against the regional HTTPS API origin.

## Compared and retained

Login form/installation identity, region selection, profile and device paths,
profile/device concurrency, MQTT profile extraction, private-key loading,
client ID/clean session/keepalive, read payloads, retry timings, session
maintenance, stop/disconnect cleanup and command recovery were compared with
-2. The direct comparison script now includes REST headers, certificate input
roles/password, endpoint, client ID, timeout and reconnect options.

Intentional differences remain: HTTPS/host/port/redirect validation, TLS 1.2-only negotiation (rather than -2's broader TLS_CLIENT negotiation),
credential isolation, redacted diagnostics, retry-once for startup -900,
certificate caching, validated product capabilities, multi-connection support,
freshness/capture coherence and later entity/UI features. These are not being
silently described as identical to -2. The certificate cache is empty at fresh
startup and retains role/reference checks during refresh.

## Validation limits

Regression tests cover a stalled HA loop during final SUBACK, reports queued
after the transport callback, late grants after actual disconnect, and a
reconnect before the HA loop processes the previous disconnect. REST tests
check legacy headers, exact certificate destinations, encoded URL components,
relative references and removal of credentials on other hosts/redirects.
Existing unsafe-host, HTTP, redirect and credential-redaction tests remain.

The mutual-TLS broker test uses actual `_start_mqtt`, asynchronous Paho,
sixteen product fixtures across two connections, delayed subscription grants,
delayed power reports and reconnect. It does not emulate Lepro's authorization
backend or Jonathan's firmware. These tests cannot establish which remaining
difference explains the physical failure. No live HA, phone, Lepro account,
public reply or release was used.

A second review found and guarded obsolete-client connection-failure callbacks:
they cannot clear the active S1 session's synchronous network flag. The regression
test checks that the new session still sends its three startup reads.

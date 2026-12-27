# Useful fixes restored after the baseline rollback

Restored separately from the GET-reply online correction:

- One bounded startup retry on vendor authentication code -900. Discovery tasks are cancelled and joined, and the rejected token, secret and account ID are cleared before a fresh password login. Other authentication errors and a second failure still propagate.
- Certificate references accept absolute or relative HTTPS Lepro URLs. Each redirect is validated; credentials are attached only to the active API origin. Broker DNS labels and port 8883 are validated before creating a client.
- Stage-specific sanitized setup errors, protected startup/discovery fingerprints, routing identity comparisons, and per-device subscription/read/socket-send/reply counters. QoS-zero completion is labelled as a socket send, never proof of device receipt.
- Native RGB/pattern dimming uses d52 while conventional white-temperature tabs retain d3; stale RGB brightness does not override white brightness.

The GET-reply correction remains: ordinary numeric-device property GET replies, including d53 alone, establish connectivity without inventing d1/power. Camera privacy handling remains excluded.

TLS uses the original verified Paho tls_set call, without an added protocol minimum or custom context. Certificates are fetched again rather than retained indefinitely by URL. The follow-up restoration also includes:

- S1 ordinary d1-only GET alongside its search-topic power read, using the same ordinary-GET helper as v0.2.13-6. This asks for actual power without changing power or inventing d1.
- Untagged split capture on getr or dsr/app/getr within an active Save attempt. Two agreeing pairs are required; changed/intervening values, off/non-scene reports and a change of reply topic invalidate the candidate. Cached brightness is never used as a missing fragment.
- Capture and optional reads included in per-device queued/socket-send summaries.
- Product metadata redirects refused rather than followed.
- Ten-device MQTT connection groups for installations with more than ten devices, with connection-local packet IDs mapped to unique coordinator IDs and every socket cleaned up after errors. Single-connection startup remains unchanged apart from the explicitly restored reads.
- Separate P1 home-row online/power and STV1 screen-setting reads after subscription grants. Their screen properties are not unioned into the pool request.
- Locked subscription registration and SUBACK handling, including callbacks arriving during subscribe itself, before all four routes have been registered.

No custom TLS context, certificate URL cache, generic pool-start timers, or experimental periodic S1 probes were restored.

Validation is offline on server. Unit fixtures and real Home Assistant tests do not constitute confirmation on Jonathan's physical strips. No live Home Assistant or devices were accessed.

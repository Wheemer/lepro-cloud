# S1 startup subscription-order investigation

## Observed log, not a firmware trace

Jonathan's v0.2.13-8 log records the first normal reads at 08:49:32.202/220,
search reads at .307-.315, and reply SUBACKs at .376/.402. Each strip has three
sent reads and zero replies. No normal read follows either grant. This does not
prove whether a device emitted a reply before subscriptions existed.

v0.2.11-2 calls `_start_device_reads` when the final reply subscription is
granted. v0.2.13-8 removed that call for S1 and retained only BC1's post-grant
read. The working release therefore establishes a concrete ordering difference.

## APK call chain rechecked

Lepro Home 1.0.9.270, paths relative to `sources/com/lepro`:

1. The shared HTTP interceptor and regional login/profile/discovery produce
   the account secret, TLS material and device records (previous audit ledger).
2. `iotCore/mqtt/MqttConnectionPool$doConnection$1.invokeSuspend` loads local
   device records, groups ten per client and calls `B(index)`.
3. `MqttConnectionPool.B` configures TLS/Paho and the connection/action callbacks.
4. `MqttPoolActionListener.onSuccess` calls `z(index)`; reconnect callbacks also
   call `z`. It launches `completeConnection`.
5. `MqttConnectionPool$completeConnection$1` reloads the device list, subscribes
   the account on index zero, invokes `subscribe` for cloud devices and delays
   100 ms before calling `searchStatus`.
6. `subscribe` launches a separate coroutine. The embedded `AnonymousClass1`
   obtains the client, delays 200 ms and calls `z0` with four reply topics.
7. `searchStatus` passes through `publish$default`, the per-model datapoint
   builder and `p0` publication. `F`/`x` prepublication topic handling applies
   to camera families, not S1. It is not an S1 subscription barrier.
8. Home-row/page `getOnline` and `searchDevice` requests have separate lifecycle
   triggers. Matching these payloads and constants is not proof that HA
   reproduces the Android app's complete runtime timing.

The pool coroutine source does not provide a SUBACK barrier for its normal
read. This is not evidence that every actual Android request precedes its
subscriptions. We do not have a live app packet trace for the affected strips.

## Correction

After the four reply topics have been successfully granted,
queue one normal state read and the existing app-style power probe if no fresh
available state has arrived. Keep the original pool and screen requests intact.
This restores the working v0.2.11-2 post-grant communication opportunity, rather
than guessing availability from a queued publish. The follow-up audit reproduced
the same loss for E1, EE1, TB1, STV1 and P1; the compatibility read now applies
to every non-BC1 family. BC1 retains its existing post-grant recovery.

The queued read rejects a stopped/disconnected/replaced client and skips an
already-available device. Duplicate SUBACKs cannot schedule duplicate reads.

## Reproduction and limits

Eighteen focused tests cover seven product models, On/Off responses and lifecycle
guards. Fourteen fast-response cases demonstrate why the fix cannot be restricted
to S1. P1 only receives simulated power data in response to a request containing
d1; its pool settings query is not treated as a power read. In the real-broker
reproduction, simulated lights reply immediately to the normal GET; non-retained
responses before subscription are lost and raw search requests are ignored.
That response policy is a test scenario, not a claim about firmware.

Real Paho and local Mosquitto tests compare v0.2.13-8 with the correction:

- Released: both simulated S1 models unavailable on startup and reconnect.
- Corrected: both available with real received On/Off reports on both sessions.
- Same result over plain MQTT and mutual TLS, with delayed subscription callbacks
  and a TLS proxy delaying SUBACK packets by 400 ms.
- The TLS test's original 1.2-second observation window was too short for two
  serial delayed grants; 2.5 seconds lets both grants complete.

Results: `apk-audit/s1-post-suback-broker-validation.json`.
Server reproduction scripts: `/root/codex-work/lepro-stock-mqtt-research/broker-test/s1-suback-repro.py`
and `s1-suback-tls-repro.py`. They use a local broker and test credentials only.
Task containers and TLS proxy were removed. No HA instance, Lepro account,
physical device, public reply or release was used.

This establishes and fixes a real transport loss case. It does not establish
that this is the sole cause of Jonathan's no-reply log or resolve app-favourite
import. Physical recovery remains unconfirmed.

## Full startup continuation and second defect

The server pass also compared login identity, profile and device discovery,
certificate resolution, Paho options, subscription callbacks, reconnect state,
entity startup and maintenance with v0.2.11-2 and the existing APK evidence.
Login identity, initial profile/discovery sequence and private-key handoff have
no new demonstrated mismatch in this comparison. HTTP headers, certificate
routing/cache and TLS restrictions remain the separately documented audit
changes; successful MQTT connection does not prove their entire vendor context.

A second reproducible defect is independent of the lost-reply case: failure of
`prp/#`, the optional debug wildcard, was handled as a required subscription
failure. Debug logging could therefore disconnect otherwise-working devices.
Diagnostic packet IDs are now tracked separately. A queue failure, rejected
grant or empty diagnostic grant logs its outcome but does not affect required
reply subscriptions or transport readiness. Required subscription failure still
fails startup. All three new failure cases fail before this correction and pass
afterward. Jonathan's latest log grants the wildcard; this is not claimed as
his cause.

Expanded mutual-TLS reproduction with delayed SUBACKs uses S1-30, S1-5, E1-60,
EE1-60, TB1 and STV1. Released -8 loses fast normal replies on startup and
reconnect for all six; corrected code receives fresh power reports for all six.
The P1 path is covered by unit tests, not this six-light broker simulation.
See `apk-audit/startup-all-family-broker-validation.json` and the server script
`/root/codex-work/lepro-stock-mqtt-research/broker-test/startup-all-families-repro.py`.
No broker, proxy or HA instance is left running from these tests.

Final checks for this continuation: 868 unit tests, Ruff, compileall, the APK
request checker and ZIP build/verification. Offline real-HA assertions were
updated for the post-grant reads but were not executed locally; no HA instance
was started and no CI run or PR was created.

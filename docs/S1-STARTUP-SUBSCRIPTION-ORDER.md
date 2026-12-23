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

For S1 only, after the four reply topics have been successfully granted, queue
one normal state read and the existing app-style power probe if no fresh
available state has arrived. Keep the original pool and screen requests intact.
This restores the working v0.2.11-2 post-grant communication opportunity, rather
than guessing availability from a queued publish. Other families are unchanged.

The queued read rejects a stopped/disconnected/replaced client and skips an
already-available device. Duplicate SUBACKs cannot schedule duplicate reads.

## Reproduction and limits

Eight focused tests cover both S1 models, On/Off responses and lifecycle guards.
The four fast-response tests fail on the released implementation and pass with
the correction. A simulated device replies immediately to the normal GET;
non-retained responses before subscription are lost and it ignores raw search
requests. That response policy is a test scenario, not a claim about firmware.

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

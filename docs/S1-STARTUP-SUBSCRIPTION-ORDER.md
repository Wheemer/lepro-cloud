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
available state has arrived. Preserve the APK pool payload and timer; home/page
payloads now run after the reply grants rather than when SUBSCRIBE is queued.
This restores the working v0.2.11-2 post-grant communication opportunity, rather
than guessing availability from a queued publish. The follow-up audit reproduced
the same loss for E1, EE1, TB1, STV1 and P1; the compatibility read now applies
to every non-BC1 family. BC1 retains its existing post-grant recovery.

The queued callback rejects a stopped/disconnected/replaced client. It skips a
redundant normal pool read when power is already fresh, but still initializes
page properties; power alone is not a complete device-page snapshot. Duplicate SUBACKs cannot schedule duplicate reads.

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

## Complete caller trace and page initialization correction

`AIotUtils.java:237,314` selects `MqttConnectionPool`; the unused single-client
class is not assumed to be the active implementation. Its constructor/connect
callbacks, pool coroutine and wire publication are traced above.

The separate reads have separate callers:

- `main/ui/adapter/HomeDeviceAdapter.java:790-794` checks the device connection
  during row binding; the binding coroutine calls `getOnline` at line 515.
- `lamp/ui/base/LightBaseActivity.java:500` requests power during view setup;
  its network listener also requests power at line 389.
- `LightBaseActivity.H3` at line 1770 routes cloud page-state refresh to
  `AIotUtils.searchDevice`; mode classification is in `n2` at line 2748.
- `MainActivity$checkMqtt$1$onTouchEvent$1` additionally refreshes power after
  user activity following 60 seconds of inactivity. This is not an autonomous
  periodic poll and has not been invented as a startup timer.
- `AIotUtils.getOnline` uses raw action 5 on the search topic. Pool status uses
  action 2 and the model-specific array. The two requests remain distinct.

The remaining startup defect was that our page reads were coupled to queueing
SUBSCRIBE, and could all finish before the reply routes existed. The earlier
post-grant correction repeated normal/power reads but not the full page read.
The callback now initializes the home probe and page state after successful
required grants. It does so even if a partial early report already supplied
power. This is HA's subscription-ready entity lifecycle adaptation; it is not
presented as a byte-for-byte Android activity scheduler.

Four new regressions first failed before the correction. Coverage was then
expanded to eight passing cases for S1-5, S1-30, E1-60 and STV1, both with and
without an already-fresh power report.
They require a post-grant full-page request before brightness/length data can
arrive. The normal pool array, command payloads and BC1 recovery remain unchanged.

The three-version real-Paho/Mosquitto mutual-TLS test now loads the whole
v0.2.11-2 component (including its original protocol helpers), compares released
v0.2.13-8, and runs the current checkout through the same immediate, non-retained
normal-response fixture and delayed subscription acknowledgements. The old
release needs a longer observation window because it sends four separate
SUBSCRIBE packets per device and the proxy delays every SUBACK serially.
An initial shorter window was invalid for that comparison and was corrected.

Physical firmware is not simulated: the fixture tests one concrete response
policy. Working -2 and corrected code receive reports for all six light models
on startup and reconnect, whereas -8 does not. This explains a transport failure
that fits the log, not proof of Jonathan's device-side actions.

Final unit suite: 876 passed. Ruff and compileall pass. No local HA instances,
Lepro account/device access, public replies, pushes or releases were used.

Three-version results: `apk-audit/startup-three-way-broker-validation.json`.

## Final startup-diff review

A further review of callback ordering and diagnostic failure handling found two
additional edge cases, each first demonstrated by a failing regression:

1. An exception from optional wildcard `subscribe()` bypassed the safe diagnostic
   path. It is now caught and summarized without the foreign exception text;
   the required subscriptions remain usable.
2. A successful device grant could queue a page-read callback, followed by a
   required rejection for another device before the HA loop drained its queue.
   The first callback still sent reads before the queued transport-disconnected
   update executed. Both normal startup reads and the post-grant callback now
   check the immediately-set subscription-failure flag. The regression covers
   S1, E1 and BC1.

The final suite has 880 passing unit tests; Ruff, compileall and validation ZIP
build/verification pass. The three-version mutual-TLS broker comparison was
rerun against the reviewed code, with the same outcome: working -2 and corrected
code receive power reports for six simulated models on startup and reconnect;
released -8 does not. Task broker and proxy were removed. The result JSON's
client-source SHA256 identifies the corrected file used in this run.

These negative-path fixes are not claimed as Jonathan's cause: his log shows
successful subscription grants and no corresponding exception. No physical
validation, live HA access, public reply, push or release was performed.

## Publish-failure continuation review

One additional failure-path defect was reproduced during the next complete diff
review: `_start_device_reads` reported failure only by queueing a transport
update, so the post-grant callback continued to queue home/page reads before
that update ran. A failed publish return code and a foreign publish exception
both demonstrate this. The method now returns success/failure explicitly and
the callback stops immediately after failure. The exception test also checks
that the foreign error text does not appear in diagnostic logs.

882 unit tests, Ruff, compileall and ZIP verification pass. The three-version
mutual-TLS startup/reconnect comparison was rerun against the corrected source;
working -2 and the correction receive reports for all six simulated light
models while -8 does not. No further startup mismatch was demonstrated in
this pass. This is still not physical-device validation. Task broker and proxy
were removed; nothing was pushed, posted or published and live HA was untouched.

## Strict response-fixture comparison with the working release

The next direct comparison confirmed that the login method, profile fetch,
device discovery, MQTT profile extraction and connection signature functions
are unchanged from v0.2.11-2. The working S1 path additionally sends a separate
normal GET for d53; the candidate instead uses the APK-derived full search
request for page properties after reply readiness. Four single-topic SUBSCRIBEs
became one batch; TLS/reconnect settings and shared HTTP headers remain other
explicit differences. The candidate is not byte-identical to the working tag.

A weakness in the broker fixture was corrected: it previously returned power
for every normal GET, including a length-only d53 read. It now returns only
requested fields: d53-only requests receive d53 only, and d1 is returned only
when requested. The fixture asserts that every returned datapoint was requested.
It still models one response policy and does not claim firmware equivalence.

With the stricter fixture, working v0.2.11-2 and corrected code receive valid
power replies for all six light fixtures on startup and reconnect; v0.2.13-8
does not. All 882 unit tests pass again. No additional integration defect was
demonstrated in this pass; only the test fixture and evidence record changed.

The server model ignores raw search requests in this specific scenario and does
not model Lepro broker authorization or actual S1 firmware. Consequently these
results support the transport correction but cannot guarantee Jonathan's
physical-device recovery. No account/device/live HA access, public reply, push
or release occurred. The task broker and TLS proxy were removed.

## Reply-path review without additional implementation changes

Another review checked the startup diff, subscription/error callbacks,
disconnect/stop guards, report validation and offline handling against the
existing APK evidence and working-tag comparison. No additional integration
defect was demonstrated in this pass.

42 integrated reply-path cases were added for S1-5 and S1-30 across ordinary
getr, rpt and search getr. They verify actual On/Off replies, length-only
reports, explicit offline status, invalid power, invalid online and malformed
envelopes. Length-only and malformed replies cannot create availability;
explicit offline status remains unavailable. None of these cases sends a SET.

All 924 unit tests pass and Ruff is clean. The client source SHA256 still
matches the recorded strict three-version mutual-TLS comparison, so its
positive-path result has not been attributed to changed production code.
No fresh physical-device evidence was obtained, and recovery on Jonathan's
strips remains unconfirmed. Only tests and this audit note changed; nothing
was pushed, posted or published and live HA was untouched.

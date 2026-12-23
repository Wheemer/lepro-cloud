# Lepro request audit — 22 December 2026

## Evidence and limits

This audit covers the operations exposed by this integration, including retained
legacy app-session renewal. It does not implement app-only camera, BLE, firmware
update, schedule or music-streaming features. No vendor account, physical device,
phone or Home Assistant instance was used. No public reply or release was made.

Primary request evidence: Lepro Home **1.0.9.270**, permanently decompiled at
`/root/codex-work/lepro-apk-1.0.9.270/decompiled`. Java paths below are relative to
`sources/com/lepro`. Kotlin default arguments and coroutine timing were also
checked against `classes4.dex`, not inferred from the displayed call arguments.
The relevant disassemblies are in [apk-audit/bytecode](apk-audit/bytecode).

The [outgoing call inventory](apk-audit/outgoing-call-inventory.json) includes all
the REST/download/MQTT publish/subscription/CONNECT call sites in the integration. Reproduce
the source checks with:

```sh
python3 scripts/audit_apk_requests.py /root/codex-work/lepro-apk-1.0.9.270/decompiled
```

Native encoding evidence additionally includes 52 re-executed encoder/decoder
witnesses from the pinned **1.0.9.269 x86_64** library. Those witnesses establish
those formats, not execution of the newer ARM64 library. The ARM64 pattern
functions and `.text`/`.rodata`/`.data` sections match between .269 and .270.
The three P1 Flutter setting-writer bodies also match byte-for-byte at their
original addresses; overall Flutter binary equivalence is not claimed. Hashes
are recorded in [native provenance](apk-audit/native-library-provenance.json). All 54 palette length
defaults and all 70 packaged product configurations were independently compared
with 1.0.9.270. The old checker was corrected to include its verified E1-60/90 IDs.

## REST request and response ledger

| Operation | APK evidence | Integration disposition |
| --- | --- | --- |
| Email region | `data/network/api/UserApi.java:91-93` | Form POST `/user/region`, account and seconds timestamp; no country guess |
| Password login | `UserApi.java:75-77` | Form POST `/user/login`; platform/account/password/mac/timestamp/language/fcmToken |
| Installation identity | Android installation identifier at login | HA instance identity replaces Android installation identity; stable across retries, not a NIC lookup |
| Profile | `UserApi.java:85-86` | GET `/user/profile`; login secret and certificate/profile fields remain distinct |
| Homes | `DeviceApi.java:68-69` | GET `/family/list/timestamp/{timestamp}`; API success payload is `data.list` |
| Devices | `DeviceApi.java:61-62`, `DeviceEntity.did` | GET `/v3/device/list/fid/{fid}/timestamp/{timestamp}`; did retained for MQTT routing |
| Product configuration | `ProductApi.java:24`, shared header/base-URL interceptors | Regional HTTPS GET `/pub/resources/config.series.json`; shared Android header profile, no unvalidated redirect |
| Direct favourites | `DeviceApi.java:81-82`, `RemoteRepository.deviceScenesList` | v3 fid/did/cid/limit/timestamp path; page size six, integer cursor; preserve scene records and per-home context |
| Group favourites | `DeviceApi.java:74-75` | Separate v3 gid path; never substitute gid for an individual device ID |
| Groups | `GroupApi.java:30-31` | v3 family/type-zero list; membership scopes group favourites to actual devices |
| Legacy scenes | `AIApi.java:46-47` | v2 unpaginated route exists in APK; empty-v3 fallback is the previously requested HA compatibility behavior, not a discovered automatic APK fallback |
| Community code | `ShareApi.java:77-78`, `ApplyEffectDialog$applyCode$1` | POST query code/did/platform; use only the returned target device's dp/command |
| Legacy token region | `UserApi.java:112-113` | JSON POST `/web/token/region`; retained session migration, no new Apple sign-in UI |
| Legacy token exchange | `UserApi.java:109-110` | JSON POST `/web/token/refresh`; account identity and expiry validation retained |
| Legacy successor token | `UserApi.java:72-73` | Empty POST `/inapp/token`; successor token persisted by existing renewal logic |
| Headers | `data/network/intercept/HttpHeaderInterceptor.java:41-48` | One header profile for every API operation, not a special scene-only profile; remove unsupported extra `token` header |
| Regional routing | `HttpBaseUrlInterceptor.java:24-54` | Use selected API host, preserve path and query, bound semantic host updates |
| HTTP/vendor response | `CommonResponse.code/data`, `DataList.list`, `RemoteErrorCode` | Keep HTTP status and actual vendor code; unknown positive codes do not invent a reauthentication error |
| PEM downloads | `DeviceApi.download`, `RemoteDataSource.download`, `AIotUtils$connectMqttServer$1` | Regional initial URL routing; accept Retrofit-relative references, cache successful PEMs by region/reference; failures never cached |

An empty `data.list` is not transformed into missing scenes by the parser. Invalid
or absent lists raise a diagnostic error instead. Jonathan's automatic-import
failure remains unresolved; no request/header change here is presented as proof
that his cloud favourites will appear.

## MQTT connection, query and receive ledger

| Operation | APK evidence | Integration disposition |
| --- | --- | --- |
| Client identity and grouping | `MqttConnectionPool.y`, `completeConnection` | At most ten supported devices per client; first login-secret ID, then suffixed IDs; account subscription on client zero |
| Connection options | `MqttConnection.java:57-73`, `SSLUtils`, Paho options | MQTT 3.1.1, clean session, keepalive 20 s, connect timeout 10 s, TLS 1.2, reconnect 1..30 s (explicit WARN_INT override) |
| Account events | `subscribeToken`, `MqttConnection.b` | Secret-scoped account topic; logout triggers reauth, disDevice triggers rediscovery |
| Reply topics | `MqttConnection.java:103-115` | rpt, setr, getr, dsr/app/getr, QoS zero, in one ordered subscription batch; count each grant in its SUBACK |
| Connection-pool timing | `MqttConnectionPool$completeConnection$1`, `MqttConnectionPool$subscribe$1` | Schedule normal status at 100 ms and subscription coroutine at 200 ms; do not reinterpret this as 100 ms after SUBACK |
| Normal status | `MqttConnectionPool.publish:1061-1075` | Exact product branch list; no scene-driven/palette-driven union |
| Request ID | `searchStatus` and `publish$default` bytecode | Mask 880 includes bit 16, so the zero argument is replaced by a random ID; compact id/d JSON |
| Home-row online read | `HomeDeviceAdapter`, `AIotUtils.getOnline`, `MqttDpDataKt.getOnlineDpStateJson` | Separate raw search request `{"d":["d1"]}`; showing HA entities is the explicit app-row lifecycle adaptation |
| Cloud light-page refresh | `LightBaseActivity.H3`, `AIotUtils.searchDevice` | Separate raw full RGBIC search for the MQTT-only and disconnected-BLE cloud branches; not part of normal status list |
| P1 power | Normal pool branch omits d1; home-row online read includes it | Preserve distinct pool and online requests; do not union a BLE plug-screen list into a cloud pool read |
| STV1 settings | `PaletteSTVFragment.f1`, `MqttDpDataKt.getTVDpStateJson` | Separate raw TV property search; do not append TV fields to normal state |
| Native table lamps | Pool default branch plus native palette paths | TB1/TB1-PRO/TB2 do not acquire an invented extended pool list just because they have native effects |
| Explicit Save refresh | `LightBaseActivity.H3` → `AIotUtils.searchDevice` | Full raw search only; remove invented delayed d2/d50/d52 field searches |
| Receive dispatch | `MqttConnectionPool` message callback | d-bearing envelopes are state; c-only envelopes are command responses |
| Command ACK | `MqttConnection.e:230-239` | Resolve/log the response; no invented normal-state read after success or rejection |
| Generic state | `MqttConnection$dealDpValue$1`, `StatusUtils` | Validate values, preserve explicit online, infer ordinary status only on its appropriate branch |
| TV property reply | Exact-TV-list branch before ordinary getr inference | Apply TV settings without inventing d1/online from d2/d52 |
| Length-only reply | HA safety requirement | d53 alone does not establish power or availability |
| Untagged split capture | App refresh has no snapshot ID | HA requires a coherent complete pair or repeated agreeing pairs during explicit capture; never combine a new pattern with cached brightness |
| Stale callbacks | HA/Paho thread boundary | Reject old client callbacks; cancel old command/connection timers; serialize subscription MID registration against SUBACK; namespace packet IDs across client connections |
| Early BC1 SUBACK | HA event-loop boundary | Queue compatibility startup after transport=True so an early grant cannot skip its power probes |

The evidence fixture includes all **54 explicit pool series** and the APK default
branch. Tests apply it to all packaged products and ensure remote scenes/pickers
cannot change the normal request. P1, STV1 and table-lamp lists are therefore
checked independently of S1.

## Entity command ledger

All SET operations use `le/{did}/prp/set`, QoS zero and a compact random-id/d
object. Individual commands omit app group/sync/trace metadata, since HA targets
the individual entity rather than a Lepro group.

| Exposed operation | APK writer / independent evidence | Result |
| --- | --- | --- |
| Power on/off | `AIotUtils.switchLed`, `DpSwitchLedValue` | d1 1/0; no optimistic power inference from queued publishes |
| Ordinary white | `tempBrightness`, `DpTempValue` | d2=0, d3 brightness, d4 temperature |
| Ordinary RGB | `colourValue`, `DpColourValue` | d2=1, twelve-digit HSV d5 |
| RGBIC brightness | `LightBaseActivity$setBrightness$1` bytecode, `rgbicBright`, `DpRGBicBrightValue` | Native RGB uses mode 2/d52 even before d2 arrives; mixed conventional white uses mode 0/d3 and never stale d52; effect minimum 100, standard minimum 10 |
| Firmware brightness exception | `DeviceExtKt.bright`, bytecode | Only S1-10 firmware 2.0.16 gets the 0.89 multiplier |
| Saved favourites | `SceneEntityKt.effect`, `LightBaseActivity.sceneEffect`, `AIotUtils.h/i` | Family dispatch, striplight→neonlight and root fallback; d50 gets d52, d5 gets its value suffix, d6 remains intact until explicit dimming |
| Bulb presets and d6 dimming | `BasicEffectBulbLampAdapter`, scene-unit writer | Existing preset bytes and white/HSV unit layout verified by source/native tests |
| RGBIC solid RGB | Palette child dispatch and native diyValue | Preserve product-specific encoder and length; no fabricated generic HSV command on a native-only route |
| RGBIC native white | E1/PG1 white palette/native mode 3 | P4 temperature axis; Kelvin is an explicit HA UI conversion |
| O1 RGB | Native diyValueForO1 encoder/decoder | Preserve T01 format and layer fields |
| E1 custom patterns | App-generated fixtures and native encoder grammar | Validate colours/runs/motion/speed and exact known LED coverage before SET |
| EE1 custom patterns | PaletteDoodle2 format evidence and existing fixtures | Retain its own header/section/LED-count validation; never treat it as bare E1 |
| TB1/TB1-PRO motion | App motion templates plus captured palette | Preserve existing colour groups/lengths when changing motion; no default single-white palette |
| STV1 screen sync | App TV work-mode writer | d2=5; retain screen-mode brightness behavior |
| STV1 two settings | `DpStvSwitchLed`, `DpStvToggleLight` | d157 and d172 remain distinct booleans |
| P1 settings | Existing P1 Flutter writer evidence, model fields | d102 lock; d100 power memory; d101 nine-character indicator string |
| Save/delete/select/name/designer | HA storage/actions only | No invented vendor save/delete endpoints; playing routes through the same validated entity writer |

Ordinary numeric-device `prp/getr` replies and `prp/dsr/app/getr` replies
remain distinct during connectivity inference, as in the APK callback. Partial
search replies must not acquire ordinary-getr inference merely because both
topics end in `getr`. Exact TV property snapshots and d53-only reports also
remain insufficient evidence of power state.

## Explicit differences that must not be called APK parity

- BC1's subscription-first startup, extra power GET and 40-second recovery are
  retained because the user requested them and the reporter confirmed recovery
  in #99. Their timing is a device-tested HA compatibility policy, not an APK
  timer. Other products no longer inherit those polling assumptions.
- HA adapts app row/page appearance to entity initialization. It has no Android
  activity lifecycle. The separate UI read payloads are APK-derived; their HA
  lifecycle trigger is explicitly an adaptation.
- The MQTT adapter now groups supported devices into ten-device clients. The HA
  entry conservatively becomes disconnected if a member connection drops, and
  resumes when every member reconnects. That aggregate availability policy is
  HA behavior; it does not claim the Android UI's per-client partial readiness.
- Certificate HTTPS/hostname/redirect restrictions, credential isolation,
  sanitized logs and diagnostic wildcards are deliberate security/diagnostic
  behavior. The APK's permissive downloads and secret-bearing logs are not copied.
- The fixed Android metadata profile describes this client, not the user's phone.
  HA installation ID, English/UTC defaults, seconds timestamps and an empty push
  token are explicit platform adaptations.
- Periodic REST discovery, bounded startup-token retry, querying multiple known
  home contexts and trying the account-default home are HA compatibility policies.
  The first returned home is only a lookup candidate, not proof of the phone's
  selected home. These policies are not evidence for adding MQTT commands.
- Automatic cloud-favourite import and physical S1 startup recovery remain
  unconfirmed on the affected strips. Broker simulation cannot establish either.

## Validation record

- Python unit suite: **847 passed**; designer JavaScript tests: **2 passed**.
- Ruff, compileall and the validation ZIP build/verification pass.
- Read-only source checker: 14 REST declarations, 54 pool branches/default,
  random-ID mask, timing, subscription order, header fields, product IDs and
  54 native length defaults.
- Existing pinned native checker and 52 encoder/decoder calls rerun successfully.
- Real Paho/local Mosquitto: sixteen product fixtures across two clients, mutual TLS, delayed SUBACK,
  disconnect/reconnect and delayed power replies; all fixtures became available.
  See [broker validation](apk-audit/broker-validation.json). This tests callbacks
  and routing, not Lepro broker authorization or firmware.
- Task-owned broker container and TLS proxy removed after testing. No live HA,
  Lepro account, phone, physical lights, public issue reply or release used.

## Subsequent S1 startup correction

The earlier APK timer alignment was insufficient for a clean HA session with
fast non-retained replies. See [subscription-order investigation](S1-STARTUP-SUBSCRIPTION-ORDER.md)
for the released-code reproduction, source call chain and per-device
post-grant compatibility read. Physical-device recovery remains unconfirmed.

The continuation also separates optional wildcard diagnostics from required
MQTT subscriptions, preventing debug-only subscription failure from taking the
entry offline. Neither correction is evidence that Jonathan's physical setup
is now fixed.

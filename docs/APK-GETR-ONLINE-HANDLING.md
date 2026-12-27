# GET replies prove connectivity separately from power

## APK source

Lepro Home 1.0.9.270, decompiled on server at
`/root/codex-work/lepro-apk-1.0.9.270/decompiled/sources/`.

`com/lepro/iotCore/mqtt/MqttConnection$dealDpValue$1.java:764` matches
`^le/+(\\d+)/prp/getr`. The non-camera GET branch at lines 1295-1310
creates status and immediately runs:

```java
companion8.setOnline(1);
companion8.setNetAvailable(companion8.getOnline());
companion8.setResult_status(100);
companion8.setTimestampLastGetOnline(System.currentTimeMillis());
```

Lines 1338-1344 merge d1 if supplied, otherwise retain stored switch_led.
Lines 1387-1392 merge d53 or retain stored length. The GET branch does not
exclude d53-only replies. The camera d204 case returns separately.

`MqttDpDataKt.java:49-54,81-109` defines exact key-set shortcuts for d1
and d1+d53. A d53-only object matches neither shortcut.
`MqttConnectionPool.java:1068-1071` distinguishes S1's eight-field GET
list (without d53) from E1/S2 lists. `HomeDeviceAdapter.java:801` displays
Wi-Fi connectivity from statusData.getOnline(), independently of power.

## Correction

The integration previously blocked GET inference specifically for d53-only
replies. That rule existed in both v0.2.11-2 and v0.2.13-14. The older
reported recovery depended on a subsequent d1 reply, which concealed the
shared receive-side mismatch. Jonathan's Dec 27 field sequence is enough
to reproduce the unavailable state: both strips repeatedly supply d53 but
never enter _fresh because the caller suppresses online inference.

Known numeric-device ordinary property GET replies now infer online=1,
including d53 alone, with the camera exception preserved. Incoming fields
merge into existing state, so length is kept and missing power is not
invented or overwritten. Partial GET replies do not reuse unsolicited-report
inference that treats an effect update as On.

There are no new startup reads, topic changes, TLS changes or UI removals.
An AST comparison verifies that only _on_message and infer_report changed
in the production modules. An unanswered device remains unavailable. A cold
start with no known/reported d1 has known connectivity but unknown power;
this patch does not invent a switch state or add disk power persistence.

## Regression evidence

The new field-sequence regressions fail against the published receive path
and pass with this correction for S1-5/S1-30, with no previous power and
with cached Off/On. Tests check length retention, freshness, no outbound
commands, ordinary GET versus other topics, camera exclusion and missing
reply behavior. Offline real-HA tests exercise the same merge and light
entity state. Physical-device confirmation is still separate from these
source-backed receive-side regression results. Automatic favourites import
and acquisition of missing d50/d52 values are outside this correction.

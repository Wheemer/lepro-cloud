# MQTT TLS negotiation

Use an explicit `SSLContext(PROTOCOL_TLS_CLIENT)` with a TLS 1.2 minimum and
no upper-version restriction. This restores negotiation of TLS 1.3 where the
broker supports it, instead of forcing TLS 1.2. Every underlying connection
in an MQTT pool receives a configured context.

Certificate verification remains `CERT_REQUIRED` and hostname checking stays
on. The context trusts the supplied vendor CA and loads the supplied client
certificate/private key with its existing password. It does not load extra
system trust roots, disable certificate checks or change endpoint validation.
Setup failures still sanitize errors and remove temporary certificate files.

## Server verification

`tests/mqtt_tls_negotiation_probe.py` runs in a separate Python process with
real Paho and the production `_start_mqtt`/context builder. Local TLS servers
require a client certificate and return an MQTT CONNACK. Generated, temporary
test certificates and an encrypted test client key are used; no Lepro account
or device is involved.

Verified cases:

- TLS 1.2-only server: single and pooled MQTT connections negotiate TLS 1.2.
- TLS 1.3-only server: single and pooled MQTT connections negotiate TLS 1.3.
- Untrusted server certificate: certificate verification rejects the handshake.
- Trusted certificate for the wrong hostname: hostname verification rejects it.
- TLS 1.1-only server: the client rejects the obsolete protocol.

The full unit suite passes (936 tests), including this real handshake probe.
A separate real-broker run exercises startup, state reports and reconnect with
sixteen mixed-product fixtures and two Paho connections. These checks verify
TLS negotiation and integration behavior, not recovery on Jonathan's physical
strips or any causal explanation of his missing power reports.

No live Home Assistant, phone, vendor account, issue reply or release is used.

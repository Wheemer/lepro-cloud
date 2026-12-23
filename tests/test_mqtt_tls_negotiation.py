"""Exercise production MQTT TLS setup with real Paho and local TLS servers."""

import json
import subprocess
import sys
from pathlib import Path


def test_real_tls_negotiation_and_verification():
    probe = Path(__file__).with_name("mqtt_tls_negotiation_probe.py")
    result = subprocess.run(
        [sys.executable, str(probe)],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    report = json.loads(result.stdout)
    assert {case["protocol"] for case in report["negotiated"]} == {"TLSv1.2", "TLSv1.3"}
    assert {case["connections"] for case in report["negotiated"]} == {1, 2}
    assert set(report["rejected"]) == {
        "untrusted_certificate",
        "hostname_mismatch",
        "legacy_protocol",
    }

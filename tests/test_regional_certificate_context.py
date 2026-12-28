"""Certificate requests must share the APK regional account context."""
import asyncio

import pytest
from test_client_rest_timestamps import (
    FakeResponse,
    RecordingSession,
    _api,
    _load_client_module,
)


@pytest.mark.parametrize("region", ["north_america", "europe", "far_east"])
def test_absolute_certificate_reference_uses_active_account_region(region):
    module = _load_client_module()
    class DestinationSession(RecordingSession):
        async def get(self, url, **kwargs):
            self.requests.append({"url": url, **kwargs})
            # Distinct fixture content makes selection observable, not just URL formatting.
            return FakeResponse("regional-account-certificate" if url.startswith("https://"+module.REGIONS[region]+"/") else "other-host-certificate")
    session = DestinationSession([])
    api = _api(module, session)
    api._host = module.REGIONS[region]
    api.token = "fixture-token"
    pem = asyncio.run(api.async_text("https://static.lepro.com/certs/client%2Fone.pem?version=1&sig=a%2Bb"))
    assert pem == "regional-account-certificate"
    request = session.requests[0]
    assert request["url"] == "https://"+module.REGIONS[region]+"/certs/client%2Fone.pem?version=1&sig=a%2Bb"
    assert request["headers"]["Authorization"] == "Bearer fixture-token"


def test_only_initial_certificate_reference_is_region_routed():
    module = _load_client_module()
    redirect = FakeResponse("", status=302)
    redirect.headers = {"Location": "https://static.lepro.com/download.pem"}
    session = RecordingSession([redirect, FakeResponse("PEM")])
    api = _api(module, session)
    api.token = "fixture-token"
    assert asyncio.run(api.async_text("https://api-na-iot.lepro.com/client.pem")) == "PEM"
    assert [request["url"] for request in session.requests] == [
        "https://api-eu-iot.lepro.com/client.pem", "https://static.lepro.com/download.pem"]
    assert session.requests[0]["headers"]["Authorization"] == "Bearer fixture-token"
    assert session.requests[1]["headers"] == {}


def test_region_routing_cannot_promote_an_untrusted_account_host():
    module = _load_client_module()
    session = RecordingSession([])
    api = _api(module, session)
    api._host = "attacker.invalid"
    api.token = "fixture-token"
    with pytest.raises(module.LeproApiError):
        asyncio.run(api.async_text("https://static.lepro.com/client.pem"))
    assert session.requests == []

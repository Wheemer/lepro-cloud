"""Offline regression tests using actual Home Assistant classes, not import stubs.

Run with the checkout at /source and writable test storage at /audit.
APK references: RemoteErrorCode; SceneEntityKt; Dp6Scene; DeviceExtKt;
MqttConnection.dealDpValue/dealSetResponse; PlugMainPage AOT writers.
"""

import asyncio
import inspect
import json
import sys
import time
import unittest
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, "/source")
# Initialize HA core before its loader.
from homeassistant.core import HomeAssistant

# isort: split

from homeassistant import loader
from homeassistant.config_entries import ConfigEntries, ConfigEntry
from homeassistant.helpers import area_registry, device_registry, entity_registry
from homeassistant.setup import async_setup_component

from custom_components.lepro_cloud import client, diagnostics, light, switch
from custom_components.lepro_cloud.catalog import BULB_PRESETS, PRODUCT_CONFIGS
from custom_components.lepro_cloud.device import is_supported_device
from custom_components.lepro_cloud.protocol import (
    ha_to_lepro_brightness,
    scene_brightness,
)
from custom_components.lepro_cloud.scenes import merge_scenes, selected_effect

RUN_ID = str(time.time_ns())


def _confirm_subscriptions(coordinator):
    """Deliver broker grants after connect has subscribed the reply topics."""
    client = coordinator.client
    for mid in list(getattr(coordinator, "_subscription_devices", {})):
        coordinator._on_subscribe(client, None, mid, [0], None)


class Broker:
    def __init__(self):
        self.messages = []
        self.subscriptions = []
        self.stopped = []

    def publish(self, topic, payload, qos=0):
        self.messages.append((topic, json.loads(payload)))
        return SimpleNamespace(rc=0)

    def subscribe(self, topic, qos=0):
        self.subscriptions.append(topic)
        return (0, len(self.subscriptions))

    def disconnect(self):
        self.stopped.append("disconnect")

    def loop_stop(self):
        self.stopped.append("loop_stop")


class OfflineRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path("/audit/config-regressions") / RUN_ID / self._testMethodName
        root.mkdir(parents=True, exist_ok=True)
        self.hass = HomeAssistant(str(root))
        self.entry = SimpleNamespace(
            entry_id="audit",
            unique_id="europe:audit@example.invalid",
            data={
                "region": "europe",
                "username": "audit@example.invalid",
                "password": "unused",
            },
            async_start_reauth=lambda hass: self.reauth.append(True),
        )
        self.reauth = []
        self.session_patch = patch.object(
            client, "async_get_clientsession", return_value=None
        )
        self.session_patch.start()
        self.co = client.LeproCoordinator(self.hass, self.entry)
        self.co.devices = {
            "lamp": {"type": 1, "did": "lamp", "series": "TB1"},
            "plug": {"type": 2, "did": "plug", "series": "P1"},
        }
        self.broker = Broker()
        self.co.client = self.broker
        self.co.connected = True

    async def asyncTearDown(self):
        await self.co.async_stop()
        await self.hass.async_stop()
        self.session_patch.stop()

    async def report(self, did, data, suffix="rpt", **extra):
        self.co._on_message(
            self.broker,
            None,
            SimpleNamespace(
                topic=f"le/{did}/prp/{suffix}",
                payload=json.dumps(
                    {**extra} if data is None else {"d": data, **extra}
                ).encode(),
            ),
        )
        await asyncio.sleep(0)

    async def test_se1_state_object_is_not_discarded_as_a_command_error(self):
        fixture = json.loads(
            (Path(__file__).parent / "fixtures/se1_upgrade.json").read_text()
        )
        did = fixture["device"]["did"]
        self.co.devices = {did: dict(fixture["device"])}
        self.co.connected = False
        self.co._on_connect(self.broker, None, None, 0, None)
        _confirm_subscriptions(self.co)
        await self.hass.async_block_till_done()
        self.co._on_message(
            self.broker,
            None,
            SimpleNamespace(
                topic=f"le/{did}/prp/getr",
                payload=json.dumps(fixture["report"]).encode(),
            ),
        )
        await self.hass.async_block_till_done()
        self.assertTrue(self.co.device_available(did))
        self.assertEqual(self.co.states[did]["d1"], 1)

    async def test_se1_prior_registry_name_and_capabilities_survive_real_upgrade(self):
        fixture = json.loads(
            (Path(__file__).parent / "fixtures/se1_upgrade.json").read_text()
        )
        hass = await self._prepare_platforms()
        kwargs = {
            "domain": "lepro_cloud",
            "title": "SE1 upgrade",
            "data": self.entry.data,
            "options": {},
            "source": "user",
            "unique_id": self.entry.unique_id,
            "version": 1,
            "minor_version": 1,
            "discovery_keys": MappingProxyType({}),
            "subentries_data": [],
        }
        entry = ConfigEntry(
            **{
                k: v
                for k, v in kwargs.items()
                if k in inspect.signature(ConfigEntry).parameters
            }
        )
        did = fixture["device"]["did"]

        async def old_start(co):
            co.devices = {
                did: {**fixture["device"], "friendlyName": fixture["prior_name"]}
            }
            co.connected = True
            co._fresh = {did}
            co.states = {did: dict(fixture["report"]["d"])}

        with patch.object(client.LeproCoordinator, "async_start", old_start):
            await hass.config_entries.async_add(entry)
            await hass.async_block_till_done()
        registry = entity_registry.async_get(hass)
        old_entities = entity_registry.async_entries_for_config_entry(
            registry, entry.entry_id
        )
        light_id = next(e.entity_id for e in old_entities if e.domain == "light")
        sensor_id = next(
            e.entity_id for e in old_entities if e.domain == "binary_sensor"
        )
        self.assertEqual(
            hass.states.get(light_id).attributes["friendly_name"], "girls room"
        )
        self.assertIn(
            "color_temp", hass.states.get(light_id).attributes["supported_color_modes"]
        )
        await hass.config_entries.async_unload(entry.entry_id)

        co_api = SimpleNamespace(
            token="fixture",
            secret="fixture",
            _host="api.example.invalid",
            async_login=AsyncMock(),
            async_profile=AsyncMock(
                return_value={
                    "mqtt": {
                        "host": "unused",
                        "port": 8883,
                        "root": "root",
                        "cert": "cert",
                    }
                }
            ),
            async_devices=AsyncMock(side_effect=lambda: [dict(fixture["device"])]),
            async_product_configs=AsyncMock(return_value=[fixture["product_config"]]),
            async_device_scenes=AsyncMock(return_value=[]),
        )
        client.cache_authenticated_api(hass, entry.unique_id, co_api)
        seen = []

        def transport(co, info, certs):
            co.client = Broker()
            seen.append(co)
            co._on_connect(co.client, None, None, 0, None)
            _confirm_subscriptions(co)

        with (
            patch.object(client.LeproCoordinator, "_start_mqtt", transport),
            patch.object(
                client.LeproCoordinator,
                "_resolve_certs",
                AsyncMock(return_value={"root": "root", "cert": "cert", "key": "key"}),
            ),
            patch.object(client, "load_mqtt_private_key", return_value="key"),
        ):
            self.assertTrue(await hass.config_entries.async_setup(entry.entry_id))
            await hass.async_block_till_done()
            co = entry.runtime_data
            # Check metadata before any fresh state can hide the upgrade defect.
            with self.subTest(regression="friendly name"):
                self.assertEqual(
                    hass.states.get(light_id).attributes["friendly_name"], "girls room"
                )
            with self.subTest(regression="colour temperature"):
                self.assertIn(
                    "color_temp",
                    hass.states.get(light_id).attributes["supported_color_modes"],
                )
            self.assertEqual(hass.states.get(light_id).state, "unavailable")
            self.assertEqual(hass.states.get(sensor_id).state, "unknown")
            for suffix in ("getr", "rpt"):
                co._on_message(
                    co.client,
                    None,
                    SimpleNamespace(
                        topic=f"le/{did}/prp/{suffix}",
                        payload=json.dumps(fixture["report"]).encode(),
                    ),
                )
                await hass.async_block_till_done()
                current = hass.states.get(light_id)
                self.assertEqual(current.state, "on")
                self.assertEqual(current.attributes["friendly_name"], "girls room")
                self.assertEqual(current.attributes["brightness"], 255)
                self.assertEqual(current.attributes["hs_color"], (356.0, 83.0))
                self.assertIn("color_temp", current.attributes["supported_color_modes"])
                self.assertEqual(hass.states.get(sensor_id).state, "on")
            self.assertTrue(
                all(topic.endswith("/get") for topic, _ in co.client.messages)
            )
            self.assertEqual(
                {
                    e.entity_id
                    for e in entity_registry.async_entries_for_config_entry(
                        registry, entry.entry_id
                    )
                },
                {e.entity_id for e in old_entities},
            )
            await co._refresh_session()
            await hass.async_block_till_done()
            self.assertEqual(
                hass.states.get(light_id).attributes["friendly_name"], "girls room"
            )
            self.assertIn(
                "color_temp",
                hass.states.get(light_id).attributes["supported_color_modes"],
            )
            self.assertTrue(await hass.config_entries.async_reload(entry.entry_id))
            await hass.async_block_till_done()
            co = entry.runtime_data
            self.assertIsNot(co, seen[0])
            co_api.async_login.assert_not_called()
            self.assertEqual(
                hass.states.get(light_id).attributes["friendly_name"], "girls room"
            )
            self.assertIn(
                "color_temp",
                hass.states.get(light_id).attributes["supported_color_modes"],
            )
            co._on_message(
                co.client,
                None,
                SimpleNamespace(
                    topic=f"le/{did}/prp/getr",
                    payload=json.dumps(fixture["report"]).encode(),
                ),
            )
            await hass.async_block_till_done()
            await hass.services.async_call(
                "light",
                "turn_on",
                {"entity_id": light_id, "color_temp_kelvin": 4000},
                blocking=True,
            )
            command = co.client.messages[-1]
            self.assertTrue(command[0].endswith("/set"))
            self.assertEqual(command[1]["d"], {"d1": 1, "d2": 0, "d3": 1000, "d4": 342})
            co._on_message(
                co.client,
                None,
                SimpleNamespace(
                    topic=f"le/{did}/prp/rpt",
                    payload=json.dumps(
                        {"c": 200, "d": {"online": 0, "d1": 1}}
                    ).encode(),
                ),
            )
            await hass.async_block_till_done()
            self.assertEqual(hass.states.get(light_id).state, "unavailable")
            self.assertEqual(hass.states.get(sensor_id).state, "off")
            self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))

    async def test_missing_first_se1_reply_is_retried_without_any_set(self):
        fixture = json.loads(
            (Path(__file__).parent / "fixtures/se1_upgrade.json").read_text()
        )
        did = fixture["device"]["did"]
        self.co.devices = {did: dict(fixture["device"])}
        published = self.broker.publish

        def drop_first(topic, payload, qos=0):
            result = published(topic, payload, qos)
            if json.loads(payload)["d"] != ["d6"] and len(self.broker.messages) == 4:
                self.co._on_message(
                    self.broker,
                    None,
                    SimpleNamespace(
                        topic=f"le/{did}/prp/getr",
                        payload=json.dumps(fixture["report"]).encode(),
                    ),
                )
            return result

        self.broker.publish = drop_first
        with patch.object(client, "REQUEST_TIMEOUT", 0.01):
            self.co._on_connect(self.broker, None, None, 0, None)
            _confirm_subscriptions(self.co)
            await self.hass.async_block_till_done()
            self.assertFalse(self.co.device_available(did))
            async with asyncio.timeout(2):
                while not self.co.device_available(did):
                    await asyncio.sleep(0.001)
            await self.hass.async_block_till_done()
            self.assertTrue(self.co.device_available(did))
            self.assertEqual(len(self.broker.messages), 5)
            self.assertTrue(
                all(topic.endswith("/get") for topic, _ in self.broker.messages)
            )
            self.assertIsNone(self.co._initial_state_timer)

    async def test_missing_state_retries_are_bounded_and_unload_cancels_them(self):
        self.co.devices = {"123": {"did": "123", "type": 1, "series": "SE1"}}
        with patch.object(client, "REQUEST_TIMEOUT", 0.005):
            self.co._on_connect(self.broker, None, None, 0, None)
            _confirm_subscriptions(self.co)
            async with asyncio.timeout(2):
                while len(self.broker.messages) < 7:
                    await asyncio.sleep(0.001)
            await self.hass.async_block_till_done()
            self.assertEqual(len(self.broker.messages), 7)
            self.assertEqual(self.co._state_query_retries, 2)
            self.assertIsNone(self.co._initial_state_timer)
        self.co._on_connect(self.broker, None, None, 0, None)
        _confirm_subscriptions(self.co)
        await self.hass.async_block_till_done()
        handle = self.co._initial_state_timer
        self.assertIsNotNone(handle)
        await self.co.async_stop()
        self.assertTrue(handle.cancelled())
        self.assertIsNone(self.co._initial_state_timer)

    async def test_data_envelopes_and_c_only_responses_have_separate_dispatch(self):
        self.co.devices = {"123": {"did": "123", "type": 1, "series": "SE1"}}
        for suffix in ("rpt", "getr", "setr"):
            for code in (0, 1, 200, -1, "not-a-result"):
                self.co.states.clear()
                await self.report(
                    "123",
                    {"d1": 1, "d2": 1, "d5": "0164033E03E8"},
                    suffix=suffix,
                    c=code,
                )
                self.assertEqual(self.co.states["123"]["d1"], 1)
                self.assertTrue(self.co.device_available("123"))
        self.assertFalse(self.broker.messages)

    async def test_certificate_reference_uses_regional_account_client_over_https(self):
        import datetime
        import socket
        import ssl

        from aiohttp import ClientSession, TCPConnector, web
        from aiohttp.abc import AbstractResolver
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = datetime.datetime.now(datetime.UTC)
        def cert(name, hosts=()):
            subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
            builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=1)))
            if hosts:
                builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(host) for host in hosts]), critical=False)
            return builder.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode()
        tls_pem = cert("fixture-server", ("api-eu-iot.lepro.com", "static.lepro.com"))
        regional_pem, static_pem = cert("regional-account-fixture"), cert("static-host-fixture")
        root = Path(self.hass.config.config_dir)
        (root / "regional-http.pem").write_text(tls_pem)
        (root / "regional-http.key").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(root / "regional-http.pem", root / "regional-http.key")
        seen = []
        async def certificate(request):
            seen.append((request.host, request.raw_path, request.headers.get("Authorization")))
            return web.Response(text=regional_pem if request.host == "api-eu-iot.lepro.com" else static_pem)
        class LoopbackResolver(AbstractResolver):
            async def resolve(self, host, port=0, family=socket.AF_INET):
                return [{"hostname": host, "host": "127.0.0.1", "port": port,
                         "family": socket.AF_INET, "proto": 0, "flags": 0}]
            async def close(self):
                pass
        app = web.Application()
        app.router.add_get("/client.pem", certificate)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 443, ssl_context=context).start()
            trust = ssl.create_default_context(cafile=str(root / "regional-http.pem"))
            async with ClientSession(connector=TCPConnector(ssl=trust, resolver=LoopbackResolver())) as session:
                api = client.LeproApi.__new__(client.LeproApi)
                api._host = "api-eu-iot.lepro.com"
                api._session = session
                api.token = "fixture-token"
                result = await api.async_text("https://static.lepro.com/client.pem?version=1")
                certificate = x509.load_pem_x509_certificate(result.encode())
                self.assertEqual(certificate.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value, "regional-account-fixture")
                self.assertEqual(seen, [("api-eu-iot.lepro.com", "/client.pem?version=1", "Bearer fixture-token")])
        finally:
            await runner.cleanup()

    async def test_certificate_http_endpoint_requires_app_authentication(self):
        import datetime
        import ipaddress
        import ssl

        from aiohttp import ClientSession, TCPConnector, web
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name(
            [x509.NameAttribute(NameOID.COMMON_NAME, "local certificate fixture")]
        )
        now = datetime.datetime.now(datetime.UTC)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(
                x509.SubjectAlternativeName(
                    [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
                ),
                critical=False,
            )
            .sign(key, hashes.SHA256())
        )
        root = Path(self.hass.config.config_dir)
        cert_path = root / "http-cert.pem"
        key_path = root / "http-key.pem"
        pem = cert.public_bytes(serialization.Encoding.PEM).decode()
        cert_path.write_text(pem)
        key_path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert_path, key_path)
        seen = []

        async def certificate(request):
            seen.append(dict(request.headers))
            if request.headers.get("Authorization") != "Bearer fixture-token":
                return web.Response(status=403)
            return web.Response(text=pem)

        app = web.Application()
        app.router.add_get("/cert", certificate)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            # Container has --network none; this port is never exposed to the host.
            await web.TCPSite(runner, "127.0.0.1", 443, ssl_context=context).start()
            trust = ssl.create_default_context(cafile=str(cert_path))
            async with ClientSession(connector=TCPConnector(ssl=trust)) as session:
                api = client.LeproApi.__new__(client.LeproApi)
                api._host = "127.0.0.1"
                api._session = session
                api.token = "fixture-token"
                with patch.object(client, "_trusted_lepro_host", return_value=True):
                    self.assertEqual(await api.async_text("https://127.0.0.1/cert"), pem)
                self.assertEqual(seen[0]["App-Name"], client.APP_NAME)
                api.token = None
                with (
                    patch.object(client, "_trusted_lepro_host", return_value=True),
                    self.assertRaises(client.LeproApiError) as error,
                ):
                    await api.async_text("https://127.0.0.1/cert")
                self.assertEqual(error.exception.http_status, 403)
        finally:
            await runner.cleanup()

    async def test_rgb_bulb_temperature_evidence_does_not_leak_into_diy_products(self):
        did = "lamp"
        for series, picker in (("SE1", "rgb"), ("S1-10", "diy2")):
            self.co.devices[did].update(series=series, _color_picker=picker)
            self.co.effect_types = {
                series: "smartbulb" if series == "SE1" else "striplight"
            }
            self.co.states[did] = {"d4": 500, "d5": "0164033E03E8"}
            entity = light.LeproCloudLight(self.co, did, self.co.devices[did])
            self.assertEqual(
                light.ColorMode.COLOR_TEMP in entity.supported_color_modes,
                series == "SE1",
            )
        self.co.devices[did]["_color_picker"] = ""
        # Missing picker metadata cannot downgrade the known S1 RGB hardware.
        self.assertEqual(entity.supported_color_modes, {light.ColorMode.HS})
        self.co.devices[did]["series"] = "D1"
        self.assertEqual(entity.supported_color_modes, {light.ColorMode.BRIGHTNESS})

    async def test_diagnostics_distinguishes_no_reply_from_rejected_state(self):
        self.entry.runtime_data = self.co
        data = await diagnostics.async_get_config_entry_diagnostics(
            self.hass, self.entry
        )
        self.assertEqual(data["mqtt_messages_received"], 0)
        self.assertEqual(data["state_reports_accepted"], 0)
        await self.report("lamp", {"d5": "invalid"})
        data = await diagnostics.async_get_config_entry_diagnostics(
            self.hass, self.entry
        )
        self.assertEqual(data["mqtt_messages_received"], 1)
        self.assertEqual(data["state_reports_accepted"], 0)
        await self.report("lamp", {"d1": 1}, c=200)
        data = await diagnostics.async_get_config_entry_diagnostics(
            self.hass, self.entry
        )
        self.assertEqual(data["mqtt_messages_received"], 2)
        self.assertEqual(data["state_reports_accepted"], 1)
        self.assertEqual(data["state_query_retry_rounds"], 0)

    async def test_full_startup_and_stop_with_existing_session(self):
        profile = {
            "mqtt": {"host": "broker", "port": 8883, "root": "root", "cert": "cert"}
        }
        self.co.api = SimpleNamespace(
            token="fixture",
            secret="fixture",
            async_login=AsyncMock(),
            async_profile=AsyncMock(return_value=profile),
            async_devices=AsyncMock(return_value=list(self.co.devices.values())),
            async_product_configs=AsyncMock(side_effect=client.LeproApiError()),
            async_device_scenes=AsyncMock(return_value=[]),
        )
        self.co._resolve_certs = AsyncMock(
            return_value={"root": "root", "cert": "cert", "key": "key"}
        )
        self.co._async_start_mqtt = AsyncMock()
        with patch.object(client, "load_mqtt_private_key", return_value="key"):
            await self.co.async_start()
        self.co.api.async_login.assert_not_called()
        self.assertIsNotNone(self.co._maintenance_task)
        self.assertTrue(self.co.effect_types)
        await self.co.async_stop()
        self.assertIsNone(self.co._maintenance_task)

    async def test_saved_scene_refresh_handles_edits_deletions_and_service_outage(self):
        self.co.devices = {
            "lamp": {"did": "lamp", "scenes": [{"cid": 1, "name": "Embedded"}]}
        }
        self.co.api = SimpleNamespace(
            async_device_scenes=AsyncMock(
                side_effect=[
                    [{"cid": 2, "name": "Old"}],
                    [],
                    [{"cid": 2, "name": "Edited"}],
                    [],
                    [],
                ]
            )
        )
        await self.co._load_device_scenes()
        self.assertEqual(
            [s["name"] for s in self.co.devices["lamp"]["scenes"]], ["Embedded", "Old"]
        )
        self.co.devices["lamp"]["scenes"] = [{"cid": 1, "name": "Embedded"}]
        await self.co._load_device_scenes()
        self.assertEqual(
            [s["name"] for s in self.co.devices["lamp"]["scenes"]],
            ["Embedded", "Edited"],
        )
        self.co.devices["lamp"]["scenes"] = []
        await self.co._load_device_scenes()
        self.assertEqual(self.co.devices["lamp"]["scenes"], [])
        self.co.api.async_device_scenes = AsyncMock(side_effect=client.LeproApiError())
        await self.co._load_device_scenes()
        self.assertEqual(self.co.devices["lamp"]["scenes"], [])

    async def test_real_flow_update_helpers_accept_minimum_ha_api(self):
        from custom_components.lepro_cloud import config_flow

        for step in ("reconfigure", "reauth_confirm"):
            entry = SimpleNamespace(
                entry_id="flow-entry",
                data={
                    "username": "audit@example.invalid",
                    "password": "old",
                    "region": "europe",
                },
                unique_id="europe:audit@example.invalid",
                update_listeners=[],
            )
            reloads = []

            def update(entry, **kwargs):
                entry.data = kwargs["data"]
                entry.unique_id = kwargs["unique_id"]
                return True

            entries = SimpleNamespace(
                async_update_entry=update,
                async_schedule_reload=reloads.append,
                async_get_entry=lambda key, saved=entry: saved,
                flow=SimpleNamespace(
                    async_progress_by_handler=lambda *args, **kwargs: []
                ),
            )
            flow = config_flow.LeproCloudFlow()
            flow.hass = SimpleNamespace(data={}, config_entries=entries)
            flow.context = {
                "entry_id": entry.entry_id,
                "source": "reauth" if step == "reauth_confirm" else "reconfigure",
            }
            api = SimpleNamespace(async_login=AsyncMock())
            with (
                patch.object(flow, "_get_reauth_entry", return_value=entry),
                patch.object(flow, "_get_reconfigure_entry", return_value=entry),
                patch.object(
                    flow,
                    "async_set_unique_id",
                    new_callable=AsyncMock,
                    return_value=None,
                ),
                patch.object(
                    config_flow,
                    "_async_account_region",
                    new_callable=AsyncMock,
                    return_value="europe",
                ),
                patch.object(config_flow, "LeproApi", return_value=api),
            ):
                result = await getattr(flow, "async_step_" + step)(
                    {"username": "audit@example.invalid", "password": "new"}
                )
            self.assertEqual(
                result["reason"],
                "reauth_successful"
                if step == "reauth_confirm"
                else "reconfigure_successful",
            )
            self.assertEqual(entry.data["password"], "new")
            self.assertEqual(reloads, ["flow-entry"])

    async def test_reauth_rejects_another_account_before_login(self):
        from custom_components.lepro_cloud.config_flow import LeproCloudFlow

        flow = LeproCloudFlow()
        flow.hass = self.hass
        with patch.object(flow, "_get_reauth_entry", return_value=self.entry):
            result = await flow.async_step_reauth_confirm(
                {"username": "someone-else@example.invalid", "password": "unused"}
            )
        self.assertEqual(result["errors"], {"base": "wrong_account"})

    async def test_failed_maintenance_task_cannot_skip_transport_cleanup(self):
        async def fail():
            raise RuntimeError("fixture")

        self.co._maintenance_task = asyncio.create_task(fail())
        await asyncio.sleep(0)
        with self.assertRaises(RuntimeError):
            await self.co.async_stop()
        self.assertIsNone(self.co.client)
        self.assertEqual(self.broker.stopped, ["disconnect", "loop_stop"])

    async def test_cancelled_mqtt_start_collects_worker_before_cleanup(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def executor(fn, *args):
            started.set()
            await release.wait()

        # Patch only this isolated executor await; actual MQTT is never started.
        with (
            patch.object(self.hass, "async_add_executor_job", side_effect=executor),
            patch.object(self.co, "_stop_transport", new_callable=AsyncMock) as stop,
        ):
            task = asyncio.create_task(self.co._async_start_mqtt({}, {}))
            await started.wait()
            task.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            stop.assert_awaited_once()

    async def test_real_paho_mutual_tls_query_command_reconnect_and_shutdown(self):
        import ssl

        root = Path(self.hass.config.path("tls-fixture"))
        root.mkdir()
        key = root / "fixture-key.pem"
        cert = root / "fixture-cert.pem"

        def generate():
            import datetime
            import ipaddress

            from cryptography import x509
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import rsa
            from cryptography.x509.oid import NameOID

            private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
            now = datetime.datetime.now(datetime.UTC)
            certificate = (
                x509.CertificateBuilder()
                .subject_name(subject)
                .issuer_name(subject)
                .public_key(private.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(minutes=1))
                .not_valid_after(now + datetime.timedelta(days=2))
                .add_extension(
                    x509.BasicConstraints(ca=True, path_length=None), critical=True
                )
                .add_extension(
                    x509.SubjectAlternativeName(
                        [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
                    ),
                    critical=False,
                )
                .sign(private, hashes.SHA256())
            )
            key.write_bytes(
                private.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
            cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))

        await asyncio.to_thread(generate)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        context.load_verify_locations(cafile=str(cert))
        context.verify_mode = ssl.CERT_REQUIRED
        packets = []
        connections = []
        tasks = set()

        def frame(topic, data):
            topic = topic.encode()
            body = len(topic).to_bytes(2, "big") + topic + json.dumps(data).encode()
            length = len(body)
            encoded = []
            while True:
                digit = length % 128
                length //= 128
                encoded.append(digit | (128 if length else 0))
                if not length:
                    break
            return bytes([0x30, *encoded]) + body

        reported = {"d1": 1, "d2": 0, "d3": 500}
        quiet_reads = getattr(self, "_quiet_s1_reads", False)
        user_set_seen = []

        async def broker(reader, writer):
            tasks.add(asyncio.current_task())
            connections.append(writer)
            try:
                while True:
                    header = (await reader.readexactly(1))[0]
                    size = 0
                    multiplier = 1
                    while True:
                        digit = (await reader.readexactly(1))[0]
                        size += (digit & 127) * multiplier
                        if not digit & 128:
                            break
                        multiplier *= 128
                    body = await reader.readexactly(size)
                    kind = header >> 4
                    if kind == 1:
                        writer.write(b"\x20\x02\x00\x00")
                    elif kind == 8:
                        offset = 2
                        grants = 0
                        while offset < len(body):
                            length = int.from_bytes(body[offset : offset + 2], "big")
                            offset += 2 + length + 1
                            grants += 1
                        writer.write(bytes([0x90, 2 + grants]) + body[:2] + bytes(grants))
                    elif kind == 12:
                        writer.write(b"\xd0\x00")
                    elif kind == 3:
                        length = int.from_bytes(body[:2], "big")
                        topic = body[2 : 2 + length].decode()
                        data = json.loads(body[2 + length :])
                        packets.append((topic, data))
                        if topic.endswith("/get"):
                            if quiet_reads:
                                # Test-controlled silence is not a model of vendor wakeup.
                                # Reads stay unanswered so recovery depends on the report.
                                continue
                            if "d6" in data.get("d", []):
                                # The APK's bulb GET omits scene writes. A strict
                                # device can reject an unsupported GET datapoint.
                                continue
                            writer.write(
                                frame(
                                    topic + "r",
                                    {
                                        **({"id": data["id"]} if "id" in data else {}),
                                        "c": 200,  # d-bearing envelope is still state.
                                        "d": reported,
                                    },
                                )
                            )
                        elif topic.endswith("/set"):
                            reported.update(data["d"])
                            if quiet_reads:
                                user_set_seen.append(data)
                                # Deliberately inject rpt instead of a command ACK.
                                writer.write(frame(topic.removesuffix("/set") + "/rpt", {"d": {"d1": data["d"]["d1"]}}))
                                await writer.drain()
                                continue
                            writer.write(
                                frame(
                                    topic + "r",
                                    {"id": data["id"], "c": 0},
                                )
                            )
                    elif kind == 14:
                        return
                    await writer.drain()
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            finally:
                writer.close()
                tasks.discard(asyncio.current_task())

        server = await asyncio.start_server(broker, "127.0.0.1", 0, ssl=context)

        async def until(predicate):
            async with asyncio.timeout(15):
                while not predicate():
                    await asyncio.sleep(0.02)

        await self.co._stop_transport()
        count = getattr(self, "_pool_test_devices", 1)
        series = getattr(self, "_socket_test_series", "B1")
        self.co.devices = {
            str(123 + index): {
                "did": str(123 + index),
                "type": 1,
                "series": series,
                **({"control": 3} if str(series).startswith("S1-") else {}),
            }
            for index in range(count)
        }
        self.co.api.secret = "fixture-secret"
        try:
            # Only this offline fixture permits loopback and its ephemeral port.
            # Production endpoint rejection is covered by the unit regressions.
            with patch.object(
                client, "_validate_mqtt_endpoint",
                side_effect=lambda info: (info["host"], info["port"]),
            ):
                await self.co._async_start_mqtt(
                    {"host": "127.0.0.1", "port": server.sockets[0].getsockname()[1]},
                    {
                        "root": cert.read_text(),
                        "cert": cert.read_text(),
                        "key": key.read_text(),
                        "key_password": "fixture",
                    },
                )
            if quiet_reads:
                await until(lambda: len(packets) >= 3)
                self.assertFalse(self.co.device_available("123"))
                self.assertNotIn("123", self.co.states)
                await self.hass.async_add_executor_job(self.co.command, "123", {"d1": 1})
                await until(lambda: self.co.states.get("123", {}).get("d1") == 1)
                self.assertTrue(self.co.device_available("123"))
                self.assertEqual(len(self.co._pending_commands), 1)
                identifier = next(iter(self.co._pending_commands))
                before = len(packets)
                self.co._expire_command(identifier)
                await until(lambda: len(packets) > before)
                self.assertEqual(packets[-1][0], "le/123/prp/get")
                self.assertEqual(
                    packets[-1][1]["d"],
                    ["online", "d1", "d2", "d3", "d4", "d5", "d50", "d52"],
                )
                self.assertEqual(self.co.states["123"]["d1"], 1)
                self.assertTrue(self.co.device_available("123"))
                self.assertEqual(len(user_set_seen), 1)
                self.assertEqual(sum(topic.endswith("/set") for topic, _ in packets), 1)
            else:
                await until(lambda: all(self.co.device_available(did) for did in self.co.devices))
                self.assertTrue(packets)
                self.assertTrue(all(topic.endswith("/get") for topic, _ in packets))
                await self.hass.async_add_executor_job(self.co.command, "123", {"d1": 0})
                await until(lambda: self.co.states["123"].get("d1") == 0)
                self.assertFalse(self.co._pending_commands)
                connections[0].close()
                await until(lambda: not self.co.connected)
                await until(
                    lambda: len(connections) > (2 if count > 10 else 1) and all(self.co.device_available(did) for did in self.co.devices)
                )
            await self.co.async_stop()
            self.assertIsNone(self.co.client)
            self.assertIsNone(self.co.tmp)
        finally:
            await self.co.async_stop()
            server.close()
            await server.wait_closed()
            for writer in connections:
                writer.close()
            for task in list(tasks):
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def test_real_paho_s1_5_unsolicited_recovery_while_reads_remain_partial(self):
        self._quiet_s1_reads = True
        self._socket_test_series = "S1-5"
        await self.test_real_paho_mutual_tls_query_command_reconnect_and_shutdown()

    async def test_real_paho_s1_30_unsolicited_recovery_while_reads_remain_partial(self):
        self._quiet_s1_reads = True
        self._socket_test_series = "S1-30"
        await self.test_real_paho_mutual_tls_query_command_reconnect_and_shutdown()

    async def test_real_paho_pool_routes_eleven_devices_and_recovers_one_connection(self):
        self._pool_test_devices = 11
        await self.test_real_paho_mutual_tls_query_command_reconnect_and_shutdown()

    async def test_s1_user_power_report_recovers_without_matching_command_ack(self):
        class ReceiptBroker(Broker):
            def publish(self, topic, payload, qos=0):
                super().publish(topic, payload, qos)
                return SimpleNamespace(rc=0, mid=len(self.messages))

        self.broker = ReceiptBroker()
        self.co.client = self.broker
        for series in ("S1-5", "S1-30"):
            for power in (0, 1):
                self.broker.messages.clear()
                self.co.devices = {"123": {"did": "123", "type": 1, "series": series, "_color_picker": "diy2"}}
                self.co.states.clear()
                self.co._fresh.clear()
                self.co._pending_commands.clear()
                self.co._query_device("123")
                self.co._probe_online("123")
                entity = light.LeproCloudLight(self.co, "123", self.co.devices["123"])
                entity.hass = self.hass
                self.assertFalse(entity.available)
                self.assertIsNone(entity.is_on)
                self.assertTrue(all(topic.endswith("/get") for topic, _ in self.broker.messages))
                if power:
                    await entity.async_turn_on()
                else:
                    await entity.async_turn_off()
                await asyncio.sleep(0)
                topic, packet = self.broker.messages[-1]
                self.assertEqual(topic, "le/123/prp/set")
                self.assertEqual(packet["d"], {"d1": power})
                self.assertFalse(entity.available)
                self.assertIsNone(entity.is_on)
                self.assertIn(packet["id"], self.co._pending_commands)
                await self.report("123", {"d1": power}, suffix="rpt")
                self.assertTrue(entity.available)
                self.assertEqual(entity.is_on, bool(power))
                self.assertIn(packet["id"], self.co._pending_commands)
                await self.report("123", {"d53": 30}, suffix="getr")
                self.co._expire_command(packet["id"])
                self.assertTrue(entity.available)
                self.assertEqual(entity.is_on, bool(power))
                self.assertEqual(sum(topic.endswith("/set") for topic, _ in self.broker.messages), 1)

    async def test_low_tv_brightness_and_white_readback_use_the_correct_fields(self):
        entity = light.LeproCloudLight(self.co, "lamp", {"type": 1, "series": "STV1"})
        entity.hass = self.hass
        self.co.states["lamp"] = {"d2": 5, "d52": 500}
        await entity.async_turn_on(brightness=1)
        self.assertEqual(self.broker.messages[-1][1]["d"], {"d1": 1, "d2": 5, "d52": 4})
        self.co.states["lamp"] = {"d2": 0, "d3": 1000, "d52": 500}
        self.assertEqual(entity.brightness, 255)

    async def test_d6_dimming_uses_the_scene_even_when_d52_is_cached(self):
        value = BULB_PRESETS["Gradient"]
        self.co.states["lamp"] = {"d2": 2, "d6": value, "d52": 500}
        entity = light.LeproCloudLight(self.co, "lamp", {"type": 1, "series": "B1"})
        entity.hass = self.hass
        self.assertEqual(entity.brightness, 255)
        await entity.async_turn_on(brightness=128)
        self.assertEqual(
            self.broker.messages[-1][1]["d"],
            {"d1": 1, "d2": 2, "d6": scene_brightness(value, 502)},
        )
        await self.report("lamp", {"d6": scene_brightness(value, 502)})
        self.assertEqual(entity.brightness, 128)
        self.assertEqual(entity.effect, "Gradient")

    async def test_saved_brightness_metadata_is_used_unless_ha_overrides_it(self):
        device = {
            "type": 1,
            "series": "TB1",
            "effect": "earthlight",
            "scenes": [
                {
                    "name": "Favorite",
                    "earthlight": {
                        "dp": "d50",
                        "res": "multipart;unchanged",
                        "scene": "brightness=345&speed=50",
                    },
                }
            ],
        }
        entity = light.LeproCloudLight(self.co, "lamp", device)
        entity.hass = self.hass
        await entity.async_turn_on(effect="Favorite")
        self.assertEqual(self.broker.messages[-1][1]["d"]["d52"], 345)
        self.assertEqual(self.broker.messages[-1][1]["d"]["d50"], "multipart;unchanged")
        await entity.async_turn_on(effect="Favorite", brightness=255)
        self.assertEqual(self.broker.messages[-1][1]["d"]["d52"], 1000)

    async def test_reconfigure_api_cache_cannot_be_overwritten_by_old_unload(self):
        fresh = SimpleNamespace(token="new")
        old = SimpleNamespace(token="old")
        client.cache_authenticated_api(self.hass, "account", fresh)
        client.cache_authenticated_api(self.hass, "account", old, replace=False)
        self.assertIs(client.take_authenticated_api(self.hass, "account"), fresh)
        self.assertIsNone(client.take_authenticated_api(self.hass, "account"))

    async def test_broker_subscription_rejection_and_publish_exception_are_visible(
        self,
    ):
        self.co._on_subscribe(self.broker, None, 1, [128], None)
        await self.hass.async_block_till_done()
        self.assertFalse(self.co.connected)
        self.co.connected = True
        self.broker.publish = lambda *args, **kwargs: (_ for _ in ()).throw(
            OSError("fixture")
        )
        with self.assertRaises(client.LeproMqttError):
            await self.hass.async_add_executor_job(self.co.command, "lamp", {"d1": 1})
        self.assertFalse(self.co._pending_commands)

    async def test_packaged_icon_decodes_and_failed_unload_keeps_transport(self):
        from PIL import Image

        from custom_components import lepro_cloud

        icon = Path(light.__file__).parent / "brand/icon.png"

        def verify_image():
            with Image.open(icon) as image:
                image.load()
                return image.size

        width, height = await asyncio.to_thread(verify_image)
        self.assertGreater(width, 0)
        self.assertGreater(height, 0)
        self.entry.runtime_data = self.co
        original = self.hass.config_entries
        self.hass.config_entries = SimpleNamespace(
            async_unload_platforms=AsyncMock(return_value=False)
        )
        try:
            self.assertFalse(
                await lepro_cloud.async_unload_entry(self.hass, self.entry)
            )
            self.assertTrue(self.co.connected)
            self.assertIs(self.co.client, self.broker)
        finally:
            self.hass.config_entries = original

    async def test_installation_identity_is_stable_across_accounts(self):
        from homeassistant.helpers import instance_id

        api = client.LeproApi(self.hass, "europe")
        api._request = AsyncMock(
            return_value={"token": "token", "uid": "uid", "secret": "secret"}
        )
        with patch.object(
            instance_id,
            "async_get",
            new_callable=AsyncMock,
            return_value="ha-instance-1",
        ):
            await api.async_login("one@example.invalid", "password")
            first = api._request.call_args.args[2]["mac"]
            await api.async_login("two@example.invalid", "password")
            self.assertEqual(api._request.call_args.args[2]["mac"], first)
        with patch.object(
            instance_id,
            "async_get",
            new_callable=AsyncMock,
            return_value="ha-instance-2",
        ):
            await api.async_login("one@example.invalid", "password")
            self.assertNotEqual(api._request.call_args.args[2]["mac"], first)

    async def test_rotating_certificate_urls_do_not_restart_an_unchanged_connection(
        self,
    ):
        certs = {
            "root": "root PEM",
            "cert": "cert PEM",
            "key": "key PEM",
            "key_password": "fixture",
        }
        first = {"host": "broker", "port": 8883, "root": "url-1", "cert": "url-2"}
        second = {"host": "broker", "port": "8883", "root": "url-3", "cert": "url-4"}
        self.assertEqual(
            self.co._signature(first, certs), self.co._signature(second, certs)
        )

    async def test_e1_colour_matches_apk_native_pattern_and_report(self):
        self.co.devices = {"lamp": {
            "type": 1, "did": "lamp", "series": "E1-30", "_color_picker": "diyEaves"
        }}
        self.co.states["lamp"] = {
            "online": 1, "d1": 1, "d2": 2, "d52": 700, "d53": 30,
            "d5": "000003E803E8",
        }
        entity = light.LeproCloudLight(self.co, "lamp", self.co.devices["lamp"])
        entity.hass = self.hass
        fixtures = json.loads((Path(__file__).parent / "fixtures/e1_native_colours.json").read_text())
        for hs, fixture in zip([(0, 100), (120, 100), (240, 100), (0, 0)], fixtures, strict=True):
            await entity.async_turn_on(hs_color=hs, brightness=128)
            command = self.broker.messages[-1][1]["d"]
            self.assertEqual(command, {
                "d1": 1, "d2": 2, "d50": fixture["payload"], "d52": 502,
            })
            await self.report("lamp", {"d2": 2, "d50": fixture["payload"], "d52": 502})
            self.assertAlmostEqual(entity.hs_color[0], hs[0], places=1)
            self.assertAlmostEqual(entity.hs_color[1], hs[1], places=1)
            self.assertEqual(entity.brightness, 128)
            await entity.async_turn_on(brightness=64)
            self.assertEqual(self.broker.messages[-1][1]["d"], {
                "d1": 1, "d2": 2, "d52": 251,
            })
        self.co.states["lamp"].pop("d53")
        self.co.states["lamp"]["d50"] = "unparsed-multipart"
        await entity.async_turn_on(hs_color=(120, 100))
        self.assertIn("000F", self.broker.messages[-1][1]["d"]["d50"])

    async def test_duplicate_discovery_preserves_e1_identity_from_complete_record(self):
        api = client.LeproApi.__new__(client.LeproApi)
        api._request = AsyncMock(side_effect=[
            {"list": [{"fid": "one"}, {"fid": "two"}]},
            {"list": [{"did": "910030", "type": 1, "control": 2, "series": "E1-30"}]},
            {"list": [{"did": "910030", "type": None, "series": ""}]},
        ])
        devices = await api.async_devices()
        self.assertEqual(len(devices), 1)
        self.assertTrue(is_supported_device(devices[0]))
        self.assertEqual(devices[0]["series"], "E1-30")
        self.assertEqual(devices[0]["type"], 1)
        # An explicit new type is a real classification change, not missing data.
        api._request = AsyncMock(side_effect=[
            {"list": [{"fid": "one"}, {"fid": "two"}]},
            {"list": [{"did": "910030", "type": 1, "control": 2, "series": "E1-30"}]},
            {"list": [{"did": "910030", "type": 2, "series": "P1", "control": 3}]},
        ])
        devices = await api.async_devices()
        self.assertEqual(devices[0]["type"], 2)
        self.assertEqual(devices[0]["series"], "P1")
        self.assertEqual(devices[0]["control"], 3)

    async def test_e1_upgrade_replaces_stale_switch_registration(self):
        hass = await self._prepare_platforms()
        kwargs = {
            "domain": "lepro_cloud", "title": "E1 classification upgrade",
            "data": self.entry.data, "options": {}, "source": "user",
            "unique_id": self.entry.unique_id, "version": 1, "minor_version": 1,
            "discovery_keys": MappingProxyType({}), "subentries_data": [],
        }
        entry = ConfigEntry(**{
            key: value for key, value in kwargs.items()
            if key in inspect.signature(ConfigEntry).parameters
        })
        discovery_type = 2

        async def start(co):
            co.devices = {"e1": {
                "did": "e1", "type": discovery_type, "control": 2,
                "series": "E1-30", "name": "Eaves", "_color_picker": "diyEaves",
            }}
            co.connected = True
            co._fresh = {"e1"}
            co.states = {"e1": {"online": 1, "d1": 1, "d2": 2, "d52": 500}}

        with patch.object(client.LeproCoordinator, "async_start", start):
            await hass.config_entries.async_add(entry)
            await hass.async_block_till_done()
            registry = entity_registry.async_get(hass)
            before = entity_registry.async_entries_for_config_entry(registry, entry.entry_id)
            old_switch = next(item for item in before if item.domain == "switch")
            self.assertEqual(hass.states.get(old_switch.entity_id).state, "on")
            old_coordinator = entry.runtime_data
            self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))
            # Keep the old registration if replacement setup has not succeeded.
            from custom_components.lepro_cloud import _remove_obsolete_primary_entities

            old_coordinator.devices["e1"]["type"] = 1
            _remove_obsolete_primary_entities(hass, entry, old_coordinator)
            self.assertIsNotNone(registry.async_get(old_switch.entity_id))
            discovery_type = 1
            self.assertTrue(await hass.config_entries.async_setup(entry.entry_id))
            await hass.async_block_till_done()
            after = entity_registry.async_entries_for_config_entry(registry, entry.entry_id)
            self.assertIsNone(registry.async_get(old_switch.entity_id))
            self.assertEqual(
                {item.domain for item in after},
                {"light", "binary_sensor", "select", "button"},
            )
            light_id = next(item.entity_id for item in after if item.domain == "light")
            self.assertEqual(hass.states.get(light_id).attributes["supported_color_modes"], ["color_temp", "hs"])
            # Stale capability metadata must not survive another upgrade/reload.
            self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))
            registry.async_update_entity(
                light_id, capabilities={"supported_color_modes": ["onoff"]},
                name="Garden lights", icon="mdi:outdoor-lamp",
            )
            self.assertTrue(await hass.config_entries.async_setup(entry.entry_id))
            await hass.async_block_till_done()
            self.assertEqual(hass.states.get(light_id).attributes["supported_color_modes"], ["color_temp", "hs"])
            self.assertEqual(registry.async_get(light_id).capabilities["supported_color_modes"], ["color_temp", "hs"])
            self.assertEqual(registry.async_get(light_id).name, "Garden lights")
            self.assertEqual(registry.async_get(light_id).icon, "mdi:outdoor-lamp")
            self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))

    async def test_e1_valid_metadata_survives_discovery_partial_reports_and_reload(self):
        hass = await self._prepare_platforms()
        kwargs = {
            "domain": "lepro_cloud", "title": "E1 valid metadata",
            "data": self.entry.data, "options": {}, "source": "user",
            "unique_id": self.entry.unique_id, "version": 1, "minor_version": 1,
            "discovery_keys": MappingProxyType({}), "subentries_data": [],
        }
        entry = ConfigEntry(**{
            key: value for key, value in kwargs.items()
            if key in inspect.signature(ConfigEntry).parameters
        })
        did = "910030"
        api = SimpleNamespace(
            token="fixture-token", secret="fixture-secret",
            async_profile=AsyncMock(return_value={"mqtt": {
                "host": "fixture.invalid", "port": 8883, "root": "root", "cert": "cert"
            }}),
            async_devices=AsyncMock(side_effect=lambda: [{
                "did": did, "type": 1, "control": 2, "series": "E1-30",
                "name": "Eaves", "fid": "fixture-family",
            }]),
            async_product_configs=AsyncMock(return_value=[{
                "series": "E1-30", "colorPicker": "diyEaves", "effect": "striplight"
            }]),
            async_device_scenes=AsyncMock(return_value=[]),
        )
        real_start = client.LeproCoordinator.async_start

        async def start(co):
            co.api = api
            await real_start(co)

        def transport(co, info, certs):
            co.client = Broker()
            co._on_connect(co.client, None, None, 0, None)
            _confirm_subscriptions(co)

        with (
            patch.object(client.LeproCoordinator, "async_start", start),
            patch.object(client.LeproCoordinator, "_start_mqtt", transport),
            patch.object(client.LeproCoordinator, "_resolve_certs", AsyncMock(
                return_value={"root": "root", "cert": "cert", "key": "key"}
            )),
            patch.object(client, "load_mqtt_private_key", return_value="fixture-key"),
        ):
            await hass.config_entries.async_add(entry)
            await hass.async_block_till_done()
            registry = entity_registry.async_get(hass)
            entries = entity_registry.async_entries_for_config_entry(registry, entry.entry_id)
            self.assertEqual(
                {item.domain for item in entries},
                {"light", "binary_sensor", "select", "button"},
            )
            entity_id = next(item.entity_id for item in entries if item.domain == "light")
            for cycle in range(2):
                co = entry.runtime_data
                attrs = hass.states.get(entity_id).attributes
                self.assertEqual(attrs["supported_color_modes"], ["color_temp", "hs"])
                queries = [
                    payload["d"] for topic, payload in co.client.messages if topic.endswith("/get")
                ]
                self.assertEqual(queries[0], [
                    "online", "d1", "d2", "d3", "d4", "d5", "d50", "d52", "d53"
                ])
                for values in (
                    {"online": 1, "d1": 1},
                    {"d2": 2, "d52": 700, "d50": "eaves-scene", "d53": 30},
                    {"d1": 0},
                    {"d1": 1, "d2": 1, "d5": "007803E803E8"},
                ):
                    co._on_message(co.client, None, SimpleNamespace(
                        topic=f"le/{did}/prp/rpt",
                        payload=json.dumps({"d": values}).encode(),
                    ))
                    await hass.async_block_till_done()
                    state = hass.states.get(entity_id)
                    self.assertEqual(state.attributes["supported_color_modes"], ["color_temp", "hs"])
                await hass.services.async_call(
                    "light", "turn_on",
                    {"entity_id": entity_id, "hs_color": [240, 100], "brightness": 128},
                    blocking=True,
                )
                self.assertEqual(co.client.messages[-1][1]["d"], {
                    "d1": 1, "d2": 2,
                    "d50": "N01:P100010000FFF210001001EU3V3000640000E1;",
                    "d52": 502,
                })
                await co._refresh_session()
                await hass.async_block_till_done()
                self.assertEqual(hass.states.get(entity_id).attributes["supported_color_modes"], ["color_temp", "hs"])
                if cycle == 0:
                    self.assertTrue(await hass.config_entries.async_reload(entry.entry_id))
                    await hass.async_block_till_done()
                    self.assertEqual(
                        next(item.entity_id for item in entity_registry.async_entries_for_config_entry(
                            registry, entry.entry_id
                        ) if item.domain == "light"),
                        entity_id,
                    )
            self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))

    async def test_e1_real_platform_exposes_colour_brightness_and_effect_service(self):
        hass = await self._prepare_platforms()
        kwargs = {
            "domain": "lepro_cloud", "title": "E1 regression",
            "data": self.entry.data, "options": {}, "source": "user",
            "unique_id": self.entry.unique_id, "version": 1, "minor_version": 1,
            "discovery_keys": MappingProxyType({}), "subentries_data": [],
        }
        entry = ConfigEntry(**{
            key: value for key, value in kwargs.items()
            if key in inspect.signature(ConfigEntry).parameters
        })

        async def start(co):
            co.devices = {"e1": {"type": 1, "did": "e1", "series": "E1-30", "name": "Eaves"}}
            co.api = SimpleNamespace(async_product_configs=AsyncMock(return_value=[
                {"series": "E1-30", "colorPicker": None, "effect": None}
            ]))
            await co._load_product_configs()
            co.devices["e1"]["scenes"] = [
                {"name": "Favourite", "striplight": {"dp": "d50", "res": "saved-eaves"}}
            ]
            co.client = Broker()
            co.connected = True
            co._fresh = {"e1"}
            co.states = {"e1": {"online": 1, "d1": 1, "d2": 2, "d50": "saved-eaves", "d52": 1000, "d53": 30}}

        with patch.object(client.LeproCoordinator, "async_start", start):
            await hass.config_entries.async_add(entry)
            await hass.async_block_till_done()
            entities = entity_registry.async_entries_for_config_entry(
                entity_registry.async_get(hass), entry.entry_id
            )
            entity_id = next(item.entity_id for item in entities if item.domain == "light")
            attrs = hass.states.get(entity_id).attributes
            self.assertEqual(attrs["supported_color_modes"], ["color_temp", "hs"])
            self.assertEqual(attrs["brightness"], 255)
            self.assertIn("Favourite", attrs["effect_list"])
            for params in ({"brightness": 128}, {"effect": "Favourite"}, {"hs_color": [120, 100]}):
                await hass.services.async_call(
                    "light", "turn_on", {"entity_id": entity_id, **params}, blocking=True
                )
                payload = entry.runtime_data.client.messages[-1][1]["d"]
                if "brightness" in params:
                    self.assertEqual(payload, {"d1": 1, "d2": 2, "d52": 502})
                elif "effect" in params:
                    self.assertEqual(payload["d50"], "saved-eaves")
                else:
                    self.assertEqual(payload["d2"], 2)
                    self.assertEqual(payload["d50"], "N01:P1000100FF00F210001001EU3V3000640000E1;")
                    self.assertEqual(payload["d52"], 1000)
                    self.assertNotIn("d5", payload)
            self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))

    async def test_ee1_saved_effect_is_chosen_played_and_deleted_from_the_device_page(self):
        pattern = (
            "#V:020F0F000000001E0F00000000;"
            "#I00:N01:P10001FF0000F210001000FU3V300164007EE1;"
            "#I01:N01:P100010000FFF210001000FU3V300264007EE1;"
        )
        await self._exercise_saved_effect_controls(
            series="EE1-30", red_pattern=pattern
        )

    async def test_e1_saved_effect_is_chosen_played_and_deleted_from_the_device_page(self):
        await self._exercise_saved_effect_controls(series="E1-30")

    async def _exercise_saved_effect_controls(self, series, red_pattern=None):
        from homeassistant.exceptions import ServiceValidationError

        hass = await self._prepare_platforms()
        kwargs = {
            "domain": "lepro_cloud", "title": "E1 delete saved effect",
            "data": self.entry.data, "options": {}, "source": "user",
            "unique_id": self.entry.unique_id, "version": 1, "minor_version": 1,
            "discovery_keys": MappingProxyType({}), "subentries_data": [],
        }
        entry = ConfigEntry(**{
            key: value for key, value in kwargs.items()
            if key in inspect.signature(ConfigEntry).parameters
        })
        green = "N01:P1000100FF00F210001001EU3V3000640000E1;"
        red = red_pattern or "N01:P10001FF0000F210001001EU3V3000640000E1;"

        async def start(co):
            co.devices = {"e1": {
                "type": 1, "did": "e1", "series": series, "name": "Eaves",
                "_color_picker": "diyEaves",
            }}
            co.client = Broker()
            co.connected = True
            co._fresh = {"e1"}
            co.states = {"e1": {"online": 1, "d1": 1, "d2": 2, "d52": 1000, "d53": 30}}

        with patch.object(client.LeproCoordinator, "async_start", start):
            await hass.config_entries.async_add(entry)
            await hass.async_block_till_done()
            entities = entity_registry.async_entries_for_config_entry(
                entity_registry.async_get(hass), entry.entry_id
            )
            ids = {item.domain: item.entity_id for item in entities}
            light_id, select_id = ids["light"], ids["select"]
            buttons = {
                item.unique_id: item.entity_id
                for item in entities
                if item.domain == "button"
            }
            delete_id = buttons["lepro_cloud_e1_delete_saved_effect"]
            play_id = buttons["lepro_cloud_e1_play_saved_effect"]
            if red_pattern is not None:
                await hass.services.async_call(
                    "lepro_cloud", "play_pattern",
                    {"entity_id": light_id, "pattern": red, "brightness_pct": 40},
                    blocking=True,
                )
                self.assertEqual(entry.runtime_data.client.messages[-1][1]["d"], {
                    "d1": 1, "d2": 2, "d50": red, "d52": 400,
                })
            for name, pattern in (("Green", green), ("Red", red)):
                await hass.services.async_call(
                    "lepro_cloud", "save_effect",
                    {"entity_id": light_id, "name": name, "pattern": pattern},
                    blocking=True,
                )
            await hass.async_block_till_done()
            self.assertEqual(
                hass.states.get(select_id).attributes["options"],
                ["Green (HA)", "Red (HA)"],
            )
            self.assertEqual(hass.states.get(select_id).state, "unknown")

            # Nothing chosen yet: both buttons refuse rather than guessing.
            for button_id in (delete_id, play_id):
                with self.assertRaises(ServiceValidationError):
                    await hass.services.async_call(
                        "button", "press", {"entity_id": button_id}, blocking=True
                    )
            sent = len(entry.runtime_data.client.messages)

            await hass.services.async_call(
                "select", "select_option",
                {"entity_id": select_id, "option": "Green (HA)"}, blocking=True,
            )
            await hass.async_block_till_done()
            self.assertEqual(hass.states.get(select_id).state, "Green (HA)")
            # Choosing alone sends nothing; Play applies the chosen effect.
            self.assertEqual(len(entry.runtime_data.client.messages), sent)
            await hass.services.async_call(
                "button", "press", {"entity_id": play_id}, blocking=True
            )
            await hass.async_block_till_done()
            self.assertEqual(entry.runtime_data.client.messages[-1][1]["d"], {
                "d1": 1, "d2": 2, "d50": green, "d52": 1000,
            })
            sent = len(entry.runtime_data.client.messages)
            await hass.services.async_call(
                "button", "press", {"entity_id": delete_id}, blocking=True
            )
            await hass.async_block_till_done()

            self.assertEqual(hass.states.get(select_id).attributes["options"], ["Red (HA)"])
            self.assertEqual(hass.states.get(select_id).state, "unknown")
            attrs = hass.states.get(light_id).attributes
            self.assertEqual(attrs["custom_effects"], ["Red (HA)"])
            self.assertNotIn("Green (HA)", attrs["effect_list"])
            self.assertEqual(
                entry.runtime_data.custom_effects.effects("e1"), {"Red": (red, 1000)}
            )
            # Deleting is local; nothing more is sent to the light.
            self.assertEqual(len(entry.runtime_data.client.messages), sent)
            self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))

    async def test_pattern_designer_panel_and_commands_follow_the_eaves_lights(self):
        from homeassistant.components import frontend, panel_custom

        from custom_components.lepro_cloud import designer

        hass = await self._prepare_platforms()
        kwargs = {
            "domain": "lepro_cloud", "title": "Pattern designer",
            "data": self.entry.data, "options": {}, "source": "user",
            "unique_id": self.entry.unique_id, "version": 1, "minor_version": 1,
            "discovery_keys": MappingProxyType({}), "subentries_data": [],
        }
        entry = ConfigEntry(**{
            key: value for key, value in kwargs.items()
            if key in inspect.signature(ConfigEntry).parameters
        })
        red_green = "N01:P10002FF000000FF00F21000200140014U3V3002640600E1;"
        ocean = "N01:P100020000FF00FFFFF21000200140014U3V3001640200E1;"

        async def start(co):
            co.devices = {
                "e1": {
                    "type": 1, "did": "e1", "series": "E1-30", "name": "Eaves",
                    "_color_picker": "diyEaves",
                    "scenes": [
                        {"name": "Ocean", "striplight": {"dp": "d50", "res": ocean}},
                    ],
                },
                "ee1": {
                    "type": 1, "did": "ee1", "series": "EE1-60", "name": "Front",
                    "_color_picker": "diyEaves",
                },
                "lamp": {"type": 1, "did": "lamp", "series": "TB1", "name": "Lamp", "_color_picker": "diyStar"},
            }
            co.client = Broker()
            co.connected = True
            co._fresh = {"e1", "ee1", "lamp"}
            co.states = {
                "e1": {"online": 1, "d1": 1, "d2": 2, "d52": 1000, "d53": 40},
                "ee1": {"online": 1, "d1": 1, "d2": 2, "d52": 1000, "d53": 60},
                "lamp": {"online": 1, "d1": 1, "d2": 2, "d53": 196},
            }

        class Connection:
            def __init__(self):
                self.user = SimpleNamespace(is_admin=True)
                self.results, self.errors = [], []

            def send_result(self, msg_id, result=None):
                self.results.append(result)

            def send_error(self, msg_id, code, message):
                self.errors.append((code, message))

        hass.config.components.add("frontend")
        hass.http = SimpleNamespace(async_register_static_paths=AsyncMock())
        with (
            patch.object(client.LeproCoordinator, "async_start", start),
            patch.object(panel_custom, "async_register_panel", AsyncMock()) as register,
            patch.object(frontend, "async_remove_panel") as remove,
        ):
            await hass.config_entries.async_add(entry)
            await hass.async_block_till_done()
            register.assert_awaited_once()
            self.assertEqual(register.await_args.kwargs["frontend_url_path"], "lepro-patterns")
            self.assertTrue(register.await_args.kwargs["require_admin"])
            module = Path(designer.FRONTEND_DIR / designer.MODULE_FILE)
            self.assertTrue(module.is_file())
            hass.http.async_register_static_paths.assert_awaited_once()

            light_id = next(
                item.entity_id
                for item in entity_registry.async_entries_for_config_entry(
                    entity_registry.async_get(hass), entry.entry_id
                )
                if item.domain == "light" and item.unique_id == "lepro_cloud_e1"
            )
            connection = Connection()
            designer.ws_build(hass, connection, {
                "id": 1, "type": "lepro_cloud/designer/build", "kind": "rgb",
                "runs": [{"colour": "FF0000", "length": 20}, {"colour": "00FF00", "length": 20}],
                "motion": "rightward", "speed": 0x600,
            })
            self.assertEqual(connection.results[-1], {"pattern": red_green})
            await hass.services.async_call(
                "lepro_cloud", "save_effect",
                {"entity_id": light_id, "name": "Duo", "pattern": red_green, "brightness_pct": 60},
                blocking=True,
            )
            designer.ws_lights(hass, connection, {"id": 2, "type": "lepro_cloud/designer/lights"})
            listing = connection.results[-1]
            # E1/EE1 eaves plus the diyStar TB1 lamp (PR #182).
            by_id = {light["entity_id"]: light for light in listing["lights"]}
            self.assertEqual(len(by_id), 3)
            light_info = by_id.pop(light_id)
            lamp_info = next(v for v in by_id.values() if v["model"] == "TB1")
            ee1_info = next(v for v in by_id.values() if v["model"] == "EE1-60")
            self.assertEqual(lamp_info["led_count"], 196)
            self.assertIsNone(lamp_info["section"])
            self.assertEqual(
                (ee1_info["model"], ee1_info["led_count"], ee1_info["section"], ee1_info["kinds"]),
                ("EE1-60", 60, 15, ["rgb"]),
            )
            self.assertEqual(light_info["led_count"], 40)
            self.assertEqual(light_info["kinds"], ["rgb", "white"])
            self.assertIsNone(light_info["section"])
            self.assertEqual(light_info["model"], "E1-30")
            (favourite,) = light_info["favourites"]
            self.assertEqual((favourite["name"], favourite["pattern"]), ("Ocean", ocean))
            self.assertEqual(
                (favourite["design"]["motion"], favourite["design"]["speed"]),
                ("leftward", 0x200),
            )
            # The panel's Play on a favourite selects it from the Effect list.
            await hass.services.async_call(
                "light", "turn_on", {"entity_id": light_id, "effect": "Ocean"}, blocking=True
            )
            self.assertEqual(entry.runtime_data.client.messages[-1][1]["d"]["d50"], ocean)
            self.assertEqual(light_info["effects"][0]["name"], "Duo")
            self.assertEqual(light_info["effects"][0]["brightness_pct"], 60)
            self.assertEqual(
                light_info["effects"][0]["design"]["runs"],
                [{"colour": "FF0000", "length": 20}, {"colour": "00FF00", "length": 20}],
            )
            designer.ws_describe(hass, connection, {
                "id": 3, "type": "lepro_cloud/designer/describe", "pattern": "nonsense",
            })
            self.assertEqual(connection.errors[-1][0], "invalid_format")
            designer.ws_build(hass, connection, {
                "id": 4, "type": "lepro_cloud/designer/build", "kind": "rgb",
                "runs": [{"colour": "red", "length": 40}], "motion": "steady", "speed": 0x7E,
            })
            self.assertIn("6 hex digits", connection.errors[-1][1])

            # Describe a design: no AI Task entity means no AI list and an error.
            self.assertEqual(listing["ai_tasks"], [])
            generate = {
                "id": 6, "type": "lepro_cloud/designer/generate",
                "entity_id": light_id, "prompt": "Christmas, chasing slowly",
            }
            designer.ws_generate(hass, connection, generate)
            await hass.async_block_till_done(wait_background_tasks=True)
            self.assertEqual(connection.errors[-1][0], "home_assistant_error")

            from homeassistant.core import SupportsResponse

            requests = []
            replies = [
                # Miscounted (30 of 40 LEDs) with an unknown motion and a text level.
                {"runs": "FF0000x10, FFD700x5, FFFFFFx5, 00FF00x10", "motion": "twinkle",
                 "speed": "3", "name": "  Christmas chase  "},
                {"runs": "lots of red", "motion": "steady", "speed": 5, "name": "Bad"},
            ]

            async def generate_data(call):
                requests.append(dict(call.data))
                return {"conversation_id": "x", "data": replies.pop(0)}

            hass.services.async_register(
                "ai_task", "generate_data", generate_data,
                supports_response=SupportsResponse.ONLY,
            )
            hass.states.async_set("ai_task.helper", "unknown", {"friendly_name": "Helper"})
            designer.ws_lights(hass, connection, {"id": 7, "type": "lepro_cloud/designer/lights"})
            self.assertEqual(
                connection.results[-1]["ai_tasks"],
                [{"entity_id": "ai_task.helper", "name": "Helper"}],
            )
            designer.ws_generate(hass, connection, {**generate, "ai_task": "ai_task.helper"})
            await hass.async_block_till_done(wait_background_tasks=True)
            (request,) = requests
            self.assertEqual(request["entity_id"], "ai_task.helper")
            self.assertIn("exactly 40 LEDs", request["instructions"])
            self.assertIn("Christmas, chasing slowly", request["instructions"])
            self.assertEqual(
                set(request["structure"]), {"runs", "motion", "speed", "name"}
            )
            result = connection.results[-1]
            self.assertEqual(result["name"], "Christmas chase")
            self.assertEqual((result["adjusted"], result["covered"]), (True, 30))
            design = result["design"]
            self.assertEqual(design["kind"], "rgb")
            self.assertEqual(design["motion"], "steady")
            self.assertEqual(
                [(run["colour"], run["length"]) for run in design["runs"]],
                [("FF0000", 13), ("FFD700", 7), ("FFFFFF", 7), ("00FF00", 13)],
            )
            # The design builds and plays like a painted one.
            designer.ws_build(hass, connection, {
                "id": 8, "type": "lepro_cloud/designer/build", **design,
            })
            self.assertTrue(connection.results[-1]["pattern"].startswith("N01:P10004"))
            errors = len(connection.errors)
            designer.ws_generate(hass, connection, generate)
            await hass.async_block_till_done(wait_background_tasks=True)
            self.assertEqual(len(connection.errors), errors + 1)
            self.assertEqual(connection.errors[-1][0], "invalid_format")
            # With none chosen and no Home Assistant default, the only AI is used.
            self.assertEqual(requests[-1]["entity_id"], "ai_task.helper")
            replies.append(replies_ok := {"runs": "FF0000x40", "motion": "steady", "speed": 1, "name": "Red"})
            hass.data["ai_task_preferences"] = SimpleNamespace(gen_data_entity_id="ai_task.helper")
            designer.ws_generate(hass, connection, generate)
            await hass.async_block_till_done(wait_background_tasks=True)
            # A Home Assistant default is left for Home Assistant to apply.
            self.assertNotIn("entity_id", requests[-1])
            self.assertEqual(connection.results[-1]["name"], replies_ok["name"])
            del hass.data["ai_task_preferences"]

            # Non-admins are refused.
            from homeassistant.exceptions import Unauthorized

            with self.assertRaises(Unauthorized):
                designer.ws_lights(
                    hass,
                    SimpleNamespace(user=SimpleNamespace(is_admin=False)),
                    {"id": 5, "type": "lepro_cloud/designer/lights"},
                )

            self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))
            remove.assert_called_once_with(hass, "lepro-patterns")

    async def test_pattern_designer_generate_refuses_what_it_cannot_use(self):
        import voluptuous as vol
        from homeassistant.components import frontend, panel_custom
        from homeassistant.core import SupportsResponse
        from homeassistant.exceptions import HomeAssistantError, Unauthorized

        from custom_components.lepro_cloud import designer

        hass = await self._prepare_platforms()
        kwargs = {
            "domain": "lepro_cloud", "title": "Pattern designer AI",
            "data": self.entry.data, "options": {}, "source": "user",
            "unique_id": self.entry.unique_id, "version": 1, "minor_version": 1,
            "discovery_keys": MappingProxyType({}), "subentries_data": [],
        }
        entry = ConfigEntry(**{
            key: value for key, value in kwargs.items()
            if key in inspect.signature(ConfigEntry).parameters
        })

        async def start(co):
            co.devices = {
                "e1": {"type": 1, "did": "e1", "series": "E1-30", "name": "Eaves",
                       "_color_picker": "diyEaves"},
                "ee1": {"type": 1, "did": "ee1", "series": "EE1-60", "name": "Front",
                        "_color_picker": "diyEaves"},
                "new": {"type": 1, "did": "new", "series": "E1-30", "name": "New",
                        "_color_picker": "diyEaves"},
            }
            co.client = Broker()
            co.connected = True
            co._fresh = {"e1", "ee1", "new"}
            co.states = {
                "e1": {"online": 1, "d1": 1, "d2": 2, "d52": 1000, "d53": 40},
                "ee1": {"online": 1, "d1": 1, "d2": 2, "d52": 1000, "d53": 60},
                # Not reported its LED count yet.
                "new": {"online": 1, "d1": 1, "d2": 2, "d52": 1000},
            }

        class Connection:
            def __init__(self):
                self.user = SimpleNamespace(is_admin=True)
                self.results, self.errors = [], []

            def send_result(self, msg_id, result=None):
                self.results.append(result)

            def send_error(self, msg_id, code, message):
                self.errors.append((code, message))

        requests, replies = [], []

        async def generate_data(call):
            requests.append(dict(call.data))
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        hass.config.components.add("frontend")
        hass.http = SimpleNamespace(async_register_static_paths=AsyncMock())
        with (
            patch.object(client.LeproCoordinator, "async_start", start),
            patch.object(panel_custom, "async_register_panel", AsyncMock()),
            patch.object(frontend, "async_remove_panel"),
        ):
            await hass.config_entries.async_add(entry)
            await hass.async_block_till_done()
            hass.services.async_register(
                "ai_task", "generate_data", generate_data,
                supports_response=SupportsResponse.ONLY,
            )
            ids = {
                item.unique_id.removeprefix("lepro_cloud_"): item.entity_id
                for item in entity_registry.async_entries_for_config_entry(
                    entity_registry.async_get(hass), entry.entry_id
                )
                if item.domain == "light"
            }
            connection = Connection()

            async def generate(entity_id, prompt="Christmas", **extra):
                errors = len(connection.errors)
                results = len(connection.results)
                designer.ws_generate(hass, connection, {
                    "id": 1, "type": "lepro_cloud/designer/generate",
                    "entity_id": entity_id, "prompt": prompt, **extra,
                })
                await hass.async_block_till_done(wait_background_tasks=True)
                if len(connection.errors) > errors:
                    return connection.errors[-1]
                self.assertEqual(len(connection.results), results + 1)
                return connection.results[-1]

            # Only AI Task entities that are available are offered or chosen.
            hass.states.async_set("ai_task.gone", "unavailable", {"friendly_name": "Gone"})
            hass.states.async_set("ai_task.live", "unknown", {"friendly_name": "Live"})
            designer.ws_lights(hass, connection, {"id": 2, "type": "lepro_cloud/designer/lights"})
            self.assertEqual(
                connection.results[-1]["ai_tasks"],
                [{"entity_id": "ai_task.live", "name": "Live"}],
            )

            # Lights the designer cannot fill are refused before asking the AI.
            self.assertEqual((await generate("light.nothing_here"))[0], "not_found")
            self.assertEqual((await generate(ids["new"]))[0], "not_found")
            self.assertEqual(requests, [])

            # The panel's request is checked: a prompt is needed, and not a novel.
            schema = designer.ws_generate._ws_schema
            base = {"id": 3, "type": "lepro_cloud/designer/generate", "entity_id": ids["e1"]}
            for prompt in ("", "x" * 1001):
                with self.assertRaises(vol.Invalid):
                    schema({**base, "prompt": prompt})
            self.assertEqual(schema({**base, "prompt": "x" * 1000})["prompt"], "x" * 1000)

            # Non-admins are refused.
            with self.assertRaises(Unauthorized):
                designer.ws_generate(
                    hass,
                    SimpleNamespace(user=SimpleNamespace(is_admin=False)),
                    {**base, "prompt": "Christmas"},
                )

            # The AI service's own failure reaches the panel word for word.
            replies.append(HomeAssistantError(
                "Anthropic API error: Your credit balance is too low"
            ))
            code, message = await generate(ids["e1"])
            self.assertEqual(code, "home_assistant_error")
            self.assertIn("credit balance is too low", message)
            self.assertEqual(requests[-1]["entity_id"], "ai_task.live")

            # Replies without a usable design are refused, not half-loaded.
            for reply in (
                {"conversation_id": "x"},
                {"conversation_id": "x", "data": None},
                {"conversation_id": "x", "data": "FF0000x40"},
                {"conversation_id": "x", "data": ["FF0000x40"]},
                {"conversation_id": "x", "data": {"motion": "steady"}},
                {"conversation_id": "x", "data": {"runs": 40, "motion": "steady"}},
            ):
                replies.append(reply)
                code, message = await generate(ids["e1"])
                self.assertEqual(code, "invalid_format", (reply, message))
            # No response at all is refused by Home Assistant itself; the
            # panel still gets its message.
            replies.append(None)
            code, message = await generate(ids["e1"])
            self.assertEqual(code, "home_assistant_error")
            self.assertIn("expected a dictionary", message)

            # The EE1-60 gets a colour design covering all 60 LEDs.
            replies.append({"conversation_id": "x", "data": {
                "runs": "FF0000x15, FFD700x15, FFFFFFx15, 00FF00x15",
                "motion": "rightward", "speed": 2, "name": "Front chase",
            }})
            result = await generate(ids["ee1"], "Christmas chase")
            self.assertIn("exactly 60 LEDs", requests[-1]["instructions"])
            self.assertEqual(result["adjusted"], False)
            design = result["design"]
            self.assertEqual(design["kind"], "rgb")
            self.assertEqual(sum(run["length"] for run in design["runs"]), 60)
            self.assertEqual(design["motion"], "rightward")
            designer.ws_build(hass, connection, {
                "id": 4, "type": "lepro_cloud/designer/build", **design,
            })
            self.assertTrue(connection.results[-1]["pattern"].startswith("N01:P10004"))
            self.assertEqual(replies, [])

            self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))

    async def test_e1_partial_metadata_cannot_remove_colour_and_saved_effects(self):
        self.co.devices = {"lamp": {"type": 1, "did": "lamp", "series": "E1-30"}}
        self.co.api = SimpleNamespace(
            async_product_configs=AsyncMock(return_value=[
                {"series": "E1-30", "colorPicker": None, "effect": None}
            ])
        )
        self.co.states["lamp"] = {"d1": 1}
        await self.co._load_product_configs()
        self.co.devices["lamp"]["scenes"] = [
            {"name": "Favourite", "striplight": {"dp": "d50", "res": "saved-eaves"}}
        ]
        entity = light.LeproCloudLight(self.co, "lamp", self.co.devices["lamp"])
        self.assertEqual(entity.supported_color_modes, {light.ColorMode.HS, light.ColorMode.COLOR_TEMP})
        self.assertEqual(entity.effect_list, ["Favourite"])
        self.assertEqual(entity._brightness_datapoint, "d52")

    async def test_e1_rgbic_queries_and_commands_preserve_pattern(self):
        self.co.devices = {"lamp": {"type": 1, "did": "lamp", "series": "E1-30"}}
        self.co.api = SimpleNamespace(
            async_product_configs=AsyncMock(side_effect=client.LeproApiError("offline"))
        )
        await self.co._load_product_configs()
        self.co.states["lamp"] = {"d1": 1, "d2": 2, "d50": "saved-eaves", "d52": 1000}
        self.co.devices["lamp"]["scenes"] = [
            {"name": "Favourite", "striplight": {"dp": "d50", "res": "saved-eaves"}}
        ]
        entity = light.LeproCloudLight(self.co, "lamp", self.co.devices["lamp"])
        entity.hass = self.hass
        self.assertEqual(entity.supported_color_modes, {light.ColorMode.HS, light.ColorMode.COLOR_TEMP})
        await entity.async_turn_on(brightness=128)
        self.assertEqual(self.broker.messages[-1][1]["d"], {"d1": 1, "d2": 2, "d52": 502})
        await entity.async_turn_on(effect="Favourite")
        self.assertEqual(self.broker.messages[-1][1]["d"]["d50"], "saved-eaves")
        self.assertEqual(self.broker.messages[-1][1]["d"]["d52"], 1000)
        self.co._on_connect(self.broker, None, None, 0, None)
        _confirm_subscriptions(self.co)
        await self.hass.async_block_till_done()
        queries = [payload["d"] for topic, payload in self.broker.messages if topic.endswith("/get")]
        self.assertTrue(any("d53" in query and "d52" in query for query in queries))

    async def test_product_metadata_refresh_merges_fields_and_retains_last_good_data(
        self,
    ):
        self.co.devices = {"lamp": {"type": 1, "did": "lamp", "series": "B1"}}
        self.co.api = SimpleNamespace(
            async_product_configs=AsyncMock(
                side_effect=[
                    [{"series": "B1", "effect": "smartbulb", "colorPicker": "rgb"}],
                    client.LeproApiError("fixture"),
                    [{"series": "B1", "effect": "smartbulb", "colorPicker": "rgbcw"}],
                ]
            )
        )
        self.assertTrue(await self.co._load_product_configs())
        self.assertEqual(self.co.devices["lamp"]["_color_picker"], "rgb")
        self.assertFalse(await self.co._load_product_configs())
        self.assertEqual(self.co.devices["lamp"]["_color_picker"], "rgb")
        self.assertTrue(await self.co._load_product_configs())
        self.assertEqual(self.co.devices["lamp"]["_color_picker"], "rgbcw")

    async def test_all_known_picker_capabilities_are_stable_before_reports(self):
        for picker in (
            "",
            "rgb",
            "diy",
            "diy2",
            "diyEaves",
            "diyStar",
            "diyString",
            "diyMusic",
        ):
            entity = light.LeproCloudLight(
                self.co, "lamp", {"type": 1, "_color_picker": picker}
            )
            before = entity.supported_color_modes
            self.co.states["lamp"] = {"d4": 0, "d5": "000000000000"}
            self.assertEqual(before, entity.supported_color_modes)
            self.assertEqual(
                before,
                {light.ColorMode.BRIGHTNESS}
                if picker == ""
                else {light.ColorMode.HS, light.ColorMode.COLOR_TEMP}
                if picker in {"diyEaves", "diyString"}
                else {light.ColorMode.HS},
            )
            self.co.states.clear()
        entity = light.LeproCloudLight(
            self.co, "lamp", {"type": 1, "_color_picker": "rgbcw"}
        )
        self.assertEqual(
            entity.supported_color_modes,
            {light.ColorMode.HS, light.ColorMode.COLOR_TEMP},
        )

    async def test_initial_rest_failure_cancels_its_sibling_request(self):
        cancelled = []

        async def devices():
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(True)

        async def profile():
            await asyncio.sleep(0)
            raise client.LeproAuthError("fixture")

        self.co.api = SimpleNamespace(
            token="fixture",
            secret="fixture",
            async_profile=profile,
            async_devices=devices,
        )
        with self.assertRaises(client.LeproAuthError):
            await self.co.async_start()
        self.assertEqual(cancelled, [True])

    async def test_account_disable_and_unknown_actions_only_request_discovery(self):
        self.co.api.secret = "fixture-secret"
        for action in ("unknown", "disDevice"):
            self.co._on_message(
                self.broker,
                None,
                SimpleNamespace(
                    topic="le/fixture-secret/act/app/exe",
                    payload=json.dumps({"d": {"action": action}}).encode(),
                ),
            )
            if action == "disDevice":
                await asyncio.wait_for(self.co._refresh_requested.wait(), timeout=1)
            else:
                await asyncio.sleep(0)
            self.assertEqual(self.co._refresh_requested.is_set(), action == "disDevice")
        self.assertFalse(self.reauth)
        self.assertFalse(self.broker.messages)

    async def test_name_and_user_override_survive_registry_refresh(self):
        from custom_components.lepro_cloud.device import device_name

        self.assertEqual(device_name({"name": "Room_ABCD"}), "Room_ABCD")
        self.assertEqual(
            device_name({"name": "TB1_ABCD", "series": "TB1", "deviceSn": "ABCD"}),
            "TB1",
        )
        self.assertEqual(
            device_name({"name": "Room_ABCD", "friendlyName": "Girls room"}),
            "Girls room",
        )

    async def test_runtime_paho_satisfies_the_manifest_minimum(self):
        from importlib.metadata import version

        manifest = json.loads(
            (Path(client.__file__).parent / "manifest.json").read_text()
        )
        from packaging.requirements import Requirement

        requirement = Requirement(manifest["requirements"][0])
        self.assertIn(version("paho-mqtt"), requirement.specifier)

    async def test_partial_platform_forward_failure_unloads_already_added_entities(
        self,
    ):
        hass = await self._prepare_platforms()
        kwargs = {
            "domain": "lepro_cloud",
            "title": "Partial failure",
            "data": self.entry.data,
            "options": {},
            "source": "user",
            "unique_id": self.entry.unique_id,
            "version": 1,
            "minor_version": 1,
            "discovery_keys": MappingProxyType({}),
            "subentries_data": [],
        }
        entry = ConfigEntry(
            **{
                k: v
                for k, v in kwargs.items()
                if k in inspect.signature(ConfigEntry).parameters
            }
        )
        started = []

        async def start(co):
            co.devices = {
                "lamp": {"type": 1, "did": "lamp", "series": "B1", "name": "Audit lamp"}
            }
            co.connected = True
            co._fresh = {"lamp"}
            co.states = {"lamp": {"d1": 1, "online": 1}}
            started.append(co)

        real_forward = hass.config_entries.async_forward_entry_setups

        async def partial(entry, platforms):
            await real_forward(entry, ["light"])
            raise RuntimeError("fixture platform failure")

        with (
            patch.object(client.LeproCoordinator, "async_start", start),
            patch.object(
                hass.config_entries, "async_forward_entry_setups", side_effect=partial
            ),
            self.assertLogs("homeassistant.config_entries", level="ERROR"),
        ):
            await hass.config_entries.async_add(entry)
            await hass.async_block_till_done()
        self.assertEqual(len(started[0].listeners), 0)
        self.assertIsNone(started[0].client)
        self.assertFalse(started[0].connected)
        # HA Entity.async_remove deliberately retains registered unavailable
        # placeholders. No active entity listener or transport may survive.
        self.assertTrue(
            all(
                state.state == "unavailable"
                for state in hass.states.async_all()
                if state.entity_id.startswith("light.")
            )
        )

    async def test_connection_and_suback_are_applied_in_order_without_stale_success(
        self,
    ):
        self.co.connected = False
        self.co._on_connect(self.broker, None, None, 0, None)
        _confirm_subscriptions(self.co)
        self.assertFalse(self.co.connected)
        self.co._on_subscribe(self.broker, None, 1, [128], None)
        await self.hass.async_block_till_done()
        self.assertFalse(self.co.connected)

    async def test_queued_connection_callback_cannot_revive_a_replaced_client(self):
        self.co.connected = False
        self.co._on_connect(self.broker, None, None, 0, None)
        _confirm_subscriptions(self.co)
        self.co.client = Broker()
        await self.hass.async_block_till_done()
        self.assertFalse(self.co.connected)

    async def test_bulb_startup_query_adds_state_for_builtin_presets(self):
        for series in ("B1", "SE1"):
            self.broker.messages.clear()
            self.co.devices = {
                "123": {"did": "123", "type": 1, "series": series, "scenes": []}
            }
            self.co.effect_types = {series: "smartbulb"}
            self.co._on_connect(self.broker, None, None, 0, None)
            _confirm_subscriptions(self.co)
            await self.hass.async_block_till_done()
            queries = [
                payload
                for topic, payload in self.broker.messages
                if topic.endswith("/get")
            ]
            self.assertEqual([query["d"] for query in queries], [
                ["online", "d1", "d2", "d3", "d4", "d5"],
                ["online", "d1", "d2", "d3", "d4", "d5"],
                ["d6"],
            ])

    async def test_initial_query_failure_marks_transport_unready(self):
        self.broker.publish = lambda *args, **kwargs: SimpleNamespace(rc=1)
        self.co.connected = False
        self.co._on_connect(self.broker, None, None, 0, None)
        _confirm_subscriptions(self.co)
        await self.hass.async_block_till_done()
        self.assertFalse(self.co.connected)
        self.assertTrue(self.co._refresh_requested.is_set())

    async def test_forced_logout_reauth_survives_an_already_failed_refresh_task(self):
        async def fail():
            raise RuntimeError("fixture")

        self.co._maintenance_task = asyncio.create_task(fail())
        await asyncio.sleep(0)
        await self.co._require_reauth()
        self.assertEqual(self.reauth, [True])
        self.assertIsNone(self.co.client)
        self.assertFalse(self.co.connected)

    async def test_cancelled_startup_stays_cancelled_when_worker_also_fails(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def executor(fn, *args):
            started.set()
            await release.wait()
            raise client.LeproMqttError("fixture")

        with (
            patch.object(self.hass, "async_add_executor_job", side_effect=executor),
            patch.object(self.co, "_stop_transport", new_callable=AsyncMock) as stop,
        ):
            task = asyncio.create_task(self.co._async_start_mqtt({}, {}))
            await started.wait()
            task.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            stop.assert_awaited_once()

    async def test_unload_during_reauth_cleanup_does_not_start_a_new_flow(self):
        started = asyncio.Event()
        release = asyncio.Event()
        original = self.co._stop_transport

        async def stop():
            started.set()
            await release.wait()
            await original()

        with patch.object(self.co, "_stop_transport", side_effect=stop):
            task = asyncio.create_task(self.co._require_reauth())
            await started.wait()
            self.co._stopping = True
            release.set()
            await task
        self.assertFalse(self.reauth)
        self.assertIsNone(self.co.client)

    async def test_one_denied_family_cannot_silently_remove_existing_devices(self):
        snapshot = {did: dict(device) for did, device in self.co.devices.items()}
        profile = {
            "mqtt": {"host": "broker", "port": 8883, "root": "root", "cert": "cert"}
        }
        self.co.api = SimpleNamespace(
            async_profile=AsyncMock(return_value=profile),
            async_devices=AsyncMock(
                side_effect=client.LeproResponseError("permission fixture")
            ),
            async_login=AsyncMock(),
        )
        with self.assertRaises(client.LeproResponseError):
            await self.co._refresh_session()
        self.assertEqual(self.co.devices, snapshot)
        self.co.api.async_login.assert_not_called()
        self.assertFalse(self.broker.messages)

    async def test_home_assistant_brands_api_serves_the_packaged_icon_without_cdn(self):
        from homeassistant.components.brands import BrandsIntegrationView
        from homeassistant.components.http import KEY_AUTHENTICATED

        loader.async_setup(self.hass)
        view = BrandsIntegrationView(self.hass)

        class Request(dict):
            def __init__(self, *args):
                super().__init__(*args)
                self.query = {}
                self.headers = {}

        request = Request({KEY_AUTHENTICATED: True})
        self.hass.data["brands"] = []
        with patch.object(
            view,
            "_fetch_and_cache",
            new_callable=AsyncMock,
            side_effect=AssertionError("Packaged icon must not use the CDN"),
        ):
            response = await view.get(request, "lepro_cloud", "icon.png")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "image/png")
        self.assertEqual(
            response.body,
            (Path(client.__file__).parent / "brand/icon.png").read_bytes(),
        )

    async def test_remote_effect_override_does_not_fall_back_to_old_bulb_presets(self):
        self.co.effect_types = {"B1": ""}
        entity = light.LeproCloudLight(
            self.co, "lamp", {"type": 1, "series": "B1", "scenes": []}
        )
        self.assertIsNone(entity.effect_list)

    async def test_http_401_is_auth_failure_even_with_non_json_body(self):
        for body in ({}, ValueError("not JSON")):
            api = client.LeproApi.__new__(client.LeproApi)
            api._host = "invalid"
            api.token = None
            parser = (
                AsyncMock(side_effect=body)
                if isinstance(body, Exception)
                else AsyncMock(return_value=body)
            )
            api._session = SimpleNamespace(
                request=AsyncMock(return_value=SimpleNamespace(status=401, json=parser))
            )
            with self.assertRaises(client.LeproAuthError):
                await api._request("GET", "/user/profile")

    async def test_brightness_mode_is_not_inferred_from_ha_display_color_mode(self):
        for picker in ("rgb", "diy2", "rgbcw"):
            entity = light.LeproCloudLight(
                self.co, "lamp", {"type": 1, "series": "STV1", "_color_picker": picker}
            )
            entity.hass = self.hass
            for mode, dp in ((0, "d3"), (1, "d5"), (2, "d52"), (3, "d52"), (5, "d52")):
                self.co.states["lamp"] = {
                    "d1": 1,
                    "d2": mode,
                    "d3": 500,
                    "d4": 500,
                    "d5": "007803E801F4",
                    "d52": 500,
                }
                await entity.async_turn_on(brightness=128)
                values = self.broker.messages[-1][1]["d"]
                with self.subTest(picker=picker, mode=mode):
                    native_rgb = picker in {"rgb", "diy2"} and mode in {0, 1}
                    self.assertEqual(values["d2"], 2 if native_rgb else mode)
                    self.assertIn("d52" if native_rgb else dp, values)

    async def test_apk_negative_auth_codes_and_non_auth_failures(self):
        for code in (-202, -203, -204, -205, -900, -904, -905, -100):
            api = client.LeproApi.__new__(client.LeproApi)
            api._host = "invalid"
            api.token = None
            response = SimpleNamespace(
                status=400,
                json=AsyncMock(
                    return_value={"code": code, "data": {}, "msg": "fixture"}
                ),
            )
            api._session = SimpleNamespace(request=AsyncMock(return_value=response))
            expected = (
                client.LeproAuthError
                if code in (-202, -203, -204, -205, -900)
                else client.LeproResponseError
            )
            with self.subTest(code=code), self.assertRaises(expected):
                await api._request("POST", "/user/login", {})

    async def test_region_migration_is_bounded_and_allowlisted(self):
        api = client.LeproApi.__new__(client.LeproApi)
        api._host = "old.invalid"
        api.token = None

        def response(data):
            return SimpleNamespace(status=200, json=AsyncMock(return_value=data))

        api._session = SimpleNamespace(
            request=AsyncMock(
                side_effect=[
                    response(
                        {"code": -100, "data": {"apiHost": "api-eu-iot.lepro.com"}}
                    ),
                    response({"code": 0, "data": {"ok": True}}),
                ]
            )
        )
        self.assertEqual(await api._request("GET", "/user/profile"), {"ok": True})
        self.assertEqual(api._host, "api-eu-iot.lepro.com")
        self.assertEqual(api._session.request.await_count, 2)

    async def test_shared_and_owned_discovery_keeps_owner_family_and_favorites(self):
        api = client.LeproApi.__new__(client.LeproApi)
        api._request = AsyncMock(
            side_effect=[
                {"list": [{"fid": "receiving"}, {"fid": "owned"}]},
                {
                    "list": [
                        {
                            "did": "shared",
                            "fid": "owner",
                            "deviceSource": 1,
                            "scenes": [{"cid": 1, "name": "Favorite"}],
                        }
                    ]
                },
                {"list": [{"did": "owned", "scenes": []}]},
            ]
        )
        devices = await api.async_devices()
        self.assertEqual(devices[0]["fid"], "owner")
        self.assertEqual(devices[0]["scenes"][0]["name"], "Favorite")
        self.assertEqual(devices[1]["fid"], "owned")
        self.assertEqual(api._request.await_count, 3)

    async def test_family_and_scene_sources_reconcile_by_identity(self):
        self.assertEqual(
            merge_scenes(
                [{"cid": 1, "name": "Old"}, {"cid": 2, "name": "Embedded"}],
                [{"cid": 1, "name": "Edited"}],
            ),
            [{"cid": 1, "name": "Edited"}, {"cid": 2, "name": "Embedded"}],
        )
        scene = {
            "smartbulb": {"dp": "d6", "res": BULB_PRESETS["Gradient"]},
            "floorlight": {"dp": "d50", "res": "wrong"},
            "neonlight": {"dp": "d50", "res": "right"},
        }
        self.assertEqual(selected_effect(scene, "smartbulb")[0], "d6")
        self.assertEqual(selected_effect(scene, "striplight"), ("d50", "right"))
        self.assertIsNone(selected_effect(scene, "earthlight"))
        self.assertIsNone(selected_effect(scene, "unknown"))

    async def test_scene_pagination_exceeds_old_hundred_page_cap(self):
        async def page(device, cursor=0):
            return [{"cid": cursor + 1}] if cursor < 102 else []

        self.co.api = SimpleNamespace(async_device_scenes=page)
        scenes = await self.co._async_device_scenes({"did": "lamp", "fid": "owner"})
        self.assertEqual(len(scenes), 102)

    async def test_partial_reports_and_explicit_offline_precedence(self):
        for data in (
            {"d1": 1},
            {"d102": 1},
            {"d2": 0, "d3": 500},
            {"d50": "pattern"},
            {"d52": 500},
        ):
            with self.subTest(data=data):
                self.co.states.clear()
                await self.report("lamp", data)
                self.assertEqual(self.co.states["lamp"]["online"], 1)
        await self.report("lamp", {"online": 0, "d52": 500})
        self.assertFalse(self.co.device_available("lamp"))
        await self.report("lamp", {"online": [], "d1": 1})
        self.assertFalse(self.co.device_available("lamp"))
        self.assertFalse(any(t.endswith("/set") for t, _ in self.broker.messages))

    async def test_reconnect_requires_fresh_device_state(self):
        await self.report("lamp", {"online": 1, "d1": 1})
        self.assertTrue(self.co.device_available("lamp"))
        self.co._on_connect(self.broker, None, None, 0, None)
        _confirm_subscriptions(self.co)
        await asyncio.sleep(0)
        self.assertFalse(self.co.device_available("lamp"))
        await self.report("lamp", {"d1": 1})
        self.assertTrue(self.co.device_available("lamp"))

    async def test_eleven_devices_subscribe_and_only_get_on_startup(self):
        self.co.devices = {
            str(i): {"did": str(i), "type": 1, "series": "B1"} for i in range(11)
        }
        self.co.api.secret = "fixture-secret"
        self.co._on_connect(self.broker, None, None, 0, None)
        _confirm_subscriptions(self.co)
        await asyncio.sleep(0)
        self.assertEqual(len(self.broker.messages), 33)
        self.assertEqual(len(self.broker.subscriptions), 45)
        self.assertIn("le/fixture-secret/act/app/exe", self.broker.subscriptions)
        self.assertTrue(all(t.endswith("/get") for t, _ in self.broker.messages))

    async def test_command_queue_acceptance_does_not_fabricate_state(self):
        await self.hass.async_add_executor_job(self.co.command, "plug", {"d1": 1})
        await asyncio.sleep(0)
        self.assertNotIn("plug", self.co.states)
        identifier = self.broker.messages[-1][1]["id"]
        await self.report("lamp", None, suffix="setr", id=identifier, c=0)
        self.assertIn(identifier, self.co._pending_commands)
        await self.report("plug", None, suffix="setr", id=identifier, c=1)
        self.assertNotIn(identifier, self.co._pending_commands)
        self.assertNotIn("plug", self.co.states)
        self.assertEqual(self.broker.messages[-1][0], "le/plug/prp/get")
        await self.report("plug", {"d1": 1})
        self.assertEqual(self.co.states["plug"]["d1"], 1)

    async def test_command_timeout_only_queries_and_cleanup_cancels_timers(self):
        await self.hass.async_add_executor_job(self.co.command, "plug", {"d1": 0})
        await asyncio.sleep(0)
        identifier = self.broker.messages[-1][1]["id"]
        self.co._expire_command(identifier)
        self.assertEqual(self.broker.messages[-1][0], "le/plug/prp/get")
        self.assertTrue(self.co._command_timers)
        await self.co.async_stop()
        self.assertFalse(self.co._command_timers)
        self.assertFalse(self.co._pending_commands)

    async def test_account_action_requires_matching_secret_and_logout_reauths_once(
        self,
    ):
        self.co.api.secret = "fixture-secret"
        for secret in ("wrong", "fixture-secret", "fixture-secret"):
            self.co._on_message(
                self.broker,
                None,
                SimpleNamespace(
                    topic=f"le/{secret}/act/app/exe",
                    payload=b'{"d":{"action":"logout"}}',
                ),
            )
            await self.hass.async_block_till_done()
        self.assertEqual(self.reauth, [True])
        self.assertFalse(self.co.connected)
        self.assertEqual(self.broker.stopped, ["disconnect", "loop_stop"])

    async def test_recovery_never_relogs_in_on_revoked_credentials(self):
        self.co.api = SimpleNamespace(
            async_profile=AsyncMock(side_effect=client.LeproAuthError()),
            async_login=AsyncMock(),
        )
        with self.assertRaises(client.LeproAuthError):
            await self.co._refresh_session()
        self.co.api.async_login.assert_not_called()
        await self.co._require_reauth()
        self.assertEqual(self.reauth, [True])

    async def test_changed_certificate_content_restarts_even_with_same_profile_urls(
        self,
    ):
        profile = {
            "mqtt": {
                "host": "broker",
                "port": 8883,
                "root": "same-root",
                "cert": "same-cert",
            }
        }
        self.co.api = SimpleNamespace(
            async_profile=AsyncMock(return_value=profile),
            async_devices=AsyncMock(return_value=list(self.co.devices.values())),
            secret="fixture",
        )
        self.co._load_product_configs = AsyncMock(return_value=False)
        self.co._load_device_scenes = AsyncMock()
        self.co._resolve_certs = AsyncMock(
            return_value={"root": "new", "cert": "new", "key": "key"}
        )
        self.co._async_start_mqtt = AsyncMock()
        with patch.object(client, "load_mqtt_private_key", return_value="key"):
            await self.co._refresh_session()
        self.co._async_start_mqtt.assert_awaited_once()
        self.assertEqual(self.broker.stopped, ["disconnect", "loop_stop"])

    async def test_stop_finishes_cleanup_when_disconnect_fails(self):
        self.broker.disconnect = lambda: (_ for _ in ()).throw(OSError("fixture"))
        cleanup = SimpleNamespace(cleanup=lambda: self.broker.stopped.append("cleanup"))
        self.co.tmp = cleanup
        await self.co.async_stop()
        self.assertEqual(self.broker.stopped, ["loop_stop", "cleanup"])
        self.assertIsNone(self.co.client)
        self.assertIsNone(self.co.tmp)

    async def test_d6_white_and_color_units_preserve_timing_and_other_fields(self):
        header = "0100320064"
        color = "01" + "0078" + "03E8" + "03E8" + "0000" + "0000"
        white = "02" + "0000" + "0000" + "0000" + "03E8" + "01F4"
        rewritten = scene_brightness(header + color + white, 500)
        self.assertEqual(
            rewritten, header + "01007803E801F400000000" + "0200000000000001F401F4"
        )
        with self.assertRaises(ValueError):
            scene_brightness("0001", 500)

    async def test_apk_brightness_ranges_and_firmware_compensation(self):
        self.assertEqual(ha_to_lepro_brightness(0), 10)
        self.assertEqual(ha_to_lepro_brightness(0, effect=True), 100)
        self.assertEqual(
            ha_to_lepro_brightness(255, series="S1-10", firmware="2.0.16"), 890
        )
        self.assertEqual(
            ha_to_lepro_brightness(255, series="S1-10", firmware="2.0.17"), 1000
        )

    async def test_brightness_preserves_all_work_modes_with_cached_color(self):
        for mode in (0, 1, 2, 3, 5):
            self.co.states["lamp"] = {
                "d1": 1,
                "d2": mode,
                "d3": 500,
                "d4": 500,
                "d5": "007803E801F4",
                "d52": 500,
            }
            entity = light.LeproCloudLight(
                self.co, "lamp", {"type": 1, "series": "STV1"}
            )
            entity.hass = self.hass
            await entity.async_turn_on(brightness=128)
            values = self.broker.messages[-1][1]["d"]
            with self.subTest(mode=mode):
                self.assertEqual(values["d2"], 2 if mode in {0, 1} else mode)
                self.assertIn("d52", values)
                self.assertEqual(self.co.states["lamp"]["d2"], mode)

    async def test_p1_writer_values_and_no_optimistic_confirmation(self):
        device = {"type": 2, "series": "P1"}
        for cls, dp, enabled, disabled in (
            (switch.LeproCloudPlugPowerMemorySwitch, "d100", 2, 0),
            (switch.LeproCloudPlugLockSwitch, "d102", 1, 0),
            (
                switch.LeproCloudPlugIndicatorLightSwitch,
                "d101",
                "100000000",
                "000000000",
            ),
        ):
            entity = cls(self.co, "plug", device)
            entity.hass = self.hass
            await entity.async_turn_on()
            self.assertEqual(self.broker.messages[-1][1]["d"], {dp: enabled})
            self.assertIsNone(entity.is_on)
            await self.report("plug", {dp: enabled, "online": 1})
            self.assertTrue(entity.is_on)
            await entity.async_turn_off()
            self.assertEqual(self.broker.messages[-1][1]["d"], {dp: disabled})

    async def test_ble_only_filter_and_packaged_catalog(self):
        self.assertFalse(is_supported_device({"type": 1, "control": 1}))
        self.assertTrue(is_supported_device({"type": 1, "control": 2}))
        self.assertTrue(is_supported_device({"type": 2, "control": 3}))
        for control in (6, 7):
            self.assertTrue(is_supported_device({"type": 1, "control": control}))
        for control in (4, 5):
            self.assertFalse(is_supported_device({"type": 1, "control": control}))
        self.assertEqual(len(PRODUCT_CONFIGS), 70)
        for value in BULB_PRESETS.values():
            scene_brightness(value, 100)

    async def test_s1_length_only_getr_matches_apk_online_without_inventing_power(self):
        for series in ("S1-5", "S1-30"):
            for power in (None, 0, 1):
                with self.subTest(series=series, power=power):
                    self.co.devices = {"123": {"did": "123", "series": series, "type": 1}}
                    self.co.states = {"123": {} if power is None else {"d1": power}}
                    self.co._fresh.clear()
                    before = len(self.broker.messages)
                    for _ in range(3):
                        await self.report("123", {"d53": 30}, suffix="getr")
                    entity = light.LeproCloudLight(self.co, "123", self.co.devices["123"])
                    self.assertFalse(entity.available)
                    self.assertEqual(self.co.states["123"]["d53"], 30)
                    self.assertIs(entity.is_on, None if power is None else bool(power))
                    self.assertGreater(len(self.broker.messages), before)

    async def test_diagnostics_excludes_account_identity_and_secrets(self):
        self.entry.runtime_data = self.co
        self.co.devices["lamp"].update(
            name="Private room", mac="private-mac", token="private-token"
        )
        self.co.states["lamp"] = {"d1": 1, "secret": "private-secret"}
        result = await diagnostics.async_get_config_entry_diagnostics(
            self.hass, self.entry
        )
        text = json.dumps(result)
        for value in (
            "Private room",
            "private-mac",
            "private-token",
            "private-secret",
            "audit@example",
            "unused",
        ):
            self.assertNotIn(value, text)
        self.assertEqual(result["devices"][0]["datapoints"], ["d1"])

    async def _prepare_platforms(self):
        hass = self.hass
        from homeassistant.helpers import frame

        frame.async_setup(hass)
        loader.async_setup(hass)
        hass.config.components.add("persistent_notification")
        hass.config_entries = ConfigEntries(hass, {})
        await hass.config_entries.async_initialize()
        if hasattr(device_registry, "async_setup"):
            device_registry.async_setup(hass)
        await device_registry.async_load(hass)
        await area_registry.async_load(hass)
        await entity_registry.async_load(hass)
        await async_setup_component(hass, "homeassistant", {})
        return hass

    async def test_s1_core_light_service_does_not_send_to_unavailable_entity(self):
        from homeassistant.exceptions import HomeAssistantError

        hass = await self._prepare_platforms()
        kwargs = {
            "domain": "lepro_cloud", "title": "Audit", "data": self.entry.data,
            "options": {}, "source": "user", "unique_id": self.entry.unique_id,
            "version": 1, "minor_version": 1, "discovery_keys": MappingProxyType({}),
            "subentries_data": [],
        }
        entry = ConfigEntry(**{k: v for k, v in kwargs.items() if k in inspect.signature(ConfigEntry).parameters})

        class ReceiptBroker(Broker):
            def publish(self, topic, payload, qos=0):
                super().publish(topic, payload, qos)
                return SimpleNamespace(rc=0, mid=len(self.messages))

        async def start(co):
            co.devices = {"123": {"did": "123", "type": 1, "series": "S1-30", "_color_picker": "diy2", "name": "Audit Strip"}}
            co.client = ReceiptBroker()
            co.connected = True
            co._fresh.clear()
            co.states.clear()

        with patch.object(client.LeproCoordinator, "async_start", start):
            await hass.config_entries.async_add(entry)
            await hass.async_block_till_done()
            co = entry.runtime_data
            registry = entity_registry.async_get(hass)
            entity_id = next(e.entity_id for e in registry.entities.values() if e.config_entry_id == entry.entry_id and e.domain == "light")
            self.assertEqual(hass.states.get(entity_id).state, "unavailable")
            try:
                await hass.services.async_call("light", "turn_on", {"entity_id": entity_id}, blocking=True)
            except HomeAssistantError:
                pass
            self.assertFalse(co.client.messages)
            co._on_message(co.client, None, SimpleNamespace(topic="le/123/prp/getr", payload=b'{"d":{"d53":30}}'))
            await hass.async_block_till_done()
            self.assertEqual(hass.states.get(entity_id).state, "unavailable")
            self.assertNotIn("d1", co.states["123"])
            co._on_message(co.client, None, SimpleNamespace(topic="le/123/prp/getr", payload=b'{"d":{"d1":0}}'))
            await hass.async_block_till_done()
            self.assertEqual(hass.states.get(entity_id).state, "off")
            await hass.services.async_call("light", "turn_on", {"entity_id": entity_id}, blocking=True)
            self.assertEqual(co.client.messages[-1][1]["d"], {"d1": 1})
            self.assertEqual(hass.states.get(entity_id).state, "off")
            co._on_message(co.client, None, SimpleNamespace(topic="le/123/prp/rpt", payload=b'{"d":{"d1":0}}'))
            await hass.async_block_till_done()
            self.assertEqual(hass.states.get(entity_id).state, "off")
            await hass.services.async_call("light", "turn_on", {"entity_id": entity_id}, blocking=True)
            self.assertEqual(co.client.messages[-1][1]["d"], {"d1": 1})
            self.assertEqual(hass.states.get(entity_id).state, "off")
            await hass.config_entries.async_unload(entry.entry_id)

    async def test_real_platform_setup_unload_reload_and_registry_cleanup(self):
        hass = await self._prepare_platforms()
        kwargs = {
            "domain": "lepro_cloud",
            "title": "Audit",
            "data": self.entry.data,
            "options": {},
            "source": "user",
            "unique_id": self.entry.unique_id,
            "version": 1,
            "minor_version": 1,
            "discovery_keys": MappingProxyType({}),
            "subentries_data": [],
        }
        kwargs = {
            k: v
            for k, v in kwargs.items()
            if k in inspect.signature(ConfigEntry).parameters
        }
        entry = ConfigEntry(**kwargs)
        devices = {
            "p1": {"did": "p1", "type": 2, "series": "P1", "name": "Audit Plug"},
            "tb1": {"did": "tb1", "type": 1, "series": "TB1", "name": "Audit Lamp", "_color_picker": "diyStar"},
            "stv": {"did": "stv", "type": 1, "series": "STV1", "name": "Audit TV"},
        }

        async def start(co):
            co.devices = {did: dict(value) for did, value in devices.items()}
            co.client = Broker()
            co.connected = True
            co._fresh = set(devices)
            co.states = {did: {"d1": 1, "online": 1} for did in devices}

        with patch.object(client.LeproCoordinator, "async_start", start):
            await hass.config_entries.async_add(entry)
            await hass.async_block_till_done()
            co = entry.runtime_data
            self.assertEqual(len(co.listeners), 12)
            registry = entity_registry.async_get(hass)
            self.assertEqual(
                len(
                    entity_registry.async_entries_for_config_entry(
                        registry, entry.entry_id
                    )
                ),
                15,
            )
            sync = registry.async_get_entity_id(
                "button", "lepro_cloud", "lepro_cloud_stv_screen_sync"
            )
            self.assertIsNotNone(sync)
            await hass.services.async_call(
                "button", "press", {"entity_id": sync}, blocking=True
            )
            self.assertEqual(co.client.messages[-1][1]["d"], {"d2": 5})
            device_reg = device_registry.async_get(hass)
            getter = getattr(device_reg, "async_get_device_by_identifier", None)
            if getter is None:
                lamp = device_reg.async_get_device(identifiers={("lepro_cloud", "tb1")})
            else:
                args = (
                    {"config_entry_id": entry.entry_id}
                    if "config_entry_id" in inspect.signature(getter).parameters
                    else {}
                )
                lamp = getter(("lepro_cloud", "tb1"), **args)
            device_reg.async_update_device(lamp.id, name_by_user="User's room")
            self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))
            self.assertEqual(len(co.listeners), 0)
            devices.pop("p1")
            devices["tb1"]["name"] = "Renamed_ABCD"
            self.assertTrue(await hass.config_entries.async_setup(entry.entry_id))
            await hass.async_block_till_done()
            self.assertEqual(len(entry.runtime_data.listeners), 7)
            getter = getattr(device_reg, "async_get_device_by_identifier", None)
            if getter is None:
                lamp = device_reg.async_get_device(identifiers={("lepro_cloud", "tb1")})
            else:
                args = (
                    {"config_entry_id": entry.entry_id}
                    if "config_entry_id" in inspect.signature(getter).parameters
                    else {}
                )
                lamp = getter(("lepro_cloud", "tb1"), **args)
            self.assertEqual(lamp.name, "Renamed_ABCD")
            self.assertEqual(lamp.name_by_user, "User's room")
            self.assertEqual(
                len(
                    entity_registry.async_entries_for_config_entry(
                        registry, entry.entry_id
                    )
                ),
                10,
            )
            self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))


if __name__ == "__main__":
    unittest.main(verbosity=2)

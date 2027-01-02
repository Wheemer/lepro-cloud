"""Lepro Cloud REST API and MQTT transport."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import ssl
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urljoin, urlsplit, urlunsplit

import paho.mqtt.client as mqtt
from aiohttp import ClientError
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .capabilities import resolved_picker, uses_native_rgb
from .catalog import PRODUCT_CONFIGS
from .const import (
    APP_NAME,
    APP_VERSION,
    DEFAULT_LANGUAGE,
    DOMAIN,
    REGION_DISCOVERY_HOST,
    REGIONS,
)
from .device import (
    device_name,
    is_light,
    is_supported_device,
    preserve_device_name,
    product_series,
)
from .log_helpers import (
    device_details,
    device_index,
    error_details,
    log_failure,
    rest_operation,
    safe_code,
    safe_region,
    state_fields,
)
from .mqtt_key import MqttKeyError, load_mqtt_private_key
from .mqtt_pool import DEVICES_PER_CONNECTION, MqttDevicePool
from .patterns import supports_effect_capture
from .protocol import (
    DP_ONLINE,
    DP_RGBIC_BRIGHTNESS,
    DP_WORK_MODE,
    WORK_MODE_SCENE,
    infer_report,
    make_get_payload,
    make_set_payload,
    parse_wire_integer,
    pool_search_status_datapoints,
    state_datapoints_for_series,
    subscription_topics,
    topic_get,
    topic_online_probe,
    topic_set,
)
from .scenes import EFFECT_FAMILIES, effect_family, merge_scenes, selected_effect

_LOGGER = logging.getLogger(__name__)
# MqttConnectionPool.completeConnection waits 100 ms, then searchStatus.
S1_STARTUP_READ_STAGGER = 1.5
S1_POWER_RETRY_INTERVAL = 40
S1_POWER_RETRY_MAX = 4
# subscribe() itself waits 200 ms before the four reply topics.
POOL_SEARCH_STATUS_DELAY = 0.1
POOL_SUBSCRIBE_DELAY = 0.2


def _mqtt_payload(payload: Mapping[str, Any]) -> str:
    """Serialize MQTT JSON the way the APK JSONObject writer does."""
    return json.dumps(payload, separators=(",", ":"))


REQUEST_TIMEOUT = 20
SCENE_PAGE_BUDGET = 120
MQTT_KEEPALIVE = 20
# MqttConnection sets ConTimeout to 10 seconds.
MQTT_CONNECT_TIMEOUT = 10
# Paho Java reconnect starts at 1 s. MqttConnection caps it at 30000 ms.
MQTT_RECONNECT_MIN_DELAY = 1
MQTT_RECONNECT_MAX_DELAY = 30


class LeproError(Exception):
    """Base error with safe, structured request diagnostics."""

    def __init__(
        self,
        message: str = "",
        *,
        code: int | None = None,
        http_status: int | None = None,
        region: str | None = None,
        reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.region = region
        self.reason = reason


class LeproAuthError(LeproError):
    """Authentication failed."""


class LeproApiError(LeproError):
    """Lepro cloud API request failed."""


class LeproResponseError(LeproApiError):
    """Lepro cloud returned an application-level error."""

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        http_status: int | None = None,
        region: str | None = None,
        reason: str | None = None,
    ) -> None:
        super().__init__(
            message, code=code, http_status=http_status, region=region, reason=reason
        )


class LeproMqttError(LeproError):
    """Lepro MQTT setup or publishing failed."""


def _now_seconds() -> int:
    return int(time.time())


def _mqtt_callback(callback: Callable[..., None]) -> Callable[..., None]:
    """Remove the secret-bearing Paho thread name before any callback logs."""

    def wrapped(*args: Any) -> None:
        thread = threading.current_thread()
        if thread.name.startswith("paho-mqtt-client-lepro-app-"):
            thread.name = "lepro-mqtt"
        callback(*args)

    return wrapped


def _persistent_mac(account: str) -> str:
    """Return a stable, locally-administered device address for an account."""
    digest = hashlib.sha256(account.strip().lower().encode()).hexdigest()
    return f"02:{digest[0:2]}:{digest[2:4]}:{digest[4:6]}:{digest[6:8]}:{digest[8:10]}"


class LeproApi:
    """Minimal Lepro Cloud API client."""

    def __init__(
        self, hass: HomeAssistant, region: str | None = None, *, host: str | None = None
    ) -> None:
        self._hass = hass
        self._session = async_get_clientsession(hass)
        self._host = host or REGIONS[region]
        self.token: str | None = None
        self.uid: str | None = None
        self.secret: str | None = None

    @classmethod
    async def async_resolve_region(cls, hass: HomeAssistant, username: str) -> str:
        """Resolve the account's regional API host using Lepro's bootstrap API."""
        bootstrap = cls(hass, host=REGION_DISCOVERY_HOST)
        region_info = await bootstrap._request(
            "POST",
            "/user/region",
            {"account": username, "timestamp": str(_now_seconds())},
        )
        api_host = str(region_info.get("apiHost") or "")
        for region, host in REGIONS.items():
            if host == api_host:
                return region
        raise LeproResponseError(
            "Lepro returned an unknown account region",
            code=0,
            region=bootstrap.region,
            http_status=getattr(bootstrap, "_last_http_status", None),
            reason="unknown_region",
        )

    @property
    def region(self) -> str:
        """Identify the actual allowlisted destination without logging a URL."""
        return next(
            (region for region, host in REGIONS.items() if host == self._host),
            "bootstrap" if self._host == REGION_DISCOVERY_HOST else "unknown",
        )

    def _headers(self, *, scene_list: bool = False) -> dict[str, str]:
        version = "1.0.9.270" if scene_list else APP_VERSION
        headers = {
            "App-Name": APP_NAME,
            "App-Version": version,
            "Platform": "2",
            "Language": DEFAULT_LANGUAGE,
            "Slanguage": DEFAULT_LANGUAGE,
            "Timestamp": str(_now_seconds()),
            "User-Agent": f"LE/{APP_VERSION} (Home Assistant)",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
            if not scene_list:
                headers["token"] = self.token
        if scene_list:
            # Use a fixed Android profile for catalogue reads. None of these
            # values identify the phone that owns the Lepro account.
            model = "google/panther/Pixel 7/14"
            headers.update(
                {
                    "Device-Model": model,
                    "Device-System": "14",
                    "GMT": "+0",
                    "Screen-Size": "1080*2400",
                    "User-Agent": f"LE/{version} (Android; {model}; OkHttp/4.2.1)",
                }
            )
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        data: Mapping[str, Any] | None = None,
        *,
        _redirected: bool = False,
        json_body: bool = False,
    ) -> dict[str, Any]:
        try:
            return await self._request_impl(
                method,
                path,
                data,
                _redirected=_redirected,
                json_body=json_body,
            )
        except LeproError as err:
            if not _redirected:
                _LOGGER.debug(
                    "Lepro REST request failed: operation=%s %s",
                    rest_operation(path),
                    error_details(err, region=self.region),
                )
            raise

    async def _request_impl(
        self,
        method: str,
        path: str,
        data: Mapping[str, Any] | None = None,
        *,
        _redirected: bool = False,
        json_body: bool = False,
    ) -> dict[str, Any]:
        url = f"https://{self._host}{path}"
        status = None
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                response = await self._session.request(
                    method,
                    url,
                    **({"json": data} if json_body else {"data": data}),
                    headers=self._headers(
                        scene_list=method == "GET"
                        and path.startswith(("/v3/scene/list/", "/v2/scene/list/"))
                    ),
                    allow_redirects=False,
                )
                status = response.status
                self._last_http_status = status
                if 300 <= status < 400:
                    raise LeproResponseError(
                        "Lepro returned an unexpected HTTP redirect",
                        http_status=status,
                        region=self.region,
                        reason="http_redirect_refused",
                    )
                try:
                    payload = await response.json(content_type=None)
                except ValueError:
                    if response.status == 401:
                        raise LeproAuthError(
                            "Lepro authentication expired",
                            http_status=401,
                            region=self.region,
                            reason="http_unauthorized",
                        ) from None
                    raise
                if response.status == 401:
                    raise LeproAuthError(
                        "Lepro authentication expired",
                        code=parse_wire_integer(payload.get("code"))
                        if isinstance(payload, dict)
                        else None,
                        http_status=401,
                        region=self.region,
                    )
        except TimeoutError:
            raise LeproApiError(
                "Timed out connecting to Lepro Cloud",
                region=self.region,
                http_status=status,
                reason="timeout",
            ) from None
        except (ClientError, OSError, ValueError) as err:
            raise LeproApiError(
                "Lepro Cloud is unavailable",
                region=self.region,
                http_status=status,
                reason="invalid_json"
                if isinstance(err, ValueError)
                else "network_error",
            ) from None

        if not isinstance(payload, dict):
            raise LeproApiError(
                "Lepro Cloud returned an invalid response",
                reason="invalid_response",
                region=self.region,
                http_status=status,
            )

        code = parse_wire_integer(payload.get("code"))
        if code is None:
            raise LeproResponseError(
                "Lepro response has no valid status code",
                reason="invalid_status_code",
                region=self.region,
                http_status=status,
            )
        if code == -100 and not _redirected:
            region = payload.get("data")
            host = region.get("apiHost") if isinstance(region, dict) else None
            if host not in REGIONS.values():
                raise LeproResponseError(
                    "Lepro returned an unknown account region",
                    reason="invalid_redirect",
                    code=code,
                    http_status=status,
                    region=self.region,
                )
            previous_region = self.region
            self._host = host
            _LOGGER.debug(
                "Lepro REST region redirect: operation=%s from_region=%s to_region=%s",
                rest_operation(path),
                previous_region,
                self.region,
            )
            return await self._request(
                method, path, data, _redirected=True, json_body=json_body
            )
        if code == -100:
            raise LeproResponseError(
                "Lepro account region redirect limit exceeded",
                code=code,
                http_status=status,
                region=self.region,
                reason="redirect_limit",
            )
        if response.status == 401 or code in (
            -202,
            -203,
            -204,
            -205,
            -900,
            401,
            1001,
            1002,
        ):
            raise LeproAuthError(
                "Lepro authentication expired or credentials were rejected",
                code=code,
                http_status=response.status,
                region=self.region,
            )
        if response.status >= 500:
            raise LeproApiError(
                "Lepro Cloud API error",
                reason="server_error",
                code=code,
                http_status=response.status,
                region=self.region,
            )
        if response.status >= 400 or code != 0:
            raise LeproResponseError(
                f"Lepro Cloud rejected the request (code {code})",
                code=code,
                http_status=response.status,
                region=self.region,
            )

        data_value = payload.get("data")
        if not isinstance(data_value, (dict, list)):
            raise LeproResponseError(
                "Lepro response has no valid data",
                reason="invalid_data",
                code=code,
                http_status=status,
                region=self.region,
            )
        return (
            data_value if isinstance(data_value, dict) else {"list": data_value or []}
        )

    async def async_login(self, username: str, password: str) -> None:
        """Authenticate with Lepro Cloud."""
        identity = _persistent_mac(username)
        if getattr(self, "_hass", None) is not None:
            from homeassistant.helpers.instance_id import async_get

            # Android's mac field is an installation identifier, not a NIC MAC.
            identity = hashlib.sha256(
                (await async_get(self._hass)).encode()
            ).hexdigest()[:16]
        login = await self._request(
            "POST",
            "/user/login",
            {
                "platform": "2",
                "account": username,
                "password": password,
                "mac": identity,
                "timestamp": str(_now_seconds()),
                "language": DEFAULT_LANGUAGE,
                "fcmToken": "",
            },
        )
        self.token = login.get("token")
        self.uid = login.get("uid")
        self.secret = login.get("secret")
        if not self.token or not self.secret:
            raise LeproAuthError("Lepro returned incomplete login credentials")

    async def async_profile(self) -> dict[str, Any]:
        """Fetch the user profile, including MQTT information."""
        return await self._request("GET", "/user/profile")

    async def async_devices(self) -> list[dict[str, Any]]:
        """Discover supported Wi-Fi lights and plugs across account families."""
        families = await self._request(
            "GET", f"/family/list/timestamp/{_now_seconds()}"
        )
        self.discovery_incomplete = False
        failure = None
        accessible = False
        devices: dict[str, dict[str, Any]] = {}
        family_list = _as_list(families)
        # RemoteRepository.deviceFamily stores the first returned home as
        # leproFid. The app's individual Favorites request uses that value.
        default_fid = family_list[0].get("fid") if family_list else None
        self.default_scene_family = str(default_fid) if default_fid else None
        for family_index, family in enumerate(family_list, 1):
            fid = family.get("fid")
            if not fid:
                continue
            try:
                result = await self._request(
                    "GET", f"/v3/device/list/fid/{fid}/timestamp/{_now_seconds()}"
                )
                family_devices = _as_list(result)
            except LeproApiError as err:
                failure = err
                self.discovery_incomplete = True
                log_failure(
                    _LOGGER,
                    logging.DEBUG,
                    "Lepro family discovery incomplete",
                    err,
                    family=family_index,
                )
                continue
            accessible = True
            for device in family_devices:
                did = device.get("did")
                if did:
                    # The app requests scenes in its selected family context,
                    # which can differ from a shared device's owning fid.
                    reported_fid = device.get("fid")
                    if reported_fid in (None, ""):
                        device["fid"] = fid
                    device["_family_ids"] = [str(fid)]
                    if isinstance(device.get("scenes"), list):
                        device["scenes"] = [
                            {**scene, "_family_id": str(fid)}
                            for scene in device["scenes"]
                            if isinstance(scene, dict)
                        ]
                    key = str(did)
                    if key in devices:
                        previous = devices[key]
                        scenes = merge_scenes(
                            previous.get("scenes", []), device.get("scenes", [])
                        )
                        # Family listings can repeat a device with a sparse
                        # record. Missing identity is not a type/series change.
                        update = dict(device)
                        update["_family_ids"] = list(
                            dict.fromkeys(
                                [
                                    *previous.get("_family_ids", []),
                                    *device["_family_ids"],
                                ]
                            )
                        )
                        if reported_fid in (None, "") and previous.get("fid"):
                            update.pop("fid", None)
                        for field in (
                            "type",
                            "deviceType",
                            "devType",
                            "series",
                            "proId",
                            "pid",
                            "control",
                        ):
                            if update.get(field) in (None, ""):
                                update.pop(field, None)
                        device = {**previous, **update, "scenes": scenes}
                    devices[key] = device
        if failure is not None and not accessible:
            raise failure
        return list(devices.values())

    async def async_shared_effect(self, did: str, code: str) -> dict[str, Any]:
        """Resolve a community share code for exactly one requested light."""
        query = urlencode({"code": code, "did": did, "platform": "app"})
        result = await self._request("POST", f"/leffect/use?{query}")
        targets = result.get("dvcs")
        if isinstance(targets, list):
            for target in targets:
                if isinstance(target, dict) and str(target.get("did")) == did:
                    return {"dp": target.get("dp"), "res": target.get("command")}
        raise LeproResponseError(
            "Lepro returned no shared effect for this light",
            reason="shared_effect_target_missing",
            region=self.region,
        )

    async def async_light_groups(self, fid: str) -> list[dict[str, Any]]:
        """Read the group catalog used by the APK's group screen."""
        result = await self._request(
            "GET", f"/v3/group/list/fid/{fid}/type/0/timestamp/{_now_seconds()}"
        )
        return _as_list(result)

    async def async_device_scenes(
        self, device: Mapping[str, Any], cursor: int = 0
    ) -> list[dict[str, Any]]:
        """Return the saved and supplied scenes for one device.

        This is the same per-device scene-list route used by the Android app.
        Scene payloads are intentionally returned unmodified: multipart RGBIC
        data is device-specific and must never be reconstructed by HA.
        """
        families = device.get("_family_ids")
        fid = (
            families[0]
            if isinstance(families, list) and families
            else device.get("fid")
        )
        gid = device.get("_scene_group_id")
        target = gid or device.get("did")
        scope = "gid" if gid else "did"
        if not fid or not target:
            raise LeproResponseError(
                "Lepro scene lookup is missing its home or target",
                reason="missing_scene_context",
                region=self.region,
            )
        result = await self._request(
            "GET",
            f"/v3/scene/list/fid/{quote(str(fid), safe='')}/{scope}/"
            f"{quote(str(target), safe='')}/cid/{cursor}/limit/6/"
            f"timestamp/{_now_seconds()}",
        )
        return self._scene_response(
            result,
            scope="group" if gid else "device",
            first_page=cursor == 0,
            target_context=device,
        )

    async def async_legacy_device_scenes(
        self, device: Mapping[str, Any]
    ) -> list[dict[str, Any]]:
        """Read the APK's unpaginated v2 list for a direct device lookup."""
        families = device.get("_family_ids")
        fid = (
            families[0]
            if isinstance(families, list) and families
            else device.get("fid")
        )
        did = device.get("did")
        if not fid or not did:
            raise LeproResponseError(
                "Lepro scene lookup is missing its home or target",
                reason="missing_scene_context",
                region=self.region,
            )
        result = await self._request(
            "GET",
            f"/v2/scene/list/fid/{quote(str(fid), safe='')}/did/"
            f"{quote(str(did), safe='')}/timestamp/{_now_seconds()}",
        )
        return self._scene_response(
            result, scope="device_v2", first_page=True, target_context=device
        )

    def _scene_response(
        self,
        result: Mapping[str, Any],
        *,
        scope: str,
        first_page: bool,
        target_context: Mapping[str, Any],
    ) -> list[dict[str, Any]]:
        raw = result.get("list")
        if not isinstance(raw, list):
            raise LeproResponseError(
                "Lepro scene response has no valid list",
                reason="invalid_scene_list",
                region=self.region,
            )
        scenes = [scene for scene in raw if isinstance(scene, dict)]
        _LOGGER.debug(
            "Lepro scene response: scope=%s first_page=%s returned=%d accepted=%d "
            "device=%s family=%s group=%s region=%s",
            scope,
            first_page,
            len(raw),
            len(scenes),
            target_context.get("_scene_device_index"),
            target_context.get("_scene_family_index"),
            target_context.get("_scene_group_index"),
            getattr(self, "region", None),
        )
        if raw and not scenes:
            raise LeproResponseError(
                "Lepro scene response contains no valid records",
                reason="invalid_scene_list",
                region=self.region,
            )
        return scenes

    async def async_product_configs(self) -> list[dict[str, Any]]:
        """Download the app's public product-to-effect mapping."""
        url = f"https://{self._host}/pub/resources/config.series.json"
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                response = await self._session.get(url, headers={}, allow_redirects=False)
                payload = await response.json(content_type=None)
        except (ClientError, OSError, TimeoutError, ValueError):
            raise LeproApiError(
                "Unable to download Lepro product configuration",
                region=self.region,
                reason="product_configuration_download",
            ) from None
        if response.status >= 300:
            raise LeproApiError("Unable to download Lepro product configuration")
        if not isinstance(payload, list):
            raise LeproApiError("Lepro product configuration is invalid")
        return [item for item in payload if isinstance(item, dict)]

    async def async_text(self, url: str) -> str:
        """Fetch PEMs over HTTPS from Lepro hosts; revalidate every redirect."""
        status = None
        destination_region = "unknown"
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                for hop in range(6):
                    parsed = urlsplit(url)
                    if hop == 0 and not parsed.scheme:
                        # Retrofit @Url accepts relative references against
                        # its API base URL. Keep the resulting request HTTPS.
                        url = (
                            urlunsplit(("https", parsed.netloc, parsed.path, parsed.query, parsed.fragment))
                            if parsed.netloc
                            else urljoin(f"https://{self._host}/", url)
                        )
                        parsed = urlsplit(url)
                    if (
                        parsed.scheme != "https"
                        or not _trusted_lepro_host(parsed.hostname)
                        or parsed.port not in (None, 443)
                        or parsed.username is not None
                        or parsed.password is not None
                        or parsed.fragment
                    ):
                        raise LeproApiError(
                            "Lepro certificate destination is not permitted",
                            reason="invalid_certificate_url",
                        )
                    if hop == 0:
                        # RemoteDataSource.download uses DeviceApi on the normal
                        # KotlinServiceGenerator. Its HttpBaseUrlInterceptor
                        # routes the initial @Url through the account API host.
                        # Validate the supplied reference first; redirects are
                        # then followed with origin-scoped credentials below.
                        if not _trusted_lepro_host(self._host):
                            raise LeproApiError(
                                "Lepro certificate account destination is not permitted",
                                reason="invalid_certificate_url",
                            )
                        url = urlunsplit(("https", self._host, parsed.path, parsed.query, ""))
                        parsed = urlsplit(url)
                    trusted = (
                        parsed.scheme == "https"
                        and parsed.hostname == self._host
                        and parsed.port in (None, 443)
                        and parsed.username is None
                        and parsed.password is None
                    )
                    destination_region = self.region if trusted else "unknown"
                    response = await self._session.get(
                        url,
                        headers=self._headers() if trusted else {},
                        allow_redirects=False,
                    )
                    status = response.status
                    if response.status in (301, 302, 303, 307, 308):
                        location = response.headers.get("Location")
                        response.release()
                        if not location:
                            raise LeproApiError(
                                "Lepro certificate redirect is invalid",
                                http_status=status,
                                region=destination_region,
                                reason="invalid_redirect",
                            )
                        url = urljoin(url, location)
                        if urlsplit(url).scheme not in ("http", "https"):
                            raise LeproApiError(
                                "Lepro certificate redirect is invalid",
                                http_status=status,
                                region=destination_region,
                                reason="invalid_redirect",
                            )
                        continue
                    if response.status >= 400:
                        raise LeproApiError(
                            "Lepro certificate download failed",
                            http_status=status,
                            region=destination_region,
                            reason="certificate_download",
                        )
                    return await response.text()
                raise LeproApiError(
                    "Lepro certificate redirect limit exceeded",
                    http_status=status,
                    region=destination_region,
                    reason="redirect_limit",
                )
        except (ClientError, OSError, TimeoutError, ValueError):
            raise LeproApiError(
                "Unable to download Lepro MQTT certificate",
                http_status=status,
                region=destination_region,
                reason="certificate_download",
            ) from None


_PENDING_APIS = f"{DOMAIN}_pending_apis"


def cache_authenticated_api(
    hass: HomeAssistant, account_id: str, api: LeproApi, *, replace: bool = True
) -> None:
    """Keep a just-authenticated API session for the first entry setup."""
    pending = hass.data.setdefault(_PENDING_APIS, {})
    if replace:
        pending[account_id] = api
    else:
        pending.setdefault(account_id, api)


def take_authenticated_api(hass: HomeAssistant, account_id: str) -> LeproApi | None:
    """Consume a config-flow API session, if this is its first entry setup."""
    return hass.data.get(_PENDING_APIS, {}).pop(account_id, None)


def _as_list(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    value = payload.get("list", payload)
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise LeproResponseError("Lepro returned an invalid list")
    return value


class LeproCoordinator:
    """Coordinates Lepro REST discovery and MQTT state for one config entry."""

    def __init__(
        self, hass: HomeAssistant, entry: Any, api: LeproApi | None = None
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.api = api or LeproApi(hass, entry.data["region"])
        self.devices: dict[str, dict[str, Any]] = {}
        self.effect_types: dict[str, str] = {}
        self.states: dict[str, dict[str, Any]] = {}
        self.capture_reports: dict[str, tuple[str, int]] = {}
        self._capture_queries: dict[tuple[str, int], dict[str, Any]] = {}
        self._capture_untagged: dict[str, dict[str, Any]] = {}
        self.listeners: set[Callable[[str], None]] = set()
        self.client: mqtt.Client | None = None
        self.tmp: tempfile.TemporaryDirectory[str] | None = None
        self.connected = False
        self._stopping = False
        self._maintenance_task: asyncio.Task[None] | None = None
        self._refresh_requested = asyncio.Event()
        self._profile_signature = ""
        self._mqtt_secret: str | None = None
        self._last_refresh = 0.0
        self._scene_cache: dict[str, list[dict[str, Any]]] = {}
        self._family_scene_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._reauth_requested = False
        self._fresh: set[str] = set()
        self._last_report_at: dict[str, float] = {}
        self._last_health_query_at: dict[str, float] = {}
        self._subscription_devices: dict[int, str] = {}
        self._pending_device_subscriptions: dict[str, set[int]] = {}
        self._pending_commands: dict[int, tuple[str, float]] = {}
        self._command_lock = threading.Lock()
        self._command_timers: set[asyncio.TimerHandle] = set()
        self._initial_state_timer: asyncio.TimerHandle | None = None
        self._state_query_retries = 0
        self._property_messages = 0
        self._accepted_reports = 0
        self._rejected_state_reports = 0
        self._filtered_state_fields = 0

    async def _async_start_once(self) -> None:
        """Authenticate, discover devices, and start MQTT."""
        self._log_startup_context("before_auth")
        if self.entry.data.get("auth_implementation") == DOMAIN:
            await self.api.async_restore_session()
        elif not self.api.token or not self.api.secret:
            await self.api.async_login(
                self.entry.data["username"], self.entry.data["password"]
            )
        self._log_startup_context("after_auth")
        tasks = [
            asyncio.create_task(self.api.async_profile()),
            asyncio.create_task(self.api.async_devices()),
        ]
        try:
            profile, devices = await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        self.devices = {
            str(device["did"]): device
            for device in devices
            if device.get("did") and is_supported_device(device)
        }
        self._log_startup_context("discovery_complete", profile)
        await self._load_product_configs()
        await self._load_device_scenes()
        info = _mqtt_info(profile)
        try:
            key = await self.hass.async_add_executor_job(load_mqtt_private_key)
        except MqttKeyError as err:
            raise LeproMqttError(str(err)) from None
        certs = await self._resolve_certs(info, key, self.api.secret or "")
        await self._async_start_mqtt(info, certs)
        self._profile_signature = self._signature(info, certs)
        self._mqtt_secret = self.api.secret
        self._maintenance_task = self.hass.async_create_background_task(
            self._maintain_session(), "Lepro Cloud refresh"
        )

    def _startup_fingerprint(self, value: Any) -> str | None:
        """Key fingerprints to an unlogged local entry identity, never plain hashes."""
        if value is None:
            return None
        key = self.__dict__.get("_startup_context_key")
        if key is None:
            entry_id = getattr(getattr(self, "entry", None), "entry_id", None)
            key = str(entry_id).encode() if entry_id else secrets.token_bytes(32)
            self._startup_context_key = key
        return hmac.new(key, str(value).encode(), hashlib.sha256).hexdigest()[:20]

    def _log_startup_context(self, stage: str, profile=None) -> None:
        if not _LOGGER.isEnabledFor(logging.DEBUG):
            return
        entry = getattr(self, "entry", None)
        data = getattr(entry, "data", {})
        configured = data.get("region")
        override = data.get("region_override", "auto")
        _LOGGER.debug(
            "Lepro startup context: stage=%s fingerprint_scope=%s "
            "configured_region=%s active_region=%s region_override=%s "
            "account_fingerprint=%s token_present=%s login_secret_present=%s",
            stage, "entry" if getattr(entry, "entry_id", None) else "startup",
            safe_region(configured), safe_region(getattr(self.api, "region", None)),
            "auto" if override == "auto" else safe_region(override),
            self._startup_fingerprint(getattr(self.api, "uid", None)),
            bool(getattr(self.api, "token", None)),
            bool(getattr(self.api, "secret", None)),
        )
        if profile is None:
            return
        info = profile.get("mqtt")
        info = info if isinstance(info, dict) else {}
        profile_uid = profile.get("uid")
        _LOGGER.debug(
            "Lepro profile context: account_fingerprint=%s login_account_matches=%s "
            "broker_fingerprint=%s tls_port=%s root_reference_fingerprint=%s "
            "certificate_reference_fingerprint=%s devices=%s",
            self._startup_fingerprint(profile_uid),
            str(profile_uid) == str(getattr(self.api, "uid", None)) if profile_uid is not None else None,
            self._startup_fingerprint(info.get("host")),
            str(info.get("port")) == "8883",
            self._startup_fingerprint(info.get("root")),
            self._startup_fingerprint(info.get("cert")), len(self.devices),
        )
        for did, device in self.devices.items():
            _LOGGER.debug(
                "Lepro discovery context: device=%s device_fingerprint=%s "
                "source_id_matches_registry=%s home_fingerprint=%s "
                "family_context_fingerprints=%s",
                device_index(self.devices, did), self._startup_fingerprint(did),
                str(device.get("did")) == did,
                self._startup_fingerprint(device.get("fid")),
                [self._startup_fingerprint(fid) for fid in device.get("_family_ids", [])],
            )

    def _log_route_identity(self, did: str, topic: str, direction: str) -> None:
        """Compare discovery and wire identities without logging either value."""
        if not _LOGGER.isEnabledFor(logging.DEBUG):
            return
        lock = self.__dict__.setdefault("_mqtt_summary_lock", threading.RLock())
        with lock:
            salt = self.__dict__.get("_mqtt_route_salt")
            if salt is None:
                salt = self._mqtt_route_salt = secrets.token_bytes(32)
            parts = topic.split("/")
            topic_id = parts[1] if len(parts) >= 4 and parts[0] == "le" and parts[2] == "prp" else None
            device = self.devices.get(did)
            source = device.get("did") if device is not None else None
            source = str(source) if source is not None else None
            def fingerprint(value):
                return hashlib.sha256(salt + value.encode()).hexdigest()[:16] if value is not None else None
            _LOGGER.debug(
                "Lepro MQTT routing identity: device=%s direction=%s "
                "discovery_id_present=%s registry_matches_discovery=%s "
                "topic_matches_registry=%s topic_matches_discovery=%s "
                "topic_device_known=%s discovery_fingerprint=%s topic_fingerprint=%s",
                device_index(self.devices, did), direction, source is not None,
                source == did if source is not None else None,
                topic_id == did, topic_id == source if source is not None else None,
                topic_id in self.devices, fingerprint(source), fingerprint(topic_id),
            )

    def _mqtt_summary_event(self, did: str, event: str, count: int = 1) -> None:
        lock = self.__dict__.setdefault("_mqtt_summary_lock", threading.RLock())
        with lock:
            summaries = self.__dict__.setdefault("_mqtt_summaries", {})
            counts = summaries.setdefault(did, dict.fromkeys(
                ("subscriptions_acked", "reads_queued", "socket_sends", "replies_received"), 0
            ))
            if event in counts:
                counts[event] += count
            snapshot = dict(counts)
        _LOGGER.debug(
            "Lepro MQTT device summary: device=%s subscriptions_acked=%s "
            "reads_queued=%s socket_sends=%s replies_received=%s "
            "device_receipt=unconfirmed",
            device_index(self.devices, did), snapshot["subscriptions_acked"],
            snapshot["reads_queued"], snapshot["socket_sends"],
            snapshot["replies_received"],
        )

    async def async_start(self) -> None:
        """Retry a rejected startup token once before requiring reauthentication."""
        try:
            await self._async_start_once()
        except LeproAuthError as err:
            if (
                err.code != -900
                or self.entry.data.get("auth_implementation") == DOMAIN
                or self._stopping
            ):
                raise
            log_failure(
                _LOGGER,
                logging.DEBUG,
                "Lepro startup token rejected; retrying password login once",
                err,
                region=getattr(self.api, "region", None),
            )
            # Discovery tasks have been cancelled and joined before this point.
            # Never send the rejected token with the replacement login request.
            self.api.token = None
            self.api.secret = None
            self.api.uid = None
            await self._async_start_once()

    async def _load_product_configs(self) -> bool:
        """Refresh reviewed capabilities; preserve the last good remote data."""
        before = {
            did: (device.get("_color_picker"), effect_family(device, self.effect_types))
            for did, device in self.devices.items()
        }
        configs = [
            dict(item) for item in getattr(self, "_product_configs", PRODUCT_CONFIGS)
        ]
        try:
            remote_configs = await self.api.async_product_configs()
        except LeproApiError as err:
            log_failure(
                _LOGGER,
                logging.DEBUG,
                "Lepro product configuration unavailable; retaining fallback",
                err,
                region=getattr(self.api, "region", None),
            )
        else:
            merged = {str(item["series"]).upper(): item for item in configs}
            for item in remote_configs:
                if item.get("series"):
                    series = str(item["series"]).upper()
                    # Missing/blank UI metadata cannot erase a known colour
                    # profile. Empty remains meaningful for dimmer-only models.
                    previous = merged.setdefault(series, {})
                    update = {
                        key: value
                        for key, value in item.items()
                        if key not in {"colorPicker", "effect"}
                        or (
                            isinstance(value, str)
                            and (
                                bool(value)
                                or (key == "colorPicker" and not previous.get(key))
                            )
                        )
                    }
                    # Preserve an APK-defined scene family when the remote
                    # record supplies a sentinel or an unsupported family.
                    if (
                        previous.get("effect") in EFFECT_FAMILIES
                        and update.get("effect") not in EFFECT_FAMILIES
                    ):
                        update.pop("effect", None)
                    previous.update(update)
            configs = list(merged.values())
        self._product_configs = configs
        self.effect_types = {
            str(item["series"]).upper(): item["effect"]
            for item in configs
            if item.get("series") and isinstance(item.get("effect"), str)
        }
        for device in self.devices.values():
            config = next(
                (
                    item
                    for item in configs
                    if str(item.get("series", "")).upper() == product_series(device)
                ),
                {},
            )
            device["_color_picker"] = config.get("colorPicker")
        return any(
            before[did]
            != (device.get("_color_picker"), effect_family(device, self.effect_types))
            for did, device in self.devices.items()
        )

    @staticmethod
    def _signature(info: Mapping[str, Any], certs: Mapping[str, str]) -> str:
        return hashlib.sha256(
            json.dumps(
                [
                    str(info["host"]),
                    int(info["port"]),
                    {key: value.strip() for key, value in certs.items()},
                ],
                sort_keys=True,
            ).encode()
        ).hexdigest()

    async def _async_start_mqtt(
        self, info: Mapping[str, Any], certs: Mapping[str, str]
    ) -> None:
        task = asyncio.ensure_future(
            self.hass.async_add_executor_job(self._start_mqtt, info, certs)
        )
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            # A cancelled executor await does not stop its worker. Collect it first.
            await asyncio.gather(task, return_exceptions=True)
            await self._stop_transport()
            raise

    async def _maintain_session(self) -> None:
        """Refresh existing credentials; revoked login always requires reauth.

        Five minutes is an integration refresh policy, not an APK token lifetime.
        Failure backoff is bounded, and never performs an automatic password login.
        """
        delay = 300
        while not self._stopping and not self._reauth_requested:
            try:
                await asyncio.wait_for(self._refresh_requested.wait(), timeout=delay)
            except TimeoutError:
                pass
            self._refresh_requested.clear()
            await asyncio.sleep(max(0, 30 - (time.monotonic() - self._last_refresh)))
            self._last_refresh = time.monotonic()
            try:
                await self._refresh_session()
                delay = 300
            except LeproAuthError as err:
                log_failure(
                    _LOGGER,
                    logging.WARNING,
                    "Lepro refresh requires reauthentication",
                    err,
                    region=getattr(self.api, "region", None),
                )
                await self._require_reauth()
                return
            except (LeproError, MqttKeyError, OSError, ValueError) as err:
                delay = min(300, max(30, delay * 2))
                log_failure(
                    _LOGGER,
                    logging.DEBUG,
                    "Lepro refresh failed",
                    err,
                    region=getattr(self.api, "region", None),
                )
                _LOGGER.debug("Lepro refresh retry scheduled: delay_seconds=%s", delay)

    async def _require_reauth(self) -> None:
        if self._reauth_requested or self._stopping:
            return
        self._reauth_requested = True
        task = self._maintenance_task
        try:
            if task is not None and task is not asyncio.current_task():
                task.cancel()
                # A previously failed background task must not prevent the prompt.
                await asyncio.gather(task, return_exceptions=True)
            await self._stop_transport()
        finally:
            if self._maintenance_task is task:
                self._maintenance_task = None
            if not self._stopping:
                self.entry.async_start_reauth(self.hass)

    def _schedule_reload(self) -> None:
        cache_authenticated_api(self.hass, self.entry.unique_id, self.api)
        self.hass.config_entries.async_schedule_reload(self.entry.entry_id)

    async def _refresh_session(self) -> None:
        profile = await self.api.async_profile()
        devices = await self.api.async_devices()
        discovered = {
            str(d["did"]): d for d in devices if d.get("did") and is_supported_device(d)
        }
        if getattr(self.api, "discovery_incomplete", False) is True:
            discovered = {**self.devices, **discovered}
        if discovered.keys() != self.devices.keys() or any(
            self.devices[did].get(key) != device.get(key)
            for did, device in discovered.items()
            if did in self.devices
            for key in (
                "name",
                "friendlyName",
                "nickname",
                "deviceName",
                "devName",
                "fwVersion",
                "hwVersion",
                "series",
                "proId",
                "control",
                "effect",
                "fid",
                "type",
                "deviceType",
                "devType",
                "pid",
                "mac",
                "deviceSn",
            )
        ):
            self._schedule_reload()
            return
        for did, device in discovered.items():
            # Preserve the dict referenced by entities; replace the source scenes.
            old = self.devices[did]
            if old is device:
                continue
            picker = old.get("_color_picker")
            previous_name = device_name(old)
            native_temperature = old.get("_native_color_temp", False)
            old.clear()
            old.update(device)
            old["_color_picker"] = picker
            old["_native_color_temp"] = native_temperature
            preserve_device_name(old, previous_name)
        if await self._load_product_configs():
            self._schedule_reload()
            return
        await self._load_device_scenes()
        info = _mqtt_info(profile)
        key = await self.hass.async_add_executor_job(load_mqtt_private_key)
        certs = await self._resolve_certs(info, key, self.api.secret or "")
        signature = self._signature(info, certs)
        if (
            not self.connected
            or signature != self._profile_signature
            or self._mqtt_secret != self.api.secret
        ):
            await self._stop_transport()
            await self._async_start_mqtt(info, certs)
            self._profile_signature = signature
            self._mqtt_secret = self.api.secret
        else:
            self._probe_unavailable_lights()
        self._notify_all()

    def _probe_unavailable_lights(self) -> None:
        """Refresh missing or quiet devices independently of user commands."""
        if self.client is None or not self.connected or self._stopping:
            return
        now = time.monotonic()
        if not hasattr(self, "_last_health_query_at"):
            self._last_health_query_at = {}
        for did, device in self.devices.items():
            if did in getattr(self, "_pending_device_subscriptions", {}):
                continue
            missing_power = product_series(
                device
            ) == "BC1" and "d1" not in self.states.get(did, {})
            if not is_light(device) and not self.device_available(did):
                self._query_device(did)
                continue
            if is_light(device) and (not self.device_available(did) or missing_power):
                if missing_power:
                    self._query_device(did)
                self._probe_online(did)
                continue
            last_report = getattr(self, "_last_report_at", {}).get(did)
            last_query = self._last_health_query_at.get(did)
            if (
                last_report is not None
                and now - last_report >= 300
                and (last_query is None or now - last_query >= 300)
            ):
                # A quiet device may be healthy. Read without inventing offline
                # state, changing its power, or restarting the transport.
                self._last_health_query_at[did] = now
                self._query_device(did)

    async def _load_device_scenes(self) -> None:
        """Load app scenes without making device discovery unavailable."""
        device_items = list(self.devices.items())
        results = await asyncio.gather(
            *(
                self._async_device_scenes({**device, "did": did})
                for did, device in device_items
            ),
            return_exceptions=True,
        )
        for (did, device), result in zip(device_items, results, strict=True):
            if isinstance(result, LeproAuthError):
                raise result
            if isinstance(result, Exception):
                log_failure(
                    _LOGGER,
                    logging.DEBUG,
                    "Lepro scene load failed; retaining cached scenes",
                    result,
                    device=device_index(getattr(self, "devices", {}), did),
                )
                result = getattr(self, "_scene_cache", {}).get(did, [])
            elif hasattr(self, "_scene_cache"):
                self._scene_cache[did] = result
            # Refresh may reuse the same discovery record. Keep the original
            # embedded scenes separate from the merged device/group catalogs.
            embedded = device.get("scenes")
            if embedded is not device.get("_merged_scenes"):
                device["_embedded_scenes"] = embedded
            embedded = device.get("_embedded_scenes")
            embedded_scenes = embedded if isinstance(embedded, list) else []
            device["scenes"] = merge_scenes(embedded_scenes, result)
            _LOGGER.debug(
                "Lepro scene sources: device=%s embedded=%d direct=%d merged=%d",
                device_index(self.devices, did),
                len(embedded_scenes),
                len(result),
                len(device["scenes"]),
            )

        await self._load_group_scenes()
        for _, device in device_items:
            device["_merged_scenes"] = device["scenes"]
        if _LOGGER.isEnabledFor(logging.DEBUG):
            for index, device in enumerate(self.devices.values(), 1):
                family = effect_family(device, getattr(self, "effect_types", {}))
                scenes = device["scenes"]
                _LOGGER.debug(
                    "Lepro scene catalog: device=%d records=%d playable=%d",
                    index,
                    len(scenes),
                    sum(selected_effect(scene, family) is not None for scene in scenes),
                )

    async def _load_group_scenes(self) -> None:
        """Expose compatible favourites from groups with explicit light membership."""
        by_family: dict[str, dict[str, dict[str, Any]]] = {}
        for did, device in self.devices.items():
            if not is_light(device):
                continue
            families = device.get("_family_ids")
            if isinstance(families, list):
                for fid in families:
                    if isinstance(fid, str) and fid.strip():
                        by_family.setdefault(fid, {})[did] = device

        for family_index, (fid, devices) in enumerate(by_family.items(), 1):
            try:
                groups = await self.api.async_light_groups(fid)
            except LeproApiError as err:
                log_failure(
                    _LOGGER,
                    logging.DEBUG,
                    "Lepro group discovery failed",
                    err,
                    family=family_index,
                )
                continue
            _LOGGER.debug(
                "Lepro scene group discovery: family=%d groups=%d lights=%d",
                family_index,
                len(groups),
                len(devices),
            )
            for group_index, group in enumerate(groups, 1):
                gid = group.get("gid")
                if not gid:
                    continue
                # The APK's group editor identifies members by the device
                # IDs in GroupEntity.devices. Details may be absent.
                member_ids = group.get("devices")
                if not isinstance(member_ids, list) or not member_ids:
                    details = group.get("devicesInfo")
                    member_ids = (
                        [
                            member.get("did")
                            for member in details
                            if isinstance(member, dict)
                        ]
                        if isinstance(details, list)
                        else []
                    )
                eligible = {
                    str(member)
                    for member in member_ids
                    if isinstance(member, (str, int)) and str(member) in devices
                }
                if not eligible:
                    continue
                # GroupViewModel.syncGroupData imports scenes embedded in
                # the group list before the Favorites screen loads its pages.
                embedded = group.get("scenes")
                try:
                    paged = await self._collect_scene_pages(
                        {
                            "fid": fid,
                            "_scene_group_id": gid,
                            "_scene_family_index": family_index,
                            "_scene_group_index": group_index,
                        }
                    )
                except (LeproApiError, TimeoutError) as err:
                    log_failure(
                        _LOGGER, logging.DEBUG, "Lepro group scenes unavailable", err
                    )
                    if (
                        isinstance(err, LeproAuthError)
                        or getattr(err, "code", None) == -904
                    ):
                        continue
                    paged = []
                scenes = merge_scenes(
                    embedded if isinstance(embedded, list) else [], paged
                )
                _LOGGER.debug(
                    "Lepro scene group sources: family=%d group=%d members=%d "
                    "embedded=%d paged=%d merged=%d",
                    family_index,
                    group_index,
                    len(eligible),
                    len(embedded) if isinstance(embedded, list) else 0,
                    len(paged),
                    len(scenes),
                )
                for did in eligible:
                    device = devices[did]
                    family = effect_family(device, getattr(self, "effect_types", {}))
                    group_scenes = [
                        {**scene, "_family_id": f"{fid}/group/{gid}"}
                        for scene in scenes
                        if selected_effect(scene, family, root_fallback=False)
                        is not None
                    ]
                    device["scenes"] = merge_scenes(device["scenes"], group_scenes)

    async def _async_device_scenes(
        self, device: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Load scenes in every discovered family context, like app selection."""
        discovered = device.get("_family_ids")
        families = (
            [fid for fid in discovered if isinstance(fid, str) and fid.strip()]
            if isinstance(discovered, list)
            else []
        )
        reported = device.get("fid")
        if not families and isinstance(reported, (str, int)) and str(reported).strip():
            families.append(str(reported))
        default_family = getattr(
            getattr(self, "api", None), "default_scene_family", None
        )
        # The app uses the selected home even when the device record omits it.
        if isinstance(default_family, str) and default_family.strip():
            families.append(default_family)
        contexts = list(dict.fromkeys(families))
        if not contexts:
            return await self._collect_scene_pages(device)
        cache = getattr(self, "_family_scene_cache", {})
        self._family_scene_cache = cache
        scenes: list[dict[str, Any]] = []
        had_result = False
        failure: LeproApiError | None = None
        for family_index, fid in enumerate(contexts, 1):
            key = (str(device.get("did")), str(fid))
            scoped = {
                **device,
                "_family_ids": [str(fid)],
                "_scene_device_index": device_index(
                    getattr(self, "devices", {}), key[0]
                ),
                "_scene_family_index": family_index,
            }
            _LOGGER.debug(
                "Lepro scene lookup: device=%s family=%d discovered_home=%s "
                "reported_home=%s app_default_home=%s",
                scoped["_scene_device_index"],
                family_index,
                isinstance(discovered, list) and fid in discovered,
                reported is not None and fid == str(reported),
                fid == default_family,
            )
            try:
                page = [
                    {**scene, "_family_id": str(fid)}
                    for scene in await self._collect_scene_pages(scoped)
                ]
            except LeproAuthError:
                raise
            except LeproApiError as err:
                if isinstance(err, LeproResponseError) and err.code == -904:
                    # A share can allow control without scene access.
                    log_failure(
                        _LOGGER,
                        logging.DEBUG,
                        "Lepro scene access denied",
                        err,
                        device=device_index(
                            getattr(self, "devices", {}), str(device.get("did"))
                        ),
                        family=family_index,
                    )
                    cache.pop(key, None)
                    had_result = True
                    continue
                log_failure(
                    _LOGGER,
                    logging.DEBUG,
                    "Lepro family scenes unavailable; retaining cached scenes",
                    err,
                    device=device_index(
                        getattr(self, "devices", {}), str(device.get("did"))
                    ),
                    family=family_index,
                )
                failure = err
                if key not in cache:
                    continue
                page = cache[key]
            else:
                cache[key] = page
                _LOGGER.debug(
                    "Lepro family scenes loaded: device=%s family=%d scenes=%d",
                    device_index(getattr(self, "devices", {}), str(device.get("did"))),
                    family_index,
                    len(page),
                )
            had_result = True
            scenes = merge_scenes(scenes, page)
        if not had_result and failure is not None:
            raise failure
        active = {(str(device.get("did")), str(fid)) for fid in contexts}
        for key in list(cache):
            if key[0] == str(device.get("did")) and key not in active:
                cache.pop(key)
        return scenes

    async def _collect_scene_pages(
        self, device: dict[str, Any]
    ) -> list[dict[str, Any]]:
        scenes: list[dict[str, Any]] = []
        cursor = 0
        deadline = asyncio.get_running_loop().time() + SCENE_PAGE_BUDGET
        for _ in range(10000):
            try:
                async with asyncio.timeout_at(deadline):
                    page = await self.api.async_device_scenes(device, cursor=cursor)
            except (LeproApiError, TimeoutError) as err:
                if not scenes and isinstance(err, TimeoutError):
                    raise LeproApiError(
                        "Lepro scene pagination exceeded its time budget",
                        reason="request_timeout",
                    ) from None
                if not scenes or getattr(err, "code", None) == -904:
                    raise
                # The APK commits each successful page before loading the
                # next one. Keep those results if a later page is unavailable.
                families = device.get("_family_ids")
                cached = (
                    getattr(self, "_family_scene_cache", {}).get(
                        (str(device.get("did")), str(families[0])), []
                    )
                    if isinstance(families, list) and families
                    else []
                )
                log_failure(
                    _LOGGER,
                    logging.DEBUG,
                    "Lepro scene pagination incomplete; keeping loaded scenes",
                    err,
                    device=device_index(
                        getattr(self, "devices", {}), str(device.get("did"))
                    ),
                )
                # The caller assigns the family marker to the returned page.
                return merge_scenes(
                    [
                        {
                            key: value
                            for key, value in scene.items()
                            if key != "_family_id"
                        }
                        for scene in cached
                    ],
                    scenes,
                )
            if not page:
                if (
                    cursor == 0
                    and not device.get("_scene_group_id")
                    and is_light(device)
                ):
                    try:
                        async with asyncio.timeout_at(deadline):
                            return merge_scenes(
                                await self.api.async_legacy_device_scenes(device)
                            )
                    except LeproAuthError:
                        raise
                    except (LeproApiError, TimeoutError) as err:
                        log_failure(
                            _LOGGER, logging.DEBUG, "Lepro v2 scenes unavailable", err
                        )
                break
            scenes = merge_scenes(scenes, page)
            cursors = [
                value
                for scene in page
                if (value := parse_wire_integer(scene.get("cid"))) is not None
            ]
            next_cursor = max(cursors, default=cursor)
            if next_cursor <= cursor:
                break
            cursor = next_cursor
        else:
            raise LeproResponseError(
                "Lepro scene pagination exceeded its safety budget"
            )
        return scenes

    async def _resolve_certs(
        self, info: Mapping[str, Any], key: str, key_password: str
    ) -> dict[str, str]:
        resolved = {}
        for role in ("root", "cert"):
            try:
                resolved[role] = await self._resolve_cert_text(str(info[role]))
            except LeproError as err:
                log_failure(
                    _LOGGER,
                    logging.DEBUG,
                    f"Lepro MQTT {role} certificate resolution failed",
                    err,
                )
                raise
        return {**resolved, "key": key, "key_password": key_password}

    async def _resolve_cert_text(self, value: str) -> str:
        if "-----BEGIN" not in value:
            value = await self.api.async_text(value)
        if "-----BEGIN" not in value:
            raise LeproMqttError(
                "Lepro MQTT profile did not provide PEM certificate data",
                reason="invalid_mqtt_certificate",
            )
        return value

    def _start_mqtt(self, info: Mapping[str, Any], certs: Mapping[str, str]) -> None:
        """Configure MQTT without blocking Home Assistant startup.

        ``connect_async`` leaves the first connection and later reconnects to
        Paho's network loop. A temporary broker outage must make entities
        unavailable, rather than repeatedly restart discovery and login.
        """
        host, port = _validate_mqtt_endpoint(info)
        setup_reason = "mqtt_certificate_file_failed"
        tmp = tempfile.TemporaryDirectory(prefix="lepro_cloud_")
        client: mqtt.Client | None = None
        loop_started = False
        try:
            directory = Path(tmp.name)
            paths = {
                "root": directory / "root.pem",
                "cert": directory / "cert.pem",
                "key": directory / "key.pem",
            }
            for name, path in paths.items():
                path.write_text(certs[name], encoding="utf-8")
                path.chmod(0o600)

            setup_reason = "mqtt_client_setup_failed"
            if len(getattr(self, "devices", {})) > DEVICES_PER_CONNECTION:
                client = MqttDevicePool(self.api.secret, list(self.devices))
            else:
                client = mqtt.Client(
                    mqtt.CallbackAPIVersion.VERSION2,
                    # The Android app uses the login secret in its client ID.
                    client_id=f"lepro-app-{self.api.secret}",
                    clean_session=True,
                )
            client.connect_timeout = MQTT_CONNECT_TIMEOUT
            setup_reason = "mqtt_tls_setup_failed"
            client.tls_set(
                ca_certs=str(paths["root"]),
                certfile=str(paths["cert"]),
                keyfile=str(paths["key"]),
                keyfile_password=certs["key_password"],
                tls_version=ssl.PROTOCOL_TLSv1_2,
            )
            client.reconnect_delay_set(
                min_delay=MQTT_RECONNECT_MIN_DELAY,
                max_delay=MQTT_RECONNECT_MAX_DELAY,
            )
            client.on_connect = _mqtt_callback(self._on_connect)
            client.on_connect_fail = _mqtt_callback(self._on_connect_fail)
            client.on_disconnect = _mqtt_callback(self._on_disconnect)
            client.on_message = _mqtt_callback(self._on_message)
            client.on_subscribe = _mqtt_callback(self._on_subscribe)
            client.on_publish = _mqtt_callback(self._on_publish)
            setup_reason = "mqtt_connection_setup_failed"
            client.connect_async(host, port, MQTT_KEEPALIVE)
            self.client = client
            self.tmp = tmp
            setup_reason = "mqtt_loop_start_failed"
            loop_result = client.loop_start()
            if loop_result not in (None, mqtt.MQTT_ERR_SUCCESS):
                raise LeproMqttError(
                    "Lepro MQTT network loop could not start",
                    code=safe_code(loop_result),
                    reason="mqtt_loop_start_failed",
                )
            loop_started = True
        except Exception as err:
            self.client = None
            self.tmp = None
            if client is not None:
                if loop_started:
                    with suppress(Exception):
                        client.loop_stop()
                with suppress(Exception):
                    client.disconnect()
            tmp.cleanup()
            log_failure(
                _LOGGER,
                logging.DEBUG,
                "Lepro MQTT setup failed",
                err,
                region=getattr(self.api, "region", None),
            )
            if isinstance(err, LeproMqttError):
                raise
            raise LeproMqttError("Unable to configure Lepro MQTT", reason=setup_reason) from None

        self.tmp = tmp
        self.client = client

    def _on_connect_fail(self, _client: mqtt.Client, _userdata: Any) -> None:
        """Expose an unavailable transport while Paho keeps retrying."""
        self.hass.loop.call_soon_threadsafe(self._set_transport_state, _client, False)
        self._request_refresh()
        _LOGGER.debug("Lepro MQTT connection attempt failed; Paho will reconnect")

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        with self.__dict__.setdefault("_subscription_lock", threading.RLock()):
            try:
                self._on_connect_locked(client, userdata, flags, reason_code, properties)
            finally:
                self._subscription_registering = False

    def _on_connect_locked(
        self,
        client: mqtt.Client,
        _userdata: Any,
        _flags: mqtt.ConnectFlags,
        reason_code: mqtt.ReasonCode,
        _properties: mqtt.Properties | None,
    ) -> None:
        if self._stopping or (
            getattr(self, "client", None) is not None and client is not self.client
        ):
            return
        with self.__dict__.setdefault("_mqtt_summary_lock", threading.RLock()):
            self._mqtt_summaries = {}
            self._mqtt_read_mids = {}
            self._mqtt_early_sends = set()
        if _reason_failed(reason_code):
            self._request_refresh()
            _LOGGER.warning(
                "Lepro MQTT connection failed: code=%s", safe_code(reason_code)
            )
            self.hass.loop.call_soon_threadsafe(
                self._set_transport_state, client, False
            )
            return
        _LOGGER.debug(
            "Lepro MQTT broker connected: account_region=%s devices=%s; awaiting device reports",
            safe_region(getattr(getattr(self, "api", None), "region", None)),
            len(self.devices),
        )
        self.hass.loop.call_soon_threadsafe(self._set_transport_state, client, True)
        # Subscribe first, then read only after the broker grants the reply
        # topics. v0.2.11-2 and the other cloud clients use this order.
        self._cancel_pool_connect_timers()
        self._subscription_registering = True
        self._early_subacks = {}
        self._subscriptions_failed = False
        self._subscription_devices = {}
        self._pending_device_subscriptions = {did: set() for did in self.devices}
        self._subscribed_devices = set()
        self._pool_reads_started = set()
        for did in self.devices:
            self._subscribe_device(client, did)
        secret = getattr(getattr(self, "api", None), "secret", None)
        if secret:
            self._check_subscription(
                client.subscribe(f"le/{secret}/act/app/exe", qos=0)
            )

        self._subscription_registering = False
        early, self._early_subacks = self._early_subacks, {}
        for mid, codes in early.items():
            self._on_subscribe_locked(client, mid, codes)

    def _cancel_pool_connect_timers(self) -> None:
        for timers in (
            getattr(self, "_pool_start_timers", {}),
            getattr(self, "_pool_subscribe_timers", {}),
        ):
            for handle in timers.values():
                handle.cancel()
        self._pool_start_timers = {}
        self._pool_subscribe_timers = {}

    def _uses_pool_connect(self, device: Mapping[str, Any]) -> bool:
        """APK completeConnection subscribes and reads only when control > 1."""
        control = parse_wire_integer(device.get("control"))
        if control is None:
            return True
        return control > 1

    def _subscribe_blocks_reads(self, did: str) -> bool:
        """Hold reads until the broker grants this device's reply topics."""
        return did in getattr(self, "_pending_device_subscriptions", {})

    def _schedule_pool_connect(self, client: mqtt.Client, did: str) -> None:
        """Match the APK pool: searchStatus at 100 ms, subscribe at 200 ms."""
        if self._stopping or client is not self.client:
            return
        self._pool_subscribe_timers = getattr(self, "_pool_subscribe_timers", {})
        self._pool_start_timers = getattr(self, "_pool_start_timers", {})
        previous_subscribe = self._pool_subscribe_timers.pop(did, None)
        previous_start = self._pool_start_timers.pop(did, None)
        if previous_subscribe is not None:
            previous_subscribe.cancel()
        if previous_start is not None:
            previous_start.cancel()
        self._pool_subscribe_timers[did] = self.hass.loop.call_later(
            POOL_SUBSCRIBE_DELAY, self._subscribe_device, client, did
        )
        self._pool_start_timers[did] = self.hass.loop.call_later(
            POOL_SEARCH_STATUS_DELAY, self._run_pool_start, client, did
        )

    def _run_pool_start(self, client: mqtt.Client, did: str) -> None:
        getattr(self, "_pool_start_timers", {}).pop(did, None)
        if (
            self._stopping
            or client is not self.client
            or did not in self.devices
            or did in getattr(self, "_pool_reads_started", set())
        ):
            return
        self._pool_reads_started = getattr(self, "_pool_reads_started", set())
        self._pool_reads_started.add(did)
        if not self._publish_state_query(client, did):
            self.hass.loop.call_soon_threadsafe(
                self._set_transport_state, client, False
            )
            self._request_refresh()

    def _subscribe_device(self, client: mqtt.Client, did: str) -> None:
        """Subscribe to the four APK reply topics for one device."""
        getattr(self, "_pool_subscribe_timers", {}).pop(did, None)
        if (
            self._stopping
            or client is not self.client
            or did not in self.devices
            or did in getattr(self, "_subscribed_devices", set())
        ):
            return
        self._subscribed_devices = getattr(self, "_subscribed_devices", set())
        self._subscribed_devices.add(did)
        self._pending_device_subscriptions = getattr(
            self, "_pending_device_subscriptions", {}
        )
        self._pending_device_subscriptions[did] = set()
        self._subscription_devices = getattr(self, "_subscription_devices", {})
        self._subscription_registering = True
        self._early_subacks = getattr(self, "_early_subacks", {})
        for topic in subscription_topics(did):
            result = client.subscribe(topic, qos=0)
            self._check_subscription(
                result, did=did, kind=topic.split("/prp/", 1)[1]
            )
            if result is not None and result[0] == mqtt.MQTT_ERR_SUCCESS:
                self._subscription_devices[result[1]] = did
                self._pending_device_subscriptions[did].add(result[1])
        self._subscription_registering = False
        early, self._early_subacks = self._early_subacks, {}
        for mid, codes in early.items():
            self._on_subscribe_locked(client, mid, codes)

    def _start_pool_followup_reads(self, client: mqtt.Client, did: str) -> None:
        if self._stopping or client is not self.client or did not in self.devices:
            return
        series = product_series(self.devices[did])
        if is_light(self.devices[did]) and (
            series == "BC1" or series.startswith("S1-")
        ):
            self._probe_online(did)
        if series in {"P1", "STV1"}:
            self._publish_screen_reads(client, did)

    def _check_subscription(
        self, result: Any, *, did: str | None = None, kind: str = "account"
    ) -> None:
        mid = result[1] if result is not None and type(result[1]) is int else None
        _LOGGER.debug(
            "Lepro MQTT subscription queued: device=%s topic_kind=%s mid=%s code=%s",
            device_index(self.devices, did),
            kind,
            mid,
            safe_code(result[0]) if result is not None else None,
        )
        if result is None or result[0] != mqtt.MQTT_ERR_SUCCESS:
            self._subscriptions_failed = True
            _LOGGER.warning(
                "Lepro MQTT subscription queue failed: code=%s",
                safe_code(result[0]) if result is not None else None,
            )
            self.hass.loop.call_soon_threadsafe(
                self._set_transport_state, self.client, False
            )
            self._request_refresh()

    def _on_subscribe(self, client, _userdata, mid, reason_codes, _properties):
        with self.__dict__.setdefault("_subscription_lock", threading.RLock()):
            if client is not self.client or self._stopping:
                return
            if getattr(self, "_subscription_registering", False):
                self._early_subacks[mid] = reason_codes
                return
            self._on_subscribe_locked(client, mid, reason_codes)

    def _on_subscribe_locked(self, client, mid, reason_codes):
        if (
            self._stopping
            or client is not self.client
            or getattr(self, "_subscriptions_failed", False)
        ):
            return
        _LOGGER.debug(
            "Lepro MQTT subscription result: mid=%s codes=%s",
            mid if type(mid) is int else None,
            [safe_code(code) for code in reason_codes],
        )
        did = getattr(self, "_subscription_devices", {}).pop(mid, None)
        if not reason_codes or any(_reason_failed(code) for code in reason_codes):
            self._subscriptions_failed = True
            _LOGGER.warning(
                "Lepro broker rejected a subscription: codes=%s",
                [safe_code(code) for code in reason_codes],
            )
            self.hass.loop.call_soon_threadsafe(
                self._set_transport_state, client, False
            )
            self._request_refresh()
            return
        if did is not None:
            self._mqtt_summary_event(did, "subscriptions_acked", len(reason_codes))
            pending = self._pending_device_subscriptions.get(did)
            if pending is not None:
                pending.discard(mid)
                if not pending:
                    self._pending_device_subscriptions.pop(did, None)
                    self._schedule_device_reads_after_subscribe(client, did)

    def _schedule_device_reads_after_subscribe(
        self, client: mqtt.Client, did: str
    ) -> None:
        """Stagger S1 startup reads so two strips do not publish back-to-back."""
        device = self.devices.get(did)
        if device is None:
            return
        delay = 0.0
        if product_series(device).startswith("S1-"):
            s1_ids = [
                key
                for key in self.devices
                if product_series(self.devices[key]).startswith("S1-")
            ]
            if did in s1_ids:
                delay = S1_STARTUP_READ_STAGGER * s1_ids.index(did)
        if delay:
            self.hass.loop.call_later(delay, self._start_device_reads, client, did)
        else:
            self._start_device_reads(client, did)

    def _publish_search_status(self, client: mqtt.Client, did: str) -> bool:
        """Send the APK pool searchStatus list once reply topics are granted."""
        if not self._uses_pool_connect(self.devices[did]):
            return True
        try:
            datapoints = pool_search_status_datapoints(
                product_series(self.devices[did])
            )
            result = client.publish(
                topic_get(did),
                json.dumps(make_get_payload(datapoints)),
                qos=0,
            )
        except Exception as err:  # noqa: BLE001
            log_failure(
                _LOGGER,
                logging.WARNING,
                "Lepro searchStatus query queue failed",
                err,
                device=device_index(self.devices, did),
            )
            return False
        if result is not None and result.rc != mqtt.MQTT_ERR_SUCCESS:
            _LOGGER.warning(
                "Lepro searchStatus query rejected: device=%s code=%s",
                device_index(self.devices, did),
                safe_code(result.rc),
            )
            return False
        self._log_read_publish(did, "search_status", result)
        _LOGGER.debug(
            "Lepro searchStatus query queued: device=%s datapoints=%s",
            device_index(self.devices, did),
            state_fields(datapoints),
        )
        return True

    def _publish_pool_optional_queries(self, client: mqtt.Client, did: str) -> None:
        """Send the HA scene query after the APK pool GET, once replies are granted."""
        if self._stopping or client is not self.client or did not in self.devices:
            return
        # S1 strips reply to a separate prp/get length read. Send it only
        # after the reply topics are granted so the getr response is received.
        if product_series(self.devices[did]).startswith("S1-"):
            self._publish_optional_state_query(client, did, "d53")
        datapoints = self._state_query_datapoints(self.devices[did])
        if "d6" not in datapoints:
            return
        if (
            product_series(self.devices[did]) == "BC1"
            and "d1" not in self.states.get(did, {})
        ):
            return
        self._publish_optional_state_query(client, did, "d6")

    def _start_device_reads(self, client: mqtt.Client, did: str) -> None:
        """Read state only once the broker has granted the reply subscriptions."""
        if self._stopping or client is not self.client or did not in self.devices:
            return
        if not self._run_device_startup_reads(client, did):
            self.hass.loop.call_soon_threadsafe(
                self._set_transport_state, client, False
            )
            self._request_refresh()

    def _run_device_startup_reads(self, client: mqtt.Client, did: str) -> bool:
        """APK pool searchStatus, state, S1 extras, probe, and capture reads."""
        if self._stopping or client is not self.client or did not in self.devices:
            return True
        device = self.devices[did]
        if self._uses_pool_connect(device) and not self._publish_search_status(
            client, did
        ):
            return False
        if not self._publish_state_query(client, did):
            return False
        if is_light(device) and (
            product_series(device) == "BC1" or product_series(device).startswith("S1-")
        ):
            self._probe_online(did)
        if (
            parse_wire_integer(device.get("control")) == 3
            and is_light(device)
            and product_series(device).startswith("S1-")
        ):
            self._publish_capture_refresh(client, did)
        if product_series(device) in {"P1", "STV1"}:
            self._publish_screen_reads(client, did)
        return True

    def _publish_screen_reads(self, client, did):
        series = product_series(self.devices[did])
        if series == "P1":
            # HomeDeviceAdapter.getOnline, separate from the P1 pool list.
            self._publish_online_probe(did, ["d1"])
        elif series == "STV1":
            self._publish_online_probe(did, ["d2", "d52", "d53", "d150", "d151", "d153", "d154", "d157", "d172"])

    def _on_publish(
        self,
        client: mqtt.Client,
        _userdata: Any,
        mid: int,
        _reason_code: Any,
        _properties: Any,
    ) -> None:
        """QoS 0 completion means socket send, not broker/device acknowledgement."""
        if self._stopping or client is not self.client:
            return
        lock = self.__dict__.setdefault("_mqtt_summary_lock", threading.RLock())
        with lock:
            did = self.__dict__.setdefault("_mqtt_read_mids", {}).pop(mid, None)
            if did is None:
                early = self.__dict__.setdefault("_mqtt_early_sends", set())
                if len(early) >= 2048:
                    early.clear()
                early.add(mid)
            else:
                self._mqtt_summary_event(did, "socket_sends")
        _LOGGER.debug(
            "Lepro MQTT publish sent: mid=%s qos=0 device_receipt=unconfirmed",
            mid if type(mid) is int else None,
        )

    def _log_read_publish(self, did: str, kind: str, result: Any) -> None:
        """Correlate local sends without exposing a device ID or topic."""
        self._log_route_identity(did, f"le/{did}/prp/get", "send")
        mid = getattr(result, "mid", None)
        lock = self.__dict__.setdefault("_mqtt_summary_lock", threading.RLock())
        with lock:
            self._mqtt_summary_event(did, "reads_queued")
            if type(mid) is int:
                early = self.__dict__.setdefault("_mqtt_early_sends", set())
                if mid in early:
                    early.remove(mid)
                    self._mqtt_summary_event(did, "socket_sends")
                else:
                    pending = self.__dict__.setdefault("_mqtt_read_mids", {})
                    if len(pending) >= 2048:
                        pending.clear()
                    pending[mid] = did
        _LOGGER.debug(
            "Lepro MQTT read queued: device=%s request=%s mid=%s qos=0",
            device_index(self.devices, did),
            kind,
            mid if type(mid) is int else None,
        )

    def _request_refresh(self) -> None:
        if hasattr(self, "_refresh_requested"):
            self.hass.loop.call_soon_threadsafe(self._refresh_requested.set)

    def _cancel_initial_state_retry(self) -> None:
        for name in ("_initial_state_timer", "_s1_power_timer"):
            handle = getattr(self, name, None)
            if handle:
                handle.cancel()
            setattr(self, name, None)

    def _retry_missing_state(self, client: mqtt.Client, attempt: int) -> None:
        """Retry missed startup GET replies, then hand off to extended probes."""
        if self._stopping or client is not self.client or not self.connected:
            return
        self._initial_state_timer = None
        if getattr(self, "_pending_device_subscriptions", {}):
            self._subscriptions_failed = True
            _LOGGER.warning(
                "Lepro MQTT reply subscriptions were not confirmed; reconnecting"
            )
            self._set_transport_state(client, False)
            self._request_refresh()
            return
        missing = self._devices_missing_initial_state()
        if not missing:
            return
        self._state_query_retries += 1
        _LOGGER.debug(
            "Retrying initial Lepro state queries for %s devices", len(missing)
        )
        for did in missing:
            device = self.devices[did]
            if product_series(device).startswith("S1-") and self._device_needs_initial_power(
                did, device
            ):
                self._run_device_startup_reads(client, did)
            else:
                self._query_device(did)
                if is_light(device) and (
                    product_series(device) == "BC1"
                    or product_series(device).startswith("S1-")
                ):
                    self._probe_online(did)
        if attempt < 2:
            self._initial_state_timer = self.hass.loop.call_later(
                REQUEST_TIMEOUT, self._retry_missing_state, client, attempt + 1
            )
            return
        if any(
            product_series(self.devices[did]) == "BC1"
            and "d1" not in self.states.get(did, {})
            for did in missing
        ):
            self._initial_state_timer = self.hass.loop.call_later(
                S1_POWER_RETRY_INTERVAL, self._retry_bc1_power, client
            )
        if self._s1_devices_missing_power():
            self._s1_power_retries = 0
            self._schedule_s1_power_retry(client)

    def _s1_devices_missing_power(self) -> list[str]:
        return sorted(
            did
            for did, device in self.devices.items()
            if product_series(device).startswith("S1-")
            and self._device_needs_initial_power(did, device)
        )

    def _schedule_s1_power_retry(self, client: mqtt.Client) -> None:
        timer = getattr(self, "_s1_power_timer", None)
        if timer is not None:
            timer.cancel()
        self._s1_power_timer = self.hass.loop.call_later(
            S1_POWER_RETRY_INTERVAL, self._retry_s1_power, client
        )

    def _retry_s1_power(self, client: mqtt.Client) -> None:
        """Continue BC1-style d1 probes until each S1 strip reports power."""
        self._s1_power_timer = None
        if self._stopping or client is not self.client or not self.connected:
            return
        missing = self._s1_devices_missing_power()
        if not missing:
            return
        round_no = getattr(self, "_s1_power_retries", 0) + 1
        self._s1_power_retries = round_no
        _LOGGER.debug(
            "Retrying S1 power probes: devices=%s round=%s", len(missing), round_no
        )
        for index, did in enumerate(missing):
            if did in getattr(self, "_pending_device_subscriptions", {}):
                continue
            delay = S1_STARTUP_READ_STAGGER * index
            if delay:
                self.hass.loop.call_later(
                    delay, self._probe_s1_missing_power, client, did, round_no
                )
            else:
                self._probe_s1_missing_power(client, did, round_no)
        self._schedule_s1_power_retry(client)

    def _probe_s1_missing_power(
        self, client: mqtt.Client, did: str, round_no: int
    ) -> None:
        if self._stopping or client is not self.client or not self.connected:
            return
        device = self.devices.get(did, {})
        if not self._device_needs_initial_power(did, device):
            return
        self._publish_power_query(did)
        self._publish_online_probe(did, ["d1"])
        self._publish_length_power_probe(did)
        if round_no <= S1_POWER_RETRY_MAX:
            self._run_device_startup_reads(client, did)

    def _retry_bc1_power(self, client: mqtt.Client) -> None:
        """Continue the APK's 40-second power probe until BC1 reports d1."""
        if self._stopping or client is not self.client or not self.connected:
            return
        self._initial_state_timer = None
        missing = [
            did
            for did, device in self.devices.items()
            if product_series(device) == "BC1" and "d1" not in self.states.get(did, {})
        ]
        if not missing:
            return
        _LOGGER.debug("Retrying Lepro BC1 power probes: devices=%s", len(missing))
        for did in missing:
            if did not in getattr(self, "_pending_device_subscriptions", {}):
                self._publish_online_probe(did, ["d1"])
                self._publish_power_query(did)
        self._initial_state_timer = self.hass.loop.call_later(
            40, self._retry_bc1_power, client
        )

    def _set_transport_state(self, client: mqtt.Client, connected: bool) -> None:
        """Serialize connection state and freshness with HA entity reads."""
        if self._stopping or client is not getattr(self, "client", None):
            return
        self._cancel_initial_state_retry()
        if connected:
            self._last_report_at = {}
            self._last_health_query_at = {}
            self._fresh = set()
            self.capture_reports.clear()
            self._capture_queries.clear()
            self._capture_untagged.clear()
            self._s1_power_retries = 0
            for did, state in self.states.items():
                state.pop(DP_ONLINE, None)
                if product_series(self.devices.get(did, {})) == "BC1":
                    state.pop("d1", None)
            if self.devices:
                self._initial_state_timer = self.hass.loop.call_later(
                    REQUEST_TIMEOUT, self._retry_missing_state, client, 1
                )
        changed = self.connected != connected
        self.connected = connected
        if changed:
            _LOGGER.debug(
                "Lepro MQTT transport state: connected=%s devices=%s",
                connected,
                len(self.devices),
            )
        self._notify_all()

    def device_available(self, did: str) -> bool:
        return (
            self.connected
            and did in self._fresh
            and str(self.states.get(did, {}).get(DP_ONLINE, 0)) == "1"
        )

    def _on_disconnect(
        self,
        _client: mqtt.Client,
        _userdata: Any,
        _disconnect_flags: mqtt.DisconnectFlags,
        reason_code: mqtt.ReasonCode,
        _properties: mqtt.Properties | None,
    ) -> None:
        if getattr(self, "client", None) is not None and _client is not self.client:
            return
        self.hass.loop.call_soon_threadsafe(self._set_transport_state, _client, False)
        if not self._stopping and _reason_failed(reason_code):
            _LOGGER.debug(
                "Lepro MQTT disconnected; Paho will reconnect: code=%s",
                safe_code(reason_code),
            )

    def _on_message(
        self, _client: mqtt.Client, _userdata: Any, message: mqtt.MQTTMessage
    ) -> None:
        self._log_mqtt_receive(message, "arrived")
        if self._stopping or (
            getattr(self, "client", None) is not None and _client is not self.client
        ):
            self._log_mqtt_receive(message, "inactive_connection")
            return
        try:
            parts = message.topic.split("/")
            payload = json.loads(message.payload.decode())
            if not isinstance(payload, dict):
                self._log_mqtt_receive(message, "envelope_not_object")
                _LOGGER.debug("Lepro MQTT message ignored: envelope_not_object")
                return
            secret = getattr(getattr(self, "api", None), "secret", None)
            if secret and message.topic == f"le/{secret}/act/app/exe":
                action = payload.get("d")
                if isinstance(action, dict):
                    self.hass.loop.call_soon_threadsafe(
                        self._dispatch_mqtt,
                        _client,
                        self._account_action,
                        action.get("action"),
                    )
                return
            if len(parts) < 4 or parts[0] != "le" or parts[2] != "prp":
                self._log_mqtt_receive(message, "unexpected_topic")
                return
            did = parts[1]
            if did not in self.devices:
                self._log_mqtt_receive(message, "unknown_device")
                return
            if message.topic not in subscription_topics(did):
                self._log_mqtt_receive(message, "unexpected_topic")
                return
            self._log_route_identity(did, message.topic, "receive")
            self._mqtt_summary_event(did, "replies_received")
            topic_kind = "/".join(
                parts[3:]
            )  # Already matched a fixed subscription suffix.
            self.hass.loop.call_soon_threadsafe(self._record_property_message)
            # APK MqttConnectionPool dispatches d-bearing messages as state,
            # regardless of c. Only c-only envelopes are command responses.
            if "d" not in payload:
                self._log_mqtt_receive(
                    message, "command_response" if "c" in payload else "missing_state"
                )
                if "c" in payload:
                    self.hass.loop.call_soon_threadsafe(
                        self._dispatch_mqtt,
                        _client,
                        self._command_response,
                        did,
                        payload.get("id"),
                        payload["c"],
                    )
                return
            state = payload["d"]
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            self._log_mqtt_receive(message, "invalid_json_or_topic")
            _LOGGER.debug("Lepro MQTT message ignored: invalid_json_or_topic")
            return
        if isinstance(state, dict):
            clean = _validated_state(state)
            if clean:
                accepted_fields = state_fields(clean)
                filtered = len(state) - len(clean)
                clean = infer_report(
                    clean,
                    # APK dealDpValue marks GET replies online, but a lone
                    # length answer does not prove switch power is known yet.
                    get_response=topic_kind == "getr"
                    and did.isdigit()
                    and "d204" not in state
                    and set(clean) != {"d53"},
                )
                if filtered:
                    self.hass.loop.call_soon_threadsafe(
                        self._record_report_filter, filtered, False
                    )
                    _LOGGER.debug(
                        "Lepro MQTT report filtered: device=%s rejected_fields=%s accepted_datapoints=%s",
                        device_index(getattr(self, "devices", {}), did),
                        filtered,
                        state_fields(clean),
                    )
                _LOGGER.debug(
                    "Lepro MQTT report accepted: device=%s topic_kind=%s wire_datapoints=%s "
                    "inferred_datapoints=%s effective_online=%s work_mode=%s",
                    device_index(getattr(self, "devices", {}), did),
                    topic_kind,
                    accepted_fields,
                    state_fields(set(clean) - set(accepted_fields)),
                    clean.get(DP_ONLINE),
                    clean.get("d2"),
                )
                identifier = payload.get("id")
                if topic_kind in {"getr", "dsr/app/getr"} and type(identifier) is int:
                    self.hass.loop.call_soon_threadsafe(
                        self._dispatch_mqtt,
                        _client,
                        self._apply_report,
                        did,
                        clean,
                        identifier,
                        topic_kind,
                    )
                else:
                    self.hass.loop.call_soon_threadsafe(
                        self._dispatch_mqtt,
                        _client,
                        self._apply_report,
                        did,
                        clean,
                        None,
                        topic_kind,
                    )
            else:
                self.hass.loop.call_soon_threadsafe(
                    self._record_report_filter, len(state), True
                )
                _LOGGER.debug(
                    "Lepro MQTT report rejected: device=%s supported_datapoints=%s",
                    device_index(getattr(self, "devices", {}), did),
                    state_fields(state),
                )
        else:
            self.hass.loop.call_soon_threadsafe(self._record_report_filter, 0, True)
            _LOGGER.debug(
                "Lepro MQTT report rejected: device=%s state_not_object",
                device_index(getattr(self, "devices", {}), did),
            )

    def _log_mqtt_receive(self, message: mqtt.MQTTMessage, outcome: str) -> None:
        """Identify receive-stage outcomes without printing untrusted wire values."""
        topic = getattr(message, "topic", None)
        parts = topic.split("/") if isinstance(topic, str) else []
        did = parts[1] if len(parts) >= 2 and parts[0] == "le" else None
        suffix = "/".join(parts[3:]) if len(parts) >= 4 else ""
        kind = (
            suffix
            if len(parts) >= 4
            and parts[2] == "prp"
            and suffix in {"rpt", "getr", "setr", "dsr/app/getr"}
            else "other"
        )
        _LOGGER.debug(
            "Lepro MQTT receive: device=%s topic_kind=%s outcome=%s",
            device_index(getattr(self, "devices", {}), did),
            kind,
            outcome,
        )

    def _dispatch_mqtt(
        self, client: mqtt.Client, handler: Callable, *args: Any
    ) -> None:
        if not self._stopping and client is getattr(self, "client", None):
            handler(*args)
        else:
            _LOGGER.debug("Lepro MQTT dispatch discarded: inactive_connection")

    def _account_action(self, action: Any) -> None:
        if self._stopping:
            return
        if action == "logout":
            _LOGGER.debug("Lepro account action: logout; requesting reauthentication")
            self.hass.async_create_task(self._require_reauth())
        elif action == "disDevice":
            _LOGGER.debug("Lepro account action: device_discovery_refresh")
            self._request_refresh()

    def _command_response(self, did: str, identifier: Any, code: Any) -> None:
        identifier = parse_wire_integer(identifier)
        code = parse_wire_integer(code)
        if identifier is None or code is None:
            _LOGGER.debug("Lepro command response ignored: invalid_identifier_or_code")
            return
        with self._command_lock:
            pending = self._pending_commands.get(identifier)
            if pending is None or pending[0] != did:
                return
            self._pending_commands.pop(identifier)
        if code != 0:
            _LOGGER.warning(
                "Lepro device rejected a command: device=%s code=%s %s",
                device_index(getattr(self, "devices", {}), did),
                code,
                device_details(getattr(self, "devices", {}).get(did, {})),
            )
        else:
            _LOGGER.debug(
                "Lepro command response: device=%s code=0; requesting authoritative state",
                device_index(getattr(self, "devices", {}), did),
            )

        self._query_device(did)

    def _state_query_datapoints(self, device: Mapping[str, Any]) -> tuple[str, ...]:
        """Use the same product-aware query for startup and recovery."""
        series = product_series(device)
        if series == "P1":
            return (DP_ONLINE, "d100", "d101", "d102", "d4", "d5")
        if series == "STV1":
            return (DP_ONLINE, "d1", "d2", "d3", "d4", "d5", "d50", "d52")
        family = effect_family(device, getattr(self, "effect_types", {}))
        extra = tuple(
            dict.fromkeys(
                selected[0]
                for scene in device.get("scenes", [])
                if isinstance(scene, dict)
                and (selected := selected_effect(scene, family)) is not None
            )
        )
        # MqttDpDataKt's DIY state JSON includes d50/d52/d53 even for
        # native palette products omitted from the connection-pool series list.
        if family == "smartbulb":
            extra += ("d6",)
        if uses_native_rgb(series, resolved_picker(device, PRODUCT_CONFIGS)):
            extra += ("d50", "d52", "d53")
        elif "d50" in extra:
            extra += ("d52",)
        return state_datapoints_for_series(series, extra)

    def _publish_state_query(
        self,
        client: mqtt.Client,
        did: str,
        *,
        capture_id: int | None = None,
        allow_before_subscribe: bool = False,
    ) -> bool:
        """Expose queue failure without logging topics or an external traceback."""
        if not allow_before_subscribe and self._subscribe_blocks_reads(did):
            return True
        try:
            datapoints = self._state_query_datapoints(self.devices[did])
            # The APK's ordinary bulb status request omits d6. Query scene
            # data separately so strict firmware can still return basic state.
            optional = {"d6"}
            # Keep length out of the S1 startup request and ask for it
            # separately, as v0.2.11-2 did when both strips came online.
            if product_series(self.devices[did]).startswith("S1-"):
                optional.add("d53")
            standard = tuple(dp for dp in datapoints if dp not in optional)
            payload = make_get_payload(standard)
            if capture_id is not None:
                payload["id"] = capture_id
            result = client.publish(topic_get(did), json.dumps(payload), qos=0)
            if result is None or result.rc == mqtt.MQTT_ERR_SUCCESS:
                for datapoint in datapoints:
                    if datapoint in optional and capture_id is None:
                        if (
                            datapoint == "d6"
                            and product_series(self.devices[did]) == "BC1"
                            and "d1" not in self.states.get(did, {})
                        ):
                            continue
                        self._publish_optional_state_query(client, did, datapoint)
        except Exception as err:  # noqa: BLE001 - never expose broker/library exception text
            log_failure(
                _LOGGER,
                logging.WARNING,
                "Lepro state query queue failed",
                err,
                device=device_index(self.devices, did),
            )
            return False
        if result is not None and result.rc != mqtt.MQTT_ERR_SUCCESS:
            _LOGGER.warning(
                "Lepro state query queue rejected: device=%s code=%s",
                device_index(self.devices, did),
                safe_code(result.rc),
            )
            return False
        self._log_read_publish(did, "state", result)
        _LOGGER.debug(
            "Lepro state query queued: device=%s datapoints=%s",
            device_index(self.devices, did),
            state_fields(standard),
        )
        return True

    def _publish_optional_state_query(
        self, client: mqtt.Client, did: str, datapoint: str
    ) -> None:
        if did in getattr(self, "_pending_device_subscriptions", {}):
            return
        try:
            result = client.publish(
                topic_get(did), json.dumps(make_get_payload((datapoint,))), qos=0
            )
        except Exception as err:  # noqa: BLE001 - sanitize transport exception text
            log_failure(
                _LOGGER, logging.DEBUG, "Lepro optional state query failed", err
            )
            return
        if result is not None and result.rc != mqtt.MQTT_ERR_SUCCESS:
            _LOGGER.debug(
                "Lepro optional state query rejected: code=%s", safe_code(result.rc)
            )

    def _query_device(self, did: str) -> None:
        if self.client and self.connected and did in self.devices:
            self._publish_state_query(self.client, did)

    def request_capture_state(self, did: str) -> int | None:
        """Request status and the APK light screen's full RGBIC search refresh."""
        client = self.client
        if (
            not client
            or not self.connected
            or self._stopping
            or did not in self.devices
            or self._subscribe_blocks_reads(did)
        ):
            return None
        identifier = make_get_payload()["id"]
        while (did, identifier) in self._capture_queries:
            identifier = make_get_payload()["id"]
        if any(device_id == did for device_id, _ in self._capture_queries):
            return None
        self._capture_queries[did, identifier] = {}
        self._capture_untagged[did] = {"fields": {}, "candidate": None, "reads": 1}
        status_queued = self._publish_state_query(client, did, capture_id=identifier)
        refresh_queued = self._publish_capture_refresh(client, did)
        if status_queued or refresh_queued:
            return identifier
        self.finish_capture_state(did, identifier)
        return None


    def _publish_length_power_probe(self, did: str) -> bool:
        """APK getDeviceLength: d1 and d53 on the search-device topic."""
        client = self.client
        if (
            not client
            or not self.connected
            or self._stopping
            or did not in self.devices
            or did in getattr(self, "_pending_device_subscriptions", {})
        ):
            return False
        try:
            result = client.publish(
                topic_online_probe(did), '{"d":["d1","d53"]}', qos=0
            )
        except Exception as err:  # noqa: BLE001
            log_failure(
                _LOGGER, logging.DEBUG, "Lepro length power probe failed", err
            )
            return False
        if result is not None and result.rc != mqtt.MQTT_ERR_SUCCESS:
            _LOGGER.debug(
                "Lepro length power probe rejected: device=%s code=%s",
                device_index(self.devices, did),
                safe_code(result.rc),
            )
            return False
        self._log_read_publish(did, "length_power", result)
        _LOGGER.debug(
            "Lepro length power probe queued: device=%s datapoints=%s",
            device_index(self.devices, did),
            ["d1", "d53"],
        )
        return True

    def _publish_capture_refresh(self, client: mqtt.Client, did: str) -> bool:
        """Use AIotUtils.searchDevice, as LightBaseActivity does for cloud reads."""
        try:
            result = client.publish(
                topic_online_probe(did),
                '{"d":["d1","d2","d3","d4","d5","d50","d52","d53"]}',
                qos=0,
            )
        except Exception as err:  # noqa: BLE001 - sanitize broker exception text
            log_failure(_LOGGER, logging.DEBUG, "Lepro capture state query failed", err)
            return False
        if result is not None and result.rc != mqtt.MQTT_ERR_SUCCESS:
            _LOGGER.debug(
                "Lepro capture state query rejected: code=%s", safe_code(result.rc)
            )
            return False
        self._log_read_publish(did, "capture", result)
        _LOGGER.debug(
            "Lepro capture state query queued: device=%s datapoints=%s",
            device_index(self.devices, did),
            ["d1", "d2", "d3", "d4", "d5", "d50", "d52", "d53"],
        )
        return True

    def finish_capture_state(self, did: str, identifier: int) -> None:
        """Discard fragments when Save completes, times out or is cancelled."""
        self._capture_queries.pop((did, identifier), None)
        pending = self._capture_untagged.pop(did, None)
        if pending is not None:
            _LOGGER.debug(
                "Lepro capture finished: device=%s complete=%s split_fields=%s confirmation_reads=%s",
                device_index(self.devices, did),
                did in self.capture_reports,
                sorted(pending["fields"]),
                pending["reads"],
            )

    def _expire_command(self, identifier: int) -> None:
        with self._command_lock:
            pending = self._pending_commands.pop(identifier, None)
        if pending is not None and not self._stopping:
            # Commands without an explicit ACK can still produce state reports.
            _LOGGER.debug(
                "Lepro matching command ACK not received: device=%s; requesting state",
                device_index(getattr(self, "devices", {}), pending[0]),
            )
            did = pending[0]
            self._query_device(did)
            device = self.devices.get(did)
            if (
                self.connected
                and self.client
                and device
                and is_light(device)
                and (
                    not self.device_available(did)
                    or (
                        product_series(device) == "BC1"
                        and "d1" not in self.states.get(did, {})
                    )
                )
            ):
                self._probe_online(did)

    def _probe_online(self, did: str) -> None:
        """Use the APK's power probe and BC1's full recovery request."""
        if did in getattr(self, "_pending_device_subscriptions", {}):
            return
        self._publish_online_probe(did, ["d1"])
        device = self.devices.get(did, {})
        series = product_series(device)
        if series.startswith("S1-") or series == "BC1":
            self._publish_power_query(did)
        if series == "BC1":
            self._publish_online_probe(
                did, ["d1", "d2", "d3", "d4", "d5", "d50", "d52", "d53"]
            )

    def _publish_power_query(self, did: str) -> None:
        """Read power alone on GET as well as the independent search path."""
        try:
            result = self.client.publish(topic_get(did), '{"d":["d1"]}', qos=0)
        except Exception as err:  # noqa: BLE001 - sanitize transport exception text
            log_failure(_LOGGER, logging.DEBUG, "Lepro power query failed", err)
            return
        if result is not None and result.rc != mqtt.MQTT_ERR_SUCCESS:
            _LOGGER.debug(
                "Lepro power query rejected: device=%s code=%s",
                device_index(self.devices, did),
                safe_code(result.rc),
            )
            return
        self._log_read_publish(did, "power", result)

    def _publish_online_probe(self, did: str, datapoints: list[str]) -> None:
        """Queue one independent read-only request without exposing its topic."""
        try:
            payload = json.dumps({"d": datapoints}, separators=(",", ":"))
            result = self.client.publish(topic_online_probe(did), payload, qos=0)
        except Exception as err:  # noqa: BLE001 - foreign messages can contain secrets
            log_failure(_LOGGER, logging.DEBUG, "Lepro online probe failed", err)
            return
        if result is not None and result.rc != mqtt.MQTT_ERR_SUCCESS:
            _LOGGER.debug("Lepro online probe rejected: code=%s", safe_code(result.rc))
        else:
            self._log_read_publish(did, "online_probe", result)
            _LOGGER.debug(
                "Lepro online probe queued: device=%s datapoints=%s",
                device_index(self.devices, did),
                state_fields(datapoints),
            )

    def _schedule_command_timeout(self, identifier: int) -> None:
        if self._stopping:
            return
        handle = None

        def expire() -> None:
            self._command_timers.discard(handle)
            self._expire_command(identifier)

        handle = self.hass.loop.call_later(10, expire)
        self._command_timers.add(handle)

    def _record_property_message(self) -> None:
        if not self._stopping:
            self._property_messages = getattr(self, "_property_messages", 0) + 1

    def _record_report_filter(self, fields: int, rejected: bool) -> None:
        """Count validation failures separately from ACKs and inferred fields."""
        if not self._stopping:
            self._filtered_state_fields = (
                getattr(self, "_filtered_state_fields", 0) + fields
            )
            self._rejected_state_reports = getattr(
                self, "_rejected_state_reports", 0
            ) + int(rejected)

    def _apply_report(
        self,
        did: str,
        state: dict[str, Any],
        identifier: int | None = None,
        topic_kind: str | None = None,
    ) -> None:
        """Apply a broker report on Home Assistant's event loop."""
        if self._stopping:
            return
        if not hasattr(self, "_last_report_at"):
            self._last_report_at = {}
        self._last_report_at[did] = time.monotonic()
        cached = self.states.setdefault(did, {})
        first_bc1_power = (
            product_series(self.devices.get(did, {})) == "BC1"
            and "d1" in state
            and "d1" not in cached
        )
        cached.update(state)
        if supports_effect_capture(self.devices.get(did, {})):
            self._update_capture_report(did, state, identifier, topic_kind)
        if not hasattr(self, "_fresh"):
            self._fresh = set()
        if DP_ONLINE in state:
            self._fresh.add(did)
        self._accepted_reports = getattr(self, "_accepted_reports", 0) + 1
        if not self._devices_missing_initial_state() and not getattr(
            self, "_pending_device_subscriptions", {}
        ):
            self._cancel_initial_state_retry()
        self._notify(did)
        if first_bc1_power and self.client and self.connected:
            self._publish_optional_state_query(self.client, did, "d6")
        # APK dealDpValue calls searchDevice when a non-GET status reply
        # reports online==0.
        if (
            topic_kind in {"rpt", "setr", "dsr/app/getr"}
            and str(state.get(DP_ONLINE, "")) == "0"
            and is_light(self.devices.get(did, {}))
            and self.client
            and self.connected
        ):
            self._publish_capture_refresh(self.client, did)
        if (
            topic_kind == "getr"
            and product_series(self.devices.get(did, {})).startswith("S1-")
            and set(state) == {"d53"}
            and self.client
            and self.connected
        ):
            self._publish_power_query(did)
            self._publish_length_power_probe(did)
            self._publish_capture_refresh(self.client, did)

    def _device_needs_initial_power(self, did: str, device: Mapping[str, Any]) -> bool:
        series = product_series(device)
        if series == "BC1" or series.startswith("S1-"):
            return "d1" not in self.states.get(did, {})
        return False

    def _devices_missing_initial_state(self) -> set[str]:
        """Keep querying until power is known for BC1 and S1 strips."""
        return {
            did
            for did, device in self.devices.items()
            if did not in self._fresh
            or self._device_needs_initial_power(did, device)
        }

    def _update_capture_report(
        self,
        did: str,
        report: dict[str, Any],
        identifier: int | None,
        topic_kind: str | None = None,
    ) -> None:
        """Remember brightness only when it can be tied to the current pattern."""
        if (
            report.get("d1") == 0
            or (DP_WORK_MODE in report and report[DP_WORK_MODE] != WORK_MODE_SCENE)
            or report.get(DP_ONLINE) == 0
        ):
            self.capture_reports.pop(did, None)
            pending = self._capture_untagged.get(did)
            if pending is not None:
                pending.update(fields={}, candidate=None)
            for (device_id, _), fields in self._capture_queries.items():
                if device_id == did:
                    fields.clear()
            return

        pattern = report.get("d50")
        brightness = report.get(DP_RGBIC_BRIGHTNESS)
        previous = self.capture_reports.get(did)
        if previous is not None and (
            (pattern is not None and pattern != previous[0])
            or (brightness is not None and brightness != previous[1])
        ):
            self.capture_reports.pop(did)

        for (device_id, query_id), fields in self._capture_queries.items():
            if device_id != did:
                continue
            if query_id != identifier:
                # An intervening change can supersede the query's snapshot.
                if pattern is not None or brightness is not None:
                    fields.clear()
                continue
            if pattern is not None:
                if "d50" in fields and fields["d50"] != pattern:
                    fields.clear()
                fields["d50"] = pattern
            if brightness is not None:
                fields[DP_RGBIC_BRIGHTNESS] = brightness
            if fields.keys() >= {"d50", DP_RGBIC_BRIGHTNESS}:
                pattern, brightness = fields["d50"], fields[DP_RGBIC_BRIGHTNESS]
                fields.clear()

        if pattern is not None and brightness is not None:
            self.capture_reports[did] = (pattern, brightness)
            return

        pending = self._capture_untagged.get(did)
        if pending is None or (pattern is None and brightness is None):
            return
        # The APK's getDpState request has no ID. Only collect its search
        # replies inside this Save attempt, never values from the state cache
        # or unsolicited reports. Both ordinary and search GETs can reply.
        if identifier is not None or topic_kind not in {"getr", "dsr/app/getr"}:
            pending.update(fields={}, candidate=None)
            return
        if pending.get("source") != topic_kind:
            pending.update(fields={}, candidate=None, source=topic_kind)
        fields = pending["fields"]
        for key, value in (("d50", pattern), (DP_RGBIC_BRIGHTNESS, brightness)):
            if value is not None:
                if key in fields and fields[key] != value:
                    fields.clear()
                    pending["candidate"] = None
                fields[key] = value
        if fields.keys() < {"d50", DP_RGBIC_BRIGHTNESS}:
            return
        pair = (fields["d50"], fields[DP_RGBIC_BRIGHTNESS])
        fields.clear()
        if pending["candidate"] == pair:
            self.capture_reports[did] = pair
            _LOGGER.debug(
                "Lepro capture confirmed: device=%s source=split_search_reply",
                device_index(self.devices, did),
            )
        else:
            pending["candidate"] = pair
            # Untagged fragments have no snapshot identity. Re-read both
            # fields and require agreement before storing a split pair.
            if self.client and self.connected and pending["reads"] < 3:
                pending["reads"] += 1
                self._publish_capture_refresh(self.client, did)

    def _schedule_device_updates(self) -> None:
        """Schedule availability updates from the MQTT callback thread."""
        self.hass.loop.call_soon_threadsafe(self._notify_all)

    def _notify_all(self) -> None:
        """Notify every device listener after a transport state change."""
        for did in self.devices:
            self._notify(did)

    def _notify(self, did: str) -> None:
        for listener in tuple(self.listeners):
            listener(did)

    def command(self, did: str, values: Mapping[str, Any]) -> None:
        """Publish a state command."""
        if not self.client or not self.connected or self._stopping:
            raise LeproMqttError("Lepro MQTT client is not started")
        if did not in self.devices:
            raise LeproMqttError("Unknown Lepro device")
        payload = make_set_payload(values)
        with self._command_lock:
            while payload["id"] in self._pending_commands:
                payload = make_set_payload(values)
            if len(self._pending_commands) >= 1000:
                raise LeproMqttError("Too many pending Lepro commands")
            self._pending_commands[payload["id"]] = (did, time.monotonic())
        message = json.dumps(payload, separators=(",", ":"))
        try:
            result = self.client.publish(topic_set(did), message, qos=0)
        except Exception as err:  # noqa: BLE001 - sanitize third-party errors before HA can log them
            with self._command_lock:
                self._pending_commands.pop(payload["id"], None)
            log_failure(
                _LOGGER,
                logging.DEBUG,
                "Lepro MQTT command queue failed",
                err,
                device=device_index(getattr(self, "devices", {}), did),
            )
            raise LeproMqttError("Lepro MQTT command could not be queued") from None
        if result.rc != mqtt.MQTT_ERR_SUCCESS:
            with self._command_lock:
                self._pending_commands.pop(payload["id"], None)
            _LOGGER.warning(
                "Lepro MQTT command publish failed: device=%s code=%s",
                device_index(self.devices, did),
                safe_code(result.rc),
            )
            raise LeproMqttError(
                "Lepro MQTT publish failed",
                code=safe_code(result.rc),
                reason="mqtt_publish_failed",
            )
        _LOGGER.debug(
            "Lepro command queued: device=%s datapoints=%s",
            device_index(getattr(self, "devices", {}), did),
            state_fields(values),
        )
        self.hass.loop.call_soon_threadsafe(
            self._schedule_command_timeout, payload["id"]
        )

    def listen(self, listener: Callable[[str], None]) -> Callable[[], None]:
        """Register a state listener."""
        self.listeners.add(listener)
        return lambda: self.listeners.discard(listener)

    async def async_stop(self) -> None:
        """Stop MQTT and clean up temporary certificate files."""
        self._stopping = True
        task = getattr(self, "_maintenance_task", None)
        try:
            if task is not None and task is not asyncio.current_task():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        finally:
            self._maintenance_task = None
            await self._stop_transport()

    async def _stop_transport(self) -> None:
        """Release the old connection even when disconnect raises."""
        for handle in getattr(self, "_command_timers", set()):
            handle.cancel()
        self._command_timers = set()
        if hasattr(self, "_command_lock"):
            with self._command_lock:
                self._pending_commands.clear()
        self._cancel_initial_state_retry()
        self._cancel_pool_connect_timers()
        self._fresh = set()
        client = self.client
        self.client = None
        self.connected = False
        tmp = self.tmp
        self.tmp = None
        try:
            if client:
                try:
                    await self.hass.async_add_executor_job(client.disconnect)
                except Exception as err:  # noqa: BLE001 - sanitize transport cleanup errors
                    log_failure(
                        _LOGGER,
                        logging.DEBUG,
                        "Lepro MQTT disconnect cleanup failed",
                        err,
                    )
                    if not isinstance(err, OSError):
                        raise LeproMqttError(
                            "Lepro MQTT disconnect failed",
                            reason="mqtt_shutdown_failed",
                        ) from None
                finally:
                    try:
                        await self.hass.async_add_executor_job(client.loop_stop)
                    except Exception as err:  # noqa: BLE001 - sanitize before HA logs the failure
                        log_failure(
                            _LOGGER,
                            logging.WARNING,
                            "Lepro MQTT network loop shutdown failed",
                            err,
                        )
                        raise LeproMqttError(
                            "Lepro MQTT network loop shutdown failed",
                            reason="mqtt_shutdown_failed",
                        ) from None
        finally:
            if tmp:
                try:
                    await self.hass.async_add_executor_job(tmp.cleanup)
                except Exception as err:  # noqa: BLE001 - paths can contain private information
                    log_failure(
                        _LOGGER,
                        logging.WARNING,
                        "Lepro MQTT certificate cleanup failed",
                        err,
                    )
                    raise LeproMqttError(
                        "Lepro MQTT certificate cleanup failed",
                        reason="mqtt_certificate_cleanup_failed",
                    ) from None
            if not self._stopping:
                self._notify_all()


def _validated_state(state: Mapping[str, Any]) -> dict[str, Any]:
    """Reject malformed values before APK-style inference."""
    result: dict[str, Any] = {}
    limits = {
        "online": 1,
        "d1": 1,
        "d2": 5,
        "d3": 1000,
        "d4": 1000,
        "d52": 1000,
        "d53": 100000,
        "d100": 2,
        "d102": 1,
        "d157": 1,
        "d172": 1,
    }
    for key, value in state.items():
        if key in limits:
            number = parse_wire_integer(value, allow_bool=True)
            if number is not None and 0 <= number <= limits[key]:
                result[key] = number
            elif key == "online":
                return {}
        elif key == "d5":
            from .protocol import parse_lepro_hsv

            if parse_lepro_hsv(value) is not None:
                result[key] = value
        elif (
            key == "d101"
            and value in ("000000000", "100000000")
            or key in ("d6", "d50")
            and isinstance(value, str)
            and 0 < len(value) <= 65536
        ):
            result[key] = value
    return result


def _mqtt_info(profile: Mapping[str, Any]) -> dict[str, Any]:
    info = profile.get("mqtt")
    if not isinstance(info, dict):
        raise LeproMqttError(
            "Lepro profile did not return MQTT credentials",
            reason="incomplete_mqtt_profile",
        )
    if not all(info.get(key) for key in ("host", "port", "root", "cert")):
        raise LeproMqttError(
            "Lepro profile returned incomplete MQTT credentials",
            reason="incomplete_mqtt_profile",
        )
    return info


def _reason_failed(reason_code: Any) -> bool:
    """Return true when a paho reason code represents failure."""
    if hasattr(reason_code, "is_failure"):
        return bool(reason_code.is_failure)
    try:
        return int(reason_code) != 0
    except (TypeError, ValueError):
        return bool(reason_code)


def _trusted_lepro_host(host: str | None) -> bool:
    """Allow only DNS labels beneath Lepro's production domain, never IPs."""
    return isinstance(host, str) and bool(
        re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+lepro\.com", host)
    )


def _trusted_mqtt_host(host: str | None) -> bool:
    """Permit Lepro hosts and AWS IoT data endpoints supplied by its profile."""
    return _trusted_lepro_host(host) or (
        isinstance(host, str)
        and bool(re.fullmatch(
            r"[a-z0-9]+(?:-ats)?\.iot\.[a-z]{2}(?:-[a-z]+)+-[0-9]+\.amazonaws\.com",
            host,
        ))
    )


def _validate_mqtt_endpoint(info: Mapping[str, Any]) -> tuple[str, int]:
    host = info.get("host")
    # DNS names are case-insensitive; one final dot denotes the DNS root.
    # Do not strip whitespace or multiple dots, which could hide malformed input.
    if isinstance(host, str):
        host = host.lower().removesuffix(".")
    port = info.get("port")
    if not _trusted_mqtt_host(host):
        raise LeproMqttError(
            "Lepro MQTT broker hostname is not permitted",
            reason="invalid_mqtt_host",
        )
    if type(port) not in (str, int) or str(port) != "8883":
        raise LeproMqttError(
            "Lepro MQTT broker port is not permitted",
            reason="invalid_mqtt_port",
        )
    return host, 8883

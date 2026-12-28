# Portions of this module (UniKey endpoints and client constants, the login
# flow, device certificate and websocket signing) are derived from
# aiokevoplus / pykevoplus, used under the MIT License:
#
# MIT License
#
# Copyright (c) 2016 cseelye
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""Async client for the Kevo (UniKey) cloud API.

This replaces the unmaintained ``aiokevoplus`` library (see the license notice
above and THIRD_PARTY_NOTICES.md in the repository). It talks to the same
UniKey endpoints but uses a single aiohttp session supplied by Home Assistant,
so TLS contexts are never built inside the event loop and connections are
reused instead of leaked. It has no third-party dependencies beyond aiohttp,
which Home Assistant ships with.
"""

from __future__ import annotations

import asyncio
import base64
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
import hashlib
import hmac
import html
import json
import logging
import math
import re
import secrets
import time
import traceback
from typing import Any
from urllib.parse import parse_qs, quote, urljoin, urlparse
import uuid

import aiohttp
from yarl import URL

_LOGGER = logging.getLogger(__name__)

CLIENT_ID = "cfced01c-f520-4a32-acac-7c6d2e0da80c"
CLIENT_SECRET = (
    "YgA3ADAANgBjADkAZgAxAC0AYwBiAGMAOQAtADQAOAA5ADcALQA5ADMANABiAC0A"
    "MgBlAGYAZABmADYANQBjAGIAYgA2ADAA"
)
TENANT_ID = "d2e2d217-61ff-4ac2-98d9-2aedc90ac044"
LOGIN_URL_BASE = "https://identity.unikey.com"
API_URL_BASE = "https://resi-prd-api.unikey.com"
WS_URL_BASE = "wss://resi-prd-ws.unikey.com"
INVALID_LOGIN_URL = "https://identity.unikey.com/account/loginlocal"
REDIRECT_URI = "https://mykevo.com/#/token"
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/108.0.0.0 Safari/537.36"
)

# Bolt states reported over the websocket.
BOLT_LOCKED = 1
BOLT_UNLOCKED = 2
BOLT_JAMMED = 8
BOLT_LOCKED_JAMMED = 9
BOLT_UNLOCKED_JAMMED = 10

# Command states reported over the websocket.
COMMAND_PROCESSING = 4
COMMAND_COMPLETE = 5
COMMAND_CANCELLED = 6
COMMAND_DELIVERED = 7

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)
TOKEN_REFRESH_MARGIN = 100  # seconds before expiry to refresh
WS_HEARTBEAT = 10
WS_CONNECT_TIMEOUT = 30  # aiohttp would wait up to 5 minutes for an answer
MAX_RECONNECT_DELAY = 60
# How long to wait before sending the saved password again, so that a problem at
# Kevo can't turn into a stream of sign-ins that locks the account.
SIGN_IN_INTERVAL = 300
# A command normally finishes within about 15 seconds.
COMMAND_TIMEOUT = 60
# Kevo's REST answers may lag behind its pushes by a moment.
RECENT_PUSH = 10
RECENT_OUTAGES = 20
_URL_SAFE = "!~*'()"


class KevoError(Exception):
    """Base error for the Kevo API."""


class KevoAuthError(KevoError):
    """Credentials were rejected or the session can no longer be refreshed."""


class KevoPermissionError(KevoError):
    """The account is not allowed to perform the request."""


class KevoConnectionError(KevoError):
    """The Kevo cloud could not be reached or answered unexpectedly."""


@dataclass
class KevoOutage:
    """One period without a push connection, for diagnostics."""

    started: str
    reason: str
    connected_for: int  # seconds connected before it; 0 if never
    lasted: int | None = None  # seconds; None while it's still going on
    failed_retries: int = 0
    last_error: str | None = None


@dataclass(frozen=True)
class _Watch:
    """A lock whose position will be checked."""

    timer: asyncio.TimerHandle
    # What the last command was for: True to lock, False to unlock. None if
    # there was no command, so that nothing suggests the position is wrong.
    target: bool | None


@dataclass
class KevoLock:
    """State of a single Kevo lock."""

    lock_id: str
    name: str
    firmware: str | None
    brand: str | None
    battery_level: int | None
    is_locked: bool | None
    is_jammed: bool | None
    is_locking: bool = False
    is_unlocking: bool = False
    # False when the latest REST snapshot no longer lists this lock.
    available: bool = True

    def update_from(
        self, other: KevoLock, *, keep: frozenset[str] = frozenset()
    ) -> None:
        """Copy a freshly fetched lock into this object, keeping its identity.

        Fields named in ``keep`` are left alone (they were pushed more
        recently than the fetched snapshot was taken).
        """
        for field in fields(self):
            if field.name != "lock_id" and field.name not in keep:
                setattr(self, field.name, getattr(other, field.name))

    def state_key(self) -> tuple[Any, ...]:
        """Return the fields that make up the reported state."""
        return tuple(
            getattr(self, f.name)
            for f in fields(self)
            if f.name not in _DESCRIPTIVE_FIELDS and f.name != "lock_id"
        )

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> KevoLock:
        """Build a lock from a REST ``locks`` entry."""
        state = data.get("boltState")
        return cls(
            lock_id=data["id"],
            name=data["name"],
            firmware=data.get("firmwareVersion"),
            brand=data.get("brand"),
            battery_level=parse_battery(data.get("batteryLevel")),
            is_locked=_REST_LOCKED.get(state),
            is_jammed=state in ("BoltJam", "UnlockedBoltJam", "LockedBoltJam"),
        )


_DESCRIPTIVE_FIELDS = frozenset({"name", "firmware", "brand"})
# Field groups a websocket push can set independently.
POSITION_FIELDS = frozenset({"is_locked"})
JAM_FIELDS = frozenset({"is_jammed"})
COMMAND_FIELDS = frozenset({"is_locking", "is_unlocking"})
BATTERY_FIELDS = frozenset({"battery_level"})

# REST boltState -> is_locked. A plain "BoltJam" (or a missing/unknown state)
# says nothing about the bolt position, so it maps to None (unknown).
_REST_LOCKED: dict[Any, bool] = {
    "Locked": True,
    "LockedBoltJam": True,
    "Unlocked": False,
    "UnlockedBoltJam": False,
}


def parse_battery(value: Any) -> int | None:
    """Return a battery level in percent, or None if it isn't a usable number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return max(0, min(100, int(value)))


def generate_pkce_pair() -> tuple[str, str]:
    """Return an RFC 7636 (verifier, S256 challenge) pair."""
    verifier = secrets.token_urlsafe(96)[:128]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def decode_jwt_payload(token: str) -> dict[str, Any]:
    """Decode a JWT payload without verifying it (only used to read ``sub``)."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (AttributeError, IndexError, TypeError, ValueError) as err:
        raise KevoConnectionError("Malformed identity token") from err
    if not isinstance(claims, dict) or not isinstance(claims.get("sub"), str):
        raise KevoConnectionError("Identity token has no subject")
    return claims


def _int32_le(value: int) -> list[int]:
    return list((value & 0xFFFFFFFF).to_bytes(4, "little"))


def _int16_le(value: int) -> list[int]:
    return list((value & 0xFFFF).to_bytes(2, "little"))


def _uuid_to_bytes(guid: str) -> list[int]:
    result: list[int] = []
    for index, part in enumerate(guid.split("-")):
        pairs = [part[i : i + 2] for i in range(0, len(part), 2)]
        if index < 3:
            pairs.reverse()
        result.extend(int(pair, 16) for pair in pairs)
    return result[::-1]


def _length_encoded(tag: int, data: list[int]) -> list[int]:
    return [tag, *_int16_le(len(data)), *data]


def generate_device_certificate(
    device_id: uuid.UUID, now: int, random_a: bytes, random_b: bytes
) -> str:
    """Build the device certificate the Kevo web client sends at login."""
    out = [17, 1, 0, 1, 19, 1, 0, 1, 16, 1, 0, 48]
    out += _length_encoded(18, _int32_le(1))
    out += _length_encoded(20, _int32_le(now))
    out += _length_encoded(21, _int32_le(now))
    out += _length_encoded(22, _int32_le(now + 86400))
    out += [48, 1, 0, 6]
    out += _length_encoded(49, _uuid_to_bytes(str(uuid.UUID(int=0))))
    out += _length_encoded(50, _uuid_to_bytes(str(device_id)))
    out += _length_encoded(53, list(random_a))
    out += _length_encoded(54, list(random_b))
    return base64.b64encode(bytes(out)).decode()


def describe_error(err: BaseException) -> str:
    """Describe an error without its message.

    aiohttp errors include the request URL, and the websocket URL carries the
    access token, so never log or wrap the raw exception text.
    """
    status = getattr(err, "status", None)
    return f"{type(err).__name__} (HTTP {status})" if status else type(err).__name__


def describe_unexpected(err: BaseException) -> str:
    """Describe an error that nothing expected, with where it happened."""
    frames = traceback.extract_tb(err.__traceback__)
    where = f" in {frames[-1].name}, line {frames[-1].lineno}" if frames else ""
    return f"{describe_error(err)}{where}"


def websocket_verification(cnonce: str, snonce: str) -> str:
    """Sign the nonces as required to open the websocket."""
    try:
        message = base64.b64decode(snonce) + base64.b64decode(cnonce)
    except ValueError as err:
        raise KevoConnectionError("Malformed server nonce") from err
    sign = hmac.new(base64.b64decode(CLIENT_SECRET), message, hashlib.sha512)
    return base64.b64encode(sign.digest()).decode()


# (is_locked, is_jammed); None keeps the current value.
_BOLT_STATES: dict[int, tuple[bool | None, bool]] = {
    BOLT_LOCKED: (True, False),
    BOLT_UNLOCKED: (False, False),
    BOLT_JAMMED: (None, True),
    BOLT_LOCKED_JAMMED: (True, True),
    BOLT_UNLOCKED_JAMMED: (False, True),
}


def _apply_bolt_state(lock: KevoLock, bolt: Any) -> bool:
    """Apply a pushed bolt state; return whether it says where the bolt is."""
    if (state := _BOLT_STATES.get(bolt)) is None:
        _LOGGER.debug("Unknown bolt state %s for %s", bolt, lock.lock_id)
        lock.is_locked = lock.is_jammed = None
        return True  # the old position no longer holds
    is_locked, lock.is_jammed = state
    if is_locked is None:
        return False  # jammed, wherever it is
    lock.is_locked = is_locked
    return True


def _apply_command_state(lock: KevoLock, command: dict[str, Any]) -> None:
    status = command.get("status")
    if status in (COMMAND_COMPLETE, COMMAND_CANCELLED):
        lock.is_locking = lock.is_unlocking = False
    elif status in (COMMAND_PROCESSING, COMMAND_DELIVERED):
        locking = command.get("type") == BOLT_LOCKED
        lock.is_locking, lock.is_unlocking = locking, not locking


class KevoApi:
    """Kevo cloud API client."""

    def __init__(self, session: aiohttp.ClientSession, device_id: uuid.UUID) -> None:
        """Initialise the client with a Home Assistant provided session."""
        self._session = session
        self._device_id = device_id
        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._expires_at = 0.0
        self._user_id: str | None = None
        self._credentials: tuple[str, str] | None = None
        self._password_sent: float | None = None
        self._token_lock = asyncio.Lock()
        self._fetch_lock = asyncio.Lock()
        self._locks: dict[str, KevoLock] = {}
        # Per lock and field group: count of websocket pushes that set it.
        # get_locks() keeps any group pushed while its request was in flight.
        self._push_revisions: dict[tuple[str, frozenset[str]], int] = {}
        self._pushed_at: dict[tuple[str, frozenset[str]], float] = {}
        self._lock_added_callbacks: list[Callable[[KevoLock], None]] = []
        self._lock_callbacks: list[Callable[[KevoLock], None]] = []
        self._connection_callbacks: list[Callable[[bool], None]] = []
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._connected = False
        self._was_connected = False
        self._closing = False
        self._attempts = 0
        self._connected_at = 0.0
        self._outage_began = 0.0
        self._outage_count = 0
        self._outages: deque[KevoOutage] = deque(maxlen=RECENT_OUTAGES)
        # Per lock: the check that's coming up, and the one that's running.
        self._command_watches: dict[str, _Watch] = {}
        self._command_checks: dict[str, asyncio.Task[None]] = {}
        self._on_auth_failed: Callable[[], None] | None = None

    @property
    def user_id(self) -> str | None:
        """Return the UniKey user id of the logged in account."""
        return self._user_id

    @property
    def connected(self) -> bool:
        """Return whether the push websocket is connected."""
        return self._connected

    def connection_report(self) -> dict[str, Any]:
        """Return the connection history since setup, without personal data."""
        return {
            "connected": self._connected,
            "outages": self._outage_count,
            "recent_outages": [asdict(outage) for outage in self._outages],
        }

    # ------------------------------------------------------------------ HTTP

    async def _request(
        self, method: str, url: str, **kwargs: Any
    ) -> tuple[int, Any, str]:
        """Perform a request without following redirects.

        Returns (status, headers, body text). Network failures are mapped to
        KevoConnectionError.
        """
        kwargs.setdefault("allow_redirects", False)
        kwargs.setdefault("timeout", REQUEST_TIMEOUT)
        try:
            async with self._session.request(method, url, **kwargs) as resp:
                return resp.status, resp.headers, await resp.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise KevoConnectionError(
                f"Error talking to Kevo: {describe_error(err)}"
            ) from err
        except (LookupError, UnicodeError) as err:
            raise KevoConnectionError("Unreadable answer from Kevo") from err

    @staticmethod
    def _location(headers: Any) -> str:
        """Return the full address that a sign-in step redirects to."""
        try:
            return urljoin(LOGIN_URL_BASE, headers["Location"])
        except (KeyError, TypeError, ValueError) as err:
            raise KevoConnectionError("Redirect without a usable address") from err

    @staticmethod
    def _expect(status: int, *allowed: int) -> None:
        if status not in allowed:
            raise KevoConnectionError(f"Unexpected response status {status}")

    @staticmethod
    def _json(body: str) -> Any:
        try:
            return json.loads(body)
        except ValueError as err:
            raise KevoConnectionError("Invalid JSON from Kevo") from err

    def _store_tokens(self, data: dict[str, Any], *, refresh: bool = False) -> None:
        """Store tokens from a token response.

        A refresh response may omit refresh_token and id_token (RFC 6749 6,
        OIDC Core 12.2); keep the stored values then. Login stays strict.
        """
        try:
            access_token = data["access_token"]
            if not isinstance(access_token, str):
                raise TypeError  # noqa: TRY301
            expires_at = time.time() + float(data["expires_in"])
            refresh_token = (
                data["refresh_token"]
                if not refresh
                else data.get("refresh_token") or self._refresh_token
            )
            id_token = data["id_token"] if not refresh else data.get("id_token")
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            raise KevoConnectionError("Incomplete token response") from err
        user_id = decode_jwt_payload(id_token)["sub"] if id_token else self._user_id
        if self._user_id is not None and user_id != self._user_id:
            # A renewed session must stay bound to the same account.
            raise KevoAuthError("Kevo returned a different account")
        self._access_token = access_token
        self._expires_at = expires_at
        self._refresh_token = refresh_token
        self._user_id = user_id

    async def login(self, username: str, password: str) -> None:
        """Log in through the UniKey web flow and obtain tokens."""
        verifier, challenge = generate_pkce_pair()
        certificate = generate_device_certificate(
            self._device_id,
            int(time.time()),
            secrets.token_bytes(32),
            secrets.token_bytes(32),
        )
        acr_values = (
            f"\n    appId:{CLIENT_ID}\n    tenant:{TENANT_ID}\n    tenantCode:KWK"
            f"\n    tenantClientId:{CLIENT_ID}\n    loginContext:Web"
            "\n    deviceType:Browser\n    deviceName:Chrome,(Windows)"
            "\n    deviceMake:Chrome,108.0.0.0\n    deviceModel:Windows,10"
            f"\n    deviceVersion:rp-1.0.2\n    staticDeviceId:{self._device_id}"
            f"\n    deviceCertificate:{certificate}\n    isDark:false"
        )
        status, headers, _ = await self._request(
            "GET",
            f"{LOGIN_URL_BASE}/connect/authorize",
            params={
                "client_id": CLIENT_ID,
                "redirect_uri": REDIRECT_URI,
                "response_type": "code",
                "scope": (
                    "openid email profile identity.api tumbler.api "
                    "tumbler.ws offline_access"
                ),
                "state": secrets.token_hex(16),
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "prompt": "login",
                "response_mode": "query",
                "acr_values": acr_values,
            },
        )
        self._expect(status, 302)

        status, _, body = await self._request("GET", self._location(headers))
        self._expect(status, 200)
        token_match = re.search(
            r'<input name="__RequestVerificationToken" .+ value="(.+?)"', body
        )
        client_match = re.search(
            r'<input .+ name="SerializedClient" value="(.+?)"', body
        )
        if token_match is None or client_match is None:
            raise KevoConnectionError("Kevo login page format not recognised")

        self._password_sent = time.monotonic()
        status, headers, _ = await self._request(
            "POST",
            f"{LOGIN_URL_BASE}/account/login",
            data={
                "SerializedClient": html.unescape(client_match.group(1)),
                "NumFailedAttempts": "0",
                "Username": username,
                "Password": password,
                "login": "",
                "__RequestVerificationToken": token_match.group(1),
            },
        )
        if status == 200:
            # The login form was rendered again: credentials were rejected. Any
            # other page counts too, because sending a wrong password again and
            # again is worse than asking the user once too often.
            raise KevoAuthError("Invalid credentials")
        self._expect(status, 302)
        location = self._location(headers)
        if location == INVALID_LOGIN_URL:
            raise KevoAuthError("Invalid credentials")

        status, headers, _ = await self._request("GET", location)
        self._expect(status, 302)
        fragment = urlparse(urlparse(self._location(headers)).fragment)
        codes = parse_qs(fragment.query).get("code")
        if not codes:
            raise KevoConnectionError("No authorisation code returned")

        status, _, body = await self._request(
            "POST",
            f"{LOGIN_URL_BASE}/connect/token",
            data={
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "code": codes[0],
                "code_verifier": verifier,
                "grant_type": "authorization_code",
                "redirect_uri": REDIRECT_URI,
            },
        )
        # Not an authentication error: Kevo accepted the password by now.
        self._expect(status, 200)
        self._store_tokens(self._json(body))
        self._credentials = (username, password)

    async def _sign_in_again(self) -> None:
        """Start a new session with the credentials that worked before.

        Kevo sessions end: refresh tokens expire, and one can be used up by a
        refresh whose answer never arrived. The user only has to step in when
        Kevo rejects the password itself (KevoAuthError from login).
        """
        if self._credentials is None:
            raise KevoAuthError("Refresh token rejected")
        if (
            self._password_sent is not None
            and time.monotonic() - self._password_sent < SIGN_IN_INTERVAL
        ):
            raise KevoConnectionError("Session rejected soon after signing in")
        _LOGGER.debug("Kevo ended the session, signing in again")
        # The same start as at setup; the session belongs to this client alone.
        self._session.cookie_jar.clear()
        try:
            await self.login(*self._credentials)
        except KevoAuthError:
            self._credentials = None  # never send a rejected password again
            raise

    async def _ensure_token(self, force: bool = False) -> None:
        """Refresh the access token if it is about to expire."""
        async with self._token_lock:
            if self._refresh_token is None and self._credentials is None:
                raise KevoAuthError("Not logged in")
            if not force and self._expires_at > time.time() + TOKEN_REFRESH_MARGIN:
                return
            if self._refresh_token is None:
                await self._sign_in_again()
                return
            status, _, body = await self._request(
                "POST",
                f"{LOGIN_URL_BASE}/connect/token",
                data={
                    "client_id": CLIENT_ID,
                    "client_secret": CLIENT_SECRET,
                    "grant_type": "refresh_token",
                    "refresh_token": self._refresh_token,
                },
            )
            if status in (400, 401):
                await self._sign_in_again()
                return
            self._expect(status, 200)
            self._store_tokens(self._json(body), refresh=True)

    async def _server_nonce(self) -> str:
        status, headers, _ = await self._request(
            "POST",
            f"{API_URL_BASE}/api/v2/nonces",
            json={"headers": {"Accept": "application/json"}},
        )
        self._expect(status, 200, 201)
        nonce = headers.get("x-unikey-nonce")
        if not isinstance(nonce, str) or not nonce:
            raise KevoConnectionError("No server nonce returned")
        return nonce

    async def _api_request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> Any:
        """Call the REST API, refreshing the token once on HTTP 403."""
        for attempt in range(2):
            await self._ensure_token(force=attempt > 0)
            headers = {
                "X-unikey-cnonce": base64.b64encode(secrets.token_bytes(64)).decode(),
                "X-unikey-context": "Web",
                "X-unikey-nonce": await self._server_nonce(),
                "Authorization": f"Bearer {self._access_token}",
                "Accept": "application/json",
            }
            status, _, text = await self._request(
                method, f"{API_URL_BASE}{path}", headers=headers, json=body
            )
            if status == 403:
                continue
            if status == 401:
                raise KevoPermissionError("Not permitted")
            self._expect(status, 200, 201, 202, 204)
            return self._json(text) if text else None
        # The session was just renewed, so a new password wouldn't change this.
        raise KevoPermissionError("Access denied after token refresh")

    async def get_locks(self) -> list[KevoLock]:
        """Fetch all locks on the account and merge them into the cache.

        Known locks are updated in place (entities hold these objects) and
        listeners are told about any state change. A lock that received a
        websocket push while the request was in flight keeps the pushed
        state: the REST snapshot may predate it.
        """
        # One fetch at a time, so an older snapshot can never land after a
        # newer one (e.g. options flow and reconnect refreshing together).
        async with self._fetch_lock:
            return await self._fetch_locks()

    async def _fetch_locks(self) -> list[KevoLock]:
        revisions = dict(self._push_revisions)
        started = time.monotonic()  # an answer can take a while
        data = await self._api_request("GET", f"/api/v2/users/{self._user_id}/locks")
        try:
            fetched = [KevoLock.from_api(item) for item in data["locks"]]
        except (AttributeError, KeyError, TypeError) as err:
            raise KevoConnectionError("Unexpected locks response") from err
        locks: list[KevoLock] = []
        changed: list[KevoLock] = []
        added: list[KevoLock] = []
        for new in fetched:
            if (current := self._locks.get(new.lock_id)) is None:
                self._locks[new.lock_id] = new
                locks.append(new)
                added.append(new)
                continue
            keep = self._fields_to_keep(new, revisions, started)
            before = current.state_key()
            current.update_from(new, keep=keep)
            current.available = True
            if current.state_key() != before:
                changed.append(current)
            locks.append(current)
        # Locks we know about that the snapshot no longer lists: their state
        # can't be trusted, so mark them unavailable until they reappear.
        listed = {new.lock_id for new in fetched}
        for lock_id, lock in self._locks.items():
            if lock_id not in listed and lock.available:
                lock.available = False
                changed.append(lock)
                self._check_later(lock)  # in case it was left out by mistake
        for lock in changed:
            self._notify(lock)
        for lock in added:
            self._call(self._lock_added_callbacks, lock)
        return locks

    def _fields_to_keep(
        self,
        new: KevoLock,
        revisions: dict[tuple[str, frozenset[str]], int],
        started: float,
    ) -> frozenset[str]:
        """Return the fields that this snapshot must not change."""
        keep = frozenset().union(
            *(
                group
                for group in (
                    POSITION_FIELDS,
                    JAM_FIELDS,
                    COMMAND_FIELDS,
                    BATTERY_FIELDS,
                )
                if self._push_revisions.get((new.lock_id, group), 0)
                != revisions.get((new.lock_id, group), 0)
            )
        )
        # While connected, a push from just now beats a snapshot that disagrees;
        # the check settles it. After an outage a push may have been missed. It
        # never hides a jam, though, because the message about it may be lost.
        current = self._locks[new.lock_id]
        for group in (POSITION_FIELDS, JAM_FIELDS):
            pushed = self._pushed_at.get((new.lock_id, group))
            if (
                self._connected
                and pushed is not None
                and started - pushed < RECENT_PUSH
                and (group is POSITION_FIELDS or current.is_jammed)
                and any(getattr(new, f) != getattr(current, f) for f in group)
            ):
                keep |= group
                self._check_later(current)
        # A command is only done once the position that's shown says so.
        position = (current if keep >= POSITION_FIELDS else new).is_locked
        watch = self._command_watches.get(new.lock_id)
        if watch and watch.target is not None and position != watch.target:
            keep |= COMMAND_FIELDS
        return keep

    def _bump(self, lock: KevoLock, group: frozenset[str]) -> None:
        key = (lock.lock_id, group)
        self._push_revisions[key] = self._push_revisions.get(key, 0) + 1
        self._pushed_at[key] = time.monotonic()

    @staticmethod
    def _call[T](callbacks: list[Callable[[T], None]], value: T) -> None:
        for callback in list(callbacks):
            try:
                callback(value)
            except Exception:
                # A failing listener must not end the push connection.
                _LOGGER.exception("Error in Kevo update listener")

    def _notify(self, lock: KevoLock) -> None:
        self._call(self._lock_callbacks, lock)

    def _watch_command(self, lock: KevoLock, target: bool | None) -> None:
        """Check the position once a command should have finished.

        A missing message would otherwise leave the lock on locking/unlocking,
        or on its old position, which could hide that a door is unlocked. A
        result that does arrive doesn't end the watch: it can belong to an
        earlier command.
        """
        self._stop_watching(lock.lock_id)
        timer = asyncio.get_running_loop().call_later(
            COMMAND_TIMEOUT, self._check_command, lock, target
        )
        self._command_watches[lock.lock_id] = _Watch(timer, target)

    def _check_later(self, lock: KevoLock) -> None:
        """Look at a lock once more in a minute, unless that's already planned."""
        if lock.lock_id not in self._command_watches and not self._closing:
            self._watch_command(lock, None)

    def _stop_watching(self, lock_id: str) -> None:
        if (watch := self._command_watches.pop(lock_id, None)) is not None:
            watch.timer.cancel()

    def _check_command(self, lock: KevoLock, target: bool | None) -> None:
        self._command_watches.pop(lock.lock_id, None)
        if (running := self._command_checks.get(lock.lock_id)) is not None:
            running.cancel()  # its answer would be older
        task = asyncio.get_running_loop().create_task(
            self._resolve_command(lock, target)
        )
        self._command_checks[lock.lock_id] = task

    async def _resolve_command(self, lock: KevoLock, target: bool | None) -> None:
        """Ask Kevo for the position; after a command it's unknown until then.

        The last pushed position may be from before the command, so showing
        that could report an open door as locked.
        """
        key = (lock.lock_id, POSITION_FIELDS)
        revision = self._push_revisions.get(key, 0)
        known, again = False, True
        try:
            await self.get_locks()
            known = True
        except KevoAuthError:
            again = False  # this needs the user first
            if self._on_auth_failed is not None:
                self._on_auth_failed()
        except KevoError as err:
            _LOGGER.debug("Can't check the position of %s: %s", lock.lock_id, err)
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("Error checking a lock: %s", describe_unexpected(err))
            again = False  # a bug won't fix itself, and would fill the log
        if (watch := self._command_watches.get(lock.lock_id)) is not None:
            if watch.target is None and target is not None:
                # Only a second look, but this command's outcome is still open.
                self._watch_command(lock, target)
            return  # otherwise a newer command is being watched
        lock.is_locking = lock.is_unlocking = False
        pushed = self._push_revisions.get(key, 0) != revision
        if not known and not pushed and target is not None:
            lock.is_locked = None
        if not known and again and not self._closing:
            self._watch_command(lock, target)
        self._notify(lock)

    def _stop_watching_commands(self) -> None:
        for lock_id in list(self._command_watches):
            self._stop_watching(lock_id)
        for task in self._command_checks.values():
            task.cancel()

    async def _send_command(self, lock_id: str, command: int) -> None:
        try:
            await self._api_request(
                "POST",
                f"/api/v2/users/{self._user_id}/locks/{lock_id}/commands",
                {"command": command},
            )
        except KevoConnectionError, asyncio.CancelledError:
            # Kevo may have acted on it all the same.
            self._watch_sent_command(lock_id, command)
            raise
        self._watch_sent_command(lock_id, command)

    def _watch_sent_command(self, lock_id: str, command: int) -> None:
        lock = self._locks.get(lock_id)
        if lock is not None and not self._closing:
            self._watch_command(lock, command == BOLT_LOCKED)

    async def lock(self, lock_id: str) -> None:
        """Send a lock command."""
        await self._send_command(lock_id, BOLT_LOCKED)

    async def unlock(self, lock_id: str) -> None:
        """Send an unlock command."""
        await self._send_command(lock_id, BOLT_UNLOCKED)

    # ------------------------------------------------------------- callbacks

    def register_lock_callback(
        self, callback: Callable[[KevoLock], None]
    ) -> Callable[[], None]:
        """Register a callback for lock state pushes; returns an unsubscriber."""
        self._lock_callbacks.append(callback)
        return lambda: self._lock_callbacks.remove(callback)

    def register_lock_added_callback(
        self, callback: Callable[[KevoLock], None]
    ) -> Callable[[], None]:
        """Register a callback for locks first seen by a later get_locks()."""
        self._lock_added_callbacks.append(callback)
        return lambda: self._lock_added_callbacks.remove(callback)

    def register_connection_callback(
        self, callback: Callable[[bool], None]
    ) -> Callable[[], None]:
        """Register a callback for websocket connect/disconnect."""
        self._connection_callbacks.append(callback)
        return lambda: self._connection_callbacks.remove(callback)

    def _record_failure(self, reason: str) -> None:
        """Note why the connection ended, or why a retry failed."""
        now = time.monotonic()
        if self._outages and self._outages[-1].lasted is None:
            outage = self._outages[-1]
            outage.failed_retries += 1
            outage.last_error = reason
            return
        self._outage_count += 1
        self._outage_began = now
        self._outages.append(
            KevoOutage(
                started=datetime.now(UTC).isoformat(timespec="seconds"),
                reason=reason,
                connected_for=round(now - self._connected_at) if self._connected else 0,
            )
        )

    def _set_connected(self, connected: bool, reason: str = "stopped") -> None:
        if connected and self._closing:
            return  # close() was called: never become available again
        if connected == self._connected:
            return
        self._connected = connected
        if connected:
            self._connected_at = time.monotonic()
            if self._outages and self._outages[-1].lasted is None:
                self._outages[-1].lasted = round(
                    self._connected_at - self._outage_began
                )
        if not self._closing:
            # Log transitions once (not every retry), per HA guidelines.
            if connected and self._was_connected:
                _LOGGER.info("Reconnected to the Kevo cloud")
            elif not connected:
                _LOGGER.info("Lost connection to the Kevo cloud: %s", reason)
        self._was_connected = True
        self._call(self._connection_callbacks, connected)

    # ------------------------------------------------------------- websocket

    def process_message(self, message: str) -> None:
        """Apply a websocket message; a bad message never ends the connection."""
        try:
            self._process_message(message)
        except Exception:
            _LOGGER.exception("Ignoring Kevo websocket message that failed to apply")

    def _process_message(self, message: str) -> None:
        try:
            data = json.loads(message)
        except ValueError:
            _LOGGER.debug("Ignoring non-JSON websocket message")
            return
        if not isinstance(data, dict) or data.get("messageType") != "LockStatus":
            return
        body = data.get("messageData")
        if not isinstance(body, dict):
            _LOGGER.debug("Ignoring LockStatus message without an object body")
            return
        lock = self._locks.get(str(body.get("lockId")))
        if lock is None:
            return

        if (battery := parse_battery(body.get("batteryLevel"))) is not None:
            lock.battery_level = battery
            self._bump(lock, BATTERY_FIELDS)
        if "boltState" in body:  # absent: position unchanged
            bolt = body["boltState"]
            valid = isinstance(bolt, int) and not isinstance(bolt, bool)
            if _apply_bolt_state(lock, bolt if valid else None):
                self._bump(lock, POSITION_FIELDS)
            self._bump(lock, JAM_FIELDS)
        command = body.get("command")
        if isinstance(command, dict):
            _apply_command_state(lock, command)
            self._bump(lock, COMMAND_FIELDS)
            if lock.is_locking or lock.is_unlocking:
                self._watch_command(lock, lock.is_locking)

        self._notify(lock)

    async def _websocket_url(self) -> URL:
        cnonce = base64.b64encode(secrets.token_bytes(64)).decode()
        snonce = await self._server_nonce()
        params = {
            "Authorization": f"Bearer {self._access_token}",
            "X-unikey-context": "web",
            "X-unikey-cnonce": cnonce,
            "X-unikey-nonce": snonce,
            "X-unikey-request-verification": websocket_verification(cnonce, snonce),
            "X-unikey-message-content-type": "application/json",
        }
        query = "".join(f"{k}={quote(v, safe=_URL_SAFE)}&" for k, v in params.items())
        return URL(f"{WS_URL_BASE}/v3/web/{self._user_id}?{query}", encoded=True)

    async def _websocket_session(self) -> str:
        """Connect once and process messages; return why the socket closed."""
        await self._ensure_token()
        url = await self._websocket_url()
        async with (
            asyncio.timeout(WS_CONNECT_TIMEOUT) as limit,
            self._session.ws_connect(
                url,
                heartbeat=WS_HEARTBEAT,
                headers={"User-Agent": BROWSER_USER_AGENT},
            ) as ws,
        ):
            limit.reschedule(None)  # only for connecting
            self._ws = ws
            _LOGGER.debug("Connected to Kevo websocket")
            # Events may have been missed since the last snapshot (setup, or
            # before an outage), so refresh state before marking entities
            # available. A failure (KevoError) ends this session: entities
            # stay unavailable and the backoff retries both.
            await self.get_locks()
            if self._closing:
                return "stopped"
            self._set_connected(True)
            self._attempts = 0  # only a fully restored session resets backoff
            for lock in self._locks.values():
                self._check_later(lock)  # the refresh may have been a bit behind
            async for msg in ws:
                if msg.type is aiohttp.WSMsgType.TEXT:
                    self.process_message(msg.data)
                elif msg.type is aiohttp.WSMsgType.BINARY:
                    self.process_message(msg.data.decode(errors="replace"))
                elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    break
            if (error := ws.exception()) is not None:
                return f"Connection failed: {describe_error(error)}"
            return f"Closed with code {ws.close_code}"

    async def run_websocket(
        self, on_auth_failed: Callable[[], None] | None = None
    ) -> None:
        """Keep the push websocket connected until close() is called.

        Intended to run as a background task. Reconnects with exponential
        backoff; stops and calls ``on_auth_failed`` if credentials stop working.
        """
        self._closing = False
        self._attempts = 0
        self._on_auth_failed = on_auth_failed
        try:
            await self._run_websocket_loop(on_auth_failed)
        finally:
            # Covers task cancellation (entry unload, shutdown) as well.
            self._ws = None
            self._stop_watching_commands()
            self._set_connected(False)

    async def _run_websocket_loop(
        self, on_auth_failed: Callable[[], None] | None
    ) -> None:
        unexpected: str | None = None
        while not self._closing:
            try:
                reason = await self._websocket_session()
            except KevoAuthError as err:
                _LOGGER.debug("Kevo credentials rejected while reconnecting")
                self._record_failure(str(err))
                self._set_connected(False, str(err))
                if on_auth_failed is not None:
                    on_auth_failed()
                return
            except KevoError as err:
                reason = str(err)
            except (aiohttp.ClientError, TimeoutError) as err:
                reason = describe_error(err)
                if getattr(err, "status", None) in (401, 403):
                    self._expires_at = 0  # get another token for the next try
            except Exception as err:  # noqa: BLE001
                # Ending here would leave the locks unavailable until a reload.
                # Not logged with its message, which could contain the token.
                reason = f"Unexpected {describe_unexpected(err)}"
                if reason != unexpected:  # once, not on every retry
                    _LOGGER.error("Error in the Kevo connection: %s", reason)
                unexpected = reason
            finally:
                self._ws = None

            _LOGGER.debug("Kevo websocket ended: %s", reason)
            if self._closing:
                self._set_connected(False)
                break
            self._record_failure(reason)
            self._set_connected(False, reason)
            self._attempts += 1
            await asyncio.sleep(min(2**self._attempts, MAX_RECONNECT_DELAY))

    async def close(self) -> None:
        """Stop the websocket loop and close the socket."""
        self._closing = True
        self._stop_watching_commands()
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()
        self._set_connected(False)

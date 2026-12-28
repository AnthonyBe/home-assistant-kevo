"""Tests for the Kevo cloud client (no network)."""

from __future__ import annotations

import asyncio
import base64
from collections import deque
import json
import logging
import time
from typing import Any, Self
from unittest.mock import MagicMock, patch
import uuid

import aiohttp
import pytest
from yarl import URL

from custom_components.kevo_plus import api as kevo
from custom_components.kevo_plus.api import (
    KevoApi,
    KevoAuthError,
    KevoConnectionError,
    KevoLock,
    KevoPermissionError,
)


class ScriptError(BaseException):
    """A test's script ran out; the client's own error handling can't hide it."""


DEVICE = uuid.UUID("8f14e45f-ceea-467f-a0f6-6f1d3c4b5a69")


def jwt(sub: str = "user-1") -> str:
    """Build an unsigned JWT with a subject."""
    payload = base64.urlsafe_b64encode(json.dumps({"sub": sub}).encode()).decode()
    return f"e30.{payload.rstrip('=')}.sig"


TOKENS = {
    "access_token": "access",
    "refresh_token": "refresh",
    "expires_in": 3600,
    "id_token": jwt(),
}
LOGIN_PAGE = (
    '<input name="__RequestVerificationToken" type="hidden" value="rvt" />\n'
    '<input type="hidden" name="SerializedClient" value="a&amp;b" />'
)


class FakeResponse:
    """Minimal aiohttp response stand-in."""

    def __init__(
        self, status: int = 200, body: Any = "", headers: dict[str, str] | None = None
    ) -> None:
        """Store the scripted reply."""
        self.status = status
        self.headers = headers or {}
        self._body = body if isinstance(body, str) else json.dumps(body)

    async def text(self) -> str:
        """Return the body."""
        return self._body

    async def __aenter__(self) -> Self:
        """Enter the context."""
        return self

    async def __aexit__(self, *args: object) -> None:
        """Exit the context."""


class FakeSession:
    """Replays scripted responses and records requests."""

    def __init__(self, *responses: FakeResponse | Exception) -> None:
        """Queue responses in order."""
        self.responses: deque[FakeResponse | Exception] = deque(responses)
        self.requests: list[tuple[str, str, dict[str, Any]]] = []
        self.cookie_jar = MagicMock()

    def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        """Return the next scripted response."""
        self.requests.append((method, url, kwargs))
        if not self.responses:
            raise ScriptError(f"unexpected request {method} {url}")
        item = self.responses.popleft()
        if isinstance(item, Exception):
            raise item
        return item


def nonce() -> FakeResponse:
    """Server nonce reply."""
    return FakeResponse(200, "", {"x-unikey-nonce": base64.b64encode(b"n").decode()})


def login_script(final_login: FakeResponse | None = None) -> list[FakeResponse]:
    """Responses for a successful login."""
    return [
        FakeResponse(302, "", {"Location": "/account/login?ReturnUrl=x"}),
        FakeResponse(200, LOGIN_PAGE),
        final_login or FakeResponse(302, "", {"Location": "/connect/authorize/cb"}),
        FakeResponse(
            302, "", {"Location": "https://mykevo.com/#/token?code=abc&state=s"}
        ),
        FakeResponse(200, TOKENS),
    ]


async def logged_in(*extra: FakeResponse | Exception) -> tuple[KevoApi, FakeSession]:
    """Return a client that has completed login, then serves ``extra``."""
    session = FakeSession(*login_script(), *extra)
    client = KevoApi(session, DEVICE)  # type: ignore[arg-type]
    await client.login("me@example.com", "pw")
    return client, session


async def test_login_happy_path() -> None:
    """Login walks the redirect chain and stores tokens and user id."""
    client, session = await logged_in()
    assert client.user_id == "user-1"
    methods = [(m, u.split("?")[0]) for m, u, _ in session.requests]
    assert methods == [
        ("GET", f"{kevo.LOGIN_URL_BASE}/connect/authorize"),
        ("GET", f"{kevo.LOGIN_URL_BASE}/account/login"),
        ("POST", f"{kevo.LOGIN_URL_BASE}/account/login"),
        ("GET", f"{kevo.LOGIN_URL_BASE}/connect/authorize/cb"),
        ("POST", f"{kevo.LOGIN_URL_BASE}/connect/token"),
    ]
    form = session.requests[2][2]["data"]
    assert form["SerializedClient"] == "a&b"
    assert form["__RequestVerificationToken"] == "rvt"
    assert session.requests[4][2]["data"]["code"] == "abc"
    assert all(kw["allow_redirects"] is False for _, _, kw in session.requests)


@pytest.mark.parametrize(
    "final",
    [
        FakeResponse(302, "", {"Location": kevo.INVALID_LOGIN_URL}),
        FakeResponse(200, "<form>login again</form>"),
    ],
)
async def test_login_invalid_credentials(final: FakeResponse) -> None:
    """Rejected credentials raise KevoAuthError."""
    session = FakeSession(*login_script(final)[:3])
    with pytest.raises(KevoAuthError):
        await KevoApi(session, DEVICE).login("me", "bad")  # type: ignore[arg-type]


async def test_login_page_changed() -> None:
    """An unrecognised login page is a connection error, not a crash."""
    session = FakeSession(login_script()[0], FakeResponse(200, "<html></html>"))
    with pytest.raises(KevoConnectionError):
        await KevoApi(session, DEVICE).login("me", "pw")  # type: ignore[arg-type]


async def test_network_error_is_wrapped() -> None:
    """aiohttp and timeout errors become KevoConnectionError."""
    for err in (aiohttp.ClientConnectionError("boom"), TimeoutError()):
        session = FakeSession(err)
        with pytest.raises(KevoConnectionError):
            await KevoApi(session, DEVICE).login("me", "pw")  # type: ignore[arg-type]


async def test_get_locks_parses_states() -> None:
    """REST lock list is parsed, including jam states."""
    body = {
        "locks": [
            {"id": "a", "name": "A", "boltState": "Locked", "batteryLevel": 90},
            {"id": "b", "name": "B", "boltState": "UnlockedBoltJam"},
            {"id": "c", "name": "C", "boltState": "LockedBoltJam"},
            {"id": "d", "name": "D", "boltState": "Unlocked"},
            {"id": "e", "name": "E", "boltState": "BoltJam"},
            {"id": "f", "name": "F"},
            {"id": "g", "name": "G", "boltState": "SomethingNew"},
        ]
    }
    client, session = await logged_in(nonce(), FakeResponse(200, body))
    locks = await client.get_locks()
    assert [(lk.lock_id, lk.is_locked, lk.is_jammed) for lk in locks] == [
        ("a", True, False),
        ("b", False, True),
        ("c", True, True),
        ("d", False, False),
        # Jammed with unknown position, and missing/unknown states, are
        # unknown rather than "unlocked".
        ("e", None, True),
        ("f", None, False),
        ("g", None, False),
    ]
    assert locks[0].battery_level == 90
    method, url, kwargs = session.requests[-1]
    assert (method, url) == ("GET", f"{kevo.API_URL_BASE}/api/v2/users/user-1/locks")
    assert kwargs["headers"]["Authorization"] == "Bearer access"


async def test_403_refreshes_token_then_succeeds() -> None:
    """A 403 triggers one forced token refresh and a retry."""
    refreshed = {**TOKENS, "access_token": "access2"}
    client, session = await logged_in(
        nonce(),
        FakeResponse(403),
        FakeResponse(200, refreshed),
        nonce(),
        FakeResponse(200, {}),
    )
    await client.lock("a")
    _method, url, kwargs = session.requests[-1]
    assert url.endswith("/locks/a/commands")
    assert kwargs["json"] == {"command": kevo.BOLT_LOCKED}
    assert kwargs["headers"]["Authorization"] == "Bearer access2"


async def test_403_after_a_refresh_is_not_an_auth_error() -> None:
    """The refresh worked, so the password is fine: nothing to ask the user."""
    client, _ = await logged_in(
        nonce(),
        FakeResponse(403),
        FakeResponse(200, TOKENS),
        nonce(),
        FakeResponse(403),
    )
    with pytest.raises(KevoPermissionError):
        await client.unlock("a")


async def test_401_is_permission_error() -> None:
    """401 means the account lacks rights on the lock."""
    client, _ = await logged_in(nonce(), FakeResponse(401))
    with pytest.raises(KevoPermissionError):
        await client.unlock("a")


async def test_not_logged_in() -> None:
    """Calls before login raise KevoAuthError."""
    with pytest.raises(KevoAuthError):
        await KevoApi(FakeSession(), DEVICE).get_locks()  # type: ignore[arg-type]


def _client_with_lock() -> tuple[KevoApi, KevoLock, list[KevoLock]]:
    client = KevoApi(MagicMock(), DEVICE)
    lock = KevoLock("a", "A", None, None, 50, False, False)
    client._locks = {"a": lock}
    seen: list[KevoLock] = []
    client.register_lock_callback(seen.append)
    return client, lock, seen


def _msg(**data: Any) -> str:
    return json.dumps({"messageType": "LockStatus", "messageData": data})


@pytest.mark.parametrize(
    ("bolt", "locked", "jammed"),
    [
        (kevo.BOLT_LOCKED, True, False),
        (kevo.BOLT_UNLOCKED, False, False),
        (kevo.BOLT_LOCKED_JAMMED, True, True),
        (kevo.BOLT_UNLOCKED_JAMMED, False, True),
        (kevo.BOLT_JAMMED, False, True),  # keeps previous locked value
        (99, None, None),
    ],
)
def test_process_message_bolt_states(
    bolt: int, locked: bool | None, jammed: bool | None
) -> None:
    """Websocket bolt states map onto the lock."""
    client, lock, seen = _client_with_lock()
    client.process_message(_msg(lockId="a", boltState=bolt, batteryLevel=40))
    assert (lock.is_locked, lock.is_jammed, lock.battery_level) == (
        locked,
        jammed,
        40,
    )
    assert seen == [lock]


async def test_process_message_command_progress() -> None:
    """Command status drives locking/unlocking flags."""
    client, lock, _ = _client_with_lock()
    client.process_message(
        _msg(
            lockId="a",
            boltState=kevo.BOLT_UNLOCKED,
            command={"status": kevo.COMMAND_PROCESSING, "type": kevo.BOLT_LOCKED},
        )
    )
    assert (lock.is_locking, lock.is_unlocking) == (True, False)
    client.process_message(
        _msg(
            lockId="a",
            boltState=kevo.BOLT_LOCKED,
            command={"status": kevo.COMMAND_COMPLETE, "type": kevo.BOLT_LOCKED},
        )
    )
    assert (lock.is_locking, lock.is_unlocking, lock.is_locked) == (False, False, True)
    await client.close()


@pytest.mark.parametrize(
    "message",
    [
        "not json",
        json.dumps(["list"]),
        json.dumps({"messageType": "Other"}),
        _msg(lockId="unknown", boltState=kevo.BOLT_LOCKED),
        json.dumps({"messageType": "LockStatus", "messageData": ["a"]}),
        json.dumps({"messageType": "LockStatus", "messageData": "a"}),
        json.dumps({"messageType": "LockStatus"}),
    ],
)
def test_process_message_ignored(message: str) -> None:
    """Irrelevant or malformed messages are ignored without callbacks."""
    client, lock, seen = _client_with_lock()
    client.process_message(message)
    assert seen == []
    assert lock.is_locked is False


def test_callback_unsubscribe() -> None:
    """Unsubscribing stops callbacks."""
    client, _, seen = _client_with_lock()
    client._lock_callbacks.clear()
    unsub = client.register_lock_callback(seen.append)
    unsub()
    client.process_message(_msg(lockId="a", boltState=kevo.BOLT_LOCKED))
    assert seen == []


def _legacy_certificate(device_id: str, now: int, rand: list[int]) -> str:
    """Reference implementation copied from aiokevoplus 4.3.0."""

    def int_val(v: int) -> list[int]:
        return [(v >> (8 * i)) & 255 for i in range(4)]

    def short_val(v: int) -> list[int]:
        return [(v >> (8 * i)) & 255 for i in range(2)]

    def uuid_to_bytes(guid: str) -> list[int]:
        import re  # noqa: PLC0415

        out: list[int] = []
        for i, part in enumerate(guid.split("-")):
            pieces = re.findall(".{1,2}", part)
            if i < 3:
                pieces = list(reversed(pieces))
            out.extend(int(p, 16) for p in pieces)
        return list(reversed(out))

    def enc(tag: int, arr: list[int]) -> list[int]:
        return [tag, *short_val(len(arr)), *arr]

    s = [17, 1, 0, 1, 19, 1, 0, 1, 16, 1, 0, 48]
    s += enc(18, int_val(1)) + enc(20, int_val(now)) + enc(21, int_val(now))
    s += [*enc(22, int_val(now + 86400)), 48, 1, 0, 6]
    s += enc(49, uuid_to_bytes("00000000-0000-0000-0000-000000000000"))
    s += enc(50, uuid_to_bytes(device_id))
    s += enc(53, rand[:32]) + enc(54, rand[32:])
    return base64.b64encode(bytearray(s)).decode()


def test_certificate_matches_legacy_library() -> None:
    """The device certificate is byte-identical to aiokevoplus's."""
    rand = list(range(64))
    ours = kevo.generate_device_certificate(
        DEVICE, 1_700_000_000, bytes(rand[:32]), bytes(rand[32:])
    )
    assert ours == _legacy_certificate(str(DEVICE), 1_700_000_000, rand)


def test_pkce_pair() -> None:
    """PKCE challenge is the S256 of the verifier."""
    import hashlib  # noqa: PLC0415

    verifier, challenge = kevo.generate_pkce_pair()
    assert 43 <= len(verifier) <= 128
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    assert challenge == expected.decode().rstrip("=")


@pytest.mark.parametrize("token", ["nodots", "a.!!!.c", f"a.{'e30'}.c"])
def test_bad_jwt(token: str) -> None:
    """Malformed identity tokens raise a connection error."""
    with pytest.raises(KevoConnectionError):
        kevo.decode_jwt_payload(token)


async def test_websocket_url_is_signed_and_preencoded() -> None:
    """The websocket URL carries the signed nonces without re-encoding."""
    client, _ = await logged_in(nonce())
    url = await client._websocket_url()
    assert isinstance(url, URL)
    raw = str(url)
    assert raw.startswith(f"{kevo.WS_URL_BASE}/v3/web/user-1?Authorization=Bearer%20")
    assert "X-unikey-request-verification=" in raw
    assert "X-unikey-message-content-type=application%2Fjson&" in raw


class FakeWs:
    """Async-iterable websocket stand-in."""

    def __init__(self, messages: list[aiohttp.WSMessage]) -> None:
        """Store messages."""
        self._messages = messages
        self.closed = False
        self.close_code: int | None = 1006
        self.error: BaseException | None = None

    def __aiter__(self) -> FakeWs:
        """Iterate messages."""
        return self

    async def __anext__(self) -> aiohttp.WSMessage:
        """Return the next message."""
        if not self._messages:
            raise StopAsyncIteration
        return self._messages.pop(0)

    async def close(self) -> None:
        """Close."""
        self.closed = True

    def exception(self) -> BaseException | None:
        """Return the connection error, as aiohttp does."""
        return self.error

    async def __aenter__(self) -> Self:
        """Enter."""
        return self

    async def __aexit__(self, *args: object) -> None:
        """Exit."""


class RoutedSession:
    """Fake session for the websocket loop.

    Nonces are always served; lock snapshots and token responses come from
    queues (the snapshot queue falls back to ``default``); websocket sessions
    come from ``sockets`` (a FakeWs, or a callable returning one).
    """

    def __init__(
        self,
        snapshots: list[FakeResponse | Exception],
        sockets: list[Any],
        default: dict[str, Any] | None = None,
        tokens: list[FakeResponse] | None = None,
    ) -> None:
        """Store the scripts."""
        self.snapshots: deque[FakeResponse | Exception] = deque(snapshots)
        self.tokens: deque[FakeResponse] = deque(tokens or [])
        self.sockets = sockets
        self.default = default or {"locks": []}
        self.connects = 0

    def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        """Route by URL."""
        if url.endswith("/api/v2/nonces"):
            return nonce()
        if url.endswith("/locks"):
            item = (
                self.snapshots.popleft()
                if self.snapshots
                else FakeResponse(200, self.default)
            )
            if isinstance(item, Exception):
                raise item
            return item
        if url.endswith("/connect/token") and self.tokens:
            return self.tokens.popleft()
        raise ScriptError(f"unexpected request {method} {url}")

    def ws_connect(self, url: URL, **kwargs: Any) -> FakeWs:
        """Open the next scripted websocket."""
        assert kwargs["heartbeat"] == kevo.WS_HEARTBEAT
        assert kwargs["headers"]["User-Agent"] == kevo.BROWSER_USER_AGENT
        self.connects += 1
        if not self.sockets:
            raise ScriptError("unexpected connection")
        item = self.sockets.pop(0)
        return item() if callable(item) else item


def connected_client(session: RoutedSession) -> KevoApi:
    """Return a client with valid tokens, as after login."""
    client = KevoApi(session, DEVICE)  # type: ignore[arg-type]
    client._access_token = "access"
    client._refresh_token = "refresh"
    client._expires_at = time.time() + 3600
    client._user_id = "user-1"
    return client


def snap(state: str, battery: int = 50, lock_id: str = "a") -> FakeResponse:
    """A one-lock REST snapshot."""
    return FakeResponse(
        200,
        {
            "locks": [
                {
                    "id": lock_id,
                    "name": "A",
                    "boltState": state,
                    "batteryLevel": battery,
                }
            ]
        },
    )


class ClosingWs(FakeWs):
    """A session that asks the loop to stop when it ends."""

    def __init__(self, client: KevoApi, messages: list[aiohttp.WSMessage]) -> None:
        """Remember the client."""
        super().__init__(messages)
        self._client = client

    async def __anext__(self) -> aiohttp.WSMessage:
        """Stop the loop after the last message."""
        if not self._messages:
            self._client._closing = True
        return await super().__anext__()


async def test_run_websocket_processes_and_reconnects() -> None:
    """Each connect refreshes state first; messages apply; reconnect works."""
    text = aiohttp.WSMessage(
        aiohttp.WSMsgType.TEXT, _msg(lockId="a", boltState=kevo.BOLT_LOCKED), None
    )
    binary = aiohttp.WSMessage(
        aiohttp.WSMsgType.BINARY, _msg(lockId="a", batteryLevel=33).encode(), None
    )
    closed = aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None)
    sockets: list[Any] = [FakeWs([text, binary, closed, text])]
    session = RoutedSession([snap("Unlocked", 50), snap("Unlocked", 20)], sockets)
    client = connected_client(session)
    sockets.append(ClosingWs(client, []))
    lock = KevoLock("a", "A", None, None, 99, True, False)
    client._locks = {"a": lock}
    states: list[bool] = []
    client.register_connection_callback(states.append)
    seen: list[tuple[bool | None, int | None, bool]] = []
    client.register_lock_callback(
        lambda lk: seen.append((lk.is_locked, lk.battery_level, client.connected))
    )

    with patch.object(kevo.asyncio, "sleep") as sleep:
        await client.run_websocket()

    assert seen == [
        (False, 50, False),  # first connect: snapshot applied before available
        (True, 50, True),  # text push
        (True, 33, True),  # battery-only binary push keeps the position
        (False, 20, False),  # reconnect: fresh snapshot before available again
    ]
    assert client._locks["a"] is lock
    assert session.connects == 2
    assert states == [True, False, True, False]
    sleep.assert_awaited_once_with(2)


async def test_failed_resync_then_recovery_resets_backoff() -> None:
    """A failed refresh keeps entities unavailable; recovery resets backoff.

    ws1 ok -> drop; ws2 refresh fails (500) -> stays unavailable, longer
    backoff; ws3 refresh ok -> available with fresh state -> drop -> backoff
    starts again at the initial delay; ws4 is interrupted by close().
    """
    session = RoutedSession(
        [snap("Locked"), FakeResponse(500), snap("Unlocked", 40)],
        [FakeWs([]), FakeWs([]), FakeWs([])],
        default={"locks": [{"id": "a", "name": "A", "boltState": "Unlocked"}]},
    )
    client = connected_client(session)

    def interrupted() -> FakeWs:
        client._closing = True
        return FakeWs([])

    session.sockets.append(interrupted)
    lock = KevoLock("a", "A", None, None, 50, True, False)
    client._locks = {"a": lock}
    observed: list[tuple[bool, bool | None, int | None]] = []
    client.register_connection_callback(
        lambda up: observed.append((up, lock.is_locked, lock.battery_level))
    )

    with patch.object(kevo.asyncio, "sleep") as sleep:
        await client.run_websocket()

    assert observed == [
        (True, True, 50),  # ws1
        (False, True, 50),  # ws1 dropped; ws2's failed refresh never shows
        (True, False, 40),  # ws3 recovered with the refreshed state
        (False, False, 40),  # ws3 dropped; ws4 never becomes available
    ]
    assert [c.args[0] for c in sleep.await_args_list] == [2, 4, 2]


async def test_close_during_connect_never_becomes_available() -> None:
    """close() while a connection is opening keeps entities unavailable."""
    session = RoutedSession([], [])
    client = connected_client(session)

    def closing() -> FakeWs:
        client._closing = True  # close() lands mid-handshake
        return FakeWs([])

    session.sockets.append(closing)
    states: list[bool] = []
    client.register_connection_callback(states.append)
    await client.run_websocket()
    assert states == []
    assert client.connected is False


async def test_cancelling_the_task_marks_unavailable() -> None:
    """Cancelling the background task (unload/shutdown) clears availability."""
    hold = asyncio.Event()

    class HangingWs(FakeWs):
        async def __anext__(self) -> aiohttp.WSMessage:
            await hold.wait()
            raise StopAsyncIteration

    client = connected_client(RoutedSession([], [HangingWs([])]))
    states: list[bool] = []
    client.register_connection_callback(states.append)
    task = asyncio.create_task(client.run_websocket())
    for _ in range(20):
        if client.connected:
            break
        await asyncio.sleep(0)
    assert client.connected is True
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.connected is False
    assert states == [True, False]


async def test_resync_auth_failure_reports() -> None:
    """Credentials rejected during the refresh stop the loop and start reauth."""
    session = RoutedSession(
        [snap("Locked"), FakeResponse(403)],
        [FakeWs([]), FakeWs([])],
        tokens=[FakeResponse(400)],
    )
    client = connected_client(session)
    failed = asyncio.Event()
    with patch.object(kevo.asyncio, "sleep"):
        await client.run_websocket(failed.set)
    assert failed.is_set()
    assert client.connected is False


async def test_lock_missing_from_snapshot_is_unavailable_until_listed() -> None:
    """A known lock the cloud stops listing is marked unavailable, then back."""
    both = {
        "locks": [
            {"id": "a", "name": "A", "boltState": "Locked"},
            {"id": "b", "name": "B", "boltState": "Locked"},
        ]
    }
    only_a = {"locks": [{"id": "a", "name": "A", "boltState": "Locked"}]}
    client = connected_client(
        RoutedSession(
            [
                FakeResponse(200, both),
                FakeResponse(200, only_a),
                FakeResponse(200, both),
            ],
            [],
        )
    )
    await client.get_locks()
    b = client._locks["b"]
    notified: list[tuple[str, bool]] = []
    client.register_lock_callback(
        lambda lk: notified.append((lk.lock_id, lk.available))
    )

    await client.get_locks()
    assert b.available is False
    assert client._locks["a"].available is True
    await client.get_locks()
    assert b.available is True
    assert notified == [("b", False), ("b", True)]
    assert "b" in client._command_watches  # looked for again in a minute
    await client.close()


async def test_run_websocket_auth_failure_stops() -> None:
    """If the session dies and so does the password, the loop stops and reports."""
    client, _ = await logged_in(
        FakeResponse(401), *login_script(FakeResponse(200, LOGIN_PAGE))[:3]
    )
    expire(client)
    failed = asyncio.Event()
    await client.run_websocket(failed.set)
    assert failed.is_set()
    assert client.connected is False


async def test_run_websocket_backoff_is_capped() -> None:
    """Connection failures back off exponentially up to the cap."""
    client, session = await logged_in()
    errors = [aiohttp.ClientConnectionError()] * 9
    delays: list[float] = []

    def ws_connect(url: URL, **kwargs: Any) -> FakeWs:
        raise errors.pop()

    async def fake_nonce() -> str:
        return base64.b64encode(b"n").decode()

    async def sleep(delay: float) -> None:
        delays.append(delay)
        if not errors:
            client._closing = True

    session.ws_connect = ws_connect  # type: ignore[attr-defined]
    with (
        patch.object(client, "_server_nonce", fake_nonce),
        patch.object(kevo.asyncio, "sleep", sleep),
    ):
        await client.run_websocket()
    assert delays == [2, 4, 8, 16, 32, 60, 60, 60, 60]


async def test_get_locks_updates_existing_objects_in_place() -> None:
    """Refetching keeps the objects entities hold, and adds new locks."""
    first = {"locks": [{"id": "a", "name": "A", "boltState": "Locked"}]}
    second = {
        "locks": [
            {"id": "a", "name": "A2", "boltState": "Unlocked", "batteryLevel": 5},
            {"id": "b", "name": "B", "boltState": "Locked"},
        ]
    }
    client, _ = await logged_in(
        nonce(), FakeResponse(200, first), nonce(), FakeResponse(200, second)
    )
    (original,) = await client.get_locks()
    refreshed = await client.get_locks()
    assert refreshed[0] is original
    assert (original.name, original.is_locked, original.battery_level) == (
        "A2",
        False,
        5,
    )
    assert refreshed[1].lock_id == "b"
    # Pushes still reach the original object.
    client.process_message(_msg(lockId="a", boltState=kevo.BOLT_LOCKED))
    assert original.is_locked is True


async def test_websocket_errors_never_log_the_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed handshake logs the error type/status, not the tokened URL."""
    caplog.set_level(logging.DEBUG)
    client, session = await logged_in(nonce())
    seen_url: list[str] = []

    def ws_connect(url: URL, **kwargs: Any) -> FakeWs:
        client._closing = True
        seen_url.append(str(url))
        raise aiohttp.WSServerHandshakeError(
            MagicMock(real_url=url, url=url), (), status=401, message="nope"
        )

    session.ws_connect = ws_connect  # type: ignore[attr-defined]
    await client.run_websocket()
    assert "Authorization=Bearer%20access" in seen_url[0]  # token really in URL
    assert "WSServerHandshakeError (HTTP 401)" in caplog.text
    assert "Bearer" not in caplog.text
    assert "resi-prd-ws" not in caplog.text


async def test_request_errors_are_sanitised() -> None:
    """Wrapped REST errors carry the type, not the aiohttp message."""
    err = aiohttp.ClientConnectionError("https://x/?Authorization=Bearer%20secret")
    with pytest.raises(KevoConnectionError) as exc:
        await KevoApi(FakeSession(err), DEVICE).login("me", "pw")  # type: ignore[arg-type]
    assert "secret" not in str(exc.value)
    assert "ClientConnectionError" in str(exc.value)


@pytest.mark.parametrize(
    ("response", "refresh_token"),
    [
        ({"access_token": "a2", "expires_in": 3600}, "refresh"),
        ({"access_token": "a2", "expires_in": 3600, "refresh_token": "r2"}, "r2"),
        (
            {"access_token": "a2", "expires_in": 3600, "refresh_token": None},
            "refresh",
        ),
        (
            {"access_token": "a2", "expires_in": 3600, "id_token": jwt("user-1")},
            "refresh",
        ),
    ],
)
async def test_refresh_response_may_omit_fields(
    response: dict[str, Any], refresh_token: str
) -> None:
    """A refresh without refresh_token/id_token keeps the stored values."""
    client, _ = await logged_in(FakeResponse(200, response))
    client._expires_at = 0
    await client._ensure_token()
    assert client._access_token == "a2"
    assert client._refresh_token == refresh_token
    assert client.user_id == "user-1"
    assert client._expires_at > 0


async def test_login_token_response_stays_strict() -> None:
    """Login still requires the refresh and identity tokens."""
    script = login_script()
    script[-1] = FakeResponse(200, {"access_token": "a", "expires_in": 60})
    with pytest.raises(KevoConnectionError):
        await KevoApi(FakeSession(*script), DEVICE).login("me", "pw")  # type: ignore[arg-type]


class PushDuringFetch(FakeResponse):
    """A locks response during which a websocket push arrives."""

    def __init__(self, client_ref: list[KevoApi], push: str, body: Any) -> None:
        """Store the push to deliver mid-request."""
        super().__init__(200, body)
        self._client_ref = client_ref
        self._push = push

    async def text(self) -> str:
        """Deliver the push, then return the (older) snapshot."""
        self._client_ref[0].process_message(self._push)
        return await super().text()


async def test_push_during_fetch_wins_over_older_snapshot() -> None:
    """A push received while get_locks() awaits is not overwritten.

    Cached: locked. Snapshot (taken before the push): locked. Push: unlocked.
    The lock must end up unlocked, with only the push notified.
    """
    snapshot = {
        "locks": [
            {"id": "a", "name": "A renamed", "boltState": "Locked", "batteryLevel": 9},
            {"id": "b", "name": "B", "boltState": "Unlocked", "batteryLevel": 70},
        ]
    }
    ref: list[KevoApi] = []
    push = _msg(lockId="a", boltState=kevo.BOLT_UNLOCKED, batteryLevel=60)
    client, _ = await logged_in(nonce(), PushDuringFetch(ref, push, snapshot))
    ref.append(client)
    a = KevoLock("a", "A", None, None, 60, True, False)
    b = KevoLock("b", "B", None, None, 80, True, False)
    client._locks = {"a": a, "b": b}
    notified: list[tuple[str, bool | None]] = []
    client.register_lock_callback(
        lambda lk: notified.append((lk.lock_id, lk.is_locked))
    )

    await client.get_locks()

    # Pushed state kept for "a"; descriptive fields still refreshed.
    assert (a.is_locked, a.battery_level, a.name) == (False, 60, "A renamed")
    # "b" had no push: the snapshot applies and listeners hear about it.
    assert (b.is_locked, b.battery_level) == (False, 70)
    assert notified == [("a", False), ("b", False)]


async def test_fetch_without_changes_does_not_notify() -> None:
    """An identical snapshot causes no state writes."""
    body = {
        "locks": [{"id": "a", "name": "A", "boltState": "Locked", "batteryLevel": 9}]
    }
    client, _ = await logged_in(
        nonce(), FakeResponse(200, body), nonce(), FakeResponse(200, body)
    )
    await client.get_locks()
    notified: list[KevoLock] = []
    client.register_lock_callback(notified.append)
    await client.get_locks()
    assert notified == []


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        # Odd field types are ignored field by field; nothing raises.
        ({"boltState": [1], "batteryLevel": "high"}, (None, 50, False)),
        ({"boltState": True, "command": "lock"}, (None, 50, False)),
        ({"boltState": kevo.BOLT_LOCKED, "command": ["x"]}, (True, 50, False)),
        (
            {"batteryLevel": 77.0, "command": {"status": [1], "type": {}}},
            (False, 77, False),
        ),
    ],
)
async def test_process_message_tolerates_unexpected_types(
    data: dict[str, Any], expected: tuple[bool | None, int | None, bool]
) -> None:
    """Structurally unexpected LockStatus fields never raise."""
    client, lock, seen = _client_with_lock()
    client.process_message(_msg(lockId="a", **data))
    assert (lock.is_locked, lock.battery_level, lock.is_locking) == expected
    assert seen == [lock]
    await client.close()


def test_failing_listener_does_not_break_processing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A listener that raises is logged; other listeners still run."""
    client, lock, seen = _client_with_lock()

    def boom(_: KevoLock) -> None:
        raise RuntimeError("listener bug")

    client._lock_callbacks.insert(0, boom)
    client.process_message(_msg(lockId="a", boltState=kevo.BOLT_LOCKED))
    assert seen == [lock]
    assert "Error in Kevo update listener" in caplog.text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1e309", 50),  # json -> inf: rejected, previous value kept
        ("-1e309", 50),
        ("NaN", 50),
        ("Infinity", 50),
        ("150", 100),  # clamped to a valid percentage
        ("-5", 0),
        ("77.0", 77),
        ("1" + "0" * 400, 100),  # too large for a float
    ],
)
def test_battery_values_are_finite_and_clamped(raw: str, expected: int) -> None:
    """Non-finite battery values are ignored and later messages still apply."""
    client, lock, _ = _client_with_lock()
    message = (
        '{"messageType": "LockStatus", "messageData": '
        f'{{"lockId": "a", "batteryLevel": {raw}}}}}'
    )
    client.process_message(message)
    assert lock.battery_level == expected
    client.process_message(_msg(lockId="a", boltState=kevo.BOLT_LOCKED))
    assert lock.is_locked is True


def test_any_failure_applying_a_message_is_contained(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unexpected error while applying one message is logged, not raised."""
    client, lock, seen = _client_with_lock()
    with patch.object(kevo, "_apply_bolt_state", side_effect=ValueError("bug")):
        client.process_message(_msg(lockId="a", boltState=kevo.BOLT_LOCKED))
    assert "failed to apply" in caplog.text
    client.process_message(_msg(lockId="a", boltState=kevo.BOLT_LOCKED))
    assert lock.is_locked is True
    assert seen == [lock]


class DelayedResponse(FakeResponse):
    """A response whose body is only available once ``release`` is set."""

    def __init__(self, release: asyncio.Event, body: Any) -> None:
        """Store the gate."""
        super().__init__(200, body)
        self._release = release

    async def text(self) -> str:
        """Wait for the gate."""
        await self._release.wait()
        return await super().text()


async def test_concurrent_fetches_apply_in_request_order() -> None:
    """An older snapshot can't land after a newer one.

    Fetch 1 (older: locked) is slow; fetch 2 (newer: unlocked) starts while
    it is in flight. The newer snapshot must be the one that sticks.
    """
    release = asyncio.Event()
    older = DelayedResponse(
        release, {"locks": [{"id": "a", "name": "A", "boltState": "Locked"}]}
    )
    newer = snap("Unlocked")
    client = connected_client(RoutedSession([older, newer], []))
    lock = KevoLock("a", "A", None, None, 50, None, False)
    client._locks = {"a": lock}

    first = asyncio.create_task(client.get_locks())
    await asyncio.sleep(0)
    second = asyncio.create_task(client.get_locks())
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(first, second)
    assert lock.is_locked is False


async def test_refresh_for_a_different_account_is_rejected() -> None:
    """A refreshed token for another account raises and stores nothing."""
    other = {
        "access_token": "a2",
        "refresh_token": "r2",
        "expires_in": 3600,
        "id_token": jwt("someone-else"),
    }
    client, _ = await logged_in(FakeResponse(200, other))
    client._expires_at = 0
    with pytest.raises(KevoAuthError):
        await client._ensure_token()
    assert (client._access_token, client._refresh_token, client.user_id) == (
        "access",
        "refresh",
        "user-1",
    )


@pytest.mark.parametrize(
    ("push", "expected"),
    [
        # Battery-only push: REST position applies, pushed battery kept.
        ({"batteryLevel": 11}, (False, 11)),
        # Position-only push: pushed position kept, REST battery applies.
        ({"boltState": kevo.BOLT_LOCKED}, (True, 70)),
        # Both pushed: both kept.
        ({"boltState": kevo.BOLT_LOCKED, "batteryLevel": 11}, (True, 11)),
    ],
)
async def test_fetch_merges_per_pushed_field(
    push: dict[str, Any], expected: tuple[bool, int]
) -> None:
    """Only the fields a mid-fetch push actually set are protected."""
    snapshot = {
        "locks": [{"id": "a", "name": "A", "boltState": "Unlocked", "batteryLevel": 70}]
    }
    ref: list[KevoApi] = []
    response = PushDuringFetch(ref, _msg(lockId="a", **push), snapshot)
    client, _ = await logged_in(nonce(), response)
    ref.append(client)
    lock = KevoLock("a", "A", None, None, 50, True, False)
    client._locks = {"a": lock}
    await client.get_locks()
    assert (lock.is_locked, lock.battery_level) == expected


async def test_lock_added_callback_only_for_new_locks() -> None:
    """Locks first seen by a later fetch are announced once."""
    one = {"locks": [{"id": "a", "name": "A", "boltState": "Locked"}]}
    two = {
        "locks": [
            {"id": "a", "name": "A", "boltState": "Locked"},
            {"id": "b", "name": "B", "boltState": "Locked"},
        ]
    }
    client = connected_client(
        RoutedSession(
            [FakeResponse(200, one), FakeResponse(200, two), FakeResponse(200, two)],
            [],
        )
    )
    await client.get_locks()
    added: list[str] = []
    unsub = client.register_lock_added_callback(lambda lk: added.append(lk.lock_id))
    await client.get_locks()
    await client.get_locks()
    assert added == ["b"]
    unsub()
    assert client._lock_added_callbacks == []


# ---------------------------------------------------------------- recovery


def expire(client: KevoApi, *, minutes_since_sign_in: float = 60) -> None:
    """Make the access token expire, some time after the password was sent."""
    client._expires_at = 0
    client._password_sent = time.monotonic() - minutes_since_sign_in * 60


async def test_rejected_refresh_signs_in_again_with_the_saved_password() -> None:
    """Kevo ending the session is not a reason to ask the user anything."""
    client, session = await logged_in(FakeResponse(400), *login_script())
    expire(client)
    await client._ensure_token()
    assert client._expires_at > time.time()
    session.cookie_jar.clear.assert_called_once_with()
    posts = [r[2]["data"] for r in session.requests if r[1].endswith("/account/login")]
    assert [(p["Username"], p["Password"]) for p in posts] == [
        ("me@example.com", "pw")
    ] * 2


async def test_lost_refresh_answer_recovers() -> None:
    """The refresh token was used up by a request whose answer got lost."""
    client, _ = await logged_in(TimeoutError(), FakeResponse(400), *login_script())
    expire(client)
    with pytest.raises(KevoConnectionError):
        await client._ensure_token()
    await client._ensure_token()
    assert client._expires_at > time.time()


async def test_wrong_password_when_signing_in_again_needs_the_user() -> None:
    """Only a password that Kevo rejects leads to re-authentication."""
    client, _ = await logged_in(
        FakeResponse(400), *login_script(FakeResponse(200, LOGIN_PAGE))[:3]
    )
    expire(client)
    with pytest.raises(KevoAuthError, match="Invalid credentials"):
        await client._ensure_token()


async def test_password_is_not_sent_again_soon_after() -> None:
    """A session rejected straight away must not become a stream of sign-ins."""
    client, session = await logged_in(FakeResponse(400))
    expire(client, minutes_since_sign_in=4)
    with pytest.raises(KevoConnectionError, match="soon after"):
        await client._ensure_token()
    assert not session.responses


async def test_signing_in_again_to_a_different_account_is_rejected() -> None:
    """A new session must belong to the account the locks came from."""
    script = login_script()
    script[-1] = FakeResponse(200, {**TOKENS, "id_token": jwt("someone-else")})
    client, _ = await logged_in(FakeResponse(400), *script)
    expire(client)
    with pytest.raises(KevoAuthError):
        await client._ensure_token()
    assert client.user_id == "user-1"


@pytest.mark.parametrize("step", [0, 2, 3])
@pytest.mark.parametrize("headers", [{}, {"Location": "https://[x/"}])
async def test_redirect_without_an_address(step: int, headers: dict[str, str]) -> None:
    """Each sign-in step reports a redirect that leads nowhere."""
    script = login_script()
    script[step] = FakeResponse(302, "", headers)
    with pytest.raises(KevoConnectionError, match="address"):
        await KevoApi(FakeSession(*script), DEVICE).login("me", "pw")  # type: ignore[arg-type]


async def test_unreadable_answer_is_a_connection_error() -> None:
    """Bytes that don't fit their encoding don't escape as another error."""

    class Garbled(FakeResponse):
        async def text(self) -> str:
            return b"\xff".decode("utf-8")

    client, _ = await logged_in(Garbled())
    with pytest.raises(KevoConnectionError, match="Unreadable"):
        await client._server_nonce()


def test_malformed_nonce_is_a_connection_error() -> None:
    """A nonce that isn't base64 is Kevo's problem, to be retried."""
    with pytest.raises(KevoConnectionError, match="nonce"):
        kevo.websocket_verification("AAAA", "abc")


@pytest.mark.parametrize("body", [["a"], {"locks": ["a"]}, {"locks": [None]}])
async def test_unexpected_locks_response(body: Any) -> None:
    """Whatever shape the answer has, it ends as a connection error."""
    client, _ = await logged_in(nonce(), FakeResponse(200, body))
    with pytest.raises(KevoConnectionError):
        await client.get_locks()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(55, 55), (55.9, 55), (140, 100), ("N/A", None), (True, None), (None, None)],
)
def test_rest_battery_values(raw: Any, expected: int | None) -> None:
    """The battery sensor only ever gets a percentage or nothing."""
    lock = KevoLock.from_api({"id": "a", "name": "A", "batteryLevel": raw})
    assert lock.battery_level == expected


async def test_unexpected_error_does_not_end_updates(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The loop outlives a bug, says so once, and never logs the message."""
    session = RoutedSession([], [])
    client = connected_client(session)

    def broken() -> FakeWs:
        raise RuntimeError("token=secret-token")

    session.sockets.extend([broken, broken, ClosingWs(client, [])])
    states: list[bool] = []
    client.register_connection_callback(states.append)
    with patch.object(kevo.asyncio, "sleep"):
        await client.run_websocket()
    assert states == [True, False]
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "RuntimeError in broken" in errors[0].getMessage()
    assert "secret-token" not in caplog.text


async def test_failing_connection_listener_does_not_end_updates(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One entity that can't write its state doesn't stop the others."""
    session = RoutedSession([], [])
    client = connected_client(session)
    session.sockets.append(ClosingWs(client, []))
    client.register_connection_callback(MagicMock(side_effect=ValueError("bug")))
    states: list[bool] = []
    client.register_connection_callback(states.append)
    await client.run_websocket()
    assert states == [True, False]
    assert "Error in Kevo update listener" in caplog.text


async def test_connecting_has_a_time_limit() -> None:
    """A connection that's never answered is retried; an open one stays."""

    class Unanswered(FakeWs):
        async def __aenter__(self) -> Self:
            await asyncio.sleep(3600)
            return self

    class Slow(FakeWs):
        async def __anext__(self) -> aiohttp.WSMessage:
            await asyncio.sleep(0.05)  # longer than the limit for connecting
            raise StopAsyncIteration

    session = RoutedSession([], [Unanswered([]), Slow([])])
    client = connected_client(session)
    with patch.object(kevo, "WS_CONNECT_TIMEOUT", 0.01):
        with pytest.raises(TimeoutError):
            await client._websocket_session()
        assert await client._websocket_session() == "Closed with code 1006"


async def test_connection_report() -> None:
    """Diagnostics show why the connection dropped and how the retries went."""
    dropped = FakeWs([])
    dropped.error = aiohttp.ServerTimeoutError()
    session = RoutedSession(
        [snap("Locked"), FakeResponse(500), snap("Locked"), snap("Locked")],
        [dropped, FakeWs([]), FakeWs([])],
    )
    client = connected_client(session)
    session.sockets.append(ClosingWs(client, []))
    with patch.object(kevo.asyncio, "sleep"):
        await client.run_websocket()
    report = client.connection_report()
    assert (report["connected"], report["outages"]) == (False, 2)
    first, second = report["recent_outages"]
    assert first["reason"] == "Connection failed: ServerTimeoutError"
    assert first["failed_retries"] == 1
    assert first["last_error"] == "Unexpected response status 500"
    assert first["lasted"] == 0
    assert second["reason"] == "Closed with code 1006"
    assert (second["failed_retries"], second["last_error"]) == (0, None)


async def test_only_recent_outages_are_kept() -> None:
    """The report can't grow without end, but the count stays right."""
    client = connected_client(RoutedSession([], []))
    for _ in range(kevo.RECENT_OUTAGES + 5):
        client._set_connected(True)
        client._record_failure("x")
        client._set_connected(False)
    report = client.connection_report()
    assert report["outages"] == kevo.RECENT_OUTAGES + 5
    assert len(report["recent_outages"]) == kevo.RECENT_OUTAGES


def _locking(status: int = kevo.COMMAND_PROCESSING) -> str:
    return _msg(
        lockId="a",
        boltState=kevo.BOLT_UNLOCKED,
        command={"status": status, "type": kevo.BOLT_LOCKED},
    )


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (snap("Locked"), True),  # it had worked; the last push said unlocked
        (snap("Unlocked"), False),
        (FakeResponse(500), None),  # better unknown than possibly wrong
    ],
)
async def test_command_without_a_result_asks_for_the_position(
    answer: FakeResponse, expected: bool | None
) -> None:
    """A missing result neither hides the position nor shows an old one."""
    client = connected_client(RoutedSession([answer], []))
    lock = KevoLock("a", "A", None, None, 50, False, False)
    client._locks = {"a": lock}
    seen: list[tuple[bool, bool | None]] = []
    client.register_lock_callback(lambda lk: seen.append((lk.is_locking, lk.is_locked)))
    client.process_message(_locking())
    client._stop_watching("a")
    await client._resolve_command(lock, True)
    assert seen[0] == (True, False)
    assert seen[-1] == (False, expected)
    # Without an answer it keeps asking, still because of that command.
    watch = client._command_watches.get("a")
    assert (watch is not None and watch.target is True) is (expected is None)
    await client.close()


async def test_late_result_wins_over_the_check() -> None:
    """A push that arrives during the check is newer, so it stays."""
    client = connected_client(RoutedSession([], []))
    lock = KevoLock("a", "A", None, None, 50, False, False)
    client._locks = {"a": lock}

    async def failing_get_locks() -> None:
        client.process_message(_msg(lockId="a", boltState=kevo.BOLT_LOCKED))
        raise KevoConnectionError("x")

    lock.is_locking = True
    with patch.object(client, "get_locks", failing_get_locks):
        await client._resolve_command(lock, True)
    assert (lock.is_locking, lock.is_locked) == (False, True)
    assert "a" in client._command_watches  # the check itself failed: once more
    await client.close()


async def test_check_leaves_a_newer_command_alone() -> None:
    """A command that starts during the check keeps its own timer and state."""
    client = connected_client(RoutedSession([], []))
    lock = KevoLock("a", "A", None, None, 50, False, False)
    client._locks = {"a": lock}

    async def get_locks() -> None:
        client.process_message(_locking())

    with patch.object(client, "get_locks", get_locks):
        await client._resolve_command(lock, True)
    assert lock.is_locking is True
    await client.close()


async def test_closing_stops_the_check() -> None:
    """Unloading the integration leaves no task behind."""
    client = connected_client(RoutedSession([], []))
    lock = KevoLock("a", "A", None, None, 50, False, False)
    with patch.object(client, "get_locks", lambda: asyncio.sleep(3600)):
        client._check_command(lock, True)
        (task,) = client._command_checks.values()
        await asyncio.sleep(0)
        await client.close()
        await asyncio.wait([task])
    assert task.cancelled()


async def test_command_watch_lasts_until_its_check() -> None:
    """Progress restarts the timer, a result doesn't end it, close() does."""
    client = connected_client(RoutedSession([], []))
    client._locks = {"a": KevoLock("a", "A", None, None, 50, False, False)}
    client.process_message(_locking())
    first = client._command_watches["a"].timer
    client.process_message(_locking(kevo.COMMAND_DELIVERED))
    second = client._command_watches["a"].timer
    assert first.cancelled()
    client.process_message(_locking(kevo.COMMAND_COMPLETE))
    assert client._locks["a"].is_locking is False
    assert not second.cancelled()
    await client.close()
    assert second.cancelled()
    client._watch_sent_command("a", kevo.BOLT_LOCKED)
    client._check_later(client._locks["a"])
    assert client._command_watches == {}  # nothing new after close()


@pytest.mark.parametrize(
    ("snapshot", "unlocking"), [("Locked", True), ("Unlocked", False)]
)
async def test_snapshot_during_a_command(snapshot: str, unlocking: bool) -> None:
    """A reconnect mid-unlock must not make the door look locked."""
    client = connected_client(RoutedSession([snap(snapshot)], []))
    lock = KevoLock("a", "A", None, None, 50, True, False)
    client._locks = {"a": lock}
    client.process_message(
        _msg(
            lockId="a",
            boltState=kevo.BOLT_LOCKED,
            command={"status": kevo.COMMAND_PROCESSING, "type": kevo.BOLT_UNLOCKED},
        )
    )
    await client.get_locks()
    assert lock.is_unlocking is unlocking
    assert "a" in client._command_watches
    await client.close()


async def test_accepted_command_without_any_push_is_checked() -> None:
    """Kevo accepts an unlock and then says nothing at all."""
    lock = KevoLock("a", "A", None, None, 50, True, False)
    client, _ = await logged_in(
        nonce(), FakeResponse(200), nonce(), snap("Unlocked"), nonce()
    )
    client._locks = {"a": lock}
    with patch.object(kevo, "COMMAND_TIMEOUT", 0.01):
        await client.unlock("a")
        assert client._command_watches["a"].target is False
        await asyncio.sleep(0.05)
    assert lock.is_locked is False


@pytest.mark.parametrize("during", [True, False])
async def test_result_of_an_earlier_command_does_not_end_the_check(
    during: bool,
) -> None:
    """Lock, then unlock; only the lock's result arrives. The door is open."""
    client = connected_client(RoutedSession([snap("Unlocked")], []))
    lock = KevoLock("a", "A", None, None, 50, False, False)
    client._locks = {"a": lock}
    locked = _msg(
        lockId="a",
        boltState=kevo.BOLT_LOCKED,
        command={"status": kevo.COMMAND_COMPLETE, "type": kevo.BOLT_LOCKED},
    )

    async def request(method: str, path: str, body: Any) -> None:
        if during and body["command"] == kevo.BOLT_UNLOCKED:
            client.process_message(locked)

    with patch.object(kevo, "COMMAND_TIMEOUT", 0.02):
        with patch.object(client, "_api_request", request):
            await client.lock("a")
            await client.unlock("a")
        if not during:
            client.process_message(locked)
        assert lock.is_locked is True
        await asyncio.sleep(0.05)
    assert lock.is_locked is False


@pytest.mark.parametrize(
    "error", [KevoConnectionError("no answer"), asyncio.CancelledError()]
)
async def test_unanswered_command_is_checked_too(error: BaseException) -> None:
    """Kevo can act on a command although nobody waited for its answer."""
    client = connected_client(RoutedSession([], []))
    client._locks = {"a": KevoLock("a", "A", None, None, 50, True, False)}
    with (
        patch.object(client, "_api_request", side_effect=error),
        pytest.raises(type(error)),
    ):
        await client.unlock("a")
    assert client._command_watches["a"].target is False
    await client.close()


async def test_check_stops_when_the_user_is_needed() -> None:
    """With rejected credentials, asking every minute makes no sense."""
    client = connected_client(RoutedSession([], []))
    lock = KevoLock("a", "A", None, None, 50, True, False)
    client._on_auth_failed = MagicMock()
    with patch.object(client, "get_locks", side_effect=KevoAuthError("x")):
        await client._resolve_command(lock, False)
    client._on_auth_failed.assert_called_once_with()
    assert lock.is_locked is None
    assert client._command_watches == {}


async def test_unexpected_error_during_the_check(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Whatever goes wrong, the lock ends up unknown and not on locking."""
    client = connected_client(RoutedSession([], []))
    lock = KevoLock("a", "A", None, None, 50, False, False, is_locking=True)
    with patch.object(client, "get_locks", side_effect=RuntimeError("secret")):
        await client._resolve_command(lock, True)
    assert (lock.is_locking, lock.is_locked) == (False, None)
    assert client._command_watches == {}
    assert "RuntimeError" in caplog.text
    assert "secret" not in caplog.text


async def test_newer_check_replaces_a_slow_one() -> None:
    """A slow, older answer can't overwrite what the newer check finds."""
    client = connected_client(RoutedSession([], []))
    lock = KevoLock("a", "A", None, None, 50, False, False)
    with patch.object(client, "get_locks", lambda: asyncio.sleep(3600)):
        client._check_command(lock, True)
        first = client._command_checks["a"]
        await asyncio.sleep(0)
        client._check_command(lock, True)
        await asyncio.wait([first])
        assert first.cancelled()
        second = client._command_checks["a"]
        await client.close()
        await asyncio.wait([second])


async def test_end_of_the_loop_stops_watching() -> None:
    """Rejected credentials end the loop without leaving a timer behind."""
    session = RoutedSession([FakeResponse(403)], [], tokens=[FakeResponse(400)])
    client = connected_client(session)
    client._locks = {"a": KevoLock("a", "A", None, None, 50, False, False)}
    client.process_message(_locking())
    timer = client._command_watches["a"].timer
    client._expires_at = 0
    await client.run_websocket()
    assert timer.cancelled()


async def test_rejected_password_is_never_sent_again() -> None:
    """After Kevo rejects the saved password, it's up to the user."""
    client, session = await logged_in(
        FakeResponse(400),
        *login_script(FakeResponse(200, LOGIN_PAGE))[:3],
        FakeResponse(400),
    )
    expire(client)
    with pytest.raises(KevoAuthError):
        await client._ensure_token()
    expire(client)
    with pytest.raises(KevoAuthError):
        await client._ensure_token()
    posts = [r for r in session.requests if r[1].endswith("/account/login")]
    assert len(posts) == 2  # setup, and the one that was rejected


async def test_sign_in_records_when_the_password_was_sent() -> None:
    """The pause applies after setup and after a sign-in that failed halfway."""
    client, session = await logged_in(
        FakeResponse(400),  # right after setup: not again yet
        FakeResponse(400),
        *login_script()[:3],
        FakeResponse(500),  # accepted the password, then failed
        FakeResponse(400),
    )
    client._expires_at = 0
    with pytest.raises(KevoConnectionError, match="soon after"):
        await client._ensure_token()
    expire(client)
    with pytest.raises(KevoConnectionError, match="500"):
        await client._ensure_token()
    with pytest.raises(KevoConnectionError, match="soon after"):
        await client._ensure_token()
    assert not session.responses


async def test_rejected_code_is_not_a_rejected_password() -> None:
    """Kevo accepted the password by then, so this is worth a retry."""
    script = login_script()
    script[-1] = FakeResponse(400)
    with pytest.raises(KevoConnectionError):
        await KevoApi(FakeSession(*script), DEVICE).login("me", "pw")  # type: ignore[arg-type]


async def test_missing_refresh_token_signs_in_again() -> None:
    """Without a refresh token, the saved password still works."""
    client, _ = await logged_in(*login_script())
    client._refresh_token = None
    await client._ensure_token()  # still valid: nothing to do
    expire(client)
    await client._ensure_token()
    assert client._refresh_token == "refresh"


@pytest.mark.parametrize("status", [401, 403])
async def test_refused_connection_gets_another_token(status: int) -> None:
    """A token that Kevo no longer accepts isn't kept until it expires."""
    session = RoutedSession([], [], tokens=[FakeResponse(200, TOKENS)])
    client = connected_client(session)

    def refused() -> FakeWs:
        raise aiohttp.WSServerHandshakeError(MagicMock(), (), status=status)

    session.sockets.extend([refused, ClosingWs(client, [])])
    with patch.object(kevo.asyncio, "sleep"):
        await client.run_websocket()
    assert not session.tokens


@pytest.mark.parametrize(
    ("connected", "age", "locked"),
    [
        (True, 0, False),  # the snapshot lags behind the push
        (True, 11, True),  # an old push says nothing about now
        (False, 0, True),  # a reconnect: a newer push may have been missed
    ],
)
async def test_recent_push_beats_a_snapshot_that_disagrees(
    connected: bool, age: float, locked: bool
) -> None:
    """Someone opens the door just as a check for another lock is running."""
    client = connected_client(RoutedSession([snap("Locked")], []))
    lock = KevoLock("a", "A", None, None, 50, True, False)
    client._locks = {"a": lock}
    client._connected = connected
    client.process_message(_msg(lockId="a", boltState=kevo.BOLT_UNLOCKED))
    client._pushed_at["a", kevo.POSITION_FIELDS] -= age
    await client.get_locks()
    assert lock.is_locked is locked
    # A push that won is checked once more.
    assert ("a" in client._command_watches) is (not locked)
    await client.close()


async def test_slow_answer_does_not_make_a_push_look_old() -> None:
    """What counts is how fresh the push was when the question was asked."""
    client = connected_client(RoutedSession([], []))
    lock = KevoLock("a", "A", None, None, 50, True, False)
    client._locks = {"a": lock}
    client._connected = True
    client.process_message(_msg(lockId="a", boltState=kevo.BOLT_UNLOCKED))

    async def slow(*args: Any) -> Any:
        client._pushed_at["a", kevo.POSITION_FIELDS] -= 15  # as if 15 seconds went by
        return {"locks": [{"id": "a", "name": "A", "boltState": "Locked"}]}

    before = time.monotonic()
    with (
        patch.object(client, "_api_request", slow),
        patch.object(kevo.time, "monotonic", side_effect=[before - 15, before]),
    ):
        await client.get_locks()
    assert lock.is_locked is False
    await client.close()


async def test_progress_without_a_position_is_no_proof_of_it() -> None:
    """A bare "complete" must not protect an old position from a snapshot."""
    client = connected_client(RoutedSession([snap("Unlocked")], []))
    lock = KevoLock("a", "A", None, None, 50, True, False)
    client._locks = {"a": lock}
    client._connected = True
    client.process_message(
        _msg(lockId="a", command={"status": kevo.COMMAND_COMPLETE, "type": 2})
    )
    await client.get_locks()
    assert lock.is_locked is False
    await client.close()


async def test_position_is_checked_again_after_connecting() -> None:
    """The refresh after an outage can be behind, with no push to correct it."""
    checked = asyncio.Event()

    class OpenWs(FakeWs):
        async def __anext__(self) -> aiohttp.WSMessage:
            await checked.wait()
            client._closing = True
            raise StopAsyncIteration

    session = RoutedSession([snap("Locked"), snap("Unlocked")], [OpenWs([])])
    client = connected_client(session)
    lock = KevoLock("a", "A", None, None, 50, True, False)
    client._locks = {"a": lock}
    client.register_lock_callback(lambda lk: lk.is_locked is False and checked.set())
    with patch.object(kevo, "COMMAND_TIMEOUT", 0):
        async with asyncio.timeout(5):
            await client.run_websocket()
    assert lock.is_locked is False


async def test_failed_routine_check_keeps_the_position() -> None:
    """Without a command there's no reason to doubt it, only to ask again."""
    client = connected_client(RoutedSession([FakeResponse(500)], []))
    lock = KevoLock("a", "A", None, None, 50, True, False)
    client._locks = {"a": lock}
    client._check_later(lock)
    planned = client._command_watches["a"]
    client._check_later(lock)
    assert client._command_watches["a"] is planned  # not postponed
    client._stop_watching("a")
    await client._resolve_command(lock, None)
    assert lock.is_locked is True
    assert client._command_watches["a"].target is None
    await client.close()


async def test_second_look_remembers_the_command() -> None:
    """A fresh push postpones the check; a failure then still means unknown."""
    client = connected_client(RoutedSession([snap("Unlocked"), FakeResponse(500)], []))
    lock = KevoLock("a", "A", None, None, 50, True, False)
    client._locks = {"a": lock}
    client._connected = True
    client.process_message(_msg(lockId="a", boltState=kevo.BOLT_LOCKED))
    await client._resolve_command(lock, False)  # after an unlock
    assert lock.is_locked is True  # the push wins for now
    target = client._command_watches["a"].target
    assert target is False
    client._stop_watching("a")
    await client._resolve_command(lock, target)
    assert lock.is_locked is None
    await client.close()


async def test_jam_without_a_position_does_not_protect_the_old_one() -> None:
    """Jammed says nothing about where the bolt is, so the snapshot counts."""
    client = connected_client(RoutedSession([snap("Unlocked")], []))
    lock = KevoLock("a", "A", None, None, 50, True, False)
    client._locks = {"a": lock}
    client._connected = True
    client.process_message(_msg(lockId="a", boltState=kevo.BOLT_JAMMED))
    assert (lock.is_locked, lock.is_jammed) == (True, True)
    await client.get_locks()
    # The jam itself is news, so that stays.
    assert (lock.is_locked, lock.is_jammed) == (False, True)
    await client.close()


@pytest.mark.parametrize(
    ("shown", "pushed", "snapshot"),
    [
        (False, kevo.BOLT_LOCKED_JAMMED, "Unlocked"),
        (True, kevo.BOLT_UNLOCKED_JAMMED, "Locked"),
        (True, kevo.BOLT_JAMMED, "Locked"),
        (True, kevo.BOLT_JAMMED, "Unlocked"),
    ],
)
async def test_lagging_snapshot_does_not_clear_a_fresh_jam(
    shown: bool, pushed: int, snapshot: str
) -> None:
    """A jammed lock must not look safely locked because Kevo's data lags."""
    client = connected_client(RoutedSession([snap(snapshot)] * 2, []))
    lock = KevoLock("a", "A", None, None, 50, shown, False)
    client._locks = {"a": lock}
    client._connected = True
    client.process_message(_msg(lockId="a", boltState=pushed))
    await client.get_locks()
    assert lock.is_jammed is True
    assert "a" in client._command_watches  # looked at again in a minute
    client._pushed_at["a", kevo.JAM_FIELDS] -= kevo.RECENT_PUSH + 1
    await client.get_locks()
    assert lock.is_jammed is False
    await client.close()


@pytest.mark.parametrize(
    ("bolt", "snapshot"),
    [(kevo.BOLT_LOCKED, "LockedBoltJam"), (kevo.BOLT_UNLOCKED, "UnlockedBoltJam")],
)
async def test_fresh_push_does_not_hide_a_jam(bolt: int, snapshot: str) -> None:
    """The message about the jam got lost, but the snapshot knows about it."""
    client = connected_client(RoutedSession([snap(snapshot)], []))
    lock = KevoLock("a", "A", None, None, 50, None, False)
    client._locks = {"a": lock}
    client._connected = True
    client.process_message(_msg(lockId="a", boltState=bolt))
    await client.get_locks()
    assert lock.is_jammed is True
    await client.close()


async def test_jam_during_a_failed_check_leaves_the_position_unknown() -> None:
    """A jam that arrives meanwhile doesn't confirm the position either."""
    client = connected_client(RoutedSession([], []))
    lock = KevoLock("a", "A", None, None, 50, True, False)
    client._locks = {"a": lock}

    async def failing_get_locks() -> None:
        client.process_message(_msg(lockId="a", boltState=kevo.BOLT_JAMMED))
        raise KevoConnectionError("x")

    with patch.object(client, "get_locks", failing_get_locks):
        await client._resolve_command(lock, False)
    assert (lock.is_locked, lock.is_jammed) == (None, True)
    await client.close()


async def test_command_is_not_done_while_the_old_position_is_shown() -> None:
    """An unlock stays "unlocking" when a fresh "locked" push is kept."""
    client = connected_client(RoutedSession([snap("Unlocked")], []))
    lock = KevoLock("a", "A", None, None, 50, True, False)
    client._locks = {"a": lock}
    client._connected = True
    client.process_message(
        _msg(
            lockId="a",
            boltState=kevo.BOLT_LOCKED,
            command={"status": kevo.COMMAND_PROCESSING, "type": kevo.BOLT_UNLOCKED},
        )
    )
    await client.get_locks()  # for another lock, say
    assert (lock.is_locked, lock.is_unlocking) == (True, True)
    await client.close()

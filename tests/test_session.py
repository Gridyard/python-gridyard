"""Test the encrypted session against the fake device."""

import hashlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from unittest.mock import MagicMock, patch

import aiohttp
import pytest
from aiohttp.test_utils import TestServer

from gridyard import (
    CannotConnect,
    DeviceSession,
    FirmwareTooOld,
    GridyardError,
    InvalidAuth,
    LocalPasswordRequired,
    LoginPaused,
    SessionLost,
    SetupCodeRequired,
    local_password_valid,
)
from gridyard.client import WAIT_ERRORS

from .conftest import SETUP_CODE, TIMEOUT_S
from .device import FakeDevice

DATA = b'{"api":1}'


async def test_request_is_encrypted(
    device: FakeDevice, make_session: Callable[..., DeviceSession]
) -> None:
    """Test a request is encrypted on the way and the response comes back decrypted."""
    session = make_session()

    assert await session.request("echo", DATA) == DATA
    assert await session.request("echo", b"second") == b"second"
    assert device.applied == [("echo", DATA), ("echo", b"second")]
    assert DATA not in device.last_raw_request


async def test_wrong_setup_code(make_session: Callable[..., DeviceSession]) -> None:
    """Test the device rejects a wrong setup code."""
    session = make_session("AAAABBBBCCCD")

    with pytest.raises(InvalidAuth):
        await session.connect()


@pytest.mark.parametrize("setup_code", [SETUP_CODE, "AAAABBBBCCCD"])
async def test_login_paused(
    make_session: Callable[..., DeviceSession], device: FakeDevice, setup_code: str
) -> None:
    """Test a refused first step says nothing about the code, right or wrong."""
    device.login_paused = True
    session = make_session(setup_code)

    with pytest.raises(LoginPaused) as error:
        await session.connect()

    assert isinstance(error.value, CannotConnect)
    assert not isinstance(error.value, InvalidAuth)


async def test_login_after_pause(
    make_session: Callable[..., DeviceSession], device: FakeDevice
) -> None:
    """Test a session that worked before logs in again once the pause is over."""
    session = make_session()
    await session.connect()
    device.lost_responses = 1
    device.login_paused = True

    with pytest.raises(LoginPaused):
        await session.request("echo", DATA)
    device.login_paused = False

    assert await session.request("echo", DATA) == DATA


async def test_login_interrupted(
    make_session: Callable[..., DeviceSession], device: FakeDevice
) -> None:
    """Test a refused second step is a rejected code, and the next login works.

    The client cannot tell a wrong code from another login in between, not even with a
    code that worked before; the caller decides how often to try.
    """
    session = make_session()
    await session.connect()
    device.lost_responses = 1
    device.interrupted_logins = 1

    with pytest.raises(InvalidAuth):
        await session.request("echo", DATA)

    assert await session.request("echo", DATA) == DATA


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (aiohttp.ServerDisconnectedError(), InvalidAuth),
        (aiohttp.ClientOSError(104, "Connection reset by peer"), InvalidAuth),
        (aiohttp.ClientConnectionResetError("closing"), InvalidAuth),
        (
            aiohttp.ClientConnectorError(MagicMock(), OSError(113, "No route to host")),
            CannotConnect,
        ),
        (aiohttp.ServerTimeoutError("read"), CannotConnect),
        (aiohttp.ClientPayloadError("incomplete"), CannotConnect),
    ],
    ids=lambda value: getattr(value, "__name__", type(value).__name__),
)
async def test_second_step_errors(
    make_session: Callable[..., DeviceSession],
    websession: aiohttp.ClientSession,
    error: Exception,
    expected: type[GridyardError],
) -> None:
    """Test only a connection the device closed is a rejected code."""
    post = websession.post
    steps = iter([None, None, error])  # proto-ver and the first step work

    def failing_post(*args: Any, **kwargs: Any) -> Any:
        step_error = next(steps)
        if step_error is not None:
            raise step_error
        return post(*args, **kwargs)

    with (
        patch.object(websession, "post", failing_post),
        pytest.raises(GridyardError) as raised,
    ):
        await make_session().connect()

    assert type(raised.value) is expected


async def test_login_timeout(
    make_session: Callable[..., DeviceSession], device: FakeDevice
) -> None:
    """Test no answer to the second step in time is not a rejected code."""
    device.slow_proof_s = TIMEOUT_S * 2

    with pytest.raises(CannotConnect) as error:
        await make_session().connect()

    assert not isinstance(error.value, LoginPaused)


async def test_setup_code_with_leading_zero_digest(
    websession: aiohttp.ClientSession,
    aiohttp_server: Callable[..., Awaitable[TestServer]],
) -> None:
    """Test a setup code whose inner SRP6a digest starts with a zero byte.

    About one in 256 codes has such a digest.
    """
    code = "AAAABBBBLDAA"
    assert hashlib.sha512(f"wifiprov:{code}".encode()).digest()[0] == 0
    server = await aiohttp_server(FakeDevice(code).app())
    session = DeviceSession(
        websession, server.host, code, port=server.port, timeout=TIMEOUT_S
    )

    assert await session.request("echo", DATA) == DATA


# Case, space and hyphen would not survive the normalization of a setup code.
PHRASE = "Ein-langes Wort 1"


async def test_local_password(
    device: FakeDevice, make_session: Callable[..., DeviceSession]
) -> None:
    """Test the device gets the password it asks for, unchanged, with both known."""
    session = make_session(local_password=PHRASE)
    assert not await session.uses_local_password()
    assert await session.request("echo", DATA) == DATA

    device.set_local_password(PHRASE)

    assert await session.request("echo", DATA) == DATA
    assert await session.uses_local_password()


@pytest.mark.parametrize("own", [True, False])
async def test_other_password_required(
    device: FakeDevice, make_session: Callable[..., DeviceSession], *, own: bool
) -> None:
    """Test the wrong kind of password is an error of its own, without a login."""
    if own:
        device.set_local_password(PHRASE)
        session, error = make_session(), LocalPasswordRequired
    else:
        session, error = make_session(None, local_password=PHRASE), SetupCodeRequired

    with pytest.raises(InvalidAuth) as raised:
        await session.request("echo", DATA)

    assert type(raised.value) is error
    assert device.logins == 0


async def test_wrong_local_password(
    device: FakeDevice, make_session: Callable[..., DeviceSession]
) -> None:
    """Test a wrong password is a rejected login, and the setup code is not tried."""
    device.set_local_password(PHRASE)

    with pytest.raises(InvalidAuth) as raised:
        await make_session(local_password=PHRASE.lower()).connect()

    assert type(raised.value) is InvalidAuth
    assert device.logins == 1


@pytest.mark.parametrize(
    ("auth", "local_password"),
    [("local_password", True), ("of-newer-firmware", False), (None, False)],
)
async def test_uses_local_password(
    device: FakeDevice,
    make_session: Callable[..., DeviceSession],
    auth: str | None,
    *,
    local_password: bool,
) -> None:
    """Test the question needs no password and no login."""
    versions = json.loads(device.proto_ver)
    versions["gridyard"]["auth"] = auth
    device.proto_ver = json.dumps(versions).encode()

    assert await make_session(None).uses_local_password() is local_password
    assert device.logins == 0


async def test_uses_local_password_changes(
    device: FakeDevice, make_session: Callable[..., DeviceSession]
) -> None:
    """Test the device is asked again as long as there is no session."""
    session = make_session(None)
    assert not await session.uses_local_password()

    device.set_local_password(PHRASE)

    assert await session.uses_local_password()


async def test_uses_local_password_unreachable(
    websession: aiohttp.ClientSession, unused_tcp_port: int
) -> None:
    """Test the question to a device that does not answer."""
    session = DeviceSession(
        websession, "127.0.0.1", None, port=unused_tcp_port, timeout=TIMEOUT_S
    )

    with pytest.raises(CannotConnect):
        await session.uses_local_password()


@pytest.mark.parametrize(
    ("password", "valid"),
    [
        (PHRASE, True),
        ("a" * 10, True),
        ("a" * 64, True),
        ("a" * 9, False),
        ("a" * 65, False),
        (" " + "a" * 10, False),
        ("a" * 10 + " ", False),
        ("Schlüsselwort", False),
        ("a" * 10 + "\t1", False),
        ("a" * 10 + "\x7f", False),
    ],
)
def test_local_password_valid(password: str, *, valid: bool) -> None:
    """Test the limits of the contract for a local password."""
    assert local_password_valid(password) is valid


async def test_session_taken_over(
    device: FakeDevice, make_session: Callable[..., DeviceSession]
) -> None:
    """Test a client sets up the session again after another client took it over."""
    first = make_session()
    second = make_session()
    await first.connect()
    await second.connect()

    assert await first.request("echo", DATA) == DATA
    assert device.applied == [("echo", DATA)]


async def test_lost_response_repeats_idempotent_request(
    device: FakeDevice, make_session: Callable[..., DeviceSession]
) -> None:
    """Test a lost response leads to a new session and one repeat of the request."""
    session = make_session()
    await session.connect()
    device.lost_responses = 1

    assert await session.request("echo", DATA) == DATA
    assert device.applied == [("echo", DATA), ("echo", DATA)]


async def test_timeout_repeats_idempotent_request(
    device: FakeDevice, make_session: Callable[..., DeviceSession]
) -> None:
    """Test a response after the time limit leads to a new session and one repeat."""
    session = make_session()
    await session.connect()
    device.slow_responses = 1
    device.slow_response_s = TIMEOUT_S * 2

    assert await session.request("echo", DATA) == DATA
    assert device.applied == [("echo", DATA), ("echo", DATA)]


async def test_lost_response_twice(
    device: FakeDevice, make_session: Callable[..., DeviceSession]
) -> None:
    """Test the request fails with SessionLost when the repeat fails too."""
    session = make_session()
    await session.connect()
    device.lost_responses = 2

    with pytest.raises(SessionLost):
        await session.request("echo", DATA)
    assert await session.request("echo", DATA) == DATA


async def test_lost_response_does_not_repeat_change(
    device: FakeDevice, make_session: Callable[..., DeviceSession]
) -> None:
    """Test a request that changes the device is not repeated after a lost response."""
    session = make_session()
    await session.connect()
    device.lost_responses = 1

    with pytest.raises(SessionLost):
        await session.request("echo", DATA, idempotent=False)
    assert device.applied == [("echo", DATA)]
    assert await session.request("echo", b"check") == b"check"


async def test_lost_response_to_change_while_restarting(
    device: FakeDevice, make_session: Callable[..., DeviceSession]
) -> None:
    """Test a lost response raises SessionLost also if the device takes no login.

    It restarts because of the change. The caller has to know that the request may have
    arrived, not that a login fails.
    """
    session = make_session()
    await session.connect()
    device.lost_responses = 1
    device.login_paused = True

    with pytest.raises(SessionLost):
        await session.request("echo", DATA, idempotent=False)
    with pytest.raises(LoginPaused):
        await session.request("echo", b"check")

    device.login_paused = False
    assert await session.request("echo", b"check") == b"check"
    assert device.applied == [("echo", DATA), ("echo", b"check")]


async def test_cannot_connect(
    websession: aiohttp.ClientSession, unused_tcp_port: int
) -> None:
    """Test a device that does not answer."""
    session = DeviceSession(
        websession, "127.0.0.1", SETUP_CODE, port=unused_tcp_port, timeout=TIMEOUT_S
    )

    with pytest.raises(CannotConnect) as error:
        await session.connect()

    assert not isinstance(error.value, LoginPaused)


async def test_closed_websession(
    make_session: Callable[..., DeviceSession], websession: aiohttp.ClientSession
) -> None:
    """Test a closed HTTP session is an error of its own, not a device to wait for."""
    session = make_session()
    await session.connect()
    await websession.close()

    async def upload() -> AsyncIterator[bytes]:
        yield DATA

    for request in (
        session.connect(),
        session.request("echo", DATA),
        session.post_plain("update", upload(), {}, TIMEOUT_S),
    ):
        with pytest.raises(GridyardError, match="HTTP session is closed") as error:
            await request
        assert not isinstance(error.value, WAIT_ERRORS)


async def test_cookie_jar_rejected() -> None:
    """Test a client session with a cookie jar is refused."""
    async with aiohttp.ClientSession() as websession:
        with pytest.raises(TypeError, match="DummyCookieJar"):
            DeviceSession(websession, "127.0.0.1", SETUP_CODE)


@pytest.mark.parametrize(
    "proto_ver",
    [
        b"not json",
        b"[]",
        b'{"gridyard":{"ver":"1"}}',
        b'{"gridyard":{"ver":"1"},"prov":{}}',
    ],
    ids=["not-json", "not-object", "no-prov", "no-sec-ver"],
)
async def test_malformed_proto_ver(
    device: FakeDevice, make_session: Callable[..., DeviceSession], proto_ver: bytes
) -> None:
    """Test a malformed proto-ver response is a GridyardError."""
    device.proto_ver = proto_ver

    with pytest.raises(GridyardError, match="proto-ver"):
        await make_session().connect()


async def test_missing_endpoint(
    device: FakeDevice, make_session: Callable[..., DeviceSession]
) -> None:
    """Test HTTP 404 means older firmware and the next request gets a new session."""
    device.missing_endpoints.add("detect")
    session = make_session()
    await session.connect()
    first_session = device.session_id

    with pytest.raises(FirmwareTooOld, match="detect"):
        await session.request("detect", b"start", idempotent=False)

    assert await session.request("echo", DATA) == DATA
    assert device.session_id != first_session
    assert device.applied == [("echo", DATA)]


@pytest.mark.parametrize(
    ("gridyard", "supported"),
    [
        ({"ver": "1", "cap": ["new", "echo"]}, True),
        ({"ver": "1", "cap": ["new"]}, False),
        ({"ver": "1", "cap": []}, False),
        ({"ver": "1", "cap": None}, False),
        ({"ver": "1"}, False),
    ],
    ids=["listed", "others", "empty", "null", "missing"],
)
async def test_supports(
    device: FakeDevice,
    make_session: Callable[..., DeviceSession],
    gridyard: dict[str, Any],
    *,
    supported: bool,
) -> None:
    """Test the capabilities of proto-ver; the first question sets up the session."""
    versions = {**json.loads(device.proto_ver), "gridyard": gridyard}
    device.proto_ver = json.dumps(versions).encode()
    session = make_session()

    assert await session.supports("echo") is supported
    first_session = device.session_id
    assert await session.supports("echo") is supported
    assert await session.request("echo", DATA) == DATA
    assert device.session_id == first_session

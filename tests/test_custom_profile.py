"""Test reading the codes of the telegram and storing a custom profile."""

import json
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import aiohttp
import pytest
from aiohttp.test_utils import TestServer

from gridyard import (
    ConfigConflict,
    ConfigInvalid,
    CustomProfile,
    GridyardClient,
    GridyardError,
    ProfileValue,
    Telegram,
    TelegramCode,
    client,
)

from .conftest import SETUP_CODE, TIMEOUT_S, load_fixture
from .device import FakeDevice

CUSTOM = "custom-7f4a2e00af0915a5"
NO_TELEGRAM = {"api": 1, "source": None, "total": 0, "offset": 0, "codes": []}


@pytest.fixture
def gridyard_client(
    server: TestServer, websession: aiohttp.ClientSession
) -> GridyardClient:
    """Return a client for the fake device."""
    return GridyardClient(
        websession, server.host, SETUP_CODE, port=server.port, timeout=TIMEOUT_S
    )


@pytest.fixture(autouse=True)
def short_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    """Poll every 10 ms for at most 0.5 s after a restart."""
    monkeypatch.setattr(client, "RESTART_POLL_INTERVAL_S", 0.01)
    monkeypatch.setattr(client, "RESTART_TIMEOUT_S", 0.5)


def answer(response: dict[str, Any]) -> Callable[[bytes], bytes]:
    """Return an endpoint handler that answers with a JSON object."""
    return lambda _data: json.dumps(response).encode()


class ProfileStore:
    """Endpoint custom-profile with device-info and state, as the contract has it."""

    def __init__(self, device: FakeDevice) -> None:
        """Start with the profile of the state example and no custom profile."""
        self.device = device
        self.info = load_fixture("device-info.response")
        self.state = load_fixture("state.response")
        self.stored: dict[str, str] | None = None
        self.definitions: list[dict[str, Any] | None] = []
        self.restarts = 0
        device.endpoints["device-info"] = lambda _data: json.dumps(self.info).encode()
        device.endpoints["state"] = lambda _data: json.dumps(self.state).encode()
        device.endpoints["custom-profile"] = self.handle

    def handle(self, data: bytes) -> bytes:
        """Read, store or delete the profile; restart if the active one changes."""
        request = json.loads(data)
        if "definition" in request:
            definition = request["definition"]
            self.definitions.append(definition)
            before = self.stored
            self.stored = (
                None
                if definition is None
                else {"id": CUSTOM, "model": definition["model"]}
            )
            active = self.info["profile"]
            if definition is not None and active != CUSTOM:
                self.restart(CUSTOM)
            elif definition is None and before is not None and active == before["id"]:
                self.restart("")
        return json.dumps({"api": 1, "custom_profile": self.stored}).encode()

    def restart(self, profile_id: str) -> None:
        """Restart after this answer with another profile."""
        self.restarts += 1
        self.device.restart_pending = True
        self.info["profile"] = profile_id
        self.state["state"]["boot_id"] = f"{self.restarts:016x}"
        self.state["state"]["profile"] = (
            {"id": profile_id, "rev": 1, "hash": "0" * 16} if profile_id else None
        )


@pytest.fixture
def store(device: FakeDevice) -> ProfileStore:
    """Return the profile store of the fake device."""
    return ProfileStore(device)


async def test_telegram(gridyard_client: GridyardClient, device: FakeDevice) -> None:
    """Test the contract example: codes with unit and exact value."""
    device.endpoints["codes"] = answer(load_fixture("codes.response"))

    telegram = await gridyard_client.telegram()

    assert telegram is not None
    assert telegram.family == "sml"
    assert telegram.serial == {"baud": 9600, "format": "8N1"}
    assert telegram.request is None
    assert not telegram.encrypted
    assert not telegram.locked
    assert not telegram.truncated
    assert len(telegram.codes) == 5
    assert telegram.codes[0] == TelegramCode(
        "1-0:1.8.0", None, "Wh", Decimal("12345678.9")
    )
    assert [value.quantity for value, _ in telegram.suggestions] == [
        "energy_import",
        "energy_export",
        "power",
        "power",
        "voltage",
    ]


async def test_telegram_new_snapshot(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test a new snapshot between pages starts again; codes never mix."""
    snapshots = iter([1, 2, 7, 7])

    def codes(data: bytes) -> bytes:
        offset = json.loads(data)["offset"]
        snapshot = next(snapshots)
        code = {"obis": f"1-0:{offset + 1}.8.0", "unit": "Wh", "m": snapshot, "e": 0}
        page = {
            **load_fixture("codes.response"),
            "snapshot": snapshot,
            "total": 2,
            "offset": offset,
            "codes": [code],
        }
        return json.dumps(page).encode()

    device.endpoints["codes"] = codes

    telegram = await gridyard_client.telegram()

    assert [(code.obis, code.value) for code in telegram.codes] == [
        ("1-0:1.8.0", Decimal(7)),
        ("1-0:2.8.0", Decimal(7)),
    ]


async def test_no_telegram(gridyard_client: GridyardClient, device: FakeDevice) -> None:
    """Test a device that heard no meter yet."""
    device.endpoints["codes"] = answer(NO_TELEGRAM)

    assert await gridyard_client.telegram() is None


async def test_telegram_locked(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test an encrypted telegram without a fitting key has no codes."""
    response = load_fixture("codes.response")
    device.endpoints["codes"] = answer(
        {**response, "family": "dlms", "encrypted": True, "total": 0, "codes": []}
    )

    telegram = await gridyard_client.telegram()

    assert telegram.locked
    assert telegram.suggestions == ()


@pytest.mark.parametrize("missing", ["source", "family", "serial", "total", "codes"])
async def test_telegram_malformed(
    gridyard_client: GridyardClient, device: FakeDevice, missing: str
) -> None:
    """Test a missing field is an error of the library, not a KeyError."""
    response = load_fixture("codes.response")
    del response[missing]
    device.endpoints["codes"] = answer(response)

    with pytest.raises(GridyardError, match="codes: unexpected response"):
        await gridyard_client.telegram()


@pytest.mark.parametrize("missing", ["codes", "custom-profile"])
async def test_supports_custom_profiles(
    gridyard_client: GridyardClient, device: FakeDevice, missing: str
) -> None:
    """Test both capabilities are needed."""
    assert await gridyard_client.supports_custom_profiles()

    versions = load_fixture("proto-ver.local.response")
    versions["gridyard"]["cap"].remove(missing)
    device.proto_ver = json.dumps(versions).encode()
    await gridyard_client.connect()

    assert not await gridyard_client.supports_custom_profiles()


# Code, unit, and what it means as (quantity, tariff, phase). The first block occurs in
# the profile catalog with this meaning.
SUGGESTIONS = [
    ("1-0:1.8.0", "Wh", ("energy_import", 0, 0)),
    ("1-0:1.8.1", "Wh", ("energy_import", 1, 0)),
    ("1-1:2.8.2", "Wh", ("energy_export", 2, 0)),
    ("2.8.0", "Wh", ("energy_export", 0, 0)),
    ("1-0:3.8.1", "varh", ("reactive_energy_import", 1, 0)),
    ("1-0:1.7.0", "W", ("power_import", 0, 0)),
    ("1-0:1.7.255", "W", ("power_import", 0, 0)),
    ("1-0:2.7.0", "W", ("power_export", 0, 0)),
    ("1-0:16.7.0", "W", ("power", 0, 0)),
    ("1-0:36.7.0", "W", ("power", 0, 1)),
    ("1-0:56.7.0", "W", ("power", 0, 2)),
    ("1-0:76.7.0", "W", ("power", 0, 3)),
    ("1-0:21.7.0", "W", ("power_import", 0, 1)),
    ("61.7.255", "W", ("power_import", 0, 3)),
    ("1-0:32.7.0", "V", ("voltage", 0, 1)),
    ("1-0:71.7.0", "A", ("current", 0, 3)),
    ("1-0:14.7.0", "Hz", ("frequency", 0, 0)),
    ("1-0:81.7.4", "°", ("phase_angle", 0, 1)),
    ("1-0:81.7.15", "°", ("phase_angle", 0, 2)),
    ("1-0:81.7.26", "°", ("phase_angle", 0, 3)),
    ("1.8.1*0", "Wh", ("energy_import", 1, 0)),
    # By the standard, not in the catalog.
    ("1-0:22.7.0", "W", ("power_export", 0, 1)),
    ("1-0:9.7.0", "VA", ("apparent_power", 0, 0)),
    ("1-0:33.7.0", None, ("power_factor", 0, 1)),
    # Unclear: other unit, past billing period, other medium or quantity, tariff of
    # an instantaneous value, angle between voltages, no line, no code.
    ("1-0:1.8.0", "varh", None),
    ("1-0:1.8.0", None, None),
    ("1-0:1.8.0*1", "Wh", None),
    ("7-0:1.8.0", "Wh", None),
    ("1-0:1.6.0", "W", None),
    ("1-0:1.8.10", "Wh", None),
    ("1-0:16.7.1", "W", None),
    ("1-0:81.7.1", "°", None),
    ("1-0:91.7.0", "A", None),
    ("1-0:0.8.0", "Wh", None),
    ("C.7.0", None, None),
    (None, None, None),
]


@pytest.mark.parametrize(("obis", "unit", "meaning"), SUGGESTIONS)
def test_suggestion(
    obis: str | None, unit: str | None, meaning: tuple[str, int, int] | None
) -> None:
    """Test what a code means, and that unclear ones are not guessed."""
    value = TelegramCode(obis, None, unit, Decimal(1)).suggestion

    if meaning is None:
        assert value is None
    else:
        assert value == ProfileValue(*meaning, required=False, obis=obis)


def telegram(*obis: str, **changes: Any) -> Telegram:
    """Return a telegram with codes in Wh or W."""
    fields: dict[str, Any] = {
        "family": "sml",
        "serial": {"baud": 9600, "format": "8N1"},
        "request": None,
        "encrypted": False,
        "truncated": False,
        "codes": tuple(
            TelegramCode(code, None, "Wh" if ".8." in code else "W", Decimal(1))
            for code in obis
        ),
    }
    return Telegram(**{**fields, **changes})


def suggested(source: Telegram) -> list[ProfileValue]:
    """Return all suggested values of a telegram."""
    return [value for value, _ in source.suggestions]


def test_suggestions_once_per_quantity() -> None:
    """Test a repeated quantity counts once, with its first code."""
    values = suggested(telegram("1-0:1.8.0", "1-1:1.8.0", "1-0:1.8.1"))

    assert [value.obis for value in values] == ["1-0:1.8.0", "1-0:1.8.1"]


def test_suggestions_prefer_present_value() -> None:
    """Test *0 counts only if the meter sends the quantity in no other way."""
    values = suggested(telegram("1.8.0*0", "2.8.0*0", "1.8.0"))

    assert [value.obis for value in values] == ["1.8.0", "2.8.0*0"]


def test_definition() -> None:
    """Test meter readings are required and power is not: it waits for the PIN."""
    source = telegram("1-0:16.7.0", "1-0:1.8.0", "1-0:36.7.0")

    assert source.definition("Keller", suggested(source)) == {
        "model": "Keller",
        "family": "sml",
        "serial": {"baud": 9600, "format": "8N1"},
        "values": [
            {"quantity": "power", "obis": "1-0:16.7.0"},
            {"quantity": "energy_import", "required": True, "obis": "1-0:1.8.0"},
            {"quantity": "power", "phase": 1, "obis": "1-0:36.7.0"},
        ],
    }


def test_definition_required() -> None:
    """Test at most 8 values are required, totals first, and never none."""
    source = telegram(
        *(f"1-0:1.8.{tariff}" for tariff in (1, 2, 3, 4, 5, 6, 7, 8, 9, 0)),
        "1-0:2.8.0",
    )
    values = source.definition("Keller", suggested(source))["values"]
    assert [value["obis"] for value in values if value.get("required")] == [
        *(f"1-0:1.8.{tariff}" for tariff in (1, 2, 3, 4, 5, 6)),
        "1-0:1.8.0",
        "1-0:2.8.0",
    ]

    only_power = telegram("1-0:16.7.0", "1-0:36.7.0")
    values = only_power.definition("Keller", suggested(only_power))["values"]
    assert [value.get("required") for value in values] == [True, None]


def test_definition_on_request() -> None:
    """Test a meter that is asked and encrypts keeps both in its definition."""
    source = telegram(
        "1-0:1.8.0", request={"start_baud": 300, "ack": "050"}, encrypted=True
    )

    definition = source.definition("Keller", suggested(source))

    assert definition["request"] == {"start_baud": 300, "ack": "050", "interval_s": 30}
    assert definition["encrypted"] is True


async def test_set_custom_profile(
    gridyard_client: GridyardClient, store: ProfileStore
) -> None:
    """Test it returns once the device reads with the new profile."""
    definition = load_fixture("custom-profile.request")["definition"]
    assert await gridyard_client.custom_profile() is None

    stored = await gridyard_client.set_custom_profile(definition)

    assert stored == CustomProfile(CUSTOM, "Hauszähler Keller")
    assert store.definitions == [definition]
    assert store.restarts == 1
    assert await gridyard_client.custom_profile() == stored
    assert (await gridyard_client.device_info()).profile_id == CUSTOM


async def test_set_custom_profile_active(
    gridyard_client: GridyardClient, store: ProfileStore
) -> None:
    """Test the active profile again returns at once: the device does not restart."""
    definition = load_fixture("custom-profile.request")["definition"]
    await gridyard_client.set_custom_profile(definition)

    stored = await gridyard_client.set_custom_profile(definition)

    assert stored.id == CUSTOM
    assert store.restarts == 1


async def test_set_custom_profile_lost_answer(
    gridyard_client: GridyardClient, device: FakeDevice, store: ProfileStore
) -> None:
    """Test a lost answer is not sent again; the restart shows it arrived."""
    await gridyard_client.custom_profile()
    handle = store.handle

    def lose(data: bytes) -> bytes:
        if "definition" in json.loads(data):
            device.lost_responses = 1
        return handle(data)

    device.endpoints["custom-profile"] = lose

    stored = await gridyard_client.set_custom_profile(
        load_fixture("custom-profile.request")["definition"]
    )

    assert stored.id == CUSTOM
    assert len(store.definitions) == 1


async def test_set_custom_profile_other_profile(
    gridyard_client: GridyardClient, device: FakeDevice, store: ProfileStore
) -> None:
    """Test a restart with another profile is an error."""
    handle = store.handle

    def fall_back(data: bytes) -> bytes:
        response = handle(data)
        store.info["profile"] = "sml-ebz-dd3"
        return response

    device.endpoints["custom-profile"] = fall_back

    with pytest.raises(GridyardError, match="restarted with sml-ebz-dd3"):
        await gridyard_client.set_custom_profile({"model": "Keller"})


@pytest.mark.usefixtures("store")
async def test_set_custom_profile_rejected(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test a rejected definition names the field and nothing waits for a restart."""
    device.endpoints["custom-profile"] = answer(
        load_fixture("custom-profile.error.response")
    )

    with pytest.raises(ConfigInvalid, match=r"values\.3\.obis") as raised:
        await gridyard_client.set_custom_profile({"model": "Keller"})

    assert raised.value.field == "values.3.obis"


@pytest.mark.usefixtures("store")
async def test_set_custom_profile_busy(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test an update on the device is a conflict that can be tried again."""
    device.endpoints["custom-profile"] = answer(
        {"api": 1, "error": "CONFIG_CONFLICT", "retryable": True}
    )

    with pytest.raises(ConfigConflict) as raised:
        await gridyard_client.set_custom_profile({"model": "Keller"})

    assert raised.value.retryable
    assert raised.value.field is None


@pytest.mark.parametrize("active", [True, False])
async def test_delete_custom_profile(
    gridyard_client: GridyardClient, store: ProfileStore, *, active: bool
) -> None:
    """Test only the active profile restarts the device; it has none afterwards."""
    await gridyard_client.set_custom_profile({"model": "Keller"})
    if not active:
        store.info["profile"] = "sml-ebz-dd3"
        store.state["state"]["profile"]["id"] = "sml-ebz-dd3"

    await gridyard_client.delete_custom_profile()

    assert await gridyard_client.custom_profile() is None
    assert store.restarts == (2 if active else 1)
    profile_id = (await gridyard_client.device_info()).profile_id
    assert profile_id == (None if active else "sml-ebz-dd3")


async def test_delete_custom_profile_without_one(
    gridyard_client: GridyardClient, store: ProfileStore
) -> None:
    """Test nothing is sent without a custom profile."""
    await gridyard_client.delete_custom_profile()

    assert store.definitions == []

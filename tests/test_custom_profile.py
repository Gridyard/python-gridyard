"""Test reading the codes of the telegram and storing a custom profile."""

import asyncio
import json
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from typing import Any

import aiohttp
import pytest
from aiohttp.test_utils import TestServer

from gridyard import (
    ConfigConflict,
    ConfigInvalid,
    CustomProfile,
    CustomProfileChanged,
    Direction,
    GridyardClient,
    GridyardError,
    PowerSign,
    ProfileDefinition,
    ProfileUnknown,
    ProfileValue,
    Telegram,
    TelegramCode,
    client,
    compare_power_sign,
    custom_model_valid,
    proposal_name_valid,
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
    assert telegram.age_ms == 5120
    assert telegram.sends_power
    assert len(telegram.codes) == 5
    assert telegram.codes[0] == TelegramCode(
        "1-0:1.8.0", None, "Wh", Decimal("12345678.9"), status=0x1C0904
    )
    assert telegram.codes[1].status is None
    assert telegram.from_detection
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


@pytest.mark.parametrize("missing", ["codes", "custom-profile", "profile-values"])
async def test_supports_custom_profiles(
    gridyard_client: GridyardClient, device: FakeDevice, missing: str
) -> None:
    """Test all three capabilities are needed."""
    assert await gridyard_client.supports_custom_profiles()

    versions = load_fixture("proto-ver.local.response")
    versions["gridyard"]["cap"].remove(missing)
    device.proto_ver = json.dumps(versions).encode()
    await gridyard_client.connect()

    assert not await gridyard_client.supports_custom_profiles()


@pytest.mark.parametrize("code", load_fixture("obis-values")["codes"])
def test_suggestion(code: dict[str, Any]) -> None:
    """Test what a code means, and that unclear ones are not guessed."""
    value = TelegramCode(code["obis"], None, code["unit"], Decimal(1)).suggestion

    if code["quantity"] is None:
        assert value is None
    else:
        meaning = (code["quantity"], code["tariff"], code["phase"])
        assert value == ProfileValue(*meaning, required=False, obis=code["obis"])


def telegram(*obis: str, **changes: Any) -> Telegram:
    """Return a telegram with codes in Wh or W."""
    fields: dict[str, Any] = {
        "age_ms": 500,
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
    values = suggested(telegram("1.8.0*0", "2.8.0*0", "1.8.0", family="iec62056-21"))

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


@pytest.mark.parametrize("trouble", ["login_paused", "interrupted_logins"])
async def test_set_custom_profile_lost_answer_while_restarting(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    store: ProfileStore,
    trouble: str,
) -> None:
    """Test the wait goes on if the answer is lost and the device takes no login yet."""
    await gridyard_client.custom_profile()
    handle = store.handle

    def lose(data: bytes) -> bytes:
        if "definition" in json.loads(data):
            device.lost_responses = 1
            setattr(device, trouble, 2)
            asyncio.get_running_loop().call_later(0.1, setattr, device, trouble, 0)
        return handle(data)

    device.endpoints["custom-profile"] = lose

    stored = await gridyard_client.set_custom_profile(
        load_fixture("custom-profile.request")["definition"]
    )

    assert stored.id == CUSTOM
    assert len(store.definitions) == 1

    await gridyard_client.delete_custom_profile(CUSTOM)

    assert len(store.definitions) == 2
    assert store.stored is None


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

    await gridyard_client.delete_custom_profile(CUSTOM)

    assert await gridyard_client.custom_profile() is None
    assert store.restarts == (2 if active else 1)
    profile_id = (await gridyard_client.device_info()).profile_id
    assert profile_id == (None if active else "sml-ebz-dd3")


async def test_delete_custom_profile_without_one(
    gridyard_client: GridyardClient, store: ProfileStore
) -> None:
    """Test nothing is sent without a custom profile."""
    await gridyard_client.delete_custom_profile(CUSTOM)

    assert store.definitions == []


async def test_delete_other_custom_profile(
    gridyard_client: GridyardClient, store: ProfileStore
) -> None:
    """Test a profile stored in the meantime, such as by the app, is not deleted."""
    store.stored = {"id": "custom-0123456789abcdef", "model": "Garage"}

    with pytest.raises(CustomProfileChanged):
        await gridyard_client.delete_custom_profile(CUSTOM)

    assert store.definitions == []


async def test_set_custom_profile_replaces(
    gridyard_client: GridyardClient, store: ProfileStore
) -> None:
    """Test an edit replaces the profile it started from."""
    await gridyard_client.set_custom_profile({"model": "Keller"})

    stored = await gridyard_client.set_custom_profile(
        {"model": "Garage"}, replaces=CUSTOM
    )

    assert stored == CustomProfile(CUSTOM, "Garage")
    assert len(store.definitions) == 2


@pytest.mark.parametrize(
    "stored", [{"id": "custom-0123456789abcdef", "model": "Garage"}, None]
)
async def test_set_custom_profile_changed_meanwhile(
    gridyard_client: GridyardClient, store: ProfileStore, stored: dict[str, str] | None
) -> None:
    """Test an edit neither overwrites another profile nor restores a deleted one."""
    store.stored = stored

    with pytest.raises(CustomProfileChanged):
        await gridyard_client.set_custom_profile({"model": "Keller"}, replaces=CUSTOM)

    assert store.definitions == []
    assert store.stored == stored


async def test_delete_custom_profile_waits_for_restart(
    gridyard_client: GridyardClient, device: FakeDevice, store: ProfileStore
) -> None:
    """Test it returns after the restart: until then the device reads as before."""
    await gridyard_client.set_custom_profile({"model": "Keller"})
    restart = store.restart
    pending: list[str] = []
    store.restart = pending.append
    polls = 0

    def state(_data: bytes) -> bytes:
        nonlocal polls
        polls += bool(pending)
        if polls == 3:
            restart(pending.pop())
        return json.dumps(store.state).encode()

    device.endpoints["state"] = state

    await gridyard_client.delete_custom_profile(CUSTOM)

    assert polls == 3
    assert (await gridyard_client.device_info()).profile_id is None


READING = {
    "family": "sml",
    "serial": {"baud": 9600, "format": "8N1"},
    "quirks": {"direction": {"status": "1-0:1.8.0", "bit": 11}},
}


async def test_profile_definition(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test an unchanged edit gives back all that the device reported, on all pages."""
    response = load_fixture("profile-values.response")
    response["values"][3]["quantity"] = "of-newer-firmware"
    requests: list[dict[str, Any]] = []

    def values(data: bytes) -> bytes:
        request = json.loads(data)
        requests.append(request)
        offset = request["offset"]
        page = {"offset": offset, "values": response["values"][offset : offset + 3]}
        return json.dumps({**response, **page}).encode()

    device.endpoints["profile-values"] = values

    definition = await gridyard_client.profile_definition(CUSTOM)

    assert requests == [
        {"api": 1, "profile": CUSTOM, "offset": 0},
        {"api": 1, "profile": CUSTOM, "offset": 3},
    ]
    assert definition.profile_id == CUSTOM
    assert definition.family == "sml"
    assert definition.interval_s == 0
    assert definition.edit("Keller", definition.values) == {
        "model": "Keller",
        **READING,
        "values": response["values"],
    }


async def test_profile_definition_unknown(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test a profile the device does not have."""
    device.endpoints["profile-values"] = answer(
        {"api": 1, "error": "PROFILE_UNKNOWN", "retryable": False}
    )

    with pytest.raises(ProfileUnknown):
        await gridyard_client.profile_definition(CUSTOM)


def stored_profile(reading: dict[str, Any], *values: ProfileValue) -> ProfileDefinition:
    """Return a profile that reads the meter reading and values."""
    energy = ProfileValue("energy_import", 0, 0, required=True, obis="1-0:1.8.0")
    return ProfileDefinition(CUSTOM, reading, (energy, *values))


def test_edit_keeps_what_the_library_would_not_choose() -> None:
    """Test interval, position, own mapping and marks survive; the name changes."""
    reading = {
        "family": "iec62056-21",
        "serial": {"baud": 9600, "format": "7E1"},
        "request": {"interval_s": 900, "start_baud": 300, "ack": "050"},
    }
    export = ProfileValue("energy_export", 0, 0, required=False, obis="1-0:2.8.0")
    power = ProfileValue("power", 0, 0, required=True, obis="1-0:1.7.0")
    profile = stored_profile(reading, export, power)
    tariff, voltage = suggested(
        telegram(
            codes=(
                TelegramCode("1-0:1.8.1", None, "Wh", Decimal(1)),
                TelegramCode("1-0:32.7.0", None, "V", Decimal(230)),
            )
        )
    )

    assert profile.interval_s == 900
    assert profile.edit("Neu", (*profile.values, tariff, voltage)) == {
        "model": "Neu",
        **reading,
        "values": [
            {"quantity": "energy_import", "required": True, "obis": "1-0:1.8.0"},
            {"quantity": "energy_export", "obis": "1-0:2.8.0"},
            {"quantity": "power", "required": True, "obis": "1-0:1.7.0"},
            {
                "quantity": "energy_import",
                "tariff": 1,
                "required": True,
                "obis": "1-0:1.8.1",
            },
            {"quantity": "voltage", "phase": 1, "obis": "1-0:32.7.0"},
        ],
    }


def test_edit_required() -> None:
    """Test a profile always has a required value, and at most 8."""
    power = ProfileValue("power", 0, 0, required=False, obis="1-0:16.7.0")
    profile = stored_profile(READING, power)
    readings = suggested(telegram(*(f"1-0:2.8.{tariff}" for tariff in range(9))))

    only_power = profile.edit("Neu", [power])["values"]
    assert [value.get("required") for value in only_power] == [True]
    many = profile.edit("Neu", [*reversed(readings), *profile.values])["values"]
    required = [value["obis"] for value in many if value.get("required")]
    assert len(required) == 8
    assert "1-0:1.8.0" in required
    assert "1-0:2.8.0" in required
    assert "1-0:2.8.8" not in required


def test_edit_added_value() -> None:
    """Test a value the device added goes into a definition without its mark.

    The device rejects a definition with it.
    """
    voltage = ProfileValue(
        "voltage", 0, 1, required=False, obis="1-0:32.7.0", added=True
    )
    profile = stored_profile(READING)

    assert profile.edit("Neu", [*profile.values, voltage])["values"] == [
        {"quantity": "energy_import", "required": True, "obis": "1-0:1.8.0"},
        {"quantity": "voltage", "phase": 1, "obis": "1-0:32.7.0"},
    ]


@pytest.mark.parametrize(
    "case",
    [
        (ProfileValue("power", 0, 0, required=False, obis="1-0:16.7.0"), True),
        (ProfileValue("power", 0, 1, required=False, obis="1-0:36.7.0"), False),
    ],
    ids=["total", "phase"],
)
def test_edit_direction(case: tuple[ProfileValue, bool]) -> None:
    """Test the direction bit goes with the total power: the device wants both."""
    value, kept = case
    profile = stored_profile(READING, value)

    assert ("quirks" in profile.edit("Neu", profile.values)) is kept
    assert "quirks" in profile.reading


@pytest.mark.parametrize(
    ("quirks", "expected"),
    [(READING["quirks"], True), ({"other": 1}, False), (None, False)],
)
def test_reads_direction(quirks: dict[str, Any] | None, *, expected: bool) -> None:
    """Test only the direction bit means that the power comes without a sign."""
    reading = {"family": "sml"} if quirks is None else {**READING, "quirks": quirks}

    assert stored_profile(reading).reads_direction is expected


POWER = ProfileValue("power", 0, 0, required=False, obis="1-0:16.7.0")
BIT_11 = Direction("1-0:1.8.0", 11)


def test_edit_new_direction() -> None:
    """Test a new bit replaces the stored one and keeps other quirks."""
    new = Direction("1-0:2.8.0", 5)
    reading = {**READING, "quirks": {**READING["quirks"], "other": 1}}
    profile = stored_profile(reading, POWER)

    assert profile.total_power is POWER
    assert profile.edit("Neu", profile.values, direction=new)["quirks"] == {
        "direction": {"status": "1-0:2.8.0", "bit": 5},
        "other": 1,
    }
    plain = stored_profile({"family": "sml"}, POWER)
    assert plain.edit("Neu", plain.values, direction=new)["quirks"] == {
        "direction": {"status": "1-0:2.8.0", "bit": 5}
    }
    assert stored_profile(READING).total_power is None
    assert "quirks" not in stored_profile(READING).edit("Neu", [], direction=new)


def sample(status: int | None, power: str = "1234") -> Telegram:
    """Return a telegram as SML_DIRECTION_* in the firmware: status word at 1.8.0."""
    return telegram(
        codes=(
            TelegramCode("1-0:1.8.0", None, "Wh", Decimal(1000), status),
            TelegramCode("1-0:2.8.0", None, "Wh", Decimal(2000)),
            TelegramCode("1-0:16.7.0", None, "W", Decimal(power)),
        )
    )


@pytest.mark.parametrize(
    ("importing", "exporting", "bit"),
    [
        (0x10104, 0x10904, 11),
        (0x8000000000000004, 0x8000000000000804, 11),
        (0x1C0104, 0x1C7904, 11),
        (0x4, 0x904, 11),
        (0x1C0104, 0x1C1104, None),
        (0x4, 0x8000000000000004, None),
        (0x182, 0x1A2, 5),
        (0x80, 0x20, 5),
        (0x1, 0x61, None),
        (0x182, 0x982, None),
        (0x182, 0x9A2, 5),
        (0x80, 0x904, None),
        (0x104, 0x9A2, None),
        (0x10104, 0x10104, None),
        (0x10904, 0x10104, None),
        (None, None, None),
        (None, 0x10904, None),
        (0x10104, None, None),
    ],
    ids=[
        "holley",
        "64-bit",
        "new-all-lines",
        "new-from-standstill",
        "new-one-line",
        "new-other-bit",
        "old",
        "old-one-on-one-off",
        "old-two-bits",
        "old-bit-of-new",
        "old-with-bit-of-new",
        "old-then-new",
        "new-then-old",
        "same",
        "mixed-up",
        "no-status",
        "status-only-exporting",
        "status-only-importing",
    ],
)
def test_compare_power_sign(
    importing: int | None, exporting: int | None, bit: int | None
) -> None:
    """Test only a clear bit is suggested; the cases are those of the gridyard app."""
    direction = None if bit is None else Direction("1-0:1.8.0", bit)

    sign = compare_power_sign(POWER, sample(importing), sample(exporting))

    assert sign == PowerSign(direction=direction)


def test_compare_power_sign_signed() -> None:
    """Test a meter that sends the minus itself, also with samples mixed up."""
    signed = PowerSign(signed=True)

    assert compare_power_sign(POWER, sample(0x104), sample(0x904, "-5")) == signed
    assert compare_power_sign(POWER, sample(0x104, "-5"), sample(0x904)) == signed


def test_compare_power_sign_without_power() -> None:
    """Test 0 W or no power while feeding in says nothing about a bit."""
    locked = telegram(codes=(TelegramCode("1-0:1.8.0", None, "Wh", Decimal(1), 0x904),))

    assert compare_power_sign(POWER, sample(0x104), sample(0x904, "0.0")) == PowerSign()
    assert compare_power_sign(POWER, sample(0x104), locked) == PowerSign()
    assert compare_power_sign(POWER, locked, sample(0x904)) == PowerSign()


def test_compare_power_sign_several_codes() -> None:
    """Test the same status word at two codes is one bit, different ones are none."""

    def both(first: int, second: int) -> Telegram:
        return telegram(
            codes=(
                TelegramCode("1-0:2.8.0", None, "Wh", Decimal(1), first),
                TelegramCode("1-0:1.8.0", None, "Wh", Decimal(1), second),
                TelegramCode("1-0:16.7.0", None, "W", Decimal(1)),
            )
        )

    same = compare_power_sign(POWER, both(0x104, 0x104), both(0x904, 0x904))
    assert same.direction == Direction("1-0:2.8.0", 11)
    other = compare_power_sign(POWER, both(0x0, 0x0), both(0x1, 0x2))
    assert other == PowerSign()


@pytest.mark.parametrize(
    ("sent", "status"),
    [
        (["1-0:1.8.0*96", "1-0:1.8.0"], "1-0:1.8.0"),
        (["1-0:1.8.0", "1-0:1.8.0*96"], "1-0:1.8.0"),
        (["1-0:1.8.0*96"], "1-0:1.8.0*96"),
    ],
    ids=["past-first", "past-last", "past-only"],
)
def test_compare_power_sign_past_period(sent: list[str], status: str) -> None:
    """Test the present value and its status word decide, not a past billing period.

    That one keeps the status word it was stored with, and its power has no meaning.
    """

    def period(present: int, power: str) -> Telegram:
        def code(obis: str, unit: str, value: str) -> TelegramCode:
            past = "*" in obis and len(sent) > 1
            return TelegramCode(
                obis,
                None,
                unit,
                Decimal(-7 if past else value),
                0x904 if past else present,
            )

        return telegram(
            codes=tuple(
                code(obis.replace("1.8.0", name), unit, value)
                for obis in sent
                for name, unit, value in (("1.8.0", "Wh", "9"), ("16.7.0", "W", power))
            )
        )

    drawing, feeding = period(0x104, "300"), period(0x904, "200")

    sign = compare_power_sign(POWER, drawing, feeding)

    assert sign == PowerSign(direction=Direction(status, 11))
    assert feeding.power(POWER, sign.direction) == Decimal(-200)
    assert drawing.power(POWER, sign.direction) == Decimal(300)


def test_power_with_direction() -> None:
    """Test the power gets its sign as on the device."""
    assert sample(0x904).power(POWER, BIT_11) == Decimal(-1234)
    assert sample(0x104).power(POWER, BIT_11) == Decimal(1234)
    assert sample(0x904).power(POWER, None) == Decimal(1234)
    assert sample(None).power(POWER, BIT_11) == Decimal(1234)
    assert sample(0x904, "-5").power(POWER, BIT_11) == Decimal(-5)
    assert str(sample(0x904, "0").power(POWER, BIT_11)) == "0"
    assert telegram().power(POWER, BIT_11) is None
    # The smallest number of the device keeps its value.
    smallest = str(-(2**63))
    assert sample(0x804, smallest).power(POWER, BIT_11) == Decimal(smallest)
    other = Direction("1-0:2.8.0", 11)
    assert sample(0x904).power(POWER, other) == Decimal(1234)
    # The first code with a status word counts, also behind one without.
    assert sample(0x904).status("1.8.0") == 0x904
    assert sample(0x904).status("1-0:2.8.0") is None


@pytest.mark.parametrize(
    ("bit", "status", "power"),
    [
        (5, 0x1A2, -1234),
        (5, 0x182, 1234),
        (5, 0x1C0904, -1234),
        (5, 0x1C0104, 1234),
        (5, 0x1C0124, -1234),
        (11, 0x1C7904, -1234),
        (11, 0x1C0104, 1234),
        (11, 0x982, 1234),
        (12, 0x10904, 1234),
        (11, 0x8000000000000804, -1234),
        (63, 0x8000000000000804, -1234),
        (64, 0x8000000000000804, 1234),
    ],
)
def test_direction_follows_status_version(bit: int, status: int, power: int) -> None:
    """Test the bit counts by the version of the status word, as on the device.

    In the new version the device reads bit 11 instead of a bit of the old one; in the
    old version a bit from 8 on means something else.
    """
    read = sample(status).power(POWER, Direction("1-0:1.8.0", bit))

    assert read == Decimal(power)


@pytest.mark.parametrize(
    ("status", "bits"),
    [(0x1C7904, {11}), (0x1C0104, set()), (0xFFFF01A2, {1, 5, 7})],
    ids=["new", "new-importing", "old"],
)
def test_suggested_bits(status: int, bits: set[int]) -> None:
    """Test a comparison suggests only bits that make the power negative."""
    before = status & 0xFF if status & 0xFF == 0x4 else 0
    suggested = set()
    for bit in range(64):
        sign = compare_power_sign(
            POWER, sample(before), sample(before | status & 1 << bit)
        )
        if sign.direction is not None:
            suggested.add(sign.direction.bit)

    assert suggested == bits
    for bit in bits:
        direction = Direction("1-0:1.8.0", bit)
        assert sample(status).power(POWER, direction) == Decimal(-1234)
        assert sample(before).power(POWER, direction) == Decimal(1234)


def proposed_telegram() -> Telegram:
    """Return a telegram with readings, status words and a meter number."""
    return telegram(
        codes=(
            TelegramCode("1-0:96.1.0", None, None, Decimal(12345678)),
            TelegramCode("1-0:0.0.9", None, None, Decimal(87654321)),
            TelegramCode("1-0:42.0.0", None, None, Decimal(11223344)),
            TelegramCode("1-0:1.8.0", None, "Wh", Decimal("98765.4"), 0x10904),
            TelegramCode("1-0:16.7.0", None, "W", Decimal(4711)),
            TelegramCode("1-0:92.7.0", None, "#255", Decimal(33).scaleb(2)),
        )
    )


def test_proposal() -> None:
    """Test a proposal has what is read and how, and nothing about the household."""
    reading = {
        **READING,
        "quirks": {**READING["quirks"], "newer": "4711"},
        "model": "Basement tenant",
        "newer": 1,
    }

    proposal = stored_profile(reading, POWER).proposal(
        " Holley ", "DTZ  541", proposed_telegram()
    )

    assert proposal == {
        "schema": 1,
        "manufacturer": "Holley",
        "model": "DTZ 541",
        "definition": {
            **READING,
            "values": [
                {"quantity": "energy_import", "required": True, "obis": "1-0:1.8.0"},
                {"quantity": "power", "obis": "1-0:16.7.0"},
            ],
        },
        "codes": [
            {"obis": "1-0:1.8.0", "unit": "Wh", "e": -1},
            {"obis": "1-0:16.7.0", "unit": "W"},
            {"obis": "1-0:92.7.0", "unit": "#255", "e": 2},
        ],
    }


def test_proposal_without_codes() -> None:
    """Test a meter that sends values only by position, with request and encryption."""
    reading = {
        "family": "dlms",
        "serial": {"baud": 9600},
        "request": {"interval_s": 30},
        "encrypted": True,
    }
    value = ProfileValue("energy_import", 0, 0, required=True, position=3)
    profile = ProfileDefinition(CUSTOM, reading, (value,))
    source = telegram(family="dlms", codes=(TelegramCode(None, 3, None, Decimal(5)),))

    proposal = profile.proposal("Iskra", "AM550", source)

    assert profile.missing(source) == []
    assert proposal["definition"] == {
        **reading,
        "values": [{"quantity": "energy_import", "required": True, "position": 3}],
    }
    assert proposal["codes"] == [{"position": 3}]


def test_missing() -> None:
    """Test what the telegram lacks: a value, and the status word of the direction."""
    profile = stored_profile(READING, POWER)
    position = ProfileValue("voltage", 0, 1, required=False, position=7)

    assert profile.missing(sample(0x104)) == []
    assert profile.missing(sample(None)) == ["1-0:1.8.0"]
    assert profile.missing(telegram("1-0:1.8.0")) == ["1-0:16.7.0", "1-0:1.8.0"]
    assert profile.missing(None) == ["1-0:1.8.0", "1-0:16.7.0"]
    assert stored_profile({"family": "sml"}, position).missing(sample(None)) == ["#7"]


@pytest.mark.parametrize(
    ("name", "valid"),
    [
        ("Landis+Gyr", True),
        ("LK13BE803319", True),
        ("Zähler MT 631-D1", True),
        ("", False),
        ("1EMH0012345678", False),
        ("1 emh00 1234 5678", False),
        ("DTZ541 12345678", False),
        ("Nr. 1234-5678", False),
        ("0123456789abcdef0123456789ABCDEF", False),
        ("a\nb", False),
    ],
)
def test_proposal_name(name: str, *, valid: bool) -> None:
    """Test names from the type plate, and the meter number next to them."""
    assert proposal_name_valid(name) is valid


@pytest.mark.parametrize("family", ["sml", "iec62056-21"])
def test_angle_needs_its_unit(family: str) -> None:
    """Test an angle is offered in degrees, not in a unit the device does not know."""
    angle = TelegramCode("1-0:81.7.4", None, "°", Decimal(12))

    source = telegram(codes=(angle,), family=family)
    assert [value.quantity for value in suggested(source)] == ["phase_angle"]
    source = telegram(codes=(replace(angle, unit="deg"),), family=family)
    assert suggested(source) == []


# Value a profile reads, family, code of the meter, and whether the device takes it.
MATCHES = {
    "same": ("1-0:16.7.0", "sml", "1-0:16.7.0", True),
    "no-medium-in-profile": ("16.7.0", "iec62056-21", "1-0:16.7.0", True),
    "no-medium-in-telegram": ("1-0:16.7.0", "iec62056-21", "16.7.0", True),
    "other-medium": ("1-0:16.7.0", "sml", "1-1:16.7.0", False),
    "other-code": ("1-0:16.7.0", "sml", "1-0:36.7.0", False),
    "default-f": ("1-0:16.7.0", "iec62056-21", "1-0:16.7.0*255", True),
    "billing-period": ("1-0:16.7.0", "iec62056-21", "1-0:16.7.0*1", False),
    "dlms-ignores-f": ("1-0:16.7.0", "dlms", "1-0:16.7.0*1", True),
    "sml-ignores-f": ("1-0:16.7.0", "sml", "1-0:16.7.0*1", True),
}


@pytest.mark.parametrize("case", MATCHES.values(), ids=MATCHES.keys())
def test_find(case: tuple[str, str, str, bool]) -> None:
    """Test a value finds its code as on the device (meter_obis_match)."""
    obis, family, sent, found = case
    source = telegram(sent, family=family)
    value = ProfileValue("power", 0, 0, required=False, obis=obis)

    assert source.find(value) == (source.codes[0] if found else None)


def test_find_first_with_unit() -> None:
    """Test only the first code counts, and not with the unit of another quantity."""
    first = TelegramCode("1-0:16.7.0", None, "W", Decimal(1))
    second = TelegramCode("1-0:16.7.0", None, "W", Decimal(2))
    varh = TelegramCode("1-0:16.7.0", None, "varh", Decimal(3))
    power = ProfileValue("power", 0, 0, required=False, obis="1-0:16.7.0")

    assert telegram(codes=(first, second)).find(power) == first
    assert telegram(codes=(varh, first)).find(power) is None
    unknown = ProfileValue("newer", 0, 0, required=False, obis="1-0:16.7.0")
    assert telegram(codes=(varh, first)).find(unknown) == varh


@pytest.mark.parametrize(
    ("family", "found"), [("dlms", True), ("sml", False), ("iec62056-21", False)]
)
def test_find_without_unit(family: str, *, found: bool) -> None:
    """Test only DLMS takes a value that comes without its unit."""
    code = TelegramCode("1-0:16.7.0", None, None, Decimal(1))
    power = ProfileValue("power", 0, 0, required=False, obis="1-0:16.7.0")

    assert telegram(family=family, codes=(code,)).find(power) == (
        code if found else None
    )


# Codes the meter sends, family, and the one the device reads for 1-0:1.8.0.
PERIODS = {
    "past-first": (["1-0:1.8.0*96", "1-0:1.8.0"], "sml", "1-0:1.8.0"),
    "past-last": (["1-0:1.8.0", "1-0:1.8.0*96"], "sml", "1-0:1.8.0"),
    "past-only": (["1-0:1.8.0*96"], "sml", "1-0:1.8.0*96"),
    "two-past": (["1-0:1.8.0*96", "1-0:1.8.0*97"], "sml", "1-0:1.8.0*96"),
    "present-as-255": (["1-0:1.8.0*96", "1-0:1.8.0*255"], "sml", "1-0:1.8.0*255"),
    "dlms-past-first": (["1-0:1.8.0*96", "1-0:1.8.0"], "dlms", "1-0:1.8.0*96"),
    "iec-past-first": (["1-0:1.8.0*96", "1-0:1.8.0"], "iec62056-21", "1-0:1.8.0"),
    "iec-past-only": (["1-0:1.8.0*96"], "iec62056-21", None),
}


@pytest.mark.parametrize("case", PERIODS.values(), ids=PERIODS.keys())
def test_find_past_period(case: tuple[list[str], str, str | None]) -> None:
    """Test SML takes the present value before those of past billing periods.

    DLMS takes the first one, and IEC 62056-21 compares F.
    """
    sent, family, read = case
    codes = tuple(
        TelegramCode(code, None, "Wh", Decimal(n), n) for n, code in enumerate(sent, 1)
    )
    source = telegram(codes=codes, family=family)
    value = ProfileValue("energy_import", 0, 0, required=True, obis="1-0:1.8.0")
    expected = next((code for code in codes if code.obis == read), None)

    assert source.find(value) == expected
    assert source.status("1-0:1.8.0") == (expected and expected.status)


def test_find_past_period_with_other_unit() -> None:
    """Test the present value counts also if the device cannot read it."""
    codes = (
        TelegramCode("1-0:1.8.0*96", None, "Wh", Decimal(1)),
        TelegramCode("1-0:1.8.0", None, "varh", Decimal(2)),
    )
    value = ProfileValue("energy_import", 0, 0, required=True, obis="1-0:1.8.0")

    assert telegram(codes=codes).find(value) is None


def test_status_past_period() -> None:
    """Test a status word only at the past billing period still counts."""
    source = telegram(
        codes=(
            TelegramCode("1-0:1.8.0", None, "Wh", Decimal(2)),
            TelegramCode("1-0:1.8.0*96", None, "Wh", Decimal(1), 0x904),
        )
    )

    assert source.status("1-0:1.8.0") == 0x904


@pytest.mark.parametrize(
    ("family", "obis"),
    [("sml", ["1-0:1.8.0"]), ("dlms", []), ("iec62056-21", ["1-0:1.8.0"])],
)
def test_suggestions_as_read(family: str, obis: list[str]) -> None:
    """Test no value is suggested with a reading that the device would not take.

    DLMS takes the first code whatever its F, so there the past billing period hides the
    present value.
    """
    source = telegram("1-0:1.8.0*1", "1-0:1.8.0", family=family)

    assert [value.obis for value in suggested(source)] == obis


@pytest.mark.parametrize(
    ("exponent", "found"), [(-10, False), (-9, True), (9, True), (10, False)]
)
def test_find_exponent(exponent: int, *, found: bool) -> None:
    """Test a value with an exponent that a profile does not read."""
    entry = {"obis": "1-0:16.7.0", "unit": "W", "m": 5, "e": exponent}
    code = TelegramCode.from_json(entry)
    power = ProfileValue("power", 0, 0, required=False, obis="1-0:16.7.0")

    assert telegram(codes=(code,)).find(power) == (code if found else None)


def test_find_position() -> None:
    """Test a DLMS value without code is found by its position."""
    codes = tuple(TelegramCode(None, n, None, Decimal(n)) for n in (0, 3))
    source = telegram(family="dlms", codes=codes)

    def value(position: int) -> ProfileValue:
        return ProfileValue("power", 0, 0, required=False, position=position)

    assert source.find(value(3)) == codes[1]
    assert source.find(value(1)) is None


@pytest.mark.parametrize(
    ("codes", "sends_power"),
    [
        (["1-0:1.8.0", "1-0:16.7.0"], True),
        (["1-0:1.8.0", "1-0:36.7.0"], True),
        (["1-0:1.8.0", "1-0:2.7.0"], True),
        (["1-0:1.8.0", "1-0:1.6.0"], False),
        (["1-0:1.8.0"], False),
        ([], False),
    ],
)
def test_telegram_sends_power(codes: list[str], *, sends_power: bool) -> None:
    """Test a locked meter sends no power; its peak (1.6.0) is none a profile reads."""
    assert telegram(*codes).sends_power is sends_power


@pytest.mark.parametrize(
    ("model", "valid"),
    [
        ("Hauszähler Keller", True),
        ("x" * 100, True),
        ("ä" * 50, True),
        ("ä" * 51, False),
        ("x" * 101, False),
        ("", False),
        ('Zähler "Keller"', False),
        ("Keller\\Garage", False),
        ("Keller\n", False),
        ("Keller\x7f", False),
        ("0123456789abcdefABCDEF012345678", True),
        ("0123456789abcdefABCDEF0123456789", False),
    ],
)
def test_custom_model_valid(model: str, *, valid: bool) -> None:
    """Test the limits of the contract for a name, counted in bytes."""
    assert custom_model_valid(model) is valid

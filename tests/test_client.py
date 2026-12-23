"""Test GridyardClient with the contract examples."""

import json
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import aiohttp
import pytest
from aiohttp.test_utils import TestServer

from gridyard import (
    ApiUnsupported,
    AuthFailed,
    CheckCause,
    CheckResult,
    ConfigConflict,
    DetectPhase,
    DetectResult,
    DetectStatus,
    DeviceError,
    FirmwareTooOld,
    GridyardClient,
    GridyardError,
    MeterHint,
    MeterHintReason,
    ProfileUnknown,
    ProfileValue,
    ProfileValues,
    Quality,
    Record,
    Rollback,
    RollbackReason,
    SelfCheck,
    SessionLost,
    StorageFailed,
    UpdateFailed,
    UpdateFellBack,
    UpdateRejected,
    Value,
    client,
    models,
)

from .conftest import SETUP_CODE, TIMEOUT_S, load_fixture
from .device import DeviceFailureError, FakeDevice


def answer(response: dict[str, Any]) -> Callable[[bytes], bytes]:
    """Return an endpoint handler that answers with a JSON object."""
    return lambda _data: json.dumps(response).encode()


@pytest.fixture
def gridyard_client(
    server: TestServer, websession: aiohttp.ClientSession
) -> GridyardClient:
    """Return a client for the fake device."""
    return GridyardClient(
        websession, server.host, SETUP_CODE, port=server.port, timeout=TIMEOUT_S
    )


@pytest.fixture
def fast_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    """Poll device-info every 10 ms for at most 0.5 s after a restart."""
    monkeypatch.setattr(client, "RESTART_POLL_INTERVAL_S", 0.01)
    monkeypatch.setattr(client, "RESTART_TIMEOUT_S", 0.5)
    monkeypatch.setattr(client, "UPDATE_CONFIRM_TIMEOUT_S", 0.5)


@pytest.fixture
def device_info(device: FakeDevice) -> dict[str, Any]:
    """Serve device-info from the contract example; changes to the dict show."""
    info = load_fixture("device-info.response")
    device.endpoints["device-info"] = lambda _data: json.dumps(info).encode()
    return info


def serve_catalog(device: FakeDevice, entries: list[dict], page_size: int) -> None:
    """Serve entries as profiles pages; device.catalog_hash can change in between."""
    device.catalog_hash = "caf9acc67c01abf6"

    def profiles(data: bytes) -> bytes:
        offset = json.loads(data)["offset"]
        page = {
            "api": 1,
            "catalog": device.catalog_hash,
            "total": len(entries),
            "offset": offset,
            "profiles": entries[offset : offset + page_size],
        }
        return json.dumps(page).encode()

    device.endpoints["profiles"] = profiles


def catalog_entries(count: int) -> list[dict]:
    """Return the entries of the example page and synthetic ones up to count."""
    entries = load_fixture("profiles.response")["profiles"]
    synthetic = [
        {"id": f"test-profile-{index}", "model": f"Test {index}", "rev": 1}
        for index in range(count - len(entries))
    ]
    return entries + synthetic


def offsets(device: FakeDevice, endpoint: str = "profiles") -> list[int]:
    """Return the offsets of all requests for pages of endpoint the device got."""
    return [
        json.loads(data)["offset"] for name, data in device.applied if name == endpoint
    ]


@pytest.mark.usefixtures("device_info")
async def test_device_info(gridyard_client: GridyardClient) -> None:
    """Test device-info from the contract example."""
    info = await gridyard_client.device_info()

    assert info.device_id == "sm-0123456789ab"
    assert info.firmware == "v0.5.0"
    assert info.variant == "smartmeter-8mb"
    assert info.mode == "local"
    assert info.catalog == "caf9acc67c01abf6"
    assert info.profile_count == 86
    assert info.profile_id == "sml-ebz-dd3"
    assert info.model == "eBZ DD3"
    assert info.wifi_ssid == "Heimnetz"


async def test_device_info_without_profile(
    gridyard_client: GridyardClient, device_info: dict[str, Any]
) -> None:
    """Test an empty profile and model become None."""
    device_info["profile"] = ""
    device_info["model"] = ""

    info = await gridyard_client.device_info()

    assert info.profile_id is None
    assert info.model is None


async def test_device_info_without_model_field(
    gridyard_client: GridyardClient, device_info: dict[str, Any]
) -> None:
    """Test firmware that does not send model yet."""
    del device_info["model"]

    assert (await gridyard_client.device_info()).model is None


async def test_device_info_without_variant(
    gridyard_client: GridyardClient, device_info: dict[str, Any]
) -> None:
    """Test firmware that predates variants."""
    del device_info["variant"]

    assert (await gridyard_client.device_info()).variant is None


@pytest.mark.parametrize(
    ("wifi_ssid", "expected"),
    [(None, None), ("Caf\ufffd \ufffd", "Caf\ufffd \ufffd")],
    ids=["none-stored", "replacement-character"],
)
async def test_device_info_wifi_ssid(
    gridyard_client: GridyardClient,
    device_info: dict[str, Any],
    wifi_ssid: str | None,
    expected: str | None,
) -> None:
    """Test null without a stored Wi-Fi; U+FFFD from the device stays as it is."""
    device_info["wifi_ssid"] = wifi_ssid

    assert (await gridyard_client.device_info()).wifi_ssid == expected


async def test_device_info_without_wifi_ssid(
    gridyard_client: GridyardClient, device_info: dict[str, Any]
) -> None:
    """Test firmware that predates wifi_ssid."""
    del device_info["wifi_ssid"]

    assert (await gridyard_client.device_info()).wifi_ssid is None


async def test_state(gridyard_client: GridyardClient, device: FakeDevice) -> None:
    """Test state from the contract example."""
    device.endpoints["state"] = answer(load_fixture("state.response"))

    state = await gridyard_client.state()

    assert state.device_id == "sm-0123456789ab"
    assert state.boot_id == "0123456789abcdef"
    assert state.firmware == "v0.5.0"
    assert state.variant == "smartmeter-8mb"
    assert state.mode == "local"
    assert state.axes["meter"].state == "valid"
    assert state.axes["mqtt"].state == "disconnected"
    assert state.axes["wifi"].error is None
    assert state.diag["rssi"] == -61
    assert state.record is not None
    assert state.record.quality is Quality.VALID
    assert state.record.age_ms == 850
    assert state.record.profile_id == "sml-ebz-dd3"
    assert len(state.record.values) == 11
    assert state.record.values[0] == Value("energy_import", 0, 0, Decimal("12345678.9"))
    assert state.record.values[1].tariff == 1
    assert state.record.values[0].unit == "Wh"
    power_l1 = state.record.values[5]
    assert (power_l1.quantity, power_l1.phase, power_l1.value) == (
        "power",
        1,
        Decimal(-150),
    )
    assert power_l1.unit == "W"


async def test_state_without_variant(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test state of firmware that predates variants."""
    response = load_fixture("state.response")
    del response["state"]["variant"]
    device.endpoints["state"] = answer(response)

    assert (await gridyard_client.state()).variant is None


async def test_state_ignores_unknown(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test unknown fields, quantities and quality values do not break state."""
    response = load_fixture("state.response")
    record = response["record"]["records"][0]
    record["quality"] = "something_new"
    record["new_field"] = 1
    record["values"].append({"q": "something_new", "m": "1", "e": 0})
    response["state"]["axes"]["new_axis"] = {
        "state": "on",
        "since_ms": 0,
        "error": None,
    }
    response["new_field"] = {"x": 1}
    device.endpoints["state"] = answer(response)

    state = await gridyard_client.state()

    assert state.record is not None
    assert state.record.quality is Quality.UNKNOWN
    assert len(state.record.values) == 11
    assert state.axes["new_axis"].state == "on"


async def test_state_without_record(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test "record": null, as without profile or right after the start."""
    response = load_fixture("state.response")
    response["record"] = None
    device.endpoints["state"] = answer(response)

    state = await gridyard_client.state()

    assert state.record is None
    assert state.boot_id == "0123456789abcdef"


async def test_state_without_values(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test a record without values and age, before the meter sends any."""
    response = load_fixture("state.response")
    record = response["record"]["records"][0]
    record |= {"quality": "partial", "values": []}
    del record["age_ms"]
    device.endpoints["state"] = answer(response)

    state = await gridyard_client.state()

    assert state.record is not None
    assert state.record.quality is Quality.PARTIAL
    assert state.record.age_ms is None
    assert state.record.values == ()
    assert state.record.power is None
    assert not state.record.sends_power


async def test_state_without_state(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test a response without the state part stays an error."""
    response = load_fixture("state.response")
    del response["state"]
    device.endpoints["state"] = answer(response)

    with pytest.raises(GridyardError, match="unexpected response"):
        await gridyard_client.state()


def test_value_is_exact() -> None:
    """Test m * 10^e keeps all digits, which a float would not."""
    value = Value.from_json({"q": "energy_import", "m": "123456789012345678", "e": -3})

    assert value.value == Decimal("123456789012345.678")
    assert str(value.value) == "123456789012345.678"
    assert float(value.value) != value.value


def record(*values: tuple[str, int, str]) -> Record:
    """Return a valid record with (quantity, phase, value) without tariff."""
    return Record(
        quality=Quality.VALID,
        age_ms=0,
        profile_id="synthetic",
        values=tuple(Value(q, 0, p, Decimal(m)) for q, p, m in values),
    )


@pytest.mark.parametrize(
    ("values", "power"),
    [
        # The meter sends power; it wins over phases and import and export.
        (
            [("power", 0, "-300"), ("power", 1, "100"), ("power_export", 0, "300")],
            "-300",
        ),
        # Import minus export, positive for import.
        ([("power_import", 0, "412.5"), ("power_export", 0, "0")], "412.5"),
        ([("power_import", 0, "0"), ("power_export", 0, "850")], "-850"),
        # Sum of L1 to L3, with a sign per phase and exact decimals.
        ([("power", 1, "160.5"), ("power", 2, "-240"), ("power", 3, "82.25")], "2.75"),
        # Sum of the phases of import minus that of export.
        (
            [("power_import", p, "100") for p in (1, 2, 3)]
            + [("power_export", p, "50") for p in (1, 2, 3)],
            "150",
        ),
    ],
    ids=["power", "import", "export", "phases", "phases-import-export"],
)
def test_power(values: list[tuple[str, int, str]], power: str) -> None:
    """Test the total power from what the meter sends."""
    total = record(*values).power

    assert total == Value("power", 0, 0, Decimal(power))
    assert total.unit == "W"


@pytest.mark.parametrize(
    "values",
    [
        [],
        [("power", 1, "160"), ("power", 2, "240")],
        [("power_import", 0, "300")],
        [("power_export", 0, "300")],
        [("power_import", p, "100") for p in (1, 2, 3)] + [("power_export", 1, "50")],
        [("energy_import", 0, "1000"), ("voltage", 1, "230")],
    ],
    ids=[
        "empty",
        "missing-phase",
        "import-only",
        "export-only",
        "export-phase",
        "other",
    ],
)
def test_no_power(values: list[tuple[str, int, str]]) -> None:
    """Test no total without a complete set of values."""
    assert record(*values).power is None


def test_power_tariff_ignored() -> None:
    """Test values of a tariff do not count as the total."""
    tariff = Value("power", 1, 0, Decimal(100))

    assert Record(Quality.VALID, 0, "synthetic", (tariff,)).power is None


def test_power_different_units(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test values of different units give no total.

    The contract gives every power quantity in W; the check holds if that changes.
    """
    monkeypatch.setitem(models.UNITS, "power_export", "kW")

    assert record(("power_import", 0, "300"), ("power_export", 0, "1")).power is None


def test_power_from_contract_example() -> None:
    """Test the contract example, whose meter sends power."""
    data = load_fixture("state.response")["record"]["records"][0]

    assert Record.from_json(data).power == Value("power", 0, 0, Decimal("-432.1"))


async def test_profiles_reads_all_pages(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test profiles follows the offsets until total."""
    serve_catalog(device, catalog_entries(14), page_size=6)

    catalog = await gridyard_client.profiles()

    assert catalog.catalog == "caf9acc67c01abf6"
    assert len(catalog.profiles) == 14
    assert catalog.profiles[0].id == "dlms-iskra-am550"
    assert catalog.profiles[0].encrypted is True
    assert catalog.profiles[3].encrypted is False
    assert offsets(device) == [0, 6, 12]


async def test_profiles_restart_when_catalog_changes(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test profiles starts again when the catalog hash changes between pages."""
    serve_catalog(device, catalog_entries(14), page_size=6)
    profiles = device.endpoints["profiles"]

    def change_after_first_page(data: bytes) -> bytes:
        response = profiles(data)
        device.catalog_hash = "0000000000000001"
        device.endpoints["profiles"] = profiles
        return response

    device.endpoints["profiles"] = change_after_first_page

    catalog = await gridyard_client.profiles()

    assert catalog.catalog == "0000000000000001"
    assert len(catalog.profiles) == 14
    assert offsets(device) == [0, 6, 0, 6, 12]


async def test_profiles_empty_page(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test an empty page before total ends with an error instead of a loop."""
    serve_catalog(device, catalog_entries(14), page_size=6)
    device.endpoints["profiles"] = answer(
        {
            "api": 1,
            "catalog": "caf9acc67c01abf6",
            "total": 14,
            "offset": 0,
            "profiles": [],
        }
    )

    with pytest.raises(GridyardError, match="empty page"):
        await gridyard_client.profiles()


def serve_profile_values(
    device: FakeDevice, values: list[dict], page_size: int
) -> None:
    """Serve values as profile-values pages; device.profile_id can change."""
    device.profile_id = "custom-7f4a2e00af0915a5"

    def profile_values(data: bytes) -> bytes:
        offset = json.loads(data)["offset"]
        page = {
            "api": 1,
            "profile": device.profile_id,
            "family": "sml",
            "serial": {"baud": 9600, "format": "8N1"},
            "total": len(values),
            "offset": offset,
            "values": values[offset : offset + page_size],
        }
        return json.dumps(page).encode()

    device.endpoints["profile-values"] = profile_values


async def test_profile_values(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test the contract example: total and phase, required and optional."""
    device.endpoints["profile-values"] = answer(load_fixture("profile-values.response"))

    assert await gridyard_client.profile_values() == ProfileValues(
        profile_id="custom-7f4a2e00af0915a5",
        values=(
            ProfileValue("energy_import", 0, 0, required=True, obis="1-0:1.8.0"),
            ProfileValue("energy_export", 0, 0, required=True, obis="1-0:2.8.0"),
            ProfileValue("power", 0, 0, required=False, obis="1-0:16.7.0"),
            ProfileValue("power", 0, 1, required=False, obis="1-0:36.7.0"),
        ),
    )
    assert device.applied == [("profile-values", b'{"api":1,"offset":0}')]


async def test_profile_values_reads_all_pages(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test 16 values, the most a profile has, over three pages, in order."""
    values = [{"quantity": "energy_import", "tariff": t} for t in range(10)]
    values += [{"quantity": "voltage", "phase": p} for p in (1, 2, 3)]
    values += [{"quantity": "current", "phase": p} for p in (1, 2, 3)]
    serve_profile_values(device, values, page_size=6)

    read = await gridyard_client.profile_values()

    assert [(v.quantity, v.tariff, v.phase) for v in read.values] == [
        (v["quantity"], v.get("tariff", 0), v.get("phase", 0)) for v in values
    ]
    assert offsets(device, "profile-values") == [0, 6, 12]


async def test_profile_values_restart_when_profile_changes(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test the list is read again when the profile changes between pages."""
    values = [{"quantity": "voltage", "phase": p} for p in (1, 2, 3)]
    serve_profile_values(device, values, page_size=2)
    profile_values = device.endpoints["profile-values"]

    def change_after_first_page(data: bytes) -> bytes:
        response = profile_values(data)
        device.profile_id = "sml-ebz-dd3"
        device.endpoints["profile-values"] = profile_values
        return response

    device.endpoints["profile-values"] = change_after_first_page

    read = await gridyard_client.profile_values()

    assert read.profile_id == "sml-ebz-dd3"
    assert len(read.values) == 3
    assert offsets(device, "profile-values") == [0, 2, 0, 2]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param(3, 4, id="grows"),
        pytest.param(5, 3, id="shrinks"),
        pytest.param(5, 1, id="ends before the next page"),
        pytest.param(3, 0, id="empty"),
    ],
)
async def test_profile_values_restart_when_length_changes(
    gridyard_client: GridyardClient, device: FakeDevice, before: int, after: int
) -> None:
    """Test the list is read again when a telegram has more or fewer added values.

    The profile stays the same, for example when the meter is unlocked with its PIN.
    """
    values = [{"quantity": "energy_import", "tariff": t} for t in range(before)]
    serve_profile_values(device, values, page_size=2)
    profile_values = device.endpoints["profile-values"]

    def change_after_first_page(data: bytes) -> bytes:
        response = profile_values(data)
        values[:] = [{"quantity": "voltage", "phase": p} for p in range(after)]
        device.endpoints["profile-values"] = profile_values
        return response

    device.endpoints["profile-values"] = change_after_first_page

    read = await gridyard_client.profile_values()

    assert [value.quantity for value in read.values] == ["voltage"] * after
    assert offsets(device, "profile-values")[:3] == [0, 2, 0]


async def test_profile_values_added(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test the values the device adds from the telegram are marked, others not."""
    values = [
        {"quantity": "energy_import", "required": True, "obis": "1-0:1.8.0"},
        {"quantity": "power", "obis": "1-0:16.7.0"},
        {"quantity": "voltage", "phase": 1, "obis": "1-0:32.7.0", "added": True},
        {"quantity": "frequency", "obis": "1-0:14.7.0", "added": True},
    ]
    serve_profile_values(device, values, page_size=3)

    read = await gridyard_client.profile_values()

    assert [value.added for value in read.values] == [False, False, True, True]
    assert read.values[2] == ProfileValue(
        "voltage", 0, 1, required=False, obis="1-0:32.7.0", added=True
    )


async def test_profile_values_keep_changing(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test a list that changes on every page ends with an error."""
    serve_profile_values(device, [{"quantity": "power"}] * 2, page_size=1)
    profile_values = device.endpoints["profile-values"]

    def change_after_every_page(data: bytes) -> bytes:
        response = profile_values(data)
        device.profile_id += "x"
        return response

    device.endpoints["profile-values"] = change_after_every_page

    with pytest.raises(GridyardError, match="list changed while reading, 3 times"):
        await gridyard_client.profile_values()


async def test_profile_values_without_profile(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test a device without profile reads no values."""
    device.endpoints["profile-values"] = answer(
        {"api": 1, "profile": "", "total": 0, "offset": 0, "values": []}
    )

    values = await gridyard_client.profile_values()

    assert values == ProfileValues(profile_id=None, values=())
    assert not values.total_power
    assert not values.reads_power


async def test_profile_values_ignores_unknown(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test unknown quantities and fields are left out, as in a record."""
    values = [{"quantity": "new_quantity"}, {"quantity": "power", "new_field": 1}]
    serve_profile_values(device, values, page_size=2)

    read = await gridyard_client.profile_values()

    assert read.values == (ProfileValue("power", tariff=0, phase=0, required=False),)


async def test_profile_values_malformed(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test a value without quantity is an error, not a missing sensor."""
    serve_profile_values(device, [{"phase": 1}], page_size=1)

    with pytest.raises(GridyardError, match="profile-values: unexpected response"):
        await gridyard_client.profile_values()


async def test_profile_values_firmware_too_old(
    gridyard_client: GridyardClient, device: FakeDevice, device_info: dict[str, Any]
) -> None:
    """Test firmware without the capability is not asked, which keeps the session."""
    versions = load_fixture("proto-ver.local.response")
    versions["gridyard"]["cap"] = []
    device.proto_ver = json.dumps(versions).encode()
    device.missing_endpoints.add("profile-values")
    await gridyard_client.device_info()
    session_id = device.session_id

    with pytest.raises(FirmwareTooOld, match="profile-values"):
        await gridyard_client.profile_values()

    assert (await gridyard_client.device_info()).device_id == device_info["device_id"]
    assert device.session_id == session_id


@pytest.mark.usefixtures("device_info")
async def test_profile_values_after_firmware_update(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test the capabilities follow a firmware update: a new session reads them."""
    proto_ver = device.proto_ver
    device.proto_ver = proto_ver.replace(b'"profile-values",', b"")
    device.endpoints["profile-values"] = answer(load_fixture("profile-values.response"))
    with pytest.raises(FirmwareTooOld):
        await gridyard_client.profile_values()

    device.proto_ver = proto_ver
    device.restart_pending = True
    await gridyard_client.device_info()
    await gridyard_client.device_info()

    assert len((await gridyard_client.profile_values()).values) == 4


# What a profile reads as (quantity, phase): does it give a total power, and does it
# read any power? Some cases do not occur in the profile catalog (import-export-phases,
# export-only, two-phases, mixed-phases); custom profiles can have them.
LINES = (1, 2, 3)
READS = {
    "power": ([("power", 0)], True, True),
    "power-and-phases": ([("power", p) for p in (0, *LINES)], True, True),
    "phases": ([("power", p) for p in LINES], True, True),
    "import-export": ([("power_import", 0), ("power_export", 0)], True, True),
    "import-export-phases": (
        [(q, p) for q in ("power_import", "power_export") for p in LINES],
        True,
        True,
    ),
    "import-only": ([("power_import", 0)], False, True),
    "import-phases-only": ([("power_import", p) for p in LINES], False, True),
    "export-only": ([("power_export", 0)], False, True),
    "one-phase": ([("power", 1)], False, True),
    "two-phases": ([("power", 1), ("power", 2)], False, True),
    "mixed-phases": (
        [("power", 1), ("power", 2), ("power_import", 3)],
        False,
        True,
    ),
    "meter-readings": ([("energy_import", 0), ("voltage", 1)], False, False),
    "nothing": ([], False, False),
}


@pytest.mark.parametrize("case", READS.values(), ids=READS.keys())
def test_profile_power(case: tuple[list[tuple[str, int]], bool, bool]) -> None:
    """Test total_power agrees with Record.power, and reads_power with sends_power."""
    reads, total_power, reads_power = case
    values = ProfileValues(
        "synthetic",
        tuple(ProfileValue(q, tariff=0, phase=p, required=False) for q, p in reads),
    )

    assert values.total_power is total_power
    assert values.reads_power is reads_power
    sent_record = record(*((q, p, "1") for q, p in reads))
    assert (sent_record.power is not None) is total_power
    assert sent_record.sends_power is reads_power


def test_profile_power_tariff() -> None:
    """Test power of a tariff is power, but not the total."""
    values = ProfileValues(
        "synthetic", (ProfileValue("power", tariff=1, phase=0, required=False),)
    )

    assert not values.total_power
    assert values.reads_power


@pytest.mark.parametrize(
    ("values", "sends_power"),
    [
        ([("power", 0, "0")], True),
        ([("power", 1, "160")], True),
        ([("power_import", 0, "300")], True),
        ([("power_export", 0, "300")], True),
        ([("energy_import", 0, "1000"), ("reactive_power", 0, "5")], False),
        ([], False),
    ],
    ids=["zero", "one-phase", "import-only", "export-only", "other", "empty"],
)
def test_sends_power(values: list[tuple[str, int, str]], *, sends_power: bool) -> None:
    """Test any active power counts, also where it gives no total."""
    assert record(*values).sends_power is sends_power


NEW_BOOT_ID = "fedcba9876543210"


@pytest.fixture
def device_state(device: FakeDevice) -> dict[str, Any]:
    """Serve state from the contract example; changes to the dict show."""
    state = load_fixture("state.response")
    device.endpoints["state"] = lambda _data: json.dumps(state).encode()
    return state


def restart(device: FakeDevice, device_state: dict[str, Any]) -> None:
    """Let the device restart after this answer, with a new boot_id."""
    device.restart_pending = True
    device_state["state"]["boot_id"] = NEW_BOOT_ID


def sent(device: FakeDevice, endpoint: str) -> int:
    """Return how often the device got a request for endpoint."""
    return [name for name, _ in device.applied].count(endpoint)


@pytest.mark.usefixtures("fast_restart")
async def test_set_profile(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    """Test set_profile returns once the device restarted with the profile."""

    def profile(data: bytes) -> bytes:
        device_info["profile"] = data.decode()
        restart(device, device_state)
        return b"OK"

    device.endpoints["profile"] = profile

    await gridyard_client.set_profile("iec-apator-12ec3")

    assert ("profile", b"iec-apator-12ec3") in device.applied
    assert (await gridyard_client.device_info()).profile_id == "iec-apator-12ec3"


@pytest.mark.usefixtures("fast_restart")
async def test_set_profile_fresh_device(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    """Test a device without profile and without live record gets one."""
    device_info["profile"] = ""
    device_state["record"] = None

    def profile(data: bytes) -> bytes:
        device_info["profile"] = data.decode()
        restart(device, device_state)
        return b"OK"

    device.endpoints["profile"] = profile

    await gridyard_client.set_profile("iec-apator-12ec3")

    assert sent(device, "profile") == 1


@pytest.mark.usefixtures("fast_restart")
async def test_set_profile_waits_for_restart(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    """Test set_profile waits for the restart even if device-info is early."""
    state_endpoint = device.endpoints["state"]
    polls_after_profile = 0

    def state(data: bytes) -> bytes:
        nonlocal polls_after_profile
        if device_info["profile"] == "iec-apator-12ec3":
            polls_after_profile += 1
        if polls_after_profile == 3:
            restart(device, device_state)
        return state_endpoint(data)

    def profile(data: bytes) -> bytes:
        device_info["profile"] = data.decode()
        return b"OK"

    device.endpoints["state"] = state
    device.endpoints["profile"] = profile

    await gridyard_client.set_profile("iec-apator-12ec3")

    assert polls_after_profile >= 3


@pytest.mark.usefixtures("fast_restart")
async def test_set_profile_lost_response(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    """Test a lost answer is not sent again; the restart shows the profile took."""

    def profile(data: bytes) -> bytes:
        device_info["profile"] = data.decode()
        device.lost_responses = 1
        restart(device, device_state)
        return b"OK"

    device.endpoints["profile"] = profile

    await gridyard_client.set_profile("iec-apator-12ec3")

    assert sent(device, "profile") == 1


@pytest.mark.usefixtures("fast_restart")
async def test_set_profile_login_interrupted(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    """Test logins that another client interrupts do not end the wait."""

    def profile(data: bytes) -> bytes:
        device_info["profile"] = data.decode()
        device.interrupted_logins = 2
        restart(device, device_state)
        return b"OK"

    device.endpoints["profile"] = profile

    await gridyard_client.set_profile("iec-apator-12ec3")

    assert device.interrupted_logins == 0
    assert sent(device, "profile") == 1


@pytest.mark.usefixtures("fast_restart", "device_info", "device_state")
async def test_set_profile_no_restart(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test set_profile fails when the device does not restart."""
    device.endpoints["profile"] = lambda _data: b"OK"

    with pytest.raises(GridyardError, match="did not restart"):
        await gridyard_client.set_profile("iec-apator-12ec3")


@pytest.mark.usefixtures("fast_restart", "device_info")
async def test_set_profile_restarted_without_profile(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_state: dict[str, Any],
) -> None:
    """Test set_profile fails when the device restarts with another profile."""

    def profile(_data: bytes) -> bytes:
        restart(device, device_state)
        return b"OK"

    device.endpoints["profile"] = profile

    with pytest.raises(GridyardError, match="restarted with sml-ebz-dd3"):
        await gridyard_client.set_profile("iec-apator-12ec3")


@pytest.mark.usefixtures("device_state")
async def test_set_profile_unknown(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test a text endpoint error code becomes its exception."""
    device.endpoints["profile"] = lambda _data: b"PROFILE_UNKNOWN"

    with pytest.raises(ProfileUnknown):
        await gridyard_client.set_profile("no-such-profile")


@pytest.mark.usefixtures("fast_restart", "device_info")
@pytest.mark.parametrize("lost", [False, True], ids=["answered", "answer-lost"])
async def test_set_meter_key(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_state: dict[str, Any],
    lost: bool,  # noqa: FBT001
) -> None:
    """Test set_meter_key returns after the restart, also when the answer got lost."""
    key = "00112233445566778899AABBCCDDEEFF"

    def meter_key(_data: bytes) -> bytes:
        device.lost_responses = int(lost)
        restart(device, device_state)
        return b"OK"

    device.endpoints["meter-key"] = meter_key

    await gridyard_client.set_meter_key(key)

    assert ("meter-key", key.encode()) in device.applied
    assert sent(device, "meter-key") == 1


async def test_error_response(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test the JSON error format becomes an exception with its retry hints."""
    device.endpoints["device-info"] = answer(load_fixture("error.response"))

    with pytest.raises(UpdateFailed) as error:
        await gridyard_client.device_info()

    assert error.value.retryable is True
    assert error.value.retry_after_s == 30


async def test_response_with_other_api(
    gridyard_client: GridyardClient, device_info: dict[str, Any]
) -> None:
    """Test a response with another api version."""
    device_info["api"] = 2

    with pytest.raises(ApiUnsupported):
        await gridyard_client.device_info()


@pytest.mark.parametrize(
    "gridyard_entry", [None, {"ver": "2", "cap": []}], ids=["missing", "other"]
)
async def test_proto_ver_without_api(
    gridyard_client: GridyardClient, device: FakeDevice, gridyard_entry: dict | None
) -> None:
    """Test firmware without the local API contract or with another version."""
    versions = load_fixture("proto-ver.local.response")
    versions.pop("gridyard")
    if gridyard_entry is not None:
        versions["gridyard"] = gridyard_entry
    device.proto_ver = json.dumps(versions).encode()

    with pytest.raises(ApiUnsupported):
        await gridyard_client.connect()


async def test_unexpected_response(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test a response without a required field."""
    device.endpoints["device-info"] = answer({"api": 1})

    with pytest.raises(GridyardError, match="unexpected response"):
        await gridyard_client.device_info()


@pytest.mark.usefixtures("device_info")
async def test_requests_carry_api(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test JSON requests carry api 1."""
    await gridyard_client.device_info()

    assert device.applied == [("device-info", b'{"api":1}')]


IMAGE = bytes(range(256)) * 200
NEW_FIRMWARE = "v0.6.0"


def set_update_axis(
    device_state: dict[str, Any], state: str, error: str | None
) -> None:
    """Set the update axis of the served state."""
    device_state["state"]["axes"]["update"] = {
        "state": state,
        "since_ms": 0,
        "error": error,
    }


@pytest.fixture
def update_device(device: FakeDevice) -> FakeDevice:
    """Return the fake device with update-begin and POST /update."""
    device.endpoints["update-begin"] = device.update_begin
    return device


@pytest.mark.usefixtures("fast_restart")
async def test_update(
    gridyard_client: GridyardClient,
    update_device: FakeDevice,
    device_state: dict[str, Any],
) -> None:
    """Test offer, upload in blocks and confirmation after the trial boot."""
    state_endpoint = update_device.endpoints["state"]
    trial_polls = 0

    def installed(version: str) -> None:
        restart(update_device, device_state)
        device_state["state"]["firmware"] = version
        set_update_axis(device_state, "trial", None)

    def state(data: bytes) -> bytes:
        nonlocal trial_polls
        if device_state["state"]["axes"]["update"]["state"] == "trial":
            trial_polls += 1
        if trial_polls == 2:
            set_update_axis(device_state, "idle", None)
        return state_endpoint(data)

    update_device.on_update = installed
    update_device.endpoints["state"] = state
    progress: list[tuple[int, int]] = []

    await gridyard_client.update(
        NEW_FIRMWARE, IMAGE, lambda sent, total: progress.append((sent, total))
    )

    assert update_device.received_image == IMAGE
    assert update_device.update_headers["Content-Length"] == str(len(IMAGE))
    assert "Transfer-Encoding" not in update_device.update_headers
    assert progress[-1] == (len(IMAGE), len(IMAGE))
    assert [sent for sent, _ in progress] == sorted(sent for sent, _ in progress)
    assert trial_polls >= 2


@pytest.mark.usefixtures("fast_restart")
async def test_update_login_interrupted(
    gridyard_client: GridyardClient,
    update_device: FakeDevice,
    device_state: dict[str, Any],
) -> None:
    """Test logins that another client interrupts do not fail the update."""

    def installed(version: str) -> None:
        restart(update_device, device_state)
        update_device.lost_responses = 1  # the session is gone
        update_device.interrupted_logins = 2
        device_state["state"]["firmware"] = version
        set_update_axis(device_state, "idle", None)

    update_device.on_update = installed

    await gridyard_client.update(NEW_FIRMWARE, IMAGE)

    assert update_device.interrupted_logins == 0


@pytest.mark.usefixtures("fast_restart")
async def test_update_falls_back(
    gridyard_client: GridyardClient,
    update_device: FakeDevice,
    device_state: dict[str, Any],
) -> None:
    """Test a failed trial boot raises UpdateFailed."""

    def fell_back(_version: str) -> None:
        restart(update_device, device_state)
        set_update_axis(device_state, "failed", "UPDATE_FAILED")

    update_device.on_update = fell_back

    with pytest.raises(
        UpdateFellBack, match=r"fell back to v0\.5\.0 \(UPDATE_FAILED\)"
    ) as raised:
        await gridyard_client.update(NEW_FIRMWARE, IMAGE)

    assert raised.value.firmware == "v0.5.0"
    assert raised.value.reason is None
    assert not isinstance(raised.value, DeviceError)


@pytest.mark.usefixtures("fast_restart")
@pytest.mark.parametrize(
    ("rollback", "reason"),
    [
        ({"version": NEW_FIRMWARE, "reason": "no_cloud"}, RollbackReason.NO_CLOUD),
        ({"version": NEW_FIRMWARE, "reason": "no_meter"}, RollbackReason.NO_METER),
        ({"version": NEW_FIRMWARE, "reason": None}, None),
        ({"version": "v0.5.1", "reason": "crash"}, None),
    ],
)
async def test_update_falls_back_with_reason(
    gridyard_client: GridyardClient,
    update_device: FakeDevice,
    device_state: dict[str, Any],
    rollback: dict[str, Any],
    reason: RollbackReason | None,
) -> None:
    """Test UpdateFellBack carries the reason of the discarded trial boot.

    Without a reason the message names the error of the update axis. A rollback of
    another version stays from an earlier update and says nothing about this one.
    """

    def fell_back(_version: str) -> None:
        restart(update_device, device_state)
        set_update_axis(device_state, "failed", "UPDATE_FAILED")
        device_state["state"]["rollback"] = rollback

    update_device.on_update = fell_back
    shown = "UPDATE_FAILED" if reason is None else reason.value

    with pytest.raises(UpdateFellBack, match=rf"v0\.5\.0 \({shown}\)") as raised:
        await gridyard_client.update(NEW_FIRMWARE, IMAGE)

    assert raised.value.reason is reason


def test_update_waits_for_whole_trial_boot() -> None:
    """Test update() waits past the latest fallback of the device, 600 s after start."""
    assert client.UPDATE_CONFIRM_TIMEOUT_S >= 600 + 60


@pytest.mark.usefixtures("device_state")
async def test_update_busy(
    gridyard_client: GridyardClient, update_device: FakeDevice
) -> None:
    """Test the device refusing an offer while an update or trial boot runs."""
    update_device.endpoints["update-begin"] = answer(
        {"api": 1, "error": "UPDATE_FAILED", "retryable": True, "retry_after_s": 30}
    )

    with pytest.raises(UpdateFailed) as raised:
        await gridyard_client.update(NEW_FIRMWARE, IMAGE)

    assert raised.value.retry_after_s == 30
    assert update_device.received_image == b""


@pytest.mark.usefixtures("fast_restart", "device_state")
async def test_update_not_confirmed(
    gridyard_client: GridyardClient, update_device: FakeDevice
) -> None:
    """Test an update that the device never confirms."""
    with pytest.raises(GridyardError, match="not confirmed"):
        await gridyard_client.update(NEW_FIRMWARE, IMAGE)

    assert update_device.received_image == IMAGE


@pytest.mark.usefixtures("device_state")
async def test_update_offer_rejected(
    gridyard_client: GridyardClient, update_device: FakeDevice
) -> None:
    """Test a rejected offer sends no image."""
    update_device.endpoints["update-begin"] = answer(
        {
            "api": 1,
            "error": "UPDATE_REJECTED",
            "retryable": False,
            "retry_after_s": None,
        }
    )

    with pytest.raises(UpdateRejected):
        await gridyard_client.update(NEW_FIRMWARE, IMAGE)

    assert update_device.received_image == b""


@pytest.mark.usefixtures("device_state")
async def test_update_wrong_token(
    gridyard_client: GridyardClient, update_device: FakeDevice
) -> None:
    """Test the upload with a token the device did not hand out."""
    update_device.endpoints["update-begin"] = answer(
        {"api": 1, "token": "0" * 32, "expires_s": 60}
    )

    with pytest.raises(AuthFailed):
        await gridyard_client.update(NEW_FIRMWARE, IMAGE)

    assert update_device.received_image == b""


RUNNING: dict[str, Any] = {
    "phase": "listen",
    "signal": True,
    "result": None,
    "profile": None,
    "reduced": False,
    "candidates": [],
}


def detect_json(**changes: Any) -> dict[str, Any]:
    """Return detect as the device sends it, running unless changes say otherwise."""
    return {**RUNNING, **changes}


async def test_state_without_detection(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test state of firmware that predates meter detection."""
    device.endpoints["state"] = answer(load_fixture("state.response"))

    state = await gridyard_client.state()

    assert state.profile_id == "sml-ebz-dd3"
    assert state.detect is None
    assert state.meter_hint is None
    assert state.rollback is None


@pytest.mark.parametrize(
    ("rollback", "expected"),
    [
        (None, None),
        (
            {"version": "v0.6.0", "reason": "no_cloud"},
            Rollback("v0.6.0", RollbackReason.NO_CLOUD),
        ),
        (
            {"version": "v0.6.0", "reason": "crash"},
            Rollback("v0.6.0", RollbackReason.CRASH),
        ),
        (
            {"version": "v0.6.0", "reason": "heap"},
            Rollback("v0.6.0", RollbackReason.HEAP),
        ),
        ({"version": "v0.6.0", "reason": None}, Rollback("v0.6.0", None)),
        (
            {"version": "v0.6.0", "reason": "brownout"},
            Rollback("v0.6.0", RollbackReason.UNKNOWN),
        ),
    ],
)
async def test_state_rollback(
    gridyard_client: GridyardClient,
    device_state: dict[str, Any],
    rollback: dict[str, Any] | None,
    expected: Rollback | None,
) -> None:
    """Test the rollback field: a discarded trial boot with its reason."""
    device_state["state"]["rollback"] = rollback

    state = await gridyard_client.state()

    assert state.rollback == expected


async def test_state_without_profile(
    gridyard_client: GridyardClient, device_state: dict[str, Any]
) -> None:
    """Test "profile": null in state, as after removing the profile."""
    device_state["state"]["profile"] = None
    device_state["record"] = None

    state = await gridyard_client.state()

    assert state.profile_id is None
    assert state.record is None


def status(**changes: Any) -> DetectStatus:
    """Return the parsed form of RUNNING with changes."""
    fields: dict[str, Any] = {
        "phase": DetectPhase.LISTEN,
        "signal": True,
        "result": None,
        "profile_id": None,
        "reduced": False,
        "candidates": (),
    }
    return DetectStatus(**{**fields, **changes})


@pytest.mark.parametrize(
    ("detect", "expected"),
    [
        (None, None),
        (RUNNING, status()),
        (
            detect_json(phase="verify", profile="sml-ebz-dd3"),
            status(phase=DetectPhase.VERIFY, profile_id="sml-ebz-dd3"),
        ),
        (
            detect_json(
                phase="done", result="found", profile="sml-ebz-dd3", reduced=True
            ),
            status(
                phase=DetectPhase.DONE,
                result=DetectResult.FOUND,
                profile_id="sml-ebz-dd3",
                reduced=True,
            ),
        ),
        (
            detect_json(
                phase="done",
                result="ambiguous",
                candidates=["sml-ebz-dd3", "iec-apator-12ec3"],
            ),
            status(
                phase=DetectPhase.DONE,
                result=DetectResult.AMBIGUOUS,
                candidates=("sml-ebz-dd3", "iec-apator-12ec3"),
            ),
        ),
        (
            {"phase": "done", "result": "no_signal"},
            status(phase=DetectPhase.DONE, signal=False, result=DetectResult.NO_SIGNAL),
        ),
        (
            detect_json(phase="something_new", result="something_new", extra=1),
            status(phase=DetectPhase.UNKNOWN, result=DetectResult.OTHER),
        ),
    ],
    ids=["null", "running", "verify", "found-reduced", "ambiguous", "minimal", "new"],
)
async def test_state_detect(
    gridyard_client: GridyardClient,
    device_state: dict[str, Any],
    detect: dict[str, Any] | None,
    expected: DetectStatus | None,
) -> None:
    """Test detect in state, also with missing optional fields and unknown values."""
    device_state["state"]["detect"] = detect
    device_state["state"]["meter_hint"] = None

    state = await gridyard_client.state()

    assert state.detect == expected
    assert state.meter_hint is None


@pytest.mark.parametrize(
    ("hint", "expected"),
    [
        (None, None),
        ("replaced_suspected", MeterHint.REPLACED_SUSPECTED),
        ("something_new", MeterHint.UNKNOWN),
    ],
)
async def test_state_meter_hint(
    gridyard_client: GridyardClient,
    device_state: dict[str, Any],
    hint: str | None,
    expected: MeterHint | None,
) -> None:
    """Test meter_hint in state, also a hint this library does not know."""
    device_state["state"]["detect"] = None
    device_state["state"]["meter_hint"] = hint

    assert (await gridyard_client.state()).meter_hint is expected


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, None),
        ({"meter_hint_reason": None}, None),
        ({"meter_hint_reason": "number"}, MeterHintReason.NUMBER),
        ({"meter_hint_reason": "reading"}, MeterHintReason.READING),
        ({"meter_hint_reason": "silent"}, MeterHintReason.SILENT),
        ({"meter_hint_reason": "something_new"}, MeterHintReason.UNKNOWN),
    ],
)
async def test_meter_hint_reason(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_state: dict[str, Any],
    fields: dict[str, Any],
    expected: MeterHintReason | None,
) -> None:
    """Test meter_hint_reason in state and detect-state, also without a hint."""
    del device_state["state"]["meter_hint_reason"]
    device_state["state"].update(fields)
    device.endpoints["detect-state"] = answer(
        {"api": 1, "detect": None, "meter_hint": None, **fields}
    )

    state = await gridyard_client.state()
    detect_state = await gridyard_client.detect_state()

    assert state.meter_hint is None
    assert state.meter_hint_reason is expected
    assert detect_state.meter_hint_reason is expected


@pytest.mark.usefixtures("device_state")
async def test_state_check_of_the_contract(gridyard_client: GridyardClient) -> None:
    """Test the example of the contract: the values of the meter fit together."""
    state = await gridyard_client.state()

    assert state.meter_hint_reason is None
    assert state.check is not None
    assert state.check.result is CheckResult.OK
    assert state.check.tests["phase_power"] is CheckResult.NOT_CHECKABLE
    assert state.check.cause is None


CHECK = {
    "result": "mismatch",
    "tests": {
        "import": "mismatch",
        "export": "open",
        "phases": "not_checkable",
        "phase_power": "ok",
        "limits": "ok",
        "counter": "ok",
        "complete": "ok",
    },
    "cause": "scale",
    "factor": 10,
    "direction_bit": None,
}


async def test_state_check(
    gridyard_client: GridyardClient, device_state: dict[str, Any]
) -> None:
    """Test the self-check in state, with every field."""
    device_state["state"]["check"] = CHECK

    check = (await gridyard_client.state()).check

    assert check == SelfCheck(
        result=CheckResult.MISMATCH,
        tests={
            "import": CheckResult.MISMATCH,
            "export": CheckResult.OPEN,
            "phases": CheckResult.NOT_CHECKABLE,
            "phase_power": CheckResult.OK,
            "limits": CheckResult.OK,
            "counter": CheckResult.OK,
            "complete": CheckResult.OK,
        },
        cause=CheckCause.SCALE,
        factor=10.0,
        direction_bit=None,
    )


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"cause": "scale", "factor": 0.000001}, (CheckCause.SCALE, 0.000001, None)),
        ({"cause": "sign", "direction_bit": 0}, (CheckCause.SIGN, None, 0)),
        ({"cause": "swapped"}, (CheckCause.SWAPPED, None, None)),
        ({"cause": "unknown"}, (CheckCause.UNKNOWN, None, None)),
        ({"cause": "something_new"}, (CheckCause.UNKNOWN, None, None)),
        ({}, (None, None, None)),
    ],
)
async def test_state_check_cause(
    gridyard_client: GridyardClient,
    device_state: dict[str, Any],
    fields: dict[str, Any],
    expected: tuple[CheckCause | None, float | None, int | None],
) -> None:
    """Test the causes, also an unknown one and missing optional fields."""
    device_state["state"]["check"] = {"result": "mismatch", **fields}

    check = (await gridyard_client.state()).check

    assert check is not None
    assert (check.cause, check.factor, check.direction_bit) == expected
    assert check.tests == {}


@pytest.mark.parametrize("fields", [{}, {"check": None}])
async def test_state_without_check(
    gridyard_client: GridyardClient,
    device_state: dict[str, Any],
    fields: dict[str, Any],
) -> None:
    """Test older firmware, and a device that reads no meter."""
    del device_state["state"]["check"]
    device_state["state"].update(fields)

    assert (await gridyard_client.state()).check is None


async def test_state_check_unknown_result(
    gridyard_client: GridyardClient, device_state: dict[str, Any]
) -> None:
    """Test a result this library does not know, in total and in a test."""
    device_state["state"]["check"] = {"result": "new", "tests": {"new_test": "new"}}

    check = (await gridyard_client.state()).check

    assert check is not None
    assert check.result is CheckResult.UNKNOWN
    assert check.tests == {"new_test": CheckResult.UNKNOWN}


async def test_state_check_without_result(
    gridyard_client: GridyardClient, device_state: dict[str, Any]
) -> None:
    """Test a self-check without its required result is an error."""
    device_state["state"]["check"] = {"tests": {}}

    with pytest.raises(GridyardError, match="unexpected response"):
        await gridyard_client.state()


async def test_state_detect_without_phase(
    gridyard_client: GridyardClient, device_state: dict[str, Any]
) -> None:
    """Test detect without its required phase stays an error."""
    device_state["state"]["detect"] = {"result": "found"}

    with pytest.raises(GridyardError, match="unexpected response"):
        await gridyard_client.state()


async def test_detect_state(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test detect-state carries detect and meter_hint as in state."""
    device.endpoints["detect-state"] = answer(
        {
            "api": 1,
            "detect": detect_json(phase="done", result="same", profile="sml-ebz-dd3"),
            "meter_hint": "replaced_suspected",
        }
    )

    detect_state = await gridyard_client.detect_state()

    assert detect_state.detect is not None
    assert detect_state.detect.result is DetectResult.SAME
    assert detect_state.detect.profile_id == "sml-ebz-dd3"
    assert detect_state.meter_hint is MeterHint.REPLACED_SUSPECTED
    assert device.applied == [("detect-state", b'{"api":1}')]


async def test_detect_state_nothing_yet(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test detect-state before any detection since the start."""
    device.endpoints["detect-state"] = answer(
        {"api": 1, "detect": None, "meter_hint": None}
    )

    detect_state = await gridyard_client.detect_state()

    assert detect_state.detect is None
    assert detect_state.meter_hint is None


@pytest.mark.parametrize("endpoint", ["detect", "detect-state"])
async def test_detection_firmware_too_old(
    gridyard_client: GridyardClient, device: FakeDevice, endpoint: str
) -> None:
    """Test firmware without detection answers HTTP 404: FirmwareTooOld."""
    device.missing_endpoints.add(endpoint)
    calls = {
        "detect": gridyard_client.detect,
        "detect-state": gridyard_client.detect_state,
    }

    with pytest.raises(FirmwareTooOld):
        await calls[endpoint]()


async def test_detect(gridyard_client: GridyardClient, device: FakeDevice) -> None:
    """Test detect sends a request that is not empty and accepts OK."""
    device.endpoints["detect"] = lambda _data: b"OK"

    await gridyard_client.detect()

    assert device.applied == [("detect", b"start")]


async def test_detect_conflict(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test CONFIG_CONFLICT while an update or certificate renewal runs."""
    device.endpoints["detect"] = lambda _data: b"CONFIG_CONFLICT"

    with pytest.raises(ConfigConflict):
        await gridyard_client.detect()


async def test_detect_lost_response(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test detect is sent again after a lost answer; a running one answers OK."""

    def detect(_data: bytes) -> bytes:
        if sent(device, "detect") == 1:
            device.lost_responses = 1
        return b"OK"

    device.endpoints["detect"] = detect

    await gridyard_client.detect()

    assert sent(device, "detect") == 2


@pytest.fixture
def fast_detect(monkeypatch: pytest.MonkeyPatch) -> None:
    """Poll state every 10 ms for at most 0.5 s during a detection."""
    monkeypatch.setattr(client, "DETECT_POLL_INTERVAL_S", 0.01)
    monkeypatch.setattr(client, "DETECT_TIMEOUT_S", 0.5)


def serve_detect_steps(
    device: FakeDevice, device_state: dict[str, Any], steps: list[Any]
) -> None:
    """Serve state with detect taken from steps, one per request; the last stays.

    A step is a detect dict, None, "restart" (new boot_id, then the next step) or
    "offline" (the device closes the connection).
    """
    state_endpoint = device.endpoints["state"]
    remaining = list(steps)

    def state(data: bytes) -> bytes:
        step = remaining.pop(0) if len(remaining) > 1 else remaining[0]
        if step == "offline":
            raise DeviceFailureError
        if step == "restart":
            device_state["state"]["boot_id"] = NEW_BOOT_ID
            step = remaining.pop(0) if len(remaining) > 1 else remaining[0]
        device_state["state"]["detect"] = step
        return state_endpoint(data)

    device.endpoints["state"] = state


# The request and its repeat on a new session fail: SessionLost during polling.
OFFLINE = ["offline", "offline"]


@pytest.mark.usefixtures("fast_detect")
@pytest.mark.parametrize(
    "result", ["same", "encrypted", "no_signal", "unknown", "failed", "cancelled"]
)
async def test_wait_for_detect_without_restart(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_state: dict[str, Any],
    result: str,
) -> None:
    """Test results without a new profile come back without a restart."""
    done = detect_json(phase="done", result=result)
    serve_detect_steps(
        device, device_state, [None, None, detect_json(phase="signal"), RUNNING, done]
    )
    progress: list[DetectStatus | None] = []

    status = await gridyard_client.wait_for_detect(progress.append)

    assert status.result is DetectResult(result)
    assert progress[0] is None
    assert progress[1] is not None
    assert progress[1].phase is DetectPhase.SIGNAL
    assert progress[-1] == status


@pytest.mark.usefixtures("fast_detect")
async def test_wait_for_detect_found_waits_for_restart(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_state: dict[str, Any],
) -> None:
    """Test FOUND before the restart waits until the device runs again."""
    found = detect_json(phase="done", result="found", profile="iec-apator-12ec3")
    serve_detect_steps(
        device, device_state, [None, RUNNING, found, *OFFLINE, "restart", found]
    )

    status = await gridyard_client.wait_for_detect()

    assert status.result is DetectResult.FOUND
    assert status.profile_id == "iec-apator-12ec3"
    assert device_state["state"]["boot_id"] == NEW_BOOT_ID


@pytest.mark.usefixtures("fast_detect")
async def test_wait_for_detect_login_interrupted(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_state: dict[str, Any],
) -> None:
    """Test logins that another client interrupts do not end the detection."""
    done = detect_json(phase="done", result="same")
    serve_detect_steps(device, device_state, [None, RUNNING, "offline", done])

    def interrupt(status: DetectStatus | None) -> None:
        if status is not None and status.result is None:
            device.interrupted_logins = 2

    status = await gridyard_client.wait_for_detect(interrupt)

    assert status.result is DetectResult.SAME
    assert device.interrupted_logins == 0


@pytest.mark.usefixtures("fast_detect")
async def test_wait_for_detect_closed_websession(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_state: dict[str, Any],
    websession: aiohttp.ClientSession,
) -> None:
    """Test the wait ends once the HTTP session is closed, not after its time limit."""
    serve_detect_steps(device, device_state, [RUNNING])
    connector = websession.connector

    # Home Assistant detaches its sessions like this when it stops.
    with pytest.raises(GridyardError, match="HTTP session is closed"):
        await gridyard_client.wait_for_detect(lambda _status: websession.detach())

    await connector.close()


@pytest.mark.usefixtures("fast_detect")
async def test_wait_for_detect_found_after_restart(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_state: dict[str, Any],
) -> None:
    """Test FOUND seen only after the restart."""
    found = detect_json(phase="done", result="found", profile="iec-apator-12ec3")
    serve_detect_steps(device, device_state, [None, RUNNING, "restart", found])

    status = await gridyard_client.wait_for_detect()

    assert status.result is DetectResult.FOUND


@pytest.mark.usefixtures("fast_detect")
async def test_wait_for_detect_restart_without_result(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_state: dict[str, Any],
) -> None:
    """Test a restart that lost the detection ends with an error."""
    serve_detect_steps(device, device_state, [None, RUNNING, "restart", None])

    with pytest.raises(GridyardError, match="restarted without a result"):
        await gridyard_client.wait_for_detect()


@pytest.mark.usefixtures("fast_detect")
async def test_wait_for_detect_timeout(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_state: dict[str, Any],
) -> None:
    """Test a detection without result ends after the time limit."""
    serve_detect_steps(device, device_state, [RUNNING])

    with pytest.raises(GridyardError, match="no result within"):
        await gridyard_client.wait_for_detect()


@pytest.mark.usefixtures("fast_detect")
async def test_wait_for_detect_offline_at_start(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_state: dict[str, Any],
) -> None:
    """Test an unreachable device before polling is an error for the caller."""
    serve_detect_steps(device, device_state, OFFLINE)

    with pytest.raises(SessionLost):
        await gridyard_client.wait_for_detect()


@pytest.mark.usefixtures("fast_restart", "device_state")
async def test_remove_profile(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    """Test remove_profile sends "-" and returns after the restart without profile."""

    def profile(_data: bytes) -> bytes:
        device_info["profile"] = ""
        device_info["model"] = ""
        restart(device, device_state)
        return b"OK"

    device.endpoints["profile"] = profile

    await gridyard_client.remove_profile()

    assert ("profile", b"-") in device.applied
    assert (await gridyard_client.device_info()).profile_id is None


@pytest.mark.usefixtures("fast_restart", "device_state")
async def test_remove_profile_without_profile(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_info: dict[str, Any],
) -> None:
    """Test a device without profile answers OK and does not restart."""
    device_info["profile"] = ""
    device.endpoints["profile"] = lambda _data: b"OK"

    await gridyard_client.remove_profile()

    assert sent(device, "profile") == 1
    assert sent(device, "state") == 0


@pytest.mark.usefixtures("fast_restart", "device_state")
@pytest.mark.parametrize("profile", ["sml-ebz-dd3", ""], ids=["profile", "none"])
async def test_remove_profile_firmware_too_old(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_info: dict[str, Any],
    profile: str,
) -> None:
    """Test PROFILE_UNKNOWN on "-" means firmware that cannot remove profiles."""
    device_info["profile"] = profile
    device.endpoints["profile"] = lambda _data: b"PROFILE_UNKNOWN"

    with pytest.raises(FirmwareTooOld):
        await gridyard_client.remove_profile()


@pytest.mark.usefixtures("fast_restart", "device_info", "device_state")
async def test_remove_profile_storage_failed(
    gridyard_client: GridyardClient, device: FakeDevice
) -> None:
    """Test STORAGE_FAILED stays its own error."""
    device.endpoints["profile"] = lambda _data: b"STORAGE_FAILED"

    with pytest.raises(StorageFailed):
        await gridyard_client.remove_profile()


@pytest.mark.usefixtures("fast_restart", "device_info")
async def test_remove_profile_restarted_with_profile(
    gridyard_client: GridyardClient,
    device: FakeDevice,
    device_state: dict[str, Any],
) -> None:
    """Test an error when the device restarts with its profile."""

    def profile(_data: bytes) -> bytes:
        restart(device, device_state)
        return b"OK"

    device.endpoints["profile"] = profile

    with pytest.raises(GridyardError, match="restarted with sml-ebz-dd3"):
        await gridyard_client.remove_profile()

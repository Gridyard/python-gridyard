"""Data of the local API, version `api` 1.

Parsers take the decoded JSON of a response and ignore fields they do not know.
"""

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

# Unit per quantity `q`, as in the contract (step 03 and the Home Assistant table).
UNITS: dict[str, str | None] = {
    "energy_import": "Wh",
    "energy_export": "Wh",
    "power": "W",
    "power_import": "W",
    "power_export": "W",
    "reactive_energy_import": "varh",
    "reactive_energy_export": "varh",
    "reactive_power": "var",
    "apparent_power": "VA",
    "voltage": "V",
    "current": "A",
    "frequency": "Hz",
    "power_factor": None,
    "phase_angle": "°",
    "heat_energy": "Wh",
    "volume": "m³",
    "flow": "m³/h",
    "flow_temperature": "°C",
    "return_temperature": "°C",
    "operating_time": "s",
}


class Quality(StrEnum):
    """Quality of a record; UNKNOWN stands for a value this library does not know."""

    VALID = "valid"
    PARTIAL = "partial"
    STALE = "stale"
    UNAVAILABLE = "unavailable"
    INVALID = "invalid"
    UNKNOWN = "unknown"

    @classmethod
    def _missing_(cls, _value: object) -> Quality:
        return cls.UNKNOWN


class DetectPhase(StrEnum):
    """Step of a meter detection; UNKNOWN stands for a step unknown to this library."""

    SIGNAL = "signal"
    LISTEN = "listen"
    QUERY = "query"
    MATCH = "match"
    VERIFY = "verify"
    DONE = "done"
    UNKNOWN = "unknown"

    @classmethod
    def _missing_(cls, _value: object) -> DetectPhase:
        return cls.UNKNOWN


class DetectResult(StrEnum):
    """Result of a meter detection.

    UNKNOWN is a result of the device: a signal came, but no profile fits. OTHER
    stands for a result this library does not know.
    """

    FOUND = "found"
    SAME = "same"
    ENCRYPTED = "encrypted"
    AMBIGUOUS = "ambiguous"
    NO_SIGNAL = "no_signal"
    UNKNOWN = "unknown"
    FAILED = "failed"
    CANCELLED = "cancelled"
    OTHER = "other"

    @classmethod
    def _missing_(cls, _value: object) -> DetectResult:
        return cls.OTHER


class MeterHint(StrEnum):
    """Hint about the meter; UNKNOWN stands for a hint unknown to this library."""

    REPLACED_SUSPECTED = "replaced_suspected"
    UNKNOWN = "unknown"

    @classmethod
    def _missing_(cls, _value: object) -> MeterHint:
        return cls.UNKNOWN


class RollbackReason(StrEnum):
    """Why the device discarded a trial boot; UNKNOWN stands for a reason unknown here.

    CRASH: a restart during the trial boot, also a power cut. HEAP: too little free
    heap. NO_CLOUD: no MQTT message acknowledged by the broker. NO_METER: no new valid
    record arrived, on the local path no record delivered by the local API.
    """

    CRASH = "crash"
    HEAP = "heap"
    NO_CLOUD = "no_cloud"
    NO_METER = "no_meter"
    UNKNOWN = "unknown"

    @classmethod
    def _missing_(cls, _value: object) -> RollbackReason:
        return cls.UNKNOWN


@dataclass(frozen=True, slots=True)
class Rollback:
    """Trial boot the device discarded, kept until the next update overwrites the slot.

    reason is None when the discarded image did not record one.
    """

    version: str
    reason: RollbackReason | None

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Rollback:
        """Parse the rollback field of state."""
        reason = data.get("reason")
        return cls(
            version=data["version"],
            reason=None if reason is None else RollbackReason(reason),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class DetectStatus:
    """Progress and result of the latest meter detection since the device started.

    result is None while the detection runs. profile_id is the result for FOUND and
    SAME and the checked candidate during VERIFY. reduced: the profile reads power,
    but the meter sends only meter readings until it is unlocked with its PIN.
    candidates are the profiles to choose from for AMBIGUOUS.
    """

    phase: DetectPhase
    signal: bool
    result: DetectResult | None
    profile_id: str | None
    reduced: bool
    candidates: tuple[str, ...]

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> DetectStatus:
        """Parse detect of state or detect-state."""
        result = data.get("result")
        return cls(
            phase=DetectPhase(data["phase"]),
            signal=data.get("signal", False),
            result=None if result is None else DetectResult(result),
            profile_id=data.get("profile"),
            reduced=data.get("reduced", False),
            candidates=tuple(data.get("candidates") or ()),
        )


def _detect_from_json(data: dict[str, Any]) -> DetectStatus | None:
    """Parse the detect field; null and firmware without detection give None."""
    detect = data.get("detect")
    return None if detect is None else DetectStatus.from_json(detect)


def _meter_hint_from_json(data: dict[str, Any]) -> MeterHint | None:
    """Parse the meter_hint field; null and firmware without it give None."""
    hint = data.get("meter_hint")
    return None if hint is None else MeterHint(hint)


def _rollback_from_json(data: dict[str, Any]) -> Rollback | None:
    """Parse the rollback field; null and firmware without it give None."""
    rollback = data.get("rollback")
    return None if rollback is None else Rollback.from_json(rollback)


@dataclass(frozen=True, slots=True)
class DetectState:
    """Response of detect-state: the detection fields of state."""

    detect: DetectStatus | None
    meter_hint: MeterHint | None

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> DetectState:
        """Parse a detect-state response."""
        return cls(
            detect=_detect_from_json(data), meter_hint=_meter_hint_from_json(data)
        )


@dataclass(frozen=True, slots=True)
class DeviceInfo:
    """Response of device-info."""

    device_id: str
    firmware: str
    variant: str | None
    mode: str
    catalog: str
    profile_count: int
    profile_id: str | None
    model: str | None
    wifi_ssid: str | None

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> DeviceInfo:
        """Parse a device-info response; an empty profile or model becomes None.

        variant identifies the hardware an image runs on; firmware that predates it
        sends none. wifi_ssid is the name of the stored Wi-Fi, None without one and
        from firmware that predates it; the device sends bytes that are not valid
        UTF-8 and control characters as U+FFFD.
        """
        return cls(
            device_id=data["device_id"],
            firmware=data["fw"],
            variant=data.get("variant") or None,
            mode=data["mode"],
            catalog=data["catalog"],
            profile_count=data["profile_count"],
            profile_id=data["profile"] or None,
            model=data.get("model") or None,
            wifi_ssid=data.get("wifi_ssid") or None,
        )


@dataclass(frozen=True, slots=True)
class Profile:
    """Entry of the profile catalog."""

    id: str
    model: str
    rev: int
    encrypted: bool

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Profile:
        """Parse one entry of a profiles page."""
        return cls(
            id=data["id"],
            model=data["model"],
            rev=data["rev"],
            encrypted=data.get("encrypted", False),
        )


@dataclass(frozen=True, slots=True)
class Catalog:
    """Profile catalog of the device, identified by its hash."""

    catalog: str
    profiles: tuple[Profile, ...]


@dataclass(frozen=True, slots=True)
class ProfileValue:
    """Value a meter profile reads; tariff and phase as in Value.

    required: part of every complete record; without it the quality is PARTIAL.
    """

    quantity: str
    tariff: int
    phase: int
    required: bool

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> ProfileValue:
        """Parse one entry of a profile-values page."""
        return cls(
            quantity=data["quantity"],
            tariff=data.get("tariff", 0),
            phase=data.get("phase", 0),
            required=data.get("required", False),
        )


@dataclass(frozen=True, slots=True)
class ProfileValues:
    """Values the active meter profile reads, known before the meter sends them.

    profile_id is None on a device without profile, which reads no values. A meter
    may send fewer values, for example no power until it is unlocked with its PIN.
    """

    profile_id: str | None
    values: tuple[ProfileValue, ...]

    def _reads(self, *keys: tuple[str, int]) -> bool:
        """Return if the profile reads every (quantity, phase) without tariff."""
        read = {
            (value.quantity, value.phase) for value in self.values if not value.tariff
        }
        return read.issuperset(keys)

    @property
    def total_power(self) -> bool:
        """Return if Record.power has a value once the meter sends every value."""
        return any(
            self._reads(*added, *subtracted) for added, subtracted in _POWER_SOURCES
        )

    @property
    def reads_power(self) -> bool:
        """Return if the profile reads what the household draws: total or L1 to L3.

        True also for power_import without power_export, unlike total_power.
        """
        return any(
            self._reads((quantity, 0)) or self._reads(*_lines(quantity))
            for quantity in ("power", "power_import")
        )


@dataclass(frozen=True, slots=True)
class Value:
    """One measured value.

    tariff 0 is the total; phase 0 is the total, 1 to 3 are L1 to L3, 4 is N.
    """

    quantity: str
    tariff: int
    phase: int
    value: Decimal

    @property
    def unit(self) -> str | None:
        """Unit of the quantity."""
        return UNITS[self.quantity]

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Value:
        """Parse a value; m * 10^e is computed exactly, never as float."""
        return cls(
            quantity=data["q"],
            tariff=data.get("t", 0),
            phase=data.get("p", 0),
            value=Decimal(data["m"]).scaleb(data["e"]),
        )


# Quantities of active power. A meter locked by its PIN sends none of them.
_POWER_QUANTITIES = frozenset({"power", "power_import", "power_export"})


def _lines(quantity: str) -> tuple[tuple[str, int], ...]:
    """Return the keys of a quantity on L1 to L3."""
    return tuple((quantity, phase) for phase in (1, 2, 3))


# What the total power is made of, best first: (quantity, phase) to add and to subtract.
_POWER_SOURCES: tuple[
    tuple[tuple[tuple[str, int], ...], tuple[tuple[str, int], ...]], ...
] = (
    ((("power", 0),), ()),
    ((("power_import", 0),), (("power_export", 0),)),
    (_lines("power"), ()),
    (_lines("power_import"), _lines("power_export")),
)


def _find(values: tuple[Value, ...], quantity: str, phase: int = 0) -> Value | None:
    """Return the value of quantity without tariff, for one phase or the total."""
    for value in values:
        if value.quantity == quantity and value.tariff == 0 and value.phase == phase:
            return value
    return None


def _combine(added: list[Value | None], subtracted: list[Value | None]) -> Value | None:
    """Return added minus subtracted as power; None if one is missing or units differ.

    A missing phase would give too small a total, and values of different units do
    not add up.
    """
    total = Decimal(0)
    units = set()
    for sign, values in ((1, added), (-1, subtracted)):
        for value in values:
            if value is None:
                return None
            total += sign * value.value
            units.add(value.unit)
    if len(units) != 1:
        return None
    return Value(quantity="power", tariff=0, phase=0, value=total)


@dataclass(frozen=True, slots=True)
class Record:
    """Latest record of the meter."""

    quality: Quality
    age_ms: int
    profile_id: str
    values: tuple[Value, ...]

    @property
    def power(self) -> Value | None:
        """Return the total power, positive for import, or None without one.

        In this order: power as the meter sends it; power_import minus
        power_export; the sum of L1 to L3 of power; the sum of L1 to L3 of
        power_import minus that of power_export. Some meters send power only per
        phase, others import and export apart. power_import alone is not the
        total: it stays 0 W while the household feeds in.
        """
        for added, subtracted in _POWER_SOURCES:
            power = _combine(
                [_find(self.values, *key) for key in added],
                [_find(self.values, *key) for key in subtracted],
            )
            if power is not None:
                return power
        return None

    @property
    def sends_power(self) -> bool:
        """Return if the meter sends any active power, also only for one phase.

        A meter locked by its PIN sends none. power can still be None: from
        power_import alone, or from one or two phases, there is no total.
        """
        return any(value.quantity in _POWER_QUANTITIES for value in self.values)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Record:
        """Parse a record; values with an unknown quantity are left out."""
        values = tuple(
            Value.from_json(value) for value in data["values"] if value["q"] in UNITS
        )
        return cls(
            quality=Quality(data["quality"]),
            age_ms=data["age_ms"],
            profile_id=data["profile"]["id"],
            values=values,
        )


@dataclass(frozen=True, slots=True)
class Axis:
    """State of one axis, such as wifi, meter or update."""

    state: str
    since_ms: int
    error: str | None

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Axis:
        """Parse one axis."""
        return cls(state=data["state"], since_ms=data["since_ms"], error=data["error"])


@dataclass(frozen=True, slots=True)
class State:
    """Response of state: the latest record and the device state."""

    device_id: str
    boot_id: str
    uptime_ms: int
    firmware: str
    variant: str | None
    mode: str
    catalog: str
    profile_id: str | None
    record: Record | None
    axes: dict[str, Axis]
    diag: dict[str, Any]
    detect: DetectStatus | None
    meter_hint: MeterHint | None
    rollback: Rollback | None = None

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> State:
        """Parse a state response; without a live record, record is None.

        The device sends "record": null as long as it has no live record, for
        example without profile or right after the start. profile_id is the profile
        the meter service runs with, None without one. Firmware that predates
        variants sends no variant; firmware that predates meter detection sends
        neither detect nor meter_hint. rollback is the trial boot the device
        discarded, None without one and from firmware that predates it.
        """
        live = data["record"]
        records = live["records"] if live is not None else []
        state = data["state"]
        profile = state.get("profile")
        return cls(
            device_id=state["device_id"],
            boot_id=state["boot_id"],
            uptime_ms=state["uptime_ms"],
            firmware=state["firmware"],
            variant=state.get("variant") or None,
            mode=state["mode"],
            catalog=state["catalog"],
            profile_id=None if profile is None else profile["id"],
            record=Record.from_json(records[0]) if records else None,
            axes={name: Axis.from_json(axis) for name, axis in state["axes"].items()},
            diag=state["diag"],
            detect=_detect_from_json(state),
            meter_hint=_meter_hint_from_json(state),
            rollback=_rollback_from_json(state),
        )


@dataclass(frozen=True, slots=True)
class FirmwareRelease:
    """Release from the manifest of one variant in the firmware repository."""

    version: str
    variant: str
    url: str
    sha256: str
    size: int
    min_api: int
    notes: str

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> FirmwareRelease:
        """Parse a manifest; the SHA-256 value is compared in lower case."""
        return cls(
            version=data["version"],
            variant=data["variant"],
            url=data["url"],
            sha256=data["sha256"].lower(),
            size=data["size"],
            min_api=data["min_api"],
            notes=data.get("notes", ""),
        )

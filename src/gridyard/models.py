"""Data of the local API, version `api` 1.

Parsers take the decoded JSON of a response and ignore fields they do not know.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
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


class MeterHintReason(StrEnum):
    """What the device noticed; UNKNOWN stands for a reason unknown to this library.

    NUMBER: the meter reports another meter number. READING: the meter reading jumped.
    SILENT: no valid values for 30 min although a signal arrives. READING without a
    hint means that the meter number is still the same, so it is no new meter.
    """

    NUMBER = "number"
    READING = "reading"
    SILENT = "silent"
    UNKNOWN = "unknown"

    @classmethod
    def _missing_(cls, _value: object) -> MeterHintReason:
        return cls.UNKNOWN


class CheckResult(StrEnum):
    """Result of the self-check; UNKNOWN stands for one unknown to this library.

    OPEN: no result yet, also for a while after a restart of the device.
    NOT_CHECKABLE: the meter does not send the values the check needs.
    """

    OPEN = "open"
    OK = "ok"
    MISMATCH = "mismatch"
    NOT_CHECKABLE = "not_checkable"
    UNKNOWN = "unknown"

    @classmethod
    def _missing_(cls, _value: object) -> CheckResult:
        return cls.UNKNOWN


class CheckCause(StrEnum):
    """Why the values do not fit together.

    SCALE: the power is wrong by a power of ten, see SelfCheck.factor. SIGN: the sign
    of the power is missing or wrong. SWAPPED: the readings for import and export are
    swapped. UNKNOWN is a cause of the device, and stands for one this library does
    not know.
    """

    SCALE = "scale"
    SIGN = "sign"
    SWAPPED = "swapped"
    UNKNOWN = "unknown"

    @classmethod
    def _missing_(cls, _value: object) -> CheckCause:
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
class SelfCheck:
    """Whether the values of the meter fit together, as the device checks itself.

    tests has the result of each test by its name, such as import: the power against
    the growth of the meter reading. cause is None unless the result is MISMATCH.
    factor comes with SCALE: the power is that many times what fits the reading, 10
    is ten times too high. direction_bit comes with SIGN, if the device found the bit
    of the status word that tells the direction, as in Direction.
    """

    result: CheckResult
    tests: dict[str, CheckResult]
    cause: CheckCause | None
    factor: float | None
    direction_bit: int | None

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> SelfCheck:
        """Parse the check field of state."""
        cause = data.get("cause")
        factor = data.get("factor")
        return cls(
            result=CheckResult(data["result"]),
            tests={
                name: CheckResult(result)
                for name, result in (data.get("tests") or {}).items()
            },
            cause=None if cause is None else CheckCause(cause),
            factor=None if factor is None else float(factor),
            direction_bit=data.get("direction_bit"),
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


def _meter_hint_reason_from_json(data: dict[str, Any]) -> MeterHintReason | None:
    """Parse the meter_hint_reason field; null and firmware without it give None."""
    reason = data.get("meter_hint_reason")
    return None if reason is None else MeterHintReason(reason)


def _check_from_json(data: dict[str, Any]) -> SelfCheck | None:
    """Parse the check field; null and firmware without it give None."""
    check = data.get("check")
    return None if check is None else SelfCheck.from_json(check)


def _rollback_from_json(data: dict[str, Any]) -> Rollback | None:
    """Parse the rollback field; null and firmware without it give None."""
    rollback = data.get("rollback")
    return None if rollback is None else Rollback.from_json(rollback)


@dataclass(frozen=True, slots=True)
class DetectState:
    """Response of detect-state: the detection fields of state."""

    detect: DetectStatus | None
    meter_hint: MeterHint | None
    meter_hint_reason: MeterHintReason | None = None

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> DetectState:
        """Parse a detect-state response."""
        return cls(
            detect=_detect_from_json(data),
            meter_hint=_meter_hint_from_json(data),
            meter_hint_reason=_meter_hint_reason_from_json(data),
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
    added: the profile lacks it, but the last telegram had it and the OBIS standard
    says what it means. Such a value is never required.
    The device finds the value in the telegram by its OBIS code, or by its position
    if the meter sends no codes; both are None for M-Bus and Kamstrup.
    """

    quantity: str
    tariff: int
    phase: int
    required: bool
    obis: str | None = None
    position: int | None = None
    added: bool = False

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> ProfileValue:
        """Parse one entry of a profile-values page."""
        return cls(
            quantity=data["quantity"],
            tariff=data.get("tariff", 0),
            phase=data.get("phase", 0),
            required=data.get("required", False),
            obis=data.get("obis"),
            position=data.get("position"),
            added=data.get("added", False),
        )

    def to_json(self) -> dict[str, Any]:
        """Return the value for the definition of a custom profile, without added."""
        fields = {
            "quantity": self.quantity,
            "tariff": self.tariff or None,
            "phase": self.phase or None,
            "required": self.required or None,
            "obis": self.obis,
            "position": self.position,
        }
        return {name: field for name, field in fields.items() if field is not None}


@dataclass(frozen=True, slots=True)
class ProfileValues:
    """Values the active meter profile reads, known before the meter sends them.

    profile_id is None on a device without profile, which reads no values. A meter
    may send fewer values, for example no power until it is unlocked with its PIN.

    It may also send more: the device adds those the OBIS standard defines, marked as
    added. They come from the last telegram, so the list can change, and a Record can
    have a value that is not in it yet.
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
        """Return if the device reads any active power, also only for one phase.

        The counterpart of Record.sends_power: if this is true and that is false, the
        meter is probably locked by its PIN. The device decides the same way (reduced).
        """
        return any(value.quantity in _POWER_QUANTITIES for value in self.values)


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
    """Latest record of the meter.

    age_ms is None in a record without values: the device leaves it out until the
    meter sends something the profile reads, for example right after a change.
    """

    quality: Quality
    age_ms: int | None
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
            age_ms=data.get("age_ms"),
            profile_id=data["profile"]["id"],
            values=values,
        )


# Limits of a custom profile: values, and required ones among them.
PROFILE_VALUES_MAX = 16
_REQUIRED_MAX = 8
# Every profile in the catalog that asks its meter does so every 30 s.
_REQUEST_INTERVAL_S = 30
# Quantity per group C and D of an OBIS code of electricity. C is the one of the total;
# L1 to L3 add 20, 40 and 60. D 8 is a meter reading, with the tariff in E.
_READING = 8
_OBIS_QUANTITIES: dict[tuple[int, int], str] = {
    (1, _READING): "energy_import",
    (2, _READING): "energy_export",
    (3, _READING): "reactive_energy_import",
    (4, _READING): "reactive_energy_export",
    (1, 7): "power_import",
    (2, 7): "power_export",
    (9, 7): "apparent_power",
    (11, 7): "current",
    (12, 7): "voltage",
    (13, 7): "power_factor",
    (14, 7): "frequency",
    (16, 7): "power",
}
# Some meters mark the present value with *0; any other *F is a past billing period.
_OBIS = re.compile(r"(?:1-\d+:)?(\d+)\.(\d+)\.(\d+)(?:\*0)?", re.ASCII)
_OBIS_NONE = 255
# A profile does not read a value with a larger exponent; codes can have one.
_EXPONENT_MAX = 9
_OBIS_PHASE_STEP = 20
_LINES_MAX = 3
_TARIFF_MAX = 9
# Angle of the current to the voltage of the same line, by group E of 81.7.
_OBIS_ANGLES = (81, 7)
_ANGLE_LINES = {4: 1, 15: 2, 26: 3}
# Name of a custom profile: UTF-8 bytes, and hex characters in a row, so that no meter
# key ends up in it.
_MODEL_BYTES_MAX = 100
_MODEL_FORBIDDEN = re.compile(r"""["\\\x00-\x1f\x7f-\x9f]|[0-9A-Fa-f]{32}""")
# Meter readings: what the catalog requires. Power is missing until the PIN is entered.
_READINGS = frozenset({"energy_import", "energy_export"})


def custom_model_valid(model: str) -> bool:
    """Return if the device takes the name for a custom profile.

    It allows 1 to 100 bytes of UTF-8 without quotation marks, backslashes and control
    characters, and no 32 hex characters in a row, which could be a meter key.
    """
    return (
        0 < len(model.encode()) <= _MODEL_BYTES_MAX
        and _MODEL_FORBIDDEN.search(model) is None
    )


# A meter number (DIN 43863-5: medium, three letters, ten digits) or a serial number.
_METER_NUMBER = re.compile(
    r"\d\s?[A-Za-z]{3}\s?(?:\d\s?){10}|(?:\d[\s.-]?){8}", re.ASCII
)
# Fields of a definition in a proposal. The name is missing: the user chose it freely.
_PROPOSED = ("family", "serial", "request", "encrypted")
# Groups C with a measured value, as the device tells them apart; the others can carry
# the meter number.
_MEASURED_MAX = 92
_NOT_MEASURED = 42
# The status word of an SML meter comes in two versions. In the new one, by the FNN
# specification for basic meters (chapter 5.1.6), the lowest byte is always 04. Bit 11
# is the direction of the total there and 12 to 14 are those of L1 to L3: feeding in
# often changes several bits, or only one of a line. In the old one only the bits of the
# lowest byte can be the direction.
_NEW_STATUS = 0x04
_NEW_STATUS_TOTAL = 11
_OLD_STATUS_BITS = 8


def proposal_name_valid(name: str) -> bool:
    """Return if name can be the manufacturer or model of a proposed meter.

    As for a custom profile, and without anything that looks like a meter number.
    """
    return custom_model_valid(name) and _METER_NUMBER.search(name) is None


def _obis_groups(obis: str) -> tuple[tuple[str, ...] | None, tuple[int, ...], int]:
    """Return A and B (None if missing), C to E, and F (255 if missing)."""
    medium, _, rest = obis.rpartition(":")
    code, _, group_f = rest.partition("*")
    return (
        tuple(medium.split("-")) if medium else None,
        tuple(map(int, code.split("."))),
        int(group_f) if group_f else _OBIS_NONE,
    )


def _values_json(
    values: Sequence[ProfileValue], stored: Sequence[ProfileValue] = ()
) -> list[dict[str, Any]]:
    """Return the values of a definition, with the required ones marked.

    Values of the stored profile keep their mark. New meter readings get it, totals
    first, up to the limit of the device. Without any the first value gets it, since a
    profile needs one.
    """
    readings = sorted(
        (
            value
            for value in values
            if value not in stored and value.quantity in _READINGS and not value.phase
        ),
        key=lambda value: value.tariff,
    )
    kept = [value for value in values if value in stored and value.required]
    required = (kept + readings)[:_REQUIRED_MAX] or values[:1]
    return [replace(value, required=value in required).to_json() for value in values]


@dataclass(frozen=True, slots=True)
class TelegramCode:
    """Code the meter sends, with its value; also one no profile reads.

    unit is that of the contract, the text of the meter for one unknown to the
    device, and None without one. position stands for a meter that sends no codes;
    then obis and unit are None. status is the status word of an SML meter.
    """

    obis: str | None
    position: int | None
    unit: str | None
    value: Decimal
    status: int | None = None

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> TelegramCode:
        """Parse one entry of a codes page."""
        return cls(
            obis=data.get("obis"),
            position=data.get("position"),
            unit=data.get("unit"),
            value=Decimal(data["m"]).scaleb(data["e"]),
            status=int(data["status"], 16) if "status" in data else None,
        )

    @property
    def measured(self) -> bool:
        """Return if the code stands for a measured value, not for a meter number."""
        if self.obis is None:
            return True
        group_c = _obis_groups(self.obis)[1][0]
        return 1 <= group_c <= _MEASURED_MAX and group_c != _NOT_MEASURED

    def to_proposal(self) -> dict[str, Any]:
        """Return the code for a proposal: no reading and no status word."""
        fields = {
            "obis": self.obis,
            "position": self.position,
            "unit": self.unit,
            "e": self.value.as_tuple().exponent or None,
        }
        return {name: field for name, field in fields.items() if field is not None}

    @property
    def suggestion(self) -> ProfileValue | None:
        """Return what the code means by the OBIS standard; None if that is unclear.

        Unclear are codes of the manufacturer, values of past billing periods (*F)
        and codes whose unit does not fit the quantity.
        """
        match = _OBIS.fullmatch(self.obis or "")
        if match is None:
            return None
        group_c, group_d, group_e = map(int, match.groups())
        if (group_c, group_d) == _OBIS_ANGLES and group_e in _ANGLE_LINES:
            quantity, tariff, phase = "phase_angle", 0, _ANGLE_LINES[group_e]
        else:
            phase = (group_c - 1) // _OBIS_PHASE_STEP
            base = (group_c - phase * _OBIS_PHASE_STEP, group_d)
            quantity = _OBIS_QUANTITIES.get(base) if phase <= _LINES_MAX else None
            tariff = 0 if group_e == _OBIS_NONE else group_e
        tariff_max = _TARIFF_MAX if group_d == _READING else 0
        if quantity is None or tariff > tariff_max or self.unit != UNITS[quantity]:
            return None
        return ProfileValue(quantity, tariff, phase, required=False, obis=self.obis)


@dataclass(frozen=True, slots=True)
class Direction:
    """Bit of a status word that says in which direction the power flows.

    Some SML meters send their power without a sign. The device makes the total power
    negative while the bit is set in the status word of the code status. Bits 0 to 7
    belong to the old version of the status word, the others to the new one, whose
    lowest byte is 04. In the new version the device reads bit 11 instead of a bit of
    the old one; in the old version a bit of the new one does not count.
    """

    status: str
    bit: int

    def feeds_in(self, status: int) -> bool:
        """Return if this status word says for the device that power is fed in."""
        bit = self.bit
        if _is_new_status(status):
            bit = _NEW_STATUS_TOTAL if bit < _OLD_STATUS_BITS else bit
        elif bit >= _OLD_STATUS_BITS:
            return False
        return bool(status >> bit & 1)

    def to_json(self) -> dict[str, Any]:
        """Return the bit for the definition of a custom profile."""
        return {"status": self.status, "bit": self.bit}


@dataclass(frozen=True, slots=True, kw_only=True)
class Telegram:
    """Latest telegram of the meter with all its codes, the base of a custom profile.

    serial and request say how the telegram arrived, as in a definition. locked: the
    telegram is encrypted and the meter key is missing or wrong, so there are no
    codes. truncated: the meter may send more codes than the device reads. age_ms: how
    long ago it arrived; one of a detection (from_detection) stays until the next.
    """

    age_ms: int
    family: str
    serial: dict[str, Any]
    request: dict[str, Any] | None
    encrypted: bool
    truncated: bool
    codes: tuple[TelegramCode, ...]
    from_detection: bool = False

    @classmethod
    def from_json(
        cls, data: dict[str, Any], codes: tuple[TelegramCode, ...]
    ) -> Telegram:
        """Parse the first codes page; codes are those of all pages."""
        return cls(
            age_ms=data["age_ms"],
            family=data["family"],
            serial=data["serial"],
            request=data.get("request"),
            encrypted=data.get("encrypted", False),
            truncated=data.get("truncated", False),
            codes=codes,
            from_detection=data["source"] == "detect",
        )

    @property
    def locked(self) -> bool:
        """Return if the device could not decrypt the telegram."""
        return self.encrypted and not self.codes

    @property
    def suggestions(self) -> tuple[tuple[ProfileValue, TelegramCode], ...]:
        """Return the values a profile can read, each with its code.

        A quantity with the same tariff and phase counts once, as in a profile;
        a code without *F wins, since *0 can also be a past billing period. A code that
        the device would not read, because it takes another one that matches too, is
        left out: its reading would not be that of the profile.
        """
        found: dict[tuple[str, int, int], tuple[ProfileValue, TelegramCode]] = {}
        for code in sorted(self.codes, key=lambda code: "*" in (code.obis or "")):
            value = code.suggestion
            if value is not None and self.find(value) is code:
                key = (value.quantity, value.tariff, value.phase)
                found.setdefault(key, (value, code))
        return tuple(found.values())

    @property
    def sends_power(self) -> bool:
        """Return if a profile can read active power from it, also only for one phase.

        A meter locked by its PIN sends none; a profile made from this telegram would
        never read it, not even after the PIN.
        """
        return any(
            value.quantity in _POWER_QUANTITIES for value, _code in self.suggestions
        )

    def find(self, value: ProfileValue) -> TelegramCode | None:
        """Return the code a profile reads for value, None if there is none.

        Codes match as on the device: one without A-B: fits any, and only IEC 62056-21
        compares F. Of several matches the first counts, for SML the first present value
        (without *F) before those of past billing periods. The device reads it only if
        its unit fits the quantity and its exponent is within ±9; DLMS also takes a
        value that comes without unit.
        """
        if value.obis is None:
            return next(
                (
                    code
                    for code in self.codes
                    if code.obis is None and code.position == value.position
                ),
                None,
            )
        code = self._match(value.obis, self.codes)
        return code if code is not None and self._readable(value, code) else None

    def status(self, obis: str) -> int | None:
        """Return the status word the device reads for obis.

        Codes match as in find(), but those without a status word do not count.
        """
        with_status = [code for code in self.codes if code.status is not None]
        code = self._match(obis, with_status)
        return None if code is None else code.status

    def power(self, value: ProfileValue, direction: Direction | None) -> Decimal | None:
        """Return the total power as a profile with this direction bit reads it.

        value is that of the total power in the profile. None if the telegram lacks it.
        """
        code = self.find(value)
        if code is None:
            return None
        status = None if direction is None else self.status(direction.status)
        if status is not None and code.value > 0 and direction.feeds_in(status):
            return -code.value
        return code.value

    def _match(self, obis: str, codes: Sequence[TelegramCode]) -> TelegramCode | None:
        """Return the code the device takes for obis among codes."""
        first = None
        for code in codes:
            if code.obis is None or not self._same_code(obis, code.obis):
                continue
            if self.family != "sml" or _obis_groups(code.obis)[2] == _OBIS_NONE:
                return code
            first = first or code
        return first

    def _readable(self, value: ProfileValue, code: TelegramCode) -> bool:
        if abs(code.value.as_tuple().exponent) > _EXPONENT_MAX:
            return False
        if value.quantity not in UNITS or (self.family == "dlms" and code.unit is None):
            return True
        return code.unit == UNITS[value.quantity]

    def _same_code(self, wanted: str, sent: str) -> bool:
        medium, code, group_f = _obis_groups(wanted)
        sent_medium, sent_code, sent_f = _obis_groups(sent)
        return (
            code == sent_code
            and (medium is None or sent_medium is None or medium == sent_medium)
            and (self.family != "iec62056-21" or group_f == sent_f)
        )

    def definition(self, model: str, values: Sequence[ProfileValue]) -> dict[str, Any]:
        """Return the definition of a new custom profile that reads values.

        Meter readings are required, totals first, up to the limit of the device.
        Without one the first value is, since a profile needs one.
        """
        definition: dict[str, Any] = {
            "model": model,
            "family": self.family,
            "serial": self.serial,
            "values": _values_json(values),
        }
        if self.request is not None:
            definition["request"] = {**self.request, "interval_s": _REQUEST_INTERVAL_S}
        if self.encrypted:
            definition["encrypted"] = True
        return definition


@dataclass(frozen=True, slots=True)
class PowerSign:
    """What two telegrams tell about the sign of the total power.

    signed: the meter sends the minus itself, there is nothing to set. direction: the
    bit for ProfileDefinition.edit(), None without a clear one.
    """

    signed: bool = False
    direction: Direction | None = None


def _is_new_status(status: int) -> bool:
    return status & 0xFF == _NEW_STATUS


def _turned_on(before: int | None, after: int | None) -> list[int]:
    """Return the bits set only in after that the device reads as the direction."""
    if before is None or after is None:
        return []
    is_new = _is_new_status(after)
    if _is_new_status(before) != is_new:
        return []
    bits = (_NEW_STATUS_TOTAL,) if is_new else range(_OLD_STATUS_BITS)
    return [bit for bit in bits if after >> bit & 1 and not before >> bit & 1]


def compare_power_sign(
    value: ProfileValue, importing: Telegram, exporting: Telegram
) -> PowerSign:
    """Compare a telegram from while the household draws power with one from feeding in.

    value is that of the total power in the profile. A bit counts only if the device
    reads it as the direction (see Direction) and it is the only one that is set while
    feeding in and not while drawing; a wrong one would turn the sign at the wrong time.
    At 0 W while feeding in there is none.
    """
    bought, fed = importing.find(value), exporting.find(value)
    if bought is None or fed is None:
        return PowerSign()
    if bought.value < 0 or fed.value < 0:
        return PowerSign(signed=True)
    if not fed.value:
        return PowerSign()
    # The same status word is often at several codes; the first one counts, a present
    # value before those of past billing periods.
    codes = [code.obis for code in exporting.codes if code.obis is not None]
    found = [
        Direction(obis, bit)
        for obis in sorted(codes, key=lambda obis: "*" in obis)
        for bit in _turned_on(importing.status(obis), exporting.status(obis))
    ]
    clear = len({direction.bit for direction in found}) == 1
    return PowerSign(direction=found[0] if clear else None)


# Fields of a profile-values page that do not belong to the definition.
_PAGE_FIELDS = frozenset({"api", "profile", "total", "offset", "values"})
# Version of the format of a proposal.
_PROPOSAL_SCHEMA = 1
# The value whose sign quirks.direction sets.
_DIRECTED = ("power", 0, 0)


@dataclass(frozen=True, slots=True)
class ProfileDefinition:
    """All that a profile reads and how, the base to edit a custom profile.

    reading has the fields of a definition besides model and values: family, serial,
    request, encrypted and quirks. values also has those with a quantity this library
    does not know, so that an edit does not lose them.
    """

    profile_id: str
    reading: dict[str, Any]
    values: tuple[ProfileValue, ...]

    @classmethod
    def from_json(
        cls, data: dict[str, Any], values: tuple[ProfileValue, ...]
    ) -> ProfileDefinition:
        """Parse the first profile-values page; values are those of all pages."""
        reading = {name: data[name] for name in data.keys() - _PAGE_FIELDS}
        return cls(profile_id=data["profile"], reading=reading, values=values)

    @property
    def family(self) -> str:
        """Return the protocol of the meter, as in Telegram."""
        return str(self.reading["family"])

    @property
    def interval_s(self) -> int:
        """Return how often the device asks the meter, 0 if it sends by itself."""
        return int(self.reading.get("request", {}).get("interval_s", 0))

    @property
    def reads_direction(self) -> bool:
        """Return if the sign of the total power comes from a direction bit.

        The meter then sends the power without a sign, also in Telegram.
        """
        return "direction" in self.reading.get("quirks", {})

    @property
    def total_power(self) -> ProfileValue | None:
        """Return the value of the total power, the only one with a direction bit."""
        for value in self.values:
            if (value.quantity, value.tariff, value.phase) == _DIRECTED:
                return value
        return None

    def edit(
        self,
        model: str,
        values: Sequence[ProfileValue],
        *,
        direction: Direction | None = None,
    ) -> dict[str, Any]:
        """Return the definition with this name and these values.

        Everything else stays, also which values are required. Values can come from
        this profile and from Telegram.suggestions. direction replaces the direction
        bit, None keeps it. It goes with the total power, since the device takes it
        only for that.
        """
        reading = dict(self.reading)
        keys = {(value.quantity, value.tariff, value.phase) for value in values}
        quirks = dict(reading.pop("quirks", {}))
        if _DIRECTED not in keys:
            quirks.pop("direction", None)
        elif direction is not None:
            quirks["direction"] = direction.to_json()
        if quirks:
            reading["quirks"] = quirks
        return {**reading, "model": model, "values": _values_json(values, self.values)}

    def missing(self, telegram: Telegram | None) -> list[str]:
        """Return the codes the profile reads and telegram lacks, as OBIS or #position.

        A proposal needs all of them, also the one with the direction bit.
        """
        lacking = [
            value.obis or f"#{value.position}"
            for value in self.values
            if telegram is None or telegram.find(value) is None
        ]
        direction = self.reading.get("quirks", {}).get("direction")
        if direction is not None and (
            telegram is None or telegram.status(direction["status"]) is None
        ):
            lacking.append(direction["status"])
        return list(dict.fromkeys(lacking))

    def proposal(
        self, manufacturer: str, model: str, telegram: Telegram
    ) -> dict[str, Any]:
        """Return the profile as a proposal for the catalog of the firmware.

        It has how the meter is read and which codes it sends, but no reading, no meter
        number, no device and not the name the user gave the profile. manufacturer and
        model are those on the type plate; check them with proposal_name_valid().
        """
        definition = {k: self.reading[k] for k in _PROPOSED if k in self.reading}
        direction = self.reading.get("quirks", {}).get("direction")
        if direction is not None:
            definition["quirks"] = {"direction": direction}
        definition["values"] = [value.to_json() for value in self.values]
        return {
            "schema": _PROPOSAL_SCHEMA,
            "manufacturer": " ".join(manufacturer.split()),
            "model": " ".join(model.split()),
            "definition": definition,
            "codes": [code.to_proposal() for code in telegram.codes if code.measured],
        }


@dataclass(frozen=True, slots=True)
class CustomProfile:
    """Custom profile stored on the device, also while another profile is active."""

    id: str
    model: str

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> CustomProfile:
        """Parse the custom_profile field."""
        return cls(id=data["id"], model=data["model"])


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
    meter_hint_reason: MeterHintReason | None = None
    check: SelfCheck | None = None

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> State:
        """Parse a state response; without a live record, record is None.

        The device sends "record": null as long as it has no live record, for
        example without profile or right after the start. profile_id is the profile
        the meter service runs with, None without one. Firmware that predates
        variants sends no variant; firmware that predates meter detection sends
        neither detect nor meter_hint. rollback is the trial boot the device
        discarded, None without one and from firmware that predates it, like
        meter_hint_reason and check. check is also None while the device reads no
        meter, such as without a profile.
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
            meter_hint_reason=_meter_hint_reason_from_json(state),
            check=_check_from_json(state),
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

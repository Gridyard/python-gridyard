"""Client for the endpoints of the local API, version `api` 1."""

import asyncio
import contextlib
import hashlib
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import aiohttp

from .exceptions import (
    ApiUnsupported,
    CannotConnect,
    CustomProfileChanged,
    FirmwareTooOld,
    GridyardError,
    InvalidAuth,
    ProfileUnknown,
    SessionLost,
    UpdateFellBack,
    device_error,
    invalid_response,
)
from .models import (
    UNITS,
    Catalog,
    CustomProfile,
    DetectResult,
    DetectState,
    DetectStatus,
    DeviceInfo,
    Profile,
    ProfileDefinition,
    ProfileValue,
    ProfileValues,
    State,
    Telegram,
    TelegramCode,
)
from .session import REQUEST_TIMEOUT_S, DeviceSession

API = 1
# The device restarts 1 s after profile or meter-key; the client then polls every
# 2 s for at most 60 s (contract, profile and meter-key).
RESTART_POLL_INTERVAL_S = 2.0
RESTART_TIMEOUT_S = 60.0
# Upload of an image: blocks for the progress, time limit for the whole upload.
UPLOAD_BLOCK_SIZE = 16384
UPLOAD_TIMEOUT_S = 300.0
# After the upload: restart and trial boot. The device confirms 60 s after the start
# at the earliest and falls back 600 s after it at the latest; 60 s more for the two
# restarts. update() reads state every RESTART_POLL_INTERVAL_S during the trial boot
# too: on the local path these reads deliver the record that proves the meter works.
UPDATE_CONFIRM_TIMEOUT_S = 660.0
# profile with this value removes the stored profile; it is never a profile ID.
REMOVE_PROFILE = "-"
# A detection runs at most 180 s on the device; the client polls state every 3 s
# and gives up after 200 s.
DETECT_POLL_INTERVAL_S = 3.0
DETECT_TIMEOUT_S = 200.0
# A list that changes while it is read page by page is read again from the start.
PAGED_ATTEMPTS = 3
# Errors that do not end the wait for a device that restarts, detects or updates. The
# password worked right before, so another client caused a rejected login; the pause
# of the device after each one spaces the next attempts.
WAIT_ERRORS = (CannotConnect, InvalidAuth, SessionLost)


class GridyardClient:
    """Read and configure one device over its local API."""

    def __init__(  # noqa: PLR0913 - as DeviceSession
        self,
        websession: aiohttp.ClientSession,
        host: str,
        setup_code: str | None,
        *,
        local_password: str | None = None,
        port: int = 80,
        timeout: float = REQUEST_TIMEOUT_S,
    ) -> None:
        """Prepare the client; see DeviceSession for websession and passwords."""
        self._session = DeviceSession(
            websession,
            host,
            setup_code,
            local_password=local_password,
            port=port,
            timeout=timeout,
        )

    async def connect(self) -> None:
        """Set up the session: checks reachability, password and API version."""
        await self._session.connect()

    async def uses_local_password(self) -> bool:
        """Ask the device if it takes its local password instead of the setup code.

        Needs no login. The answer is not authenticated: use it to choose what to ask
        the user for, never as proof of anything.
        """
        return await self._session.uses_local_password()

    async def device_info(self) -> DeviceInfo:
        """Read device-info."""
        response = await self._json("device-info", {})
        with invalid_response("device-info"):
            return DeviceInfo.from_json(response)

    async def state(self) -> State:
        """Read the latest record and the device state."""
        response = await self._json("state", {})
        with invalid_response("state"):
            return State.from_json(response)

    async def profiles(self) -> Catalog:
        """Read the whole profile catalog page by page."""
        page, profiles = await self._pages(
            "profiles", "catalog", "profiles", Profile.from_json
        )
        with invalid_response("profiles"):
            return Catalog(catalog=page["catalog"], profiles=profiles)

    async def profile_values(self) -> ProfileValues:
        """Read which values the active meter profile reads, page by page.

        Newer firmware also lists the values it adds from the last telegram.
        Values with a quantity this library does not know are left out, as in
        Record. Firmware that predates the list raises FirmwareTooOld; the values
        then only show in the records of the meter.
        """
        if not await self._session.supports("profile-values"):
            msg = "profile-values: the firmware of the device lacks this endpoint"
            raise FirmwareTooOld(msg)
        page, values = await self._pages(
            "profile-values", "profile", "values", ProfileValue.from_json
        )
        with invalid_response("profile-values"):
            return ProfileValues(
                profile_id=page["profile"] or None,
                values=tuple(value for value in values if value.quantity in UNITS),
            )

    async def profile_definition(self, profile_id: str) -> ProfileDefinition:
        """Read all that a profile reads and how: the base to edit the custom one.

        Takes any profile of the catalog and the custom profile of the device, also
        while another one is active; any other ID raises ProfileUnknown.
        """
        page, values = await self._pages(
            "profile-values",
            "profile",
            "values",
            ProfileValue.from_json,
            {"profile": profile_id},
        )
        with invalid_response("profile-values"):
            return ProfileDefinition.from_json(page, values)

    async def supports_custom_profiles(self) -> bool:
        """Return if telegram() and the methods for a custom profile work."""
        for capability in ("codes", "custom-profile", "profile-values"):
            if not await self._session.supports(capability):
                return False
        return True

    async def telegram(self) -> Telegram | None:
        """Read all codes of the latest telegram; None before the first one.

        The telegram comes from the active profile or from the latest detection,
        also from one that found no profile. Meters on M-Bus and Kamstrup send no
        codes.
        """
        page, codes = await self._pages(
            "codes", "snapshot", "codes", TelegramCode.from_json
        )
        with invalid_response("codes"):
            if page["source"] is None:
                return None
            return Telegram.from_json(page, codes)

    async def custom_profile(self) -> CustomProfile | None:
        """Read which custom profile the device stores, None without one."""
        return _custom_profile(await self._json("custom-profile", {}))

    async def set_custom_profile(
        self, definition: dict[str, Any], *, replaces: str | None = None
    ) -> CustomProfile:
        """Store a custom profile and select it; return once the device reads with it.

        Telegram.definition() makes the definition of a new profile,
        ProfileDefinition.edit() that of a changed one. It replaces the custom profile
        the device had. A rejected one raises ConfigInvalid with the field.

        replaces is the ID of the profile that was edited. If the device stores another
        one or none by now, CustomProfileChanged says so and nothing is sent.
        """
        state = await self.state()
        if replaces is not None:
            _check_stored(await self.custom_profile(), replaces)
        # A lost answer is not sent again: the restart shows that the device took it.
        with contextlib.suppress(SessionLost):
            response = await self._json(
                "custom-profile", {"definition": definition}, idempotent=False
            )
            stored = _custom_profile(response)
            if stored is not None and stored.id == state.profile_id:
                return stored  # the active profile: no restart
        info = await self._wait_for_restart("custom-profile", state.boot_id)
        stored = await self.custom_profile()
        if stored is None or info.profile_id != stored.id:
            msg = f"custom-profile: device restarted with {info.profile_id}"
            raise GridyardError(msg)
        return stored

    async def delete_custom_profile(self, profile_id: str) -> None:
        """Delete this custom profile; return once the device runs without it.

        If it is active, the device restarts and has no profile afterwards. If the
        device stores another one by now, CustomProfileChanged says so and that stays.
        """
        state = await self.state()
        stored = await self.custom_profile()
        if stored is None:
            return
        _check_stored(stored, profile_id)
        with contextlib.suppress(SessionLost):
            await self._json("custom-profile", {"definition": None}, idempotent=False)
        if state.profile_id == stored.id:
            await self._wait_for_restart("custom-profile", state.boot_id)
        if await self.custom_profile() is not None:
            msg = "custom-profile: the device still has the custom profile"
            raise GridyardError(msg)

    async def set_profile(self, profile_id: str) -> None:
        """Select the meter profile; return once the device restarted with it."""
        info = await self._send_and_wait_for_restart("profile", profile_id)
        if info.profile_id != profile_id:
            msg = f"profile: device restarted with {info.profile_id}, not {profile_id}"
            raise GridyardError(msg)

    async def remove_profile(self) -> None:
        """Remove the meter profile; return once the device runs without one.

        A device without profile answers without a restart. Firmware that predates
        removal answers PROFILE_UNKNOWN, which raises FirmwareTooOld.
        """
        has_profile = (await self.device_info()).profile_id is not None
        try:
            if not has_profile:
                await self._text("profile", REMOVE_PROFILE)
                return
            info = await self._send_and_wait_for_restart("profile", REMOVE_PROFILE)
        except ProfileUnknown as err:
            msg = "profile: the firmware of the device cannot remove the profile"
            raise FirmwareTooOld(msg) from err
        if info.profile_id is not None:
            msg = f"profile: device restarted with {info.profile_id}, not without one"
            raise GridyardError(msg)

    async def detect(self) -> None:
        """Start a meter detection; OK also while one runs.

        CONFIG_CONFLICT (an update, trial boot or certificate renewal runs) raises
        ConfigConflict; firmware that predates detection raises FirmwareTooOld.
        Selecting a profile, also removing it, cancels a running detection.
        """
        await self._text("detect", "start", idempotent=True)

    async def detect_state(self) -> DetectState:
        """Read the detection state without the rest of state (detect-state)."""
        response = await self._json("detect-state", {})
        with invalid_response("detect-state"):
            return DetectState.from_json(response)

    async def wait_for_detect(
        self, on_progress: Callable[[DetectStatus | None], None] | None = None
    ) -> DetectStatus:
        """Poll state after detect() until the detection has a result; return it.

        on_progress gets every status read, None before the device reports one.
        After FOUND the device stores the profile and restarts; the result comes
        back once the device runs again, with FOUND still in state. A restart
        without that result means the detection was lost.
        """
        boot_id = (await self.state()).boot_id
        loop = asyncio.get_running_loop()
        deadline = loop.time() + DETECT_TIMEOUT_S
        while loop.time() < deadline:
            await asyncio.sleep(DETECT_POLL_INTERVAL_S)
            try:
                state = await self.state()
            except WAIT_ERRORS:
                continue
            status = state.detect
            restarted = state.boot_id != boot_id
            if on_progress is not None:
                on_progress(status)
            if status is not None and status.result is DetectResult.FOUND:
                if restarted:
                    return status
                continue
            if restarted:
                msg = "detect: device restarted without a result"
                raise GridyardError(msg)
            if status is not None and status.result is not None:
                return status
        msg = f"detect: no result within {DETECT_TIMEOUT_S} s"
        raise GridyardError(msg)

    async def set_meter_key(self, key: str) -> None:
        """Set the meter key (32 hex characters); return once the device restarted."""
        await self._send_and_wait_for_restart("meter-key", key)

    async def update(
        self,
        version: str,
        image: bytes,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> None:
        """Install a firmware image; return once the device runs it and confirmed it.

        The image goes to the device only after update-begin accepted version, size
        and SHA-256. on_progress gets bytes sent and total during the upload. After
        the upload the device restarts into a trial boot; it confirms the new
        version (axis update idle) or falls back (update failed, UpdateFellBack
        with the reason from rollback in state). This takes up to 11 min.
        """
        boot_id = (await self.state()).boot_id
        offer = {
            "version": version,
            "size": len(image),
            "sha256": hashlib.sha256(image).hexdigest(),
        }
        response = await self._json("update-begin", offer, idempotent=False)
        with invalid_response("update-begin"):
            token = response["token"]
        headers = {
            "X-Update-Token": token,
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(image)),
        }
        _status, raw = await self._session.post_plain(
            "update", _chunks(image, on_progress), headers, UPLOAD_TIMEOUT_S
        )
        _json_response("update", raw)
        await self._wait_for_update(boot_id, version)

    async def _wait_for_update(self, boot_id: str, version: str) -> None:
        """Wait until the device restarted and confirmed version, or fell back."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + UPDATE_CONFIRM_TIMEOUT_S
        while loop.time() < deadline:
            await asyncio.sleep(RESTART_POLL_INTERVAL_S)
            try:
                state = await self.state()
            except WAIT_ERRORS:
                continue
            if state.boot_id == boot_id:
                continue
            update = state.axes["update"]
            if update.state == "failed":
                rollback = state.rollback
                reason = (
                    rollback.reason
                    if rollback is not None and rollback.version == version
                    else None
                )
                why = update.error if reason is None else reason.value
                msg = f"update: device fell back to {state.firmware} ({why})"
                raise UpdateFellBack(msg, state.firmware, reason)
            if update.state == "idle" and state.firmware == version:
                return
        msg = f"update: {version} not confirmed within {UPDATE_CONFIRM_TIMEOUT_S} s"
        raise GridyardError(msg)

    async def _send_and_wait_for_restart(self, endpoint: str, value: str) -> DeviceInfo:
        """Send a value, wait for the restart it causes and return device-info after it.

        A lost answer is not sent again, since the device may have taken the value;
        the restart shows that it did.
        """
        boot_id = (await self.state()).boot_id
        with contextlib.suppress(SessionLost):
            await self._text(endpoint, value)
        return await self._wait_for_restart(endpoint, boot_id)

    async def _wait_for_restart(self, endpoint: str, boot_id: str) -> DeviceInfo:
        """Wait until the device restarted after boot_id; return device-info then.

        The device restarts 1 s after its answer. A new boot_id in state shows the
        restart; device-info answers before it would still show the old state.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + RESTART_TIMEOUT_S
        while loop.time() < deadline:
            await asyncio.sleep(RESTART_POLL_INTERVAL_S)
            try:
                state = await self.state()
            except WAIT_ERRORS:
                continue
            if state.boot_id != boot_id:
                return await self.device_info()
        msg = f"{endpoint}: device did not restart within {RESTART_TIMEOUT_S} s"
        raise GridyardError(msg)

    async def _pages[T](
        self,
        endpoint: str,
        id_field: str,
        list_field: str,
        parse: Callable[[dict[str, Any]], T],
        request: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], tuple[T, ...]]:
        """Read a list page by page and return its first page and all entries.

        request has the fields every request sends besides the offset.

        Every page names the ID and the length of the list; if one changes in between,
        the list is read again from the start. An empty list needs no ID.
        """
        for _ in range(PAGED_ATTEMPTS):
            read = await self._read_pages(
                endpoint, id_field, list_field, parse, request or {}
            )
            if read is not None:
                return read
        msg = f"{endpoint}: list changed while reading, {PAGED_ATTEMPTS} times"
        raise GridyardError(msg)

    async def _read_pages[T](
        self,
        endpoint: str,
        id_field: str,
        list_field: str,
        parse: Callable[[dict[str, Any]], T],
        request: dict[str, Any],
    ) -> tuple[dict[str, Any], tuple[T, ...]] | None:
        """Read all pages; None if the ID or length of the list changed in between."""
        first_page: dict[str, Any] | None = None
        entries: list[T] = []
        while True:
            page = await self._json(endpoint, {**request, "offset": len(entries)})
            with invalid_response(endpoint):
                total = page["total"]
                page_id = page[id_field] if total else None
                page_entries = [parse(entry) for entry in page[list_field]]
            if first_page is None:
                first_page = page
            elif (page_id, total) != (first_page[id_field], first_page["total"]):
                return None
            entries.extend(page_entries)
            if len(entries) >= total:
                return first_page, tuple(entries)
            if not page_entries:
                msg = f"{endpoint}: empty page at offset {len(entries)} of {total}"
                raise GridyardError(msg)

    async def _json(
        self, endpoint: str, request: dict[str, Any], *, idempotent: bool = True
    ) -> dict[str, Any]:
        """Send a JSON request and return the response, or raise its error."""
        body = json.dumps({"api": API, **request}, separators=(",", ":")).encode()
        raw = await self._session.request(endpoint, body, idempotent=idempotent)
        return _json_response(endpoint, raw)

    async def _text(
        self, endpoint: str, value: str, *, idempotent: bool = False
    ) -> None:
        """Send a value to a text endpoint, which answers OK or an error code."""
        raw = await self._session.request(
            endpoint, value.encode(), idempotent=idempotent
        )
        answer = raw.decode(errors="replace").strip()
        if answer != "OK":
            raise device_error(endpoint, answer)


def _custom_profile(response: dict[str, Any]) -> CustomProfile | None:
    """Return the custom profile a custom-profile response names."""
    with invalid_response("custom-profile"):
        stored = response["custom_profile"]
        return None if stored is None else CustomProfile.from_json(stored)


def _check_stored(stored: CustomProfile | None, profile_id: str) -> None:
    """Raise CustomProfileChanged if the device stores another custom profile."""
    if stored is None or stored.id != profile_id:
        found = "none" if stored is None else stored.id
        msg = f"custom-profile: the device stores {found}, not {profile_id}"
        raise CustomProfileChanged(msg)


def _json_response(endpoint: str, raw: bytes) -> dict[str, Any]:
    """Return a JSON response of the local API, or raise its error."""
    try:
        response = json.loads(raw)
    except ValueError as err:
        msg = f"{endpoint}: response is not JSON"
        raise GridyardError(msg) from err
    if not isinstance(response, dict):
        msg = f"{endpoint}: response is not a JSON object"
        raise GridyardError(msg)
    if response.get("error"):
        raise device_error(
            endpoint,
            response["error"],
            retryable=response.get("retryable", False),
            retry_after_s=response.get("retry_after_s"),
            field=response.get("field"),
        )
    if response.get("api") != API:
        msg = f"{endpoint}: local API {response.get('api')}, expected {API}"
        raise ApiUnsupported(msg)
    return response


async def _chunks(
    image: bytes, on_progress: Callable[[int, int], None] | None
) -> AsyncIterator[bytes]:
    """Yield the image in blocks and report the bytes handed to the connection."""
    for start in range(0, len(image), UPLOAD_BLOCK_SIZE):
        yield image[start : start + UPLOAD_BLOCK_SIZE]
        if on_progress is not None:
            on_progress(min(start + UPLOAD_BLOCK_SIZE, len(image)), len(image))

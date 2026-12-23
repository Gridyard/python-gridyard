"""Errors raised by gridyard."""

import contextlib
from collections.abc import Iterator

from .models import RollbackReason


class GridyardError(Exception):
    """Base class for gridyard errors."""


class CannotConnect(GridyardError):
    """The device cannot be reached or did not answer."""


class LoginPaused(CannotConnect):
    """The device takes no login right now, whatever the setup code; try again later.

    After a failed login, also of another client, it pauses for 1 to 300 s.
    """


class InvalidAuth(GridyardError):
    """The device rejected the setup code.

    A login also fails like this if another client starts one at the same moment. With
    a code that worked before, try again a few times before asking the user for it.
    """


class LocalPasswordRequired(InvalidAuth):
    """The device has a local password and the client does not know it.

    The setup code from the label does not open the local API then. No login was tried,
    so nothing is wrong with the setup code, and the device does not pause logins.
    """


class SetupCodeRequired(InvalidAuth):
    """The device has no local password and the client does not know the setup code.

    Someone deleted the password, or older firmware runs that does not know it. No login
    was tried.
    """


class ReleaseNotFound(CannotConnect):
    """There is no file at the address of a firmware release (HTTP 404).

    Usually there is no release for the variant yet; trying again soon does not help.
    """


class SessionLost(GridyardError):
    """The session broke during a request and the request was not completed."""


class FirmwareTooOld(GridyardError):
    """The firmware of the device predates the request; an update adds it."""


class CustomProfileChanged(GridyardError):
    """The device stores another custom profile than the one to change."""


class UpdateFellBack(GridyardError):
    """The device did not confirm the new firmware and runs the previous one again.

    reason says why, as the device reports it in state; None when it does not know.
    """

    def __init__(
        self, message: str, firmware: str, reason: RollbackReason | None = None
    ) -> None:
        """Store the firmware the device runs after the fallback and the reason."""
        super().__init__(message)
        self.firmware = firmware
        self.reason = reason


class DeviceError(GridyardError):
    """The device answered with an error code of the local API contract."""

    code = ""

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        retry_after_s: int | None = None,
        field: str | None = None,
    ) -> None:
        """Store the details of the error response (JSON endpoints only)."""
        super().__init__(message)
        self.retryable = retryable
        self.retry_after_s = retry_after_s
        self.field = field


class ApiUnsupported(DeviceError):
    """The device speaks another version of the local API, or none."""

    code = "API_UNSUPPORTED"


class ConfigInvalid(DeviceError):
    """A field is missing or has the wrong format.

    field names it for a custom profile, such as serial.baud or values.3.obis.
    """

    code = "CONFIG_INVALID"


class ProfileUnknown(DeviceError):
    """The profile is not in the catalog of the device."""

    code = "PROFILE_UNKNOWN"


class ConfigConflict(DeviceError):
    """An update, trial boot or certificate renewal runs; try again later."""

    code = "CONFIG_CONFLICT"


class StorageFailed(DeviceError):
    """The device could not store the value."""

    code = "STORAGE_FAILED"


class AuthFailed(DeviceError):
    """The update token is missing, wrong, expired or used."""

    code = "AUTH_FAILED"


class UpdateRejected(DeviceError):
    """The device does not accept the update."""

    code = "UPDATE_REJECTED"


class UpdateFailed(DeviceError):
    """The update failed or another update runs."""

    code = "UPDATE_FAILED"


DEVICE_ERRORS: dict[str, type[DeviceError]] = {
    error.code: error
    for error in (
        ApiUnsupported,
        ConfigInvalid,
        ProfileUnknown,
        ConfigConflict,
        StorageFailed,
        AuthFailed,
        UpdateRejected,
        UpdateFailed,
    )
}


def device_error(
    endpoint: str,
    code: str,
    *,
    retryable: bool = False,
    retry_after_s: int | None = None,
    field: str | None = None,
) -> DeviceError:
    """Return the exception for an error code; unknown codes give DeviceError."""
    error = DEVICE_ERRORS.get(code, DeviceError)
    where = "" if field is None else f" ({field})"
    return error(
        f"{endpoint}: {code}{where}",
        retryable=retryable,
        retry_after_s=retry_after_s,
        field=field,
    )


@contextlib.contextmanager
def invalid_response(endpoint: str) -> Iterator[None]:
    """Turn a malformed response (missing field, wrong type) into GridyardError."""
    try:
        yield
    except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError) as err:
        msg = f"{endpoint}: unexpected response: {err!r}"
        raise GridyardError(msg) from err

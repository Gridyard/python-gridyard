"""Firmware releases: manifests and images from the public firmware repository."""

import hashlib
import json
import re
from http import HTTPStatus

import aiohttp

from .exceptions import (
    CannotConnect,
    GridyardError,
    ReleaseNotFound,
    invalid_response,
)
from .models import FirmwareRelease

# Manifest of the latest release for one variant, such as smartmeter-8mb.json.
MANIFEST_URL = (
    "https://github.com/Gridyard/firmware/releases/latest/download/{variant}.json"
)
MANIFEST_TIMEOUT_S = 30.0
IMAGE_TIMEOUT_S = 120.0
# The device sends the variant; it goes into the URL only as a plain file name.
_VARIANT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


async def fetch_release(
    websession: aiohttp.ClientSession, variant: str, url: str = MANIFEST_URL
) -> FirmwareRelease:
    """Read the manifest of the latest release for variant.

    url holds {variant} where the variant goes. A variant that is not a plain
    file name raises GridyardError without a request. Without a release, or one
    without a manifest for the variant (404), it raises ReleaseNotFound.
    """
    if not _VARIANT.fullmatch(variant):
        msg = f"manifest: variant {variant!r} is not a file name"
        raise GridyardError(msg)
    body = await _download(
        websession, url.replace("{variant}", variant), MANIFEST_TIMEOUT_S
    )
    with invalid_response("manifest"):
        return FirmwareRelease.from_json(json.loads(body))


async def fetch_image(
    websession: aiohttp.ClientSession, release: FirmwareRelease
) -> bytes:
    """Download the image of a release and check size and SHA-256 before use."""
    image = await _download(websession, release.url, IMAGE_TIMEOUT_S)
    if len(image) != release.size:
        msg = f"image: {len(image)} bytes, manifest says {release.size}"
        raise GridyardError(msg)
    digest = hashlib.sha256(image).hexdigest()
    if digest != release.sha256:
        msg = f"image: SHA-256 {digest}, manifest says {release.sha256}"
        raise GridyardError(msg)
    return image


async def _download(
    websession: aiohttp.ClientSession, url: str, time_limit_s: float
) -> bytes:
    client_timeout = aiohttp.ClientTimeout(total=time_limit_s)
    try:
        async with websession.get(url, timeout=client_timeout) as response:
            response.raise_for_status()
            return await response.read()
    except (aiohttp.ClientError, TimeoutError) as err:
        msg = f"{url}: {type(err).__name__}: {err}"
        if (
            isinstance(err, aiohttp.ClientResponseError)
            and err.status == HTTPStatus.NOT_FOUND
        ):
            raise ReleaseNotFound(msg) from err
        raise CannotConnect(msg) from err

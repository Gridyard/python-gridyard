"""Test reading releases and images of the firmware repository."""

import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import Mock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from gridyard import (
    MANIFEST_URL,
    CannotConnect,
    FirmwareRelease,
    GridyardError,
    ReleaseNotFound,
    fetch_image,
    fetch_release,
)

IMAGE = bytes(range(256)) * 16
FILES = web.AppKey("files", dict[str, bytes])
VARIANTS = {"smartmeter-4mb": "v0.5.1", "smartmeter-8mb": "v0.6.0"}


def manifest(server_url: str, variant: str = "smartmeter-8mb") -> dict[str, Any]:
    """Return a synthetic manifest of variant for IMAGE on the test server."""
    return {
        "version": VARIANTS[variant],
        "variant": variant,
        "url": f"{server_url}/image.bin",
        "sha256": hashlib.sha256(IMAGE).hexdigest().upper(),
        "size": len(IMAGE),
        "min_api": 1,
        "notes": "Synthetic release",
    }


@pytest.fixture
async def release_server(
    aiohttp_server: Callable[..., Awaitable[TestServer]],
) -> TestServer:
    """Serve a manifest per variant and image.bin; tests change the served files."""
    app = web.Application()
    files: dict[str, bytes] = {"image.bin": IMAGE}
    app[FILES] = files

    async def serve(request: web.Request) -> web.Response:
        name = request.match_info["name"]
        if name not in files:
            raise web.HTTPNotFound
        return web.Response(body=files[name])

    app.router.add_get("/{name}", serve)
    server = await aiohttp_server(app)
    for variant in VARIANTS:
        data = manifest(str(server.make_url("")), variant)
        files[f"{variant}.json"] = json.dumps(data).encode()
    return server


def manifest_url(server: TestServer) -> str:
    """Return the manifest address of the test server, like MANIFEST_URL."""
    return str(server.make_url("")) + "/{variant}.json"


def test_manifest_url() -> None:
    """Test the manifest of the variant comes from the latest release."""
    assert MANIFEST_URL == (
        "https://github.com/Gridyard/firmware/releases/latest/download/{variant}.json"
    )


@pytest.mark.parametrize("variant", VARIANTS)
async def test_fetch_release(release_server: TestServer, variant: str) -> None:
    """Test each variant gets the release of its own manifest."""
    async with aiohttp.ClientSession() as websession:
        release = await fetch_release(websession, variant, manifest_url(release_server))

    assert release.version == VARIANTS[variant]
    assert release.variant == variant
    assert release.size == len(IMAGE)
    assert release.sha256 == hashlib.sha256(IMAGE).hexdigest()
    assert release.min_api == 1
    assert release.notes == "Synthetic release"


async def test_fetch_release_not_found(release_server: TestServer) -> None:
    """Test a release without a manifest for the variant, a CannotConnect."""
    async with aiohttp.ClientSession() as websession:
        with pytest.raises(ReleaseNotFound, match="404") as raised:
            await fetch_release(
                websession, "smartmeter-16mb", manifest_url(release_server)
            )

    assert isinstance(raised.value, CannotConnect)


@pytest.mark.parametrize("status", [403, 429, 500, 503])
async def test_fetch_release_server_error(
    aiohttp_server: Callable[..., Awaitable[TestServer]], status: int
) -> None:
    """Test other errors of the server do not look like a missing release."""

    async def fail(_request: web.Request) -> web.Response:
        return web.Response(status=status)

    app = web.Application()
    app.router.add_get("/{name}", fail)
    server = await aiohttp_server(app)

    async with aiohttp.ClientSession() as websession:
        with pytest.raises(CannotConnect, match=str(status)) as raised:
            await fetch_release(websession, "smartmeter-8mb", manifest_url(server))

    assert not isinstance(raised.value, ReleaseNotFound)


@pytest.mark.parametrize("variant", ["", "../image.bin", "a/b", ".json", "a?b"])
async def test_fetch_release_bad_variant(variant: str) -> None:
    """Test a variant that is not a plain file name sends no request."""
    websession = Mock(spec=aiohttp.ClientSession)

    with pytest.raises(GridyardError, match="not a file name"):
        await fetch_release(websession, variant)

    websession.get.assert_not_called()


async def test_fetch_release_malformed(release_server: TestServer) -> None:
    """Test a manifest without a required field."""
    release_server.app[FILES]["smartmeter-8mb.json"] = b'{"version": "v0.6.0"}'

    async with aiohttp.ClientSession() as websession:
        with pytest.raises(GridyardError, match="manifest: unexpected response"):
            await fetch_release(
                websession, "smartmeter-8mb", manifest_url(release_server)
            )


async def test_fetch_image(release_server: TestServer) -> None:
    """Test the image is returned when size and SHA-256 match."""
    async with aiohttp.ClientSession() as websession:
        release = await fetch_release(
            websession, "smartmeter-8mb", manifest_url(release_server)
        )
        image = await fetch_image(websession, release)

    assert image == IMAGE


@pytest.mark.parametrize(
    ("field", "value", "match"),
    [("sha256", "0" * 64, "SHA-256"), ("size", 1, "bytes")],
)
async def test_fetch_image_mismatch(
    release_server: TestServer, field: str, value: Any, match: str
) -> None:
    """Test an image that does not match the manifest is refused."""
    data = manifest(str(release_server.make_url("")))
    data[field] = value
    release = FirmwareRelease.from_json(data)

    async with aiohttp.ClientSession() as websession:
        with pytest.raises(GridyardError, match=match):
            await fetch_image(websession, release)

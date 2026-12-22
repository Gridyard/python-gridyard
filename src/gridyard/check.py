"""gridyard-check: open a session with a device and print the responses of endpoints.

The setup code or local password is read from a file so that it does not end up in the
shell history.
"""

import argparse
import asyncio
import json
import time
from pathlib import Path

import aiohttp

from .session import DeviceSession

DEFAULT_ENDPOINTS = ["device-info", "state"]
REQUEST = b'{"api":1}'


async def check(host: str, port: int, password: str, endpoints: list[str]) -> None:
    """Set up a session, then read and print each endpoint."""
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as websession:
        # The user passes the one the device takes; a setup code is no local password.
        session = DeviceSession(
            websession, host, password, local_password=password, port=port
        )
        started = time.monotonic()
        await session.connect()
        print(f"session: {time.monotonic() - started:.2f} s")  # noqa: T201
        for endpoint in endpoints:
            started = time.monotonic()
            response = await session.request(endpoint, REQUEST)
            print(f"{endpoint}: {time.monotonic() - started:.2f} s")  # noqa: T201
            print(json.dumps(json.loads(response), indent=2))  # noqa: T201


def main() -> None:
    """Run gridyard-check from the command line."""
    parser = argparse.ArgumentParser(
        prog="gridyard-check", description=__doc__.splitlines()[0]
    )
    parser.add_argument(
        "--host", required=True, help="IP address or host name of the device"
    )
    parser.add_argument("--port", type=int, default=80)
    parser.add_argument(
        "--code-file",
        required=True,
        type=Path,
        help="file with the 12-character setup code, or with the local password of "
        "a device that has one",
    )
    parser.add_argument(
        "--endpoint",
        action="append",
        dest="endpoints",
        help="endpoint to read, repeatable (default: device-info and state; "
        "the setup window has no state)",
    )
    args = parser.parse_args()
    password = args.code_file.read_text(encoding="utf-8").strip()
    endpoints = args.endpoints or DEFAULT_ENDPOINTS
    asyncio.run(check(args.host, args.port, password, endpoints))

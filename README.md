# python-gridyard

Async Python client for the local API of gridyard devices. Home Assistant uses it in the
[gridyard integration](https://github.com/Gridyard/home-assistant).

**Status:** in development, not ready for use.

## Usage

```python
import aiohttp

from gridyard import GridyardClient

async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as websession:
    client = GridyardClient(websession, "192.0.2.10", setup_code)
    info = await client.device_info()
    state = await client.state()
    for value in state.record.values:
        print(value.quantity, value.tariff, value.phase, value.value, value.unit)
```

| Method | Endpoint | Result |
| --- | --- | --- |
| `connect()` | `proto-ver`, `prov-session` | checks reachability, setup code and API version |
| `device_info()` | `device-info` | `DeviceInfo` |
| `state()` | `state` | `State` with the latest `Record`; values are `Decimal`, never `float` |
| `profiles()` | `profiles` | `Catalog`, read page by page |
| `set_profile(id)` | `profile` | returns once the device restarted with the profile |
| `remove_profile()` | `profile` with `-` | returns once the device runs without profile |
| `set_meter_key(key)` | `meter-key` | returns once the device restarted |
| `detect()` | `detect` | starts a meter detection on the device, at most 3 min |
| `wait_for_detect(on_progress)` | `state` | `DetectStatus` with the result; after `FOUND` once the device restarted with the profile |
| `detect_state()` | `detect-state` | `DetectState`: `detect` and `meter_hint` without the rest of `state` |
| `update(version, image, on_progress)` | `update-begin`, `POST /update` | uploads the image; returns once the device confirmed the version after its trial boot, `UpdateFellBack` after a fallback |

The client sets up the encrypted session (Security 2) on the first request and again
after a failed one. It sends the session cookie itself, so the `ClientSession` must use
`aiohttp.DummyCookieJar`. Errors derive from `GridyardError`: `CannotConnect`,
`InvalidAuth`, `SessionLost`, `FirmwareTooOld` for a request the firmware of the device
predates, and `DeviceError` with one subclass per error code of the device, such as
`ApiUnsupported` or `ConfigConflict`.

`State` carries the latest detection as `detect` (`None` before the first one since the
start) and `meter_hint`, which is `REPLACED_SUSPECTED` when the device suspects a new
meter. Values this library does not know become `DetectPhase.UNKNOWN`,
`DetectResult.OTHER` and `MeterHint.UNKNOWN`.

Firmware releases come from `manifest.json` of the latest release in
[Gridyard/firmware](https://github.com/Gridyard/firmware): `fetch_release()` reads it,
`fetch_image()` downloads the image and checks size and SHA-256 before it goes to a device.
A release fits a device only if its `variant` equals the one the device reports in
`DeviceInfo` and `State`; a device that reports no variant gets no release.

To check a device from the command line, put the setup code in a file and run:

```sh
gridyard-check --host 192.0.2.10 --code-file setup-code.txt
```

## Development

Requires Python 3.14 and pip 25.1 or later.

```sh
python3.14 -m venv .venv
.venv/bin/pip install --group dev -e .
.venv/bin/ruff check
.venv/bin/ruff format --check
.venv/bin/pytest
```

## Releases

`.github/workflows/release.yml` publishes with PyPI Trusted Publishing, without tokens: every push to TestPyPI,
a tag `v*` also to PyPI.

Code copied from Espressif is listed in [NOTICE](NOTICE).

## License

[Apache-2.0](LICENSE)

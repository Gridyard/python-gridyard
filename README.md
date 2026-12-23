# python-gridyard

Async Python client for the local API of gridyard devices. Home Assistant uses it in the
[gridyard integration](https://github.com/Gridyard/home-assistant).

**Status:** ready for use. Before version 1.0 the interface can still change with a minor version; the
[changelog](CHANGELOG.md) says how. Pin the version.

## Usage

```python
import asyncio

import aiohttp

from gridyard import GridyardClient


async def main(setup_code: str) -> None:
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as websession:
        client = GridyardClient(websession, "192.0.2.10", setup_code)
        info = await client.device_info()
        print(info.device_id, info.firmware, info.profile_id)
        state = await client.state()
        # record is None without a meter profile and right after a start
        if state.record is not None:
            for v in state.record.values:
                print(v.quantity, v.tariff, v.phase, v.value, v.unit)


asyncio.run(main(input("Setup code: ")))
```

| Method | Endpoint | Result |
| --- | --- | --- |
| `connect()` | `proto-ver`, `prov-session` | checks reachability, password and API version |
| `uses_local_password()` | `proto-ver` | whether the device takes a local password instead of the setup code; needs no login |
| `device_info()` | `device-info` | `DeviceInfo` |
| `state()` | `state` | `State` with the latest `Record`; values are `Decimal`, never `float` |
| `profiles()` | `profiles` | `Catalog`, read page by page |
| `profile_values()` | `profile-values` | `ProfileValues`: which values the active profile reads, before the meter sends them |
| `set_profile(id)` | `profile` | returns once the device restarted with the profile |
| `telegram()` | `codes` | `Telegram`: all codes the meter sends, with unit and value; `None` before the first telegram |
| `custom_profile()` | `custom-profile` | `CustomProfile` (`id`, `model`) stored on the device, or `None` |
| `set_custom_profile(definition, replaces=…)` | `custom-profile` | stores and selects a custom profile; returns it once the device reads with it. With `replaces`, the ID of the edited profile, `CustomProfileChanged` if the device stores another one |
| `profile_definition(id)` | `profile-values` | `ProfileDefinition`: all that a profile reads and how, to edit the custom one |
| `delete_custom_profile(id)` | `custom-profile` | returns once the device runs without it; `CustomProfileChanged` if it stores another one |
| `remove_profile()` | `profile` with `-` | returns once the device runs without profile |
| `set_meter_key(key)` | `meter-key` | returns once the device restarted |
| `detect()` | `detect` | starts a meter detection on the device, at most 3 min |
| `wait_for_detect(on_progress)` | `state` | `DetectStatus` with the result; after `FOUND` once the device restarted with the profile |
| `detect_state()` | `detect-state` | `DetectState`: `detect`, `meter_hint` and `meter_hint_reason` without the rest of `state` |
| `update(version, image, on_progress)` | `update-begin`, `POST /update` | uploads the image; returns once the device confirmed the version after its trial boot, `UpdateFellBack` after a fallback; up to 11 min |

The client sets up the encrypted session (Security 2) on the first request and again
after a failed one. It sends the session cookie itself, so the `ClientSession` must use
`aiohttp.DummyCookieJar`. Errors derive from `GridyardError`: `CannotConnect`,
`InvalidAuth`, `SessionLost` for a request that may have arrived although its answer
got lost, `FirmwareTooOld` for a request the firmware of the device predates, and
`DeviceError` with one subclass per error code of the device, such as `ApiUnsupported`
or `ConfigConflict`.

The login has two steps, and each fails for its own reason:

- `LoginPaused` (a `CannotConnect`): the device refused the first step. After a failed login, also of another client,
  it takes none for 1 to 300 s, not even with the right code. Try again later.
- `InvalidAuth`: the device refused the second step. The code is wrong, or another client started a login at the same
  moment. With a code the user just typed, report it at once. With one that worked before, try again a few times with
  growing waits; each failure doubles the pause of the device.

Newer firmware can have a local password, which then replaces the setup code. `GridyardClient(websession, host,
setup_code, local_password=…)` takes both, either can be `None`, and the client sends the one the device asks for. If
that one is missing, it raises `LocalPasswordRequired` or `SetupCodeRequired` (both `InvalidAuth`) without a login, so
ask the user at once. What the device says about this is not authenticated: use it only to choose the question.
`local_password_valid()` checks a typed password; send it unchanged.

A local password is not unique like a setup code. If the address of a device can change, compare `device_id` with the
expected one after the login: another device can have the same password.

`Record.power` is the total power in W, positive for import, as a `Value` of `power` without tariff and phase. For a
meter that sends no `power` it is derived, in this order:

1. `power_import` minus `power_export`, if the meter sends both;
2. the sum of `power` on L1 to L3;
3. the sum of `power_import` on L1 to L3 minus that of `power_export`.

A sum needs all its values in one unit; a missing value or phase gives `None`. `power_import` alone gives `None`: it
stays 0 W while the household feeds in.

`profile_values()` tells which sensors to expect: `ProfileValues` lists `quantity`, `tariff`, `phase` and `required`
of each value the active profile reads, and `profile_id`, `None` without a profile. A meter may send fewer values.
Many send no power until they are unlocked with their PIN; then `ProfileValues.reads_power` is true and
`Record.sends_power` false.

A meter may also send more. Newer firmware adds the values that the OBIS standard defines and the profile lacks, such
as voltage and frequency. `Record` has them like any other; in `ProfileValues` they come last, with `added` true and
never `required`. They follow the last telegram, so the list can grow, for example after the PIN, and lacks them
right after a restart of the device. Expect a sensor for each value of `Record` as well.

| Property | True if |
| --- | --- |
| `ProfileValues.reads_power` | the device reads any `power`, `power_import` or `power_export`, also of one phase or tariff |
| `ProfileValues.total_power` | `Record.power` has a value once the meter sends all values; `power_import` alone is not enough |
| `Record.sends_power` | the record has any `power`, `power_import` or `power_export`, also of one phase or tariff |

Firmware that predates the list raises `FirmwareTooOld` without a request to the endpoint: the client reads the
capabilities of the firmware (`gridyard.cap` in `proto-ver`) with every new session.
`DeviceSession.supports(capability)` returns if the firmware has one.

### Custom profiles

For a meter without a profile in the catalog. The device keeps one custom profile; it stays stored while another
profile is active, and `set_profile()` with its ID selects it again.

```python
if await client.supports_custom_profiles():
    # From the active profile or the latest detection.
    telegram = await client.telegram()
    if telegram is not None and not telegram.locked:
        values = [value for value, code in telegram.suggestions]
        await client.set_custom_profile(
            telegram.definition("Meter in the cellar", values)
        )
```

- `Telegram.suggestions` holds the codes whose meaning is clear from the OBIS standard, each as a `ProfileValue` with
  its `TelegramCode`. Codes of the manufacturer, past billing periods and codes with an unexpected unit are only in
  `Telegram.codes`. To read them, make a `ProfileValue` yourself.
- `Telegram.definition(model, values)` takes at most 16 values (`PROFILE_VALUES_MAX`). Meter readings become required
  values, so a record without them is `PARTIAL`; power does not, since many meters hide it until the PIN is entered.
- **Before you create a profile:** `telegram.sends_power` is false for a meter locked by its PIN. The profile would
  never read power, not even after the PIN. `telegram.age_ms` tells how old the telegram is; `detect()` gets a new one.
  Some meters send power without a sign and the direction only as a bit: see [below](#direction-of-the-power).
- `telegram.locked`: the telegram is encrypted and the meter key is missing or wrong; set it with `set_meter_key()`.
- The device checks the definition. A rejected one raises `ConfigInvalid` with `field`, such as `model` or
  `values.3.obis`. `custom_model_valid()` checks a name before.

To change the stored profile, start from its definition, not from a telegram, which has only what the meter sends right
now. `ProfileDefinition.edit()` keeps everything else: interval, direction bit, own mappings and required values.

```python
stored = await client.custom_profile()
if stored is not None:
    definition = await client.profile_definition(stored.id)
    values = [value for value in definition.values if value.quantity != "voltage"]
    await client.set_custom_profile(
        definition.edit(stored.model, values), replaces=stored.id
    )
```

With `replaces` a profile that someone else stored in the meantime stays: `CustomProfileChanged` says so, and nothing is
sent. If `ProfileDefinition.reads_direction` is true, the meter sends its power without a sign and the direction as a
bit; an edit without the total power drops that bit.

`Telegram.find(value)` returns the code a value of a profile reads, `None` if the meter does not send it or the device
cannot read it. If several codes match, it chooses as the device does: for SML the present value before those of past
billing periods (`*F`), else the first one.

#### Direction of the power

Some SML meters send their power without a sign, and the direction only as a bit in a status word. To find the bit,
compare a telegram from while the household draws power with one from while it feeds in:

```python
definition = await client.profile_definition(stored.id)
power = definition.total_power
drawing = await client.telegram()  # then again while feeding in
sign = compare_power_sign(power, drawing, feeding_in)
if sign.direction is not None:
    print(feeding_in.power(power, sign.direction))  # with a minus; ask the user
    await client.set_custom_profile(
        definition.edit(stored.model, definition.values, direction=sign.direction),
        replaces=stored.id,
    )
```

- `sign.signed`: the meter sends the minus itself, there is nothing to set.
- `sign.direction` is `None` without a clear bit. It has to be the only one that is set while feeding in and not while
  drawing, and one that the device reads as the direction. That depends on the version of the status word: if its lowest
  byte is `04`, only bit 11 counts, the total next to bits per phase; otherwise only bits 0 to 7 do.
- `Telegram.from_detection`: the telegram of a detection stays the same until the next one. Store the profile first,
  then compare: from then on each telegram is new.

#### Propose a meter for the catalog

`definition.proposal(manufacturer, model, telegram)` returns the profile as JSON for the catalog of the firmware, so that
the device recognizes the same meter for others. It holds how the meter is read and the codes it sends with unit and
exponent: no readings, no status words, no meter number, nothing about the device and not the name of the profile. The
library sends it nowhere; show it to the user first.

- `definition.missing(telegram)` lists the codes the profile reads and the telegram lacks. A proposal needs all of them.
- `proposal_name_valid()` checks manufacturer and model from the type plate and rejects what looks like a meter number.

`DeviceInfo.wifi_ssid` is the name of the Wi-Fi stored on the device, `None` without one and from firmware that
predates it. Bytes that are not valid UTF-8 and control characters arrive as U+FFFD. The library does not log it.

During the trial boot `update()` reads `state` every 2 s. The device confirms the new version 60 s after its start
at the earliest and falls back 600 s after it at the latest, so `update()` waits up to 660 s after the upload. On the
local path these reads deliver the record that proves the meter works; without them the device falls back with
`no_meter`. `UpdateFellBack` carries `firmware`, the version the device runs again, and `reason`, a `RollbackReason`
(`CRASH`, `HEAP`, `NO_CLOUD`, `NO_METER`, or `UNKNOWN` for one this library does not know); `None` when the device
does not know it. `State.rollback` is the discarded trial boot (`version`, `reason`) until the next update, `None`
without one and from firmware that predates it.

`State` carries the latest detection as `detect` (`None` before the first one since the
start) and `meter_hint`, which is `REPLACED_SUSPECTED` when the device suspects a new
meter. `meter_hint_reason` says what it noticed: `NUMBER` (another meter number),
`READING` (the meter reading jumped) or `SILENT` (no valid values for 30 min although a
signal arrives); `None` without a reason and from firmware that predates it. `READING`
while `meter_hint` is `None` means that the meter number is still the same: the reading
is worth a look, but the meter is not new. Values this library does not know become
`DetectPhase.UNKNOWN`, `DetectResult.OTHER`, `MeterHint.UNKNOWN` and
`MeterHintReason.UNKNOWN`.

`State.check` is the self-check of the device: whether power, meter readings and phases
fit together. `result` is `OPEN`, `OK`, `MISMATCH` or `NOT_CHECKABLE`, `tests` has the
result of each test. For `MISMATCH`, `cause` is `SCALE` (`factor` 10: the power is ten
times too high for the reading), `SIGN` (`direction_bit` is the suggested bit, if the
device found one), `SWAPPED` or `UNKNOWN`. A stored `MISMATCH` is `OPEN` for a while
after a restart of the device. `check` is `None` while the device reads no meter and
from firmware that predates it.

Firmware releases come from the latest release in [Gridyard/firmware](https://github.com/Gridyard/firmware), with one
manifest per variant, such as `smartmeter-8mb.json`. `fetch_release(websession, variant)` reads
`releases/latest/download/<variant>.json` (`MANIFEST_URL`; another address takes `{variant}` the same way). A variant
that is not a plain file name raises `GridyardError` without a request. Without a release, or one without a manifest for
the variant (404), it raises `ReleaseNotFound`, a `CannotConnect`. `fetch_image()` downloads the image and checks size
and SHA-256 before it goes to a device. A release fits a device only if its `variant` equals the one the device reports
in `DeviceInfo` and `State`; a device that reports no variant gets no release, so do not call `fetch_release()` for it.

To check a device from the command line, put the setup code, or the local password if it has one, in a file and run:

```sh
gridyard-check --host 192.0.2.10 --code-file setup-code.txt
```

## Development

For maintainers. The Home Assistant integration [Gridyard/home-assistant](https://github.com/Gridyard/home-assistant)
pins this library; protocol and device logic belong here, not there.

### Set up, lint and test

**Where:** a clone of this repository. **Needs:** Python 3.14 and pip 25.1 or later (for `--group`).

```sh
python3.14 -m venv .venv
.venv/bin/pip install --group dev -e .   # dev tools from [dependency-groups], the package editable
.venv/bin/ruff check                     # lint; rules in pyproject.toml
.venv/bin/ruff format --check            # formatting; `ruff format` fixes it
.venv/bin/pytest                         # all tests in tests/
.venv/bin/python -m build && .venv/bin/twine check --strict dist/*   # sdist and wheel in dist/
```

Success: every command ends without errors; `dist/` holds `gridyard-<version>.tar.gz` and a `.whl`. CI
([ci.yml](.github/workflows/ci.yml)) runs the same three jobs (ruff, pytest, build) on every push and pull request.

- The tests need no device: `tests/device.py` (`FakeDevice`) plays the device side of Security 2 as an aiohttp server
  on 127.0.0.1, and the tests answer with the examples of the local API contract in `tests/fixtures/` (synthetic
  values; source in its README).
- Code copied from Espressif (`srp6a.py`, `security2.py`, `proto/*_pb2.py`) is listed in [NOTICE](NOTICE) and excluded
  from ruff; keep it close to its source.
- Dependency lower bounds are the pins of Home Assistant 2026.10.4 (comment in `pyproject.toml`), so the library
  installs next to it; raise them only together with the minimum Home Assistant version of the integration.

### Test with a device

`gridyard-check` (see [Usage](#usage)) opens a session and prints its duration (`session: <s> s`), then the time and
JSON of each endpoint. Default endpoints are `device-info` and `state`; `--endpoint <name>` (repeatable) reads others,
`--port` sets a port other than 80. In the setup window the device has no `state`. Keep the setup code file outside
the repository.

### Release

[release.yml](.github/workflows/release.yml) publishes with PyPI Trusted Publishing, without tokens: every push builds
and publishes to TestPyPI (a version already there is skipped); a tag `v*` also publishes to PyPI after TestPyPI.

1. Raise `version` in `pyproject.toml` on a `stage/<task>` branch. In `CHANGELOG.md`, rename `## [Unreleased]` to
   `## [<version>] - <yyyy-mm-dd>`, add a new empty `## [Unreleased]` above it and update the links at the end. Open a
   pull request to `main`, merge after CI.
   The first push of a new version already publishes it to TestPyPI; later pushes with the same version are skipped
   there.
2. Tag the merged commit and push the tag:
   ```sh
   git fetch origin
   git tag v<version> origin/main
   git push origin v<version>
   ```
   Success: the *Release* run of the tag passes `dist`, `publish-testpypi` and `publish-pypi`;
   `https://pypi.org/p/gridyard` lists the version. If the tag is not `v` and the `version` from `pyproject.toml`,
   `dist` fails and nothing is published: delete the tag and set it on the right commit.
3. Pin the new version in the integration (`manifest.json` and `requirements_test.txt`, see its
   [release steps](https://github.com/Gridyard/home-assistant#release)).

## License

[Apache-2.0](LICENSE)

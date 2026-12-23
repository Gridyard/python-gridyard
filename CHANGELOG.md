# Changelog

All notable changes to this library. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.3.0] - 2026-12-23

### Added

- Local password: `GridyardClient(…, setup_code, local_password=…)` sends the one the device asks for, and either can
  be `None`. `uses_local_password()` says which one it takes, `local_password_valid()` checks the rules.
  `gridyard-check` takes the local password from its file as well.
- `profile_values()` lists what the active profile reads, before the meter sends it. `Record.sends_power` says whether
  a record has any power.
- Custom meter profiles: `telegram()` reads the codes the meter sends, `set_custom_profile()` stores a profile made of
  them, with `custom_profile()`, `profile_definition()` and `delete_custom_profile()`. An edit does not overwrite a
  profile that the device stored meanwhile (`CustomProfileChanged`). `supports_custom_profiles()` says whether the
  firmware can do it.
- `compare_power_sign()` finds the direction bit of a meter that sends its power without a sign.
- `ProfileDefinition.proposal()` returns a custom profile as JSON for the catalog of the firmware, without readings,
  status words, meter number or meter key.
- `ProfileValue.added`: a value the profile lacks and the device adds, because the last telegram had it and the OBIS
  standard says what it means.
- `State.meter_hint_reason` and `DetectState.meter_hint_reason`: why the device suspects a new meter, or that the
  reading of the same meter jumped.
- `State.check`: the self-check of the device, whether power, meter readings and phases fit together.
- `DeviceError.field` names the field that the device rejected.
- `ReleaseNotFound`, a `CannotConnect`: there is no firmware release for the variant yet.

### Changed

- A login refused in its first step raises `LoginPaused`, a `CannotConnect`, no longer `InvalidAuth`: the device pauses
  logins after a failed one, so the code can still be right.
- A timeout in the second step of the login raises `CannotConnect`, no longer `InvalidAuth`.
- `LocalPasswordRequired` and `SetupCodeRequired`, both an `InvalidAuth`, report the missing one without a login
  attempt.
- A list whose length changes between two pages is read again from the start.
- Waiting for a restart, a detection or an update goes on after an interrupted login.
- `Record.age_ms` can be `None`: the device sends no age in a record without values.

### Fixed

- A change of the meter profile or the meter key failed with `CannotConnect` or `InvalidAuth` if its answer got lost
  while the device already restarted, although the device had taken it.
- A request after the HTTP session was closed raised `RuntimeError`. It raises `GridyardError`, and waiting for the
  device ends at once.
- `state()` failed as long as the meter sent nothing that the profile reads, for example right after a change of the
  profile. The record then has no values and no age.

## [0.2.1] - 2026-12-22

### Fixed

- About one in 256 setup codes and passwords was never accepted, because leading zero bytes of the inner SRP6a digest
  were lost.

## [0.2.0] - 2026-12-22

First version: encrypted session (Security 2) over the local API, device information, state and readings, meter
profiles and detection, settings, and firmware updates.

[Unreleased]: https://github.com/Gridyard/python-gridyard/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/Gridyard/python-gridyard/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/Gridyard/python-gridyard/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/Gridyard/python-gridyard/tree/v0.2.0

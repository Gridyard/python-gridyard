# Test data

Examples from the gridyard local API contract, version `api` 1 (planning repository, commit `1581d26`,
`homeassistant/lokale-api/`), unchanged. Values are synthetic.

| File | Endpoint |
| --- | --- |
| `proto-ver.local.response.json` | `proto-ver` of the local API |
| `proto-ver.local-password.response.json` | `proto-ver` of a device with a local password |
| `device-info.response.json` | `device-info` |
| `profiles.response.json` | `profiles`, first page |
| `profile-values.response.json` | `profile-values`, the only page |
| `codes.response.json` | `codes`, the only page |
| `custom-profile.request.json` | `custom-profile`, storing a profile |
| `custom-profile.response.json` | `custom-profile` |
| `custom-profile.error.response.json` | `custom-profile`, a rejected definition |
| `state.response.json` | `state` |
| `error.response.json` | error format of the JSON endpoints |

`obis-values.json` lists what an OBIS code of an electricity meter means, by code and unit. The sources of the firmware
hold the same file, and the gridyard app tests with it as well, so that app and library suggest the same values for a
meter. Change it there first and copy it here unchanged.

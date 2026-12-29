# ADR 0004: Keep optional management-controller readings separate

Accepted · 2026-12-29

## Problem

Dell PowerEdge/iDRAC and Supermicro BMCs can report chassis temperatures,
fans, rails and PSU readings missing from local hwmon. A controller may serve
a different machine or observe a power domain already counted locally. DDR
generation does not establish management protocol support. Opening a desktop
panel or an SSH monitor must not initiate a network login.

## Decision

Run `hwinfo-bmc` only on explicit request as the same unprivileged user as
the monitor. It collects one sample. Neither monitor launches it, reads its
credentials, scans for controllers, configures firmware or controls fans.
Choose by actual firmware capabilities, not by date:

| Available interface | Path | Boundary |
| --- | --- | --- |
| Local IPMI, including older DDR1/DDR2-era boards with an accessible interface | `local`: `ipmitool -I open -c sensor list` | Needs a BMC, Linux IPMI device and existing access. No network. Some systems require an optional management card. |
| Remote IPMI 2.0 | `ipmi`: LAN+, cipher suite 17, USER privilege | Explicit host and read-only account. No IPMI 1.5 LAN or cipher downgrade. Old firmware lacking this suite needs another supported path. |
| Chassis Thermal/Power, including compatible iDRAC7/8 and later firmware | `redfish`: HTTPS GET of both resources below a supplied chassis ID | Accept one missing resource (404). Keep PSU input, output and line voltage distinct. Firmware, access and resource support vary. |
| Typed chassis Sensors, including compatible Supermicro and newer DDR4/DDR5-era controllers | `redfish-sensors`: inline readings or individual members | Accept only members directly below that chassis's Sensors collection. No arbitrary URLs, pagination or vendor-specific OEM commands. |

These are alternatives, not a promise of Redfish on early servers or IPMI on
every board. A proprietary-only controller, an unavailable device or an
untrusted server certificate is not a reason to weaken the transport.

The sampler invokes fixed `/usr/bin/ipmitool` or `/usr/bin/curl` executables
with bounded output and a shared 45-second deadline. Remote inputs are
user-owned regular files, mode `0600`, 1–4096 bytes, opened without following
a final symlink and passed on stdin. Passwords are not arguments. HTTPS uses
normal certificate and hostname verification, no proxy or redirect, and
only the supplied host. Use an account restricted to sensor reads. Treat host,
username, file paths, aliases and sensor labels as potentially identifying.

### Private snapshot contract

Atomically replace `/run/user/<uid>/hwinfo-bmc/sensors.json` in a user-owned
`0700` directory with a `0600` file. Only one target is retained. A failed
transport does not refresh the previous frame. Reject stale, future,
malformed or unsafe frames, duplicate keys and duplicate IDs. There is no
history on disk beyond this last sample.

- Version 1: `version`, `sampled_ms` (Linux boot time, milliseconds), `target`
  (display alias, up to 32 characters), `protocol` (`local`, `ipmi` or
  `redfish`) and `sensors`. Maximum 65,536 bytes, 256 rows and 120 seconds.
- Rows carry `id`, `label`, `kind`, `value` (a number or explicit `null`).
  Accept measured W, V, A, °C, RPM and percent. Preserve duplicate names with
  distinct IDs. Exclude discrete states, capacities, thresholds, power caps,
  VID requests and setpoints. A disabled resource does not yield a reading.
- Keep `bmc:<protocol>:<target>` and method `bmc` distinct from CPU, Memory,
  GPU, board and System groups. A repeated publication counts once in history.
  Use a different alias per machine. The frame is user-supplied telemetry,
  not attestation of a host's identity or a system total.

## Evidence and consequences

The contract is tested offline with analog IPMI records, iDRAC-style Thermal
and Power, and Supermicro-style Sensors documents. Fixtures do not prove an
actual firmware version, physical access or account permissions. No remote
endpoint or credentials are needed for ordinary monitoring or tests.

References: [ipmitool sensor output](https://github.com/ipmitool/ipmitool/blob/IPMITOOL_1_8_19/lib/ipmi_sensor.c),
[DMTF Sensor schema](https://redfish.dmtf.org/schemas/v1/Sensor.v1_9_2.json),
[Dell iDRAC7/8 Redfish Power](https://www.dell.com/support/manuals/en-us/idrac7-8-lifecycle-controller-v2.30.30.30/redfish_v2.30.30.30/power?guid=guid-aba3700c-8b2b-4d9b-9c89-73c3177055cc&lang=en-us)
and [Supermicro Redfish API list](https://www.supermicro.com/manuals/other/redfish-user-guide-4-0/Content/general-content/available-apis.htm).

## Implementation and checks

The widget uses only [the passive reader](../../collector.py) and
[model](../../Model.js). [Reader](../../tests/test_bmc.py) and
[history](../../tests/model.test.cjs) fixtures cover private frames and stale
or invalid input. The separate `hwinfo-bmc` binary comes from
[rusty-hwinfo](https://github.com/TyphooN-/rusty-hwinfo), not the system timers.

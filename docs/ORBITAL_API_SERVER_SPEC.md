# Orbital-Compatible API Server Specification

## 1. Scope and status

This document specifies the server required by Neato robots. It is not an HTTP/OpenAPI API: the robot uses a persistent, bidirectional TLS/TCP connection with length-prefixed JSON messages.

The words **MUST**, **SHOULD**, and **MAY** describe compatibility requirements.

This specification does not define a mobile-app API, account authentication, or an administrative API. Public-key enrollment is outside this protocol. A server needs the board’s public key before accepting login, even for an unlinked robot.

## 2. Endpoint and transport

The client opens an IPv4 TCP connection on port `3443` and upgrades it directly to TLS (there is no HTTP or WebSocket handshake). The production hostname is derived as follows:

- Production: `orbital.<vendor-host>`
- Other environments: `orbital-<environment>.<vendor-host>`

Known configured hosts are `neatocloud.com` for vendor `N`, `ksecosys.com` for vendor `3`, and `orbital.professional.vorwerk.com` for vendors `1` and `2`. The prefixing rule is literal: for example, production vendor `N` becomes `orbital.neatocloud.com`, while production vendors `1` and `2` become `orbital.orbital.professional.vorwerk.com`. Deployments MAY override the client configuration instead of reproducing public DNS.

The server certificate MUST validate against the certificate configured for the vendor and MUST match the selected hostname.

## 3. Framing

Every application frame is:

```text
+----------------------+--------------------------+
| 4-byte payload size  | payload                  |
| unsigned, big-endian | exactly size bytes       |
+----------------------+--------------------------+
```

Normal payloads are UTF-8 encoded JSON objects. Two one-byte control payloads are reserved:

| Payload | Meaning |
| --- | --- |
| `0x06` | Heartbeat |
| `0x00` | Graceful close |

The length prefix for either control frame is therefore `00 00 00 01`. The server MUST handle partial TCP/TLS reads and multiple frames in one read. It SHOULD send the prefix and payload together to avoid interoperability problems with fragmented headers. A zero-length frame MUST NOT be sent.

The four-byte unsigned length can represent up to 4,294,967,295 payload bytes. This is a framing ceiling only. The protocol advertises no device capacity. Serialize writes on each connection and reject oversized frames before allocating the payload. Size the server limit for the entire UTF-8 JSON envelope, including every map and track. Each compressed binary of N bytes adds 4 × ceil(N / 3) Base64 characters before JSON overhead.

## 4. Session lifecycle and login

The session state is `TLS connected -> login pending -> authenticated -> closed`.

The first frame is a login object without a `type` field:

```json
{
  "vendor": "N",
  "datetime": "2026-10-06T12:34:56.123456Z",
  "serial": "BOARD-SERIAL",
  "signature": "BASE64_RSA_SIGNATURE",
  "firmware": "4.5.3-189"
}
```

Despite its name, `serial` contains the **board serial number**, not the consumer-facing robot serial. The signature is Base64-encoded RSA PKCS#1 v1.5 with SHA-256 over these exact UTF-8 bytes:

```text
lowercase(vendor) + "\n" + lowercase(board_serial) + "\n" + datetime
```

The server MUST maintain a robot registry keyed by vendor and board serial with the corresponding RSA public key. It MUST verify the signature before accepting the session. It SHOULD parse the UTC timestamp, enforce a small clock-skew window, and reject replayed login tuples. Login `datetime` uses UTC with a trailing `Z`, with or without six fractional digits. Verify the exact timestamp text received, preserving fractional digits and trailing zeros. The two separators are single LF bytes, with no trailing newline.

Successful login response:

```json
{
  "code": 200,
  "body": {
    "ip_address": "203.0.113.10",
    "timezone": "Europe/London"
  }
}
```

`body.ip_address` is optional. `body.timezone` SHOULD be a valid non-empty IANA time-zone name; it MAY be `null`. Any code other than `200` causes disconnect and retry. The response does not need a `type` or `id`. For a rejected login, return a framed JSON object with a non-200 integer `code` (for example, `{"code":401}`) and close the connection.

Immediately after login the client sends its current state. The server MUST accept authenticated sessions for robots not yet associated with a user because `robots.link` happens after login.

The robot normally sends a heartbeat every 60 seconds and disconnects if it receives no frame for more than 70 seconds. The server MUST send a heartbeat or another frame at least once per 60 seconds. Receipt of `0x00` SHOULD close the session without sending another application message. Unexpected EOF, invalid JSON, or an authentication failure SHOULD close the connection. A robot may send `0x00` before disconnecting. To terminate a session from the server, close the connection without waiting for an application acknowledgment.

### Robot identification and hardware capabilities

After login, request `info.robot` and store its `serial_number` and `firmware` alongside the authenticated registry entry. Use the robot serial for model lookup. Keep the login pair `(vendor, serial)` as the board identity even when model lookup fails.

For 17-character Neato robot serials, count positions from 1 and include both endpoints.

| Field | Positions | Interpretation |
|---|---|---|
| Vendor code | 5 | `N` for Neato |
| Appliance code | 5–6 | `N1` → D9, `N2` → D10, `N3` → D8, `N4` → D20 |
| Manufacturing site | 7–8 | Manufacturer code |
| Full model code | 5–6 followed by 9–10 | Concatenate both pairs in order. |

For example, the synthetic serial `XXXXN2AB12XXXXXXX` yields D10 and model code `N212`. Leave the commercial model unknown for unrecognized codes or unsupported serial formats.

Login, `info.robot` and `info.abilities` expose no board platform ID or per-action capability flags. The serial-derived model code identifies a product variant. It does not establish the board platform. Keep that field unknown unless a separate, verified device record supplies it.

`info.abilities` reports ability versions. A reported version does not guarantee support for every action in that group. Refresh this information after firmware changes. For an unfamiliar version, use only actions whose compatibility has been established. Use verified device capabilities for optional features.

**Optional features.** A robot advertising `settings` version `1.1.0` can still return `503` on a sound command. Enable `settings.sounds` and `settings.set_sounds` only for devices with confirmed support. A single `503` is insufficient to classify the platform or permanently disable a capability. Avoid using a settings change as a discovery probe.

## 5. Authenticated message envelope

### Request

```json
{
  "type": "request",
  "id": "550e8400-e29b-41d4-a716-446655440000",
  "to": {"service": "firmware.check"},
  "body": {"version": "1.7.0-2933", "only_mandatory": true}
}
```

### Response

```json
{
  "type": "response",
  "id": "550e8400-e29b-41d4-a716-446655440000",
  "code": 200,
  "body": {"url": "https://downloads.example/firmware.swu"}
}
```

### Event

```json
{
  "type": "event",
  "id": "550e8400-e29b-41d4-a716-446655440000",
  "to": {"service": "robots.error_codes"},
  "body": {"code": "dustbin_missing", "severity": "warning", "created": null}
}
```

Authenticated messages carry a string `type` and a string `id`, normally a UUID. Robot requests and events carry `to.service` and the body defined in section 7. Server requests carry the object described in section 6. Responses MUST echo the request ID exactly and include an integer `code`. Include `body` whenever the operation specifies one, including an explicit empty object. Accept an absent body when no payload is specified. Preserve explicit nulls inside payloads.

The robot accepts only `request` and `response` messages from the server. A server-originated `event`, unknown `type`, non-object top level, or malformed JSON causes message processing to fail and normally reconnect. The server MUST NOT send events to the robot.

Correlate requests by connection, direction and ID. Allow concurrent requests and out-of-order replies. Use a fresh ID for each command. Ignore responses with unknown, expired or already completed IDs. Section 7.4 defines an exception for repeated log status requests. Reply well before 30 seconds to robot calls requiring a response. The exact timeout varies by operation. A timeout leaves the outcome uncertain. See section 8 before retrying.

## 6. Server-to-robot ability commands

To invoke a robot ability, send a request whose body contains `ability`. The `to` field is ignored by the client and SHOULD be omitted.

```json
{
  "type": "request",
  "id": "server-generated-id",
  "body": {
    "ability": "cleaning.pause"
  }
}
```

The server MUST send a non-empty string `id` and an object `body` containing a string `ability` in `<group>.<action>` form. Unless explicitly marked optional or nullable, every field shown in a command structure is required.

The following scalar conventions are used in the command schemas:

| Name | JSON representation |
| --- | --- |
| UUID | Non-empty string. Use canonical UUIDs for new identifiers and preserve received values exactly. |
| UTC timestamp | String in `YYYY-MM-DDTHH:MM:SSZ` form. |
| Encoded map | Base64 string containing compressed PGM map bytes. |
| Cleaning mode | `"eco"`, `"turbo"`, `"auto"`, or `"max"`. |
| Navigation mode | `"normal"` or `"gentle"`. |

An encoded map is the standard Base64 encoding (RFC 4648 alphabet with `=` padding, no line breaks) of the raw bytes of one of the robot's compressed PGM map files (`.pgm.nz`). It appears as `rank_binary` and `real_binary` in `maps.create`, `maps.promote_floorplan`, and `maps.update_floorplan`, and as `binary` in `nogo_track`/`cleaning_tracks` and as `track_binary` in `maps.save_track`. The server MUST return stored map binaries byte-for-byte as received.

The configured command surface is:

| Ability/version | Actions |
| --- | --- |
| `debug` 1.0.0 | `echo_body`, `send_map` |
| `state` 1.1.1 | `show` |
| `cleaning` 1.2.1 | `start`, `pause`, `cancel`, `resume`, `show` |
| `extraction` 1.0.0 | `start` |
| `navigation` 1.0.0 | `return_to_base` |
| `scheduling` 1.0.0 | `show`, `add`, `update`, `delete` |
| `info` 1.0.0 | `abilities`, `robot`, `wifi` |
| `utilities` 1.1.0 | `find_me`, `light_ring`, `switch_env` |
| `maps` 1.2.0 | `promote_floorplan`, `demote_floorplan`, `update_floorplan`, `save_track`, `delete_track` |
| `settings` 1.1.0 | `robot_language`, `set_robot_language`, `sounds`, `set_sounds`, `factory_reset`, `cleaning_options`, `set_cleaning_options`, `ota_updates`, `set_ota_updates` |
| `logs` 1.0.0 | `request_upload` |
| `ota_update` 1.1.0 | `start`, `show` |

### 6.1 Cleaning and state commands

The shared cleaning structures are:

```text
CleaningSettings = {
  "mode": CleaningMode,
  "navigation_mode": NavigationMode
}

CleaningMap = {
  "rank_id": UUID,
  "track_id": UUID | null,
  "nogo_enabled": boolean
}

CleaningRun = {
  "settings": CleaningSettings,
  "map": CleaningMap | null
}
```

`map:null` selects non-persistent cleaning. A non-null map selects the promoted floor plan in `rank_id`; `track_id:null` means the entire floor plan and a non-null `track_id` means one zone. In a multi-zone request every run MUST use the same non-null `rank_id`, every referenced floor plan and track MUST already exist on the robot, and each track MUST belong to that floor plan.

`cleaning.start` has this body:

```json
{
  "ability": "cleaning.start",
  "force_floorplan": false,
  "runs": [
    {
      "settings": {
        "mode": "eco",
        "navigation_mode": "normal"
      },
      "map": {
        "rank_id": "fb7f8145-0615-4a32-8f0d-8d833cd51a5e",
        "track_id": null,
        "nogo_enabled": true
      }
    }
  ]
}
```

`runs` is required, non-null, and MUST be a non-empty array of `CleaningRun`. An empty or malformed array normally returns `503`. `force_floorplan` is optional and defaults to `false`, but an Orbital-initiated start is classified as app-started and the robot replaces this value with its saved `settings.cleaning_options.force_floorplan` setting. Success is `200` with `{}`; invalid or unavailable maps return `422` with `{}`.

On firmware 1.7.0-2933, `200` acknowledges receipt. A map or track failure can still prevent cleaning and trigger `pm_load_fail` (severity `error`). A server learns of the failure only asynchronously: through the `robots.error_codes` event and `robots.notify` message carrying `pm_load_fail`, through `pm_load_fail` appearing in `peer.state` `errors`, and through `cleaning.show` returning `503` because no session exists. A server MUST treat these signals, not the `200`, as the outcome of a start.

The other cleaning/state controls have no fields beyond `ability` unless stated:

| Ability | Successful response |
| --- | --- |
| `state.show` | `200` with the state structure in section 7.1, excluding the event-only `ability` field. |
| `cleaning.pause` | `200` with `{}`. |
| `cleaning.cancel` | `200` with `{}`. |
| `cleaning.resume` | `200` with `{}`. |
| `navigation.return_to_base` | `200` with `{}`. |
| `extraction.start` | `200` with `{}` after requesting extraction from a cleaning-center base. |
| `cleaning.show` | `200` with `CleaningSession` while cleaning is active; otherwise `503` with `{}`. |

`CleaningSession` has the following exact shape:

```json
{
  "started_by": "app",
  "floorplan_uuid": "fb7f8145-0615-4a32-8f0d-8d833cd51a5e",
  "timing": {
    "start": "2026-10-06T12:00:00Z",
    "end": null,
    "charging": 0,
    "error": 0,
    "paused": 12
  },
  "cleaning_type": "zone",
  "runs": [
    {
      "track_uuid": "888aa432-1067-2a25-9fd7-432169d2d556",
      "track_name": "Kitchen",
      "state": "in_progress",
      "timing": {
        "start": "2026-10-06T12:00:00Z",
        "end": null,
        "charging": 0,
        "error": 0,
        "paused": 12
      },
      "stats": {"area": 8.5, "pickup_count": 42},
      "settings": {"mode": "eco", "navigation_mode": "normal"}
    }
  ]
}
```

`started_by` is `app`, `button`, `schedule`, or `internal`; `cleaning_type` is `non_persistent`, `persistent`, or `zone`; and run `state` is `not_started`, `done`, `in_progress`, `not_reachable`, `canceled`, `paused`, `suspend_charging`, or `error`. `floorplan_uuid`, `track_uuid`, `track_name`, and each `end` may be `null`. Timing counters are integer seconds, `area` is numeric, and `pickup_count` is an integer. For a run that has yet to start, `timing.start` may be `1970-01-01T00:00:00Z`. On firmware 1.7.0-2933, interpret `stats.area` as cleaned area in square metres (m²) for both `cleaning.show` and `maps.create`.

### 6.2 Scheduling commands

On firmware 1.7.0-2933, `scheduling.add` and `scheduling.update` both create or replace an entire event. Omit `event.id` to allocate an ID. A supplied decimal string replaces the event and its runs if it exists, or creates an event with that ID otherwise. Success returns `200` with `{}`. Retrieve allocated IDs with `scheduling.show`. After an uncertain result, check the schedule before repeating a creation request.

Times use the robot’s local time zone. On firmware 1.7.0-2933, `scheduling.show.enabled` is always `true`. Use each event’s `enabled` flag to determine whether it is active.

**Clock changes.** A scheduled wall time skipped by the spring transition is excluded from that day’s valid occurrences. For a repeated autumn time, the scheduler selects the standard-time occurrence when scheduling ahead. For example, in `Europe/London`, a Sunday 01:30 event evaluated at midnight is skipped on 29 March 2026 and targets the second 01:30 (GMT) on 25 October 2026. Avoid promising exact execution if the robot restarts or its clock changes during the repeated hour.

The API advertises no maximum event count or number of runs per event or immediate cleaning. Do not assume unlimited capacity. See section 11.

```json
{
  "ability": "scheduling.add",
  "event": {
    "enabled": true,
    "days": ["mon", "wed", "fri"],
    "time": "09:30",
    "command": {
      "ability": "cleaning.start",
      "runs": [
        {
          "settings": {"mode": "eco", "navigation_mode": "normal"},
          "map": null
        }
      ]
    }
  }
}
```

`event.id`, when present, is a decimal string. `enabled` is Boolean, `days` is an array containing only `mon`, `tue`, `wed`, `thu`, `fri`, `sat`, and `sun`, and `time` is a 24-hour `HH:MM` string from `00:00` through `23:59`. `event.command.ability` MUST be `cleaning.start`; `event.command.runs` uses `CleaningRun`. The `force_floorplan` and deprecated `auto_localization` fields may appear in the command returned by `scheduling.show`, but updates ignore both and use the robot's current cleaning option at execution time.

For a scheduled zone run, the robot stores and uses that run's `settings.mode` even when it differs from the zone's `cleaning_mode` on the floor plan. For example, the same Kitchen zone can run in `turbo` on Monday and `max` on Friday. Saving the zone again can change both events (see `maps.save_track` in section 6.3).

`scheduling.show` takes only `ability` and returns:

```json
{
  "enabled": true,
  "events": [
    {
      "id": "1",
      "enabled": true,
      "days": ["mon", "wed", "fri"],
      "time": "09:30",
      "command": {
        "ability": "cleaning.start",
        "auto_localization": false,
        "force_floorplan": false,
        "runs": [
          {
            "settings": {"mode": "eco", "navigation_mode": "normal"},
            "map": null
          }
        ]
      }
    }
  ]
}
```

`scheduling.delete` requires string `id` and returns `200` with `{}`. Invalid schedule data returns `500` with `{}` without field-level details.

### 6.3 Map commands

This section describes maps ability `1.2.0`. Maps `1.1.0` added `maps.update_floorplan` and the `cleaning_mode` field of `maps.save_track`, and that maps `1.2.0` extended `maps.save_track` and `maps.delete_track` to multiple tracks in one call; earlier versions took a single track per call.

`maps.promote_floorplan` requires exactly the following nested `base` and track shapes. Extra top-level fields are tolerated, but extra or missing keys inside `base`, `nogo_track`, or `cleaning_tracks` make the request invalid.

```json
{
  "ability": "maps.promote_floorplan",
  "rank_uuid": "414fb561-91a7-4a95-8fc7-200169d2d5af",
  "rank_binary": "BASE64_COMPRESSED_PGM",
  "real_binary": "BASE64_COMPRESSED_PGM",
  "old_rank_uuid": null,
  "base": {"x": 20, "y": 200, "dir": 45.0},
  "date_created": "2026-10-06T12:34:56Z",
  "nogo_track": {
    "track_uuid": "888aa432-1067-2a25-9fd7-432169d2d555",
    "binary": "BASE64_COMPRESSED_PGM"
  },
  "cleaning_tracks": [
    {
      "track_uuid": "888aa432-1067-2a25-9fd7-432169d2d556",
      "binary": "BASE64_COMPRESSED_PGM"
    }
  ]
}
```

`rank_uuid` and track UUIDs are strings; binaries are Base64 strings; `base.x` and `base.y` are integer millimetres; `base.dir` is a numeric heading in degrees; and `date_created` is a UTC timestamp. `old_rank_uuid` is `null` for a new promotion or the UUID of the promoted floor plan being superseded. `nogo_track` may be `null`, and `cleaning_tracks` may be `null` or an array. Success is `200` with `{}`; malformed top-level data returns `400`, while a failure after validation returns `422`.

On firmware 1.7.0-2933, `date_created` MUST be a valid UTC timestamp. It may differ from the upload’s `timing.end`. Reusing a `rank_uuid` with different binaries returns `422`. Out-of-range `base` values may be accepted.

`maps.update_floorplan` supersedes an existing promoted floor plan and requires this reduced structure:

```json
{
  "ability": "maps.update_floorplan",
  "rank_uuid": "NEW-FLOORPLAN-UUID",
  "rank_binary": "BASE64_COMPRESSED_PGM",
  "real_binary": "BASE64_COMPRESSED_PGM",
  "old_rank_uuid": "EXISTING-FLOORPLAN-UUID",
  "base": {"x": 20, "y": 200, "dir": 45.0},
  "date_created": "2026-10-06T12:34:56Z"
}
```

`old_rank_uuid` MUST be non-null. Success is `200` with `{}`; malformed data returns `400` and update failures return `422`. See the replacement effects below before updating a floor plan.

`maps.save_track` creates or replaces one or more zone/no-go maps:

```json
{
  "ability": "maps.save_track",
  "tracks": [
    {
      "rank_uuid": "414fb561-91a7-4a95-8fc7-200169d2d5af",
      "track_uuid": "888aa432-1067-2a25-9fd7-432169d2d556",
      "track_name": "Kitchen",
      "track_binary": "BASE64_COMPRESSED_PGM",
      "type": "cleaning",
      "cleaning_mode": "eco"
    }
  ]
}
```

`tracks` MUST be a non-empty array, all tracks MUST use the same currently promoted `rank_uuid`, and every item requires all six shown fields. `type` is `cleaning` or `no-go`. A cleaning track requires a non-null `track_name` and a valid `cleaning_mode`; a no-go track conventionally uses `null` for both fields. Success is `200` with `{}`, a malformed structure returns `400`, and an empty array, a missing or unpromoted plan, or mixed plan IDs return `422`.

On firmware 1.7.0-2933, a successful save can still leave an unusable track. Validate Base64, dimensions and raster format before sending (section 6.3.1). Reusing a track UUID replaces that track. Treat UUIDs as unique across all plans on one robot. Submit at most one no-go track per batch. It replaces the previous no-go track for the plan. Send `null` for its name and mode.

**Repeated IDs on save.** A repeated `track_uuid` in `maps.save_track` need not produce a validation error. A successful batch can retain the last entry’s name and type, but the resulting raster and schedule changes are not guaranteed to match that entry. Resolve conflicts before sending and submit each UUID once.

**Partial failures.** Multi-track saves and deletes are not atomic. A save can change tracks before returning `500` on a schedule change. A delete can remove tracks before returning `422` or `500` on a later failure. Retain the prior definitions and intended changes, then check `scheduling.show` before retrying. This response alone cannot confirm track contents.

**Scheduled modes.** Saving a zone compares the submitted `cleaning_mode` with one scheduled mode for its UUID. A mismatch replaces the mode on every matching scheduled run. A match leaves those runs unchanged. With differing modes, no precedence by day, event ID or array position is guaranteed. Even a rename can change schedules. Capture `scheduling.show` before saving, refresh it afterwards, and restore intended per-event modes with `scheduling.update`.

`maps.delete_track` takes `tracks`, an array of existing track UUID strings. Success returns `200` with `{}`. On firmware 1.7.0-2933, an empty array succeeds without deleting anything. A duplicate or unknown UUID returns `422` with `{}` before any deletion, even if the other IDs are valid. Deleted zones disappear from scheduled runs.

`maps.demote_floorplan` requires `rank_uuid` and returns `200` with `{}` even if the plan is absent or already demoted.

**Floor plan and schedule changes on firmware 1.7.0-2933**

| Operation | Tracks after success | Scheduled runs |
| --- | --- | --- |
| Promote a new plan (`old_rank_uuid:null`) | Only the supplied tracks. Automatic promotion under section 7.3 starts without tracks. | Non-persistent runs become persistent on the new plan. |
| Promote with an existing `old_rank_uuid` | Omitted zones transfer. A supplied zone with an existing UUID replaces its raster and clears its name. A new UUID adds a zone. The supplied no-go track replaces the old one, or `null` removes it. | References to the old plan move to the new plan. |
| `maps.update_floorplan` | **All cleaning zones are deleted.** The no-go track transfers to the new plan. | Zone runs are removed. Remaining references move to the new plan. |
| `maps.demote_floorplan` | The plan and its tracks are removed. | Affected routines are disabled and converted to non-persistent cleaning. |

Promotion accepts no zone name or mode. To assign them after promotion, use `maps.save_track` with the same zone UUID and review scheduled modes as described above.

When removal of zones leaves a routine without runs, the robot disables it and substitutes a whole-house run (`eco`, `normal`, no-go enabled while mapped). Check `scheduling.show` before re-enabling any affected routine. To preserve zones across `maps.update_floorplan`, retain their definitions and schedules beforehand, verify placement against the replacement map, then recreate the zones and restore the intended runs.

#### 6.3.1 Track map files and floor-plan loading (firmware 1.7.0-2933)

Map validation may fail only when a run starts. A `pm_load_fail` alert (severity `error`) can appear in `robots.error_codes`, `peer.state` and, subject to section 7.1, `robots.notify`. See section 6.1 for the meaning of the start acknowledgment. A corrupt zone affects runs using its `track_id`. A corrupt no-go track affects runs with `nogo_enabled`. A corrupt rank or real map affects every persistent run on that plan.

Map file format verified on firmware 1.7.0-2933

- zlib-compressed (RFC 1950) binary PGM. Any compression level is accepted; the robot's own files use zlib's default.
- The first line must contain `P5` (a substring match, not strict equality).
- Lines starting with `#` are comments. A comment line containing `# Neato metadata` is parsed for `origin_x=%d origin_y=%d resolution=%d alignment=%f`; at least three of the four assignments must parse for the metadata to be used, and an omitted `alignment` defaults to `0`. The comment is optional: without it the raster still loads, but the map has no geographic reference. `origin_x`/`origin_y` locate the map in millimetres, `resolution` is the side of a cell in millimetres, and `alignment` is a rotation in radians, normalized into [0, 2π). Floor-plan training gives the `rank_binary` a non-zero alignment (for example `1.535890`) while the `real_binary` of the same run carries `0.000000`. Each header line must be shorter than 128 bytes.
- The first non-comment line gives width and height as decimal numbers; width × height must not exceed the destination layer (2000×2000 for floor-plan maps on 1.7.0-2933).
- The next line gives the maxval, and its range selects the layer kind. Byte-per-cell layers — the rank and real maps — require a maxval from 129 through 255 (the robot writes 255). The 16-bit layers used by **track maps** require a maxval from 32769 through 65536 (65535 is the value to write); their raster is two bytes per cell, little-endian. A file whose maxval fits neither range fails the load.
- The raster begins one or two whitespace bytes (space or carriage return) after the maxval digits — the robot writes a single `\r`. A load fails, and the run later raises `pm_load_fail`, when any of these structural checks fails.
- The first raster row in the file is the map's last row: x runs across a row and y runs upward, so the file's first row is the far end of the y axis and cell (0, 0) sits at (`origin_x`, `origin_y` + height × `resolution`) in millimetre space.
- Rank cells are occupancy confidence: `128` is unseen, lower values are increasingly certain clear floor (`0` clearest), higher values increasingly certain obstacle (`255` a wall). Real-map cells use `0` for uncleaned, `3` and `4` for cleaned (each cell covers `(resolution / 1000)²` m² when resolution is in millimetres), and `6` for a small square around the robot's trail; the two layouts are not interchangeable.

Track placement and content:

- Tracks use the **real** map coordinate frame. A track’s width and height MUST therefore equal the floor plan's (2000×2000 on 1.7.0-2933), and its header SHOULD be that of the floor plan's `real_binary` — origin, resolution, and `alignment` — rather than of `rank_binary`, whose non-zero alignment belongs to the rotated rank frame, with only the maxval changed to the track file's `65535`. At 2000 × 2000 cells the raw raster occupies 4,000,000 bytes for each 8-bit map and 8,000,000 bytes for each 16-bit track, excluding headers. Compressed sizes vary.
- Mark cleaning-zone cells with the 16-bit value **1024** (`0x0400`, bytes `00 04`). No-go tracks share the 16-bit format. The no-go marking value remains unverified. A successful save does not confirm that the robot will enforce a boundary.
- A zone must contain usable interior cells on cleanable floor.
- On firmware 1.7.0-2933, `maps.save_track` accepted an 8-bit cleaning track with maxval `255`, but a zone run using it failed with `pm_load_fail`.

When a run starts on a floor plan, the robot first localizes into the loaded map and reports the `recovering_location` warning while doing so. This is normal at the start of persistent and zone runs and clears when the position is recovered; if localization fails, the robot reports `persistent_relocalization_fail_clean` or `persistent_relocalization_fail_cancel` according to `force_floorplan` (see section 7.1).

### 6.4 Settings, information, utilities, and maintenance

| Ability | Request fields beyond `ability` | Successful response body |
| --- | --- | --- |
| `info.abilities` | None | Object mapping configured ability names to version strings. |
| `info.robot` | None | `{"serial_number":string,"firmware":string}`. |
| `info.wifi` | None | Object with `SSID` (string or null), `MAC` (`12:12:12:12`), and `ip` (`192.168.1.1`). Only `SSID` is read from the current connection; the other values are provisional and fixed. |
| `settings.robot_language` | None | Object with `language` (string or null) and `available_languages` (string array); Vorwerk variants also include `gender` (string or null). |
| `settings.set_robot_language` | `language`: non-empty string from the preceding `available_languages` array, matched case-insensitively | `{}`. |
| `settings.cleaning_options` | None | `{"force_floorplan":boolean}`. |
| `settings.set_cleaning_options` | Optional `force_floorplan`: Boolean | `{}`. An omitted setting is a no-op. |
| `settings.sounds` | None | Object with Boolean `enabled`, `voice` (`on` or `off`), and integer `volume`; volume is conventionally `0` through `100`. See [hardware capabilities](#robot-identification-and-hardware-capabilities). |
| `settings.set_sounds` | Required `enabled`: Boolean; optional `voice` defaults to `"on"` when `enabled` is true and `"off"` otherwise; optional `volume`: integer defaulting to `100` | `{}`. See [hardware capabilities](#robot-identification-and-hardware-capabilities). |
| `settings.ota_updates` | None | `{"auto":boolean}`. |
| `settings.set_ota_updates` | Required `auto`: Boolean | `{}`; a missing or non-Boolean value returns `400` with `{}`. |
| `settings.factory_reset` | None | `{}` after initiating a local factory reset. |
| `utilities.find_me` | None | `{}` after requesting the audible locator. |
| `utilities.light_ring` | None specified | Vendor-specific response on supported Vorwerk devices only. |
| `extraction.start` | None | `{}` after requesting cleaning-center extraction. |
| `ota_update.start` | Optional `silent`: Boolean, default `false` | `{}` immediately; checking, download, and installation continue asynchronously. |
| `ota_update.show` | None | `{"state":string,"download_percent":number}`. |
| `debug.echo_body` | Any JSON members | The complete request body, unchanged. |

Omitting `voice` or `volume` in `settings.set_sounds` applies the defaults above. To retain current values, read `settings.sounds` and include them explicitly.

Pre-installation values for `ota_update.show.state` are `checking_for_update`, `downloading_update`, `error_checking_for_update`, `error_downloading_update`, `no_recent_update_check`, `no_update_available`, and `update_downloaded`. During installation the field is replaced by the robot's string status, including `swu_started`, `swu_started_silent`, `swu_success`, `swu_new_version_detected`, `swu_error_low_battery`, `swu_error_internal`, and the specific `swu_error_*` installer failures. `download_percent` is normally from `0.0` through `100.0`.

`utilities.switch_env` requires `env` to be `playground`, `qa`, `staging`, or `production`. Success sends `200` with `{}` before disconnecting and reconnecting to the new hostname. Missing, invalid, or unchanged environments return `400` with an `error` string.

`logs.request_upload` requires `range.from` and `range.to` as `YYYY-MM-DD` strings plus `type` as `robot`, `system`, or `all`; see section 7.4 for the resulting transaction. Success returns `200` with `{"message":string}`. A concurrent upload returns `400`, invalid arguments return `404`, and no matching files returns `403`; these error bodies contain `{"message":string}`.

`debug.send_map` has no portable request or response contract. Exclude it from conformance tests.

### 6.5 Command routing errors

Generic routing errors are:

| Condition | Code/body |
| --- | --- |
| Missing body or `ability` | `400` (body may be absent). |
| Unknown ability/action | `422`, `{"errors":{"ability":["invalid"]}}`. |
| `cleaning.start` missing or null `runs` | `422`, `{"errors":{"missing_params":["runs"]}}`. |
| Unexpected command failure | `503`, `{"message":string}` with diagnostic text. |

Malformed top-level field types may result in no response. Servers MUST validate their command bodies locally and MUST NOT rely on diagnostic text as input validation.

## 7. Robot-to-server services

The server routes a robot request/event by `to.service` on its authenticated connection.

| Service | Envelope | Reply? | Required behavior |
| --- | --- | --- | --- |
| `peer.state` | event | No | Store/publish the latest robot state. |
| `robots.error_codes` | event | No | Store an error occurrence. |
| `robots.notify` | request | **No** | Dispatch a push notification. |
| `robots.link` | request | Yes | Associate the authenticated robot with a user. |
| `firmware.check` | request | Yes | Return an applicable firmware artifact or no-update code. |
| `maps.create` | request | Yes | Persist uploaded map data and decide floorplan promotion. |
| `logs.list_files` | request | Yes | Create log records and presigned HTTP PUT URLs. |
| `logs.update_status` | request | Yes | Update one log upload record. |

Although `robots.notify` uses a request envelope, it requires no acknowledgment. The server MUST NOT reply.

### 7.1 State and notifications

`peer.state` is an event and MUST NOT receive a response. Its body is the robot's `state.show` result plus `"ability":"state.show"`:

```json
{
  "type": "event",
  "id": "robot-generated-id",
  "to": {"service": "peer.state"},
  "body": {
    "state": "idle",
    "action": "invalid",
    "errors": null,
    "available_commands": {
      "start": true,
      "cancel": false,
      "pause": false,
      "resume": false,
      "return_to_base": false
    },
    "details": {
      "is_charging": false,
      "is_docked": false,
      "charge": 78,
      "base_type": "standard",
      "is_quickboost": false,
      "quickboost_estimate": -1
    },
    "cleaning_center": {
      "base_error": null,
      "bag_status": "bag_ok",
      "is_extracting": false
    },
    "autonomy_states": {},
    "ability": "state.show"
  }
}
```

The state fields are:

| Field | Type and values |
| --- | --- |
| `state` | `idle`, `busy`, `paused`, or `error`. |
| `action` | `invalid`, `cleaning`, `cleaning_standby`, `docking`, `diagnostic_test`, or `updating_software`. |
| `errors` | `null` or an array of error objects. Every object has string `code` and `severity`; `severity` is `warning`, `error`, or `critical`. `nav_floorplan_zone_unreachable` also has `zone_name`, which is string or `null`. |
| `available_commands` | Object containing exactly the five Boolean fields shown above. |
| `details.is_charging`, `details.is_docked`, `details.is_quickboost` | Booleans. |
| `details.charge` | Integer battery percentage, normally `0` through `100`. |
| `details.base_type` | `unknown`, `standard`, or `cleaning_center`. |
| `details.quickboost_estimate` | Signed integer target charge percentage; `-1` means no estimate. |
| `cleaning_center.base_error` | `null`, `comm_error`, `critical_error`, or `perm_error`. |
| `cleaning_center.bag_status` | Normally `bag_ok`, `no_bag`, `bag_half`, or `bag_full`; `bag_status` may be the JSON string `"NULL"` for an unclassified cleaning-center error status. |
| `cleaning_center.is_extracting` | Boolean. |
| `autonomy_states` | `{}` until data is available; otherwise contains Boolean `started_on_base` and dynamic state-name keys whose values are signed integer timestamps (`-1` means unseen). |
| `ability` | Always `state.show` in the event; absent from a direct `state.show` response. |

The `errors` field excludes `routine_cleaning_start`, `routine_cleaning_start_offbase_error`, and `routine_cleaning_start_low_battery_error`. When no errors remain, `errors` is `null`. The server MUST preserve unknown state fields.

`robots.error_codes` is an event sent once when an alert code newly appears. It MUST NOT receive a response. Its body always contains all three fields:

```json
{
  "code": "dustbin_missing",
  "severity": "warning",
  "created": null
}
```

`code` and `severity` are strings. On this version, `created` is JSON `null`. A code may recur after it clears.

`robots.notify` is a request-shaped, fire-and-forget notification. The body always contains `message_code` and `payload`, including when the latter is `null`:

```json
{
  "type": "request",
  "id": "robot-generated-id",
  "to": {"service": "robots.notify"},
  "body": {
    "message_code": "fuel_less_than_10",
    "payload": null
  }
}
```

The server MUST dispatch the notification and MUST NOT send a response. `message_code` is a string. Known notification values and payloads are:

| Condition | `message_code` | `payload` |
| --- | --- | --- |
| Low battery (repeated indications may be suppressed) | `fuel_less_than_10` | `null` |
| A zone cannot be reached | `nav_floorplan_zone_unreachable` | Object containing `zone_name` as string or null |
| A routine begins | `routine_cleaning_start` | `null` |
| A routine cannot start off-base | `routine_cleaning_start_offbase_error` | `null` |
| A routine cannot start due to low battery | `routine_cleaning_start_low_battery_error` | `null` |
| Persistent localization fails and `force_floorplan` is true | `persistent_relocalization_fail_clean` | `null` |
| Persistent localization fails and `force_floorplan` is false | `persistent_relocalization_fail_cancel` | `null` |

For each state transition, at most the first newly appearing alert is considered for notification. If it is ineligible, other new alerts in that transition can also go unreported. Use `peer.state` to determine current alerts. Other eligible alerts of severity `error` or `critical` use their `code` as `message_code`. `swu_error_low_battery`, `picked_up`, `dustbin_missing` and `busy_charging` do not generate notifications. The error payload contains the fields besides `code` and `severity`, or `null` if none remain.

### 7.2 Linking and firmware

`robots.link.body` contains non-empty `user_id` and `timezone`. Return `201` on success; any other code becomes the BLE linking state. The association SHOULD be idempotent for the same robot/user pair.

`firmware.check.body.version` is the installed firmware version string. When Boolean `only_mandatory` is true, offer only mandatory updates. When false, optional updates are also eligible. A manual `ota_update.start` requests both. For an applicable update, return the following response.

```json
{"type":"response","id":"<same-id>","code":200,"body":{"url":"https://downloads.example/fw.bin"}}
```

Any non-`200` response indicates no update, for example `{"type":"response","id":"<same-id>","code":204}`. A `200` offers a download. It confirms neither installation nor download completion. Use `ota_update.show` for progress and check the reported firmware after reconnection.

Serve the complete artifact via HTTP GET. For compatibility, use a direct HTTPS URL with a non-empty filename, a correct `Content-Length` and sufficient validity for the download. The protocol specifies no fixed URL lifetime, redirect policy or resumable transfer. Do not rely on automatic retries.

### 7.3 Map creation

The robot sends `maps.create` after a completed or interrupted cleaning that produced map data. The `map` object contains exactly `origin`, `rank_binary`, and `real_binary`. The `timing.end` field contains a UTC timestamp. The server MUST preserve unknown top-level fields.

```json
{
  "version": "1.0.0",
  "rank_uuid": "414fb561-91a7-4a95-8fc7-200169d2d5af",
  "persistent_rank_uuid": null,
  "started_by": "app",
  "force_floorplan": false,
  "cleaning_complete": true,
  "is_valid_quick_boost_data": true,
  "timing": {
    "start": "2026-10-06T12:00:00Z",
    "end": "2026-10-06T12:45:00Z",
    "charging": 0,
    "error": 0,
    "pause": 12
  },
  "map": {
    "origin": {"x": -120, "y": 85},
    "rank_binary": "BASE64_COMPRESSED_PGM",
    "real_binary": "BASE64_COMPRESSED_PGM"
  },
  "robot": {
    "pos": {"x": 100, "y": 200, "dir": 90.0},
    "base": {"x": 20, "y": 200, "dir": 45.0}
  },
  "battery_consumed": 24,
  "runs": [
    {
      "timing": {
        "start": "2026-10-06T12:00:00Z",
        "end": "2026-10-06T12:45:00Z",
        "charging": 0,
        "error": 0,
        "pause": 12
      },
      "track_uuid": "",
      "state": "done",
      "autonomous_dock": true,
      "stats": {"area": 48.2, "pickup_count": 120},
      "settings": {"mode": "eco", "navigation_mode": "normal"}
    }
  ]
}
```

`version` is currently `1.0.0` (`unknown` is used for an unrecognized producer version). `persistent_rank_uuid` is string or `null`; `started_by` has the values defined for `CleaningSession`; `force_floorplan`, `cleaning_complete`, and `is_valid_quick_boost_data` are Booleans; coordinates are integer millimetres; headings are numeric degrees; and timing counters are integer seconds. `battery_consumed` is a non-negative integer. `runs` may be empty and uses the cleaning mode, navigation mode, run state, timing, and statistics values defined in section 6.1. Unlike `CleaningSession`, map timing uses the key `pause`, not `paused`, and a whole-floor run uses an empty string for `track_uuid`, not `null`.

When the base pose is unknown, `robot.base` may be `{"x":2147483647,"y":2147483647,"dir":0.0}`. Treat those coordinates as unavailable. Prefer a known base pose for promotion.

`rank_binary` and `real_binary` are Base64 strings containing the compressed PGM files. They can be large and SHOULD be decoded or streamed to binary storage rather than retained in structured logs.

After a disconnect, an upload may arrive late or repeat an earlier `maps.create`. The server MUST tolerate retransmission. For an identical upload from the same robot with the same `rank_uuid`, reuse the recorded promotion decision and echo the current request ID. Do not assume the robot will retry after a timeout or a non-`201` response.

Return `201` with a mandatory Boolean:

```json
{"type":"response","id":"<same-id>","code":201,"body":{"floorplan":false}}
```

When `floorplan` is `true`, the robot promotes the uploaded map without a separate server command. The server receives no confirmation of promotion. A `201` response requires `body.floorplan`. Other response codes indicate upload failure.

### 7.4 Log upload transaction

The server begins the flow with:

```json
{
  "type":"request",
  "id":"upload-job-id",
  "body":{
    "ability":"logs.request_upload",
    "range":{"from":"2026-10-01","to":"2026-10-06"},
    "type":"all"
  }
}
```

`type` is `robot`, `system`, or `all`; both endpoints are inclusive and use `YYYY-MM-DD` and `from <= to`. The robot first returns `200` with `{"message":string}`, then sends a new request with a new robot-generated ID:

```json
{
  "type": "request",
  "id": "list-files-request-id",
  "to": {"service": "logs.list_files"},
  "body": {
    "files": [
      {
        "path": "/user/black_box/power.csv",
        "last_mtime": "2026-10-06",
        "size": 48123,
        "type": "robot"
      }
    ]
  }
}
```

`files` is a non-empty array. `path` is an absolute string, `last_mtime` is a `YYYY-MM-DD` string in the robot's local time, `size` is a positive integer byte count, and file `type` is `robot` or `system`.

The server MUST answer `logs.list_files` with `200` and:

```json
{
  "urls":[
    {"path":"/user/black_box/power.csv","url":"https://upload.example/...","log_id":"log-123"}
  ]
}
```

Each `urls` item requires string `path`, `url`, and `log_id`. `path` MUST exactly match a listed path. The array MUST be non-empty; the robot ignores a non-`200` response and aborts when `body.urls` is missing or empty. The URL MUST accept an unauthenticated or presigned HTTP `PUT` with `Content-Type: application/octet-stream` and the file's `Content-Length`, and MUST return status `200` (not `201` or `204`). Only files with returned URLs are attempted. Assign a distinct `log_id` to each selected file and keep URLs valid for sequential uploads. A non-200 PUT result counts as failure. No automatic PUT retry is guaranteed.

After each attempted upload the robot sends:

```json
{
  "type": "request",
  "id": "upload-job-id",
  "to": {"service": "logs.update_status"},
  "body": {
    "log_id": "log-123",
    "state": "completed",
    "errors": []
  }
}
```

`log_id` is copied from the matching URL item. `state` is `completed` or `failed`; `errors` is empty on success or a one-element array containing the string form of the upload exception. The request deliberately reuses the original server command's `upload-job-id`. The server MUST return code `200` for every status update and MUST tolerate several requests reusing that ID during one job.

Track each file by robot, job ID and `log_id`. Count a repeated status for the same file only once. A missing acknowledgment can lead to a subsequent failure report for that file. There is no job-complete message. Finish the job when all selected files have terminal reports. If reports are missing at the server’s deadline, mark the job incomplete.

## 8. Persistence and operational behavior

A useful minimum data model contains:

- robot identity: vendor, board serial, RSA public key, firmware, user link, timezone;
- live session: connection ID, login time, last receive time, and pending calls;
- latest state plus append-only error and notification records;
- firmware rules and downloadable artifacts;
- maps and their floorplan decision;
- log-upload jobs, files, URLs, and status.

Only one active connection per robot SHOULD control commands. On duplicate login, the server SHOULD atomically replace the older session or reject the newer one. Pending server calls MUST fail when their connection closes and MUST NOT be replayed automatically unless the operation is known to be idempotent.

The server SHOULD log connection identity, message direction/type/service/id, response code, latency, and disconnect reason without recording private keys, signatures, firmware binaries, map binaries, or log contents. It SHOULD enforce authentication rate limits, timestamp replay protection, frame-size limits, per-robot command authorization, and upload URL expiry.

## 9. Minimum conformance suite

An implementation is compatible when automated tests demonstrate that it:

1. accepts a fragmented TLS frame and parses the four-byte big-endian length;
2. accepts a valid signed login and rejects an altered vendor, serial, timestamp, or signature;
3. keeps an idle session alive with framed `0x06` heartbeats for longer than 70 seconds;
4. receives the immediate `peer.state` event after login without replying;
5. invokes `debug.echo_body` and correlates the response ID;
6. invokes an unknown ability and receives `422`;
7. handles several concurrent ability calls with out-of-order responses;
8. responds to `robots.link`, `firmware.check`, and `maps.create` within 30 seconds;
9. completes the multi-message log upload transaction, including repeated job IDs;
10. does not respond to `peer.state`, `robots.error_codes`, or `robots.notify`;
11. cleanly handles heartbeat, close, invalid JSON, timeout, and abrupt disconnect;
12. reconnects a robot after `utilities.switch_env` without treating it as a new identity.
13. accepts signed login timestamps with and without fractional seconds, preserving the exact timestamp text;
14. ignores stale responses without completing an unrelated pending call;
15. handles several simultaneous alerts without requiring a notification per alert;
16. distinguishes `"NULL"` from JSON `null` and preserves both where specified;
17. verifies replacement of a floor plan with zones and a no-go track, including disabled routines and their new run lists;
18. handles repeated map uploads and a subset of requested logs without duplicating records;
19. respects mandatory-only firmware checks and distinguishes a download offer from an installed version;
20. checks that duplicate and unknown deletion IDs leave existing tracks intact and that an empty deletion succeeds on 1.7.0-2933.

Use disposable fixtures or a simulator for tests that change maps, schedules, firmware or device settings.

## 10. Compatibility across versions

Command support and response fields may vary by vendor, firmware, and ability version. Servers SHOULD preserve unknown response and event fields and test compatibility against recorded protocol exchanges for each supported version.

## 11. Open compatibility questions

The following points remain unresolved for the indicated devices or versions. They are excluded from the minimum conformance suite.

| Priority | Question | Guidance pending confirmation |
| --- | --- | --- |
| High | Which 16-bit no-go value and line geometry reliably prevent crossing on each firmware? | Validate with a known working no-go file and a controlled navigation test. Do not infer enforcement from a command acknowledgment. |
| High | Which commercial variants and firmware versions support sound controls, cleaning-center actions and vendor-specific commands? | Record verified support per device and version. No standard platform query is available. |
| High | For duplicate IDs on save, which raster survives when entries differ in length or overwrite an existing zone? | Send distinct IDs. Do not depend on last-write behavior. |
| Medium | What are the practical limits on events, runs, zones, tracks per batch and compressed payload sizes? | Measure per device and firmware. Keep transport limits separate from map dimensions. |
| Medium | How do restarts, clock changes and simultaneous events affect execution around daylight-saving transitions? | Verify actual executions separately from the scheduled wall times. |
| Low | Which requests and responses are supported for `utilities.light_ring` and `debug.send_map`? | Exclude until verified on the target device. |
| Low | Which download redirects, interrupted transfers and service-specific timeout intervals are supported across versions? | Use direct downloads and respond within the budget in section 5. |
| Low | Which additional alert codes and notification payloads can each version emit? | Preserve unfamiliar codes and fields. |

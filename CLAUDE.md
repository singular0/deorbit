# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Clean-room rule

This is a clean-room reimplementation of the server that Neato robot vacuums connect to (the "Orbital" protocol). The **only** permitted source of protocol knowledge is the specification at `docs/ORBITAL_API_SERVER_SPEC.md`. Do not read, grep or list the robot's own client software, or anything that comes with it, wherever a copy is — looking at it would contaminate the clean room. When the spec is silent or ambiguous, choose a conservative behaviour and say so, or ask.

## Do not read `mtp-fs.js`

Never read the contents of a file named `mtp-fs.js`, wherever it is: no Read, `cat`, `grep` or any other tool, and none through a subagent, whose prompt has to carry this rule. A search over a directory that may hold it must exclude it by name, since a match would print its lines. Seeing its name in a listing, or asserting on the length of an HTTP response that carries it, is not reading it. The user gave the rule (2026-10-08) and the reason, which the README repeats: it contains an exploit that the Vacuula team (https://github.com/vacuula) is in the process of disclosing to Vorwerk. It is in `deorbit/static/`, where the user put it; if a task seems to need what is in it, say what is missing and leave it unread.

Distributing it is allowed (user): the web UI serves it from `_PAGES` like any other file of `static/`, and a wheel or Docker image carries it when it is on disk at build time. The Docker build stops without it (user): a `RUN` before the `pip install` says it is missing, why, and where to put it, and exits 1; a wheel or `pip install` is still made without it. It is not committed: `.gitignore` names it, which stops only a plain `git add`, so check it is not staged before a commit and never force-add it. Commit it only if the user asks for that in plain words.

## Whose decision

**(user)** marks a decision the user made: change it only when asked, and keep wording quoted as the user's. Anything unmarked is Claude's choice or reading of the spec, which can be revisited, saying so.

## Sub-agents

Use a sub-agent for these tasks, with this model and effort (user):

| Task | Agent | Model | Effort |
| --- | --- | --- | --- |
| Find where something is defined or used across many files | Explore | haiku | low |
| Answer a question from the spec, quoting its sections and saying where it is silent | Explore | haiku | medium |
| Check CLAUDE.md or the README against the code | Explore | sonnet | medium |
| Look something up on the web (Home Assistant, aiomqtt, WebUSB, Chrome flags) | web-fetch | sonnet | low |
| Plan a feature that touches the server, the store and the page | Plan | opus | high |
| Check the page in a browser against a real database | general-purpose | sonnet | medium |
| Decode or analyse map binaries from the database (Node, `map.js`) | general-purpose | sonnet | medium |
| Look for protocol mistakes in a finished change | general-purpose | opus | high |

- Do these directly instead: edits, commits, anything that depends on the conversation so far, running the tests, a search likely to take one or two tries, decisions marked (user), and anything in README.md or CLAUDE.md.
- Every sub-agent prompt carries the `mtp-fs.js` rule (exclude it by name from any search) and the clean-room rule.
- Sub-agents do not edit or touch git unless the task is an edit delegated on purpose.
- Check what a sub-agent reports before acting on it or passing it on, and say which agent and model did the work.
- Use a fork only where a task needs the whole conversation; it runs on the main model and effort, so the table does not apply to it.

## Documentation

`README.md` is for the people who run the server (user). It has six sections and no others: a brief background, the features table, the server's settings, running the server as a container, implementation details, and the license. Implementation details holds two statements the user asked for, so change them only when asked: that the code is all "vibe-coded", none of it written by hand, and why `mtp-fs.js` is withheld from the source. The license is the GNU GPL, version 3 only (user): `LICENSE` is gnu.org's text and `pyproject.toml` says `GPL-3.0-only`. No file carries a license header or copyright line, the user having named no holder.

Everything technical lives here instead. A change reaches the README only where it changes what an owner sees or does: a row of the features table, a setting, or a step of running the server or binding a robot. Nothing in the README points to the HTTP API. The README is concise and easy to understand (user). Its features table follows "Current scope" and says nothing of what has been tried on a real robot (user), which is kept here alone. ✅ is a feature that works and 🟡 one that works in part, not one untried. Most rows have no note (user); a row gets one only where an owner needs it. Firmware updates: will not be supported. Floor plans is ✅ though floor plans the robot has from elsewhere are not listed; Zones is ✅. The background comes from news reports of the shutdown and from the spec, not from the robot's software.

The binding instructions enable WebUSB for an HTTP network origin through Chrome or Edge's `unsafely-treat-insecure-origin-as-secure` flag (enter the exact origin, enable, relaunch). It is a trusted-network workaround, not encryption; they say to remove the exception afterwards and to prefer HTTPS or an SSH tunnel to localhost.

## Commands

```sh
.venv/bin/python -m unittest                  # all tests (stdlib unittest), about 11 s
.venv/bin/python -m unittest tests.test_server.LoginTests.test_login_response   # one test
.venv/bin/python -X dev -m unittest           # also asyncio debug warnings and unclosed resources
.venv/bin/python -m deorbit.certs [HOST ...]  # dev CA + server cert into certs/ (gitignored)
.venv/bin/python -m deorbit [-c FILE]         # run the server; settings from FILE, default ./deorbit.yml
docker compose up --build                     # the same in a container, as the README has it
docker compose run --rm deorbit python -m deorbit.certs [HOST ...]
```

- Python runs from the virtualenv `.venv` (user), gitignored; the `python` on the PATH lacks the dependencies (`aiomqtt`, `cryptography`, `PyYAML`). Where `.venv` is missing: `python3 -m venv .venv && .venv/bin/pip install -e .`. Python 3.12+ (3.11's `asyncio.wait_for`, which aiomqtt uses, could swallow a cancellation and hang a test's cleanup); 3.14 in the image.
- Run the tests before every commit that touches a Python file, and do not commit while they fail (user, 2026-12-21). Nothing enforces it.
- `python -m deorbit.certs` with hosts keeps the CA and reissues only the server certificate, for names other than `orbital.deorbit`. A robot that rejects the certificate shows as a `TLS handshake failed` line.
- The web UI is at `http://localhost:8080`, no build step. `static/` is read once at startup, so restart the server to see an edit; an open page then offers to reload.
- No linter or formatter.
- Stop a server smoke-tested from a script with `kill` (SIGTERM): a process started with `&` from a non-interactive shell ignores SIGINT.

## Current scope

The server handles the whole wire protocol and logs what robots do. SQLite keeps each robot's last `peer.state` and heartbeat time, every `maps.create` body, the floor plans it accepted from this server with their zones and no-go lines, names given to robots and maps, each robot's own serial and firmware, which log files robots uploaded (the files are beside it), and an event log. Other robot services get the minimal reply that keeps a robot happy (`firmware.check` → 404 "no update"); a stored map is still answered `floorplan: false`. There is no authentication.

The web UI lists robots and shows each one's state, events and maps as pictures. It can:

- send commands (start, pause, resume, cancel, return to base, find me), and a start of one or more areas, each with its own mode, navigation and no-go lines;
- read and edit the robot's schedule, including events of several zones;
- read and change language, force floor plan and automatic updates;
- name robots and maps (only this server knows names), delete a map from this server, delete a robot;
- promote an uploaded map to a floor plan, replace or demote one, and draw zones and no-go lines on it;
- ask a robot what it says of itself (state, abilities, Wi-Fi, firmware update) and show the raw answer;
- ask a robot for its log files of some days, download or delete the ones that came, and read a systemd journal among them;
- bind a robot to this server over WebUSB.

Home Assistant gets the robots over MQTT discovery: a vacuum (start, pause, stop, return home, locate, fan speed as mode), sensors, alerts and notifications as events, zones as rooms. The UI shows whether the server is connected to the broker.

What has met a real robot (firmware 1.7.0); everything else only the tests' scripted robot:

- Commands: accepted start, pause, resume, cancel, return to base, and a start chosen in the Start menu. It answered `utilities.find_me` with 200.
- Schedule: answered `scheduling.show` and accepted `scheduling.update`; `scheduling.add` and `scheduling.delete` not sent, nor an event of several zones.
- Floor plans: accepted `maps.promote_floorplan` and `maps.save_track`, then acknowledged a start on that zone and raised `pm_load_fail`: the zone was an 8-bit file of maxval 255, which the robot's 16-bit track reader refuses. No zone or no-go lines drawn as they now are have been sent, nor a promotion in place of another floor plan (`old_rank_uuid`). It accepted `maps.demote_floorplan` and `maps.delete_track`.
- Settings: answered `settings.robot_language`, `settings.cleaning_options` and `settings.ota_updates`; failed `settings.sounds` and `settings.set_sounds`, neither sent any more, with a 503; accepted `settings.set_ota_updates`. The other two setters have not been sent.
- `cleaning.show` was answered all through a run of two zones with a pause (2026-12-27), as "The run under way" says. So was a run on no floor plan that ended after 10 s. How it answers once docked, or while charging mid-run, is not known.
- Debug tab: `state.show`, `info.abilities`, `info.wifi` and `ota_update.show` have not been sent.
- `info.robot`, sent after every login, has not met a real robot, so neither has the model read from its serial.
- No real robot has been deleted while connected.
- `logs.request_upload` has not been sent, so whether a robot uploads to a plain `http://` URL is not known.
- No Home Assistant has met the MQTT side: only the tests' broker, and a Mosquitto a copy of the database was published to.

## Architecture

| Module | Role |
| --- | --- |
| `config.py` | settings, their defaults, the YAML file, `local_address` |
| `framing.py` | 4-byte length prefix, heartbeat and close control frames |
| `auth.py` | robot registry, signature, clock-skew and replay checks; the model a robot serial tells |
| `session.py` | one connection: login, `info.robot`, heartbeats, routing, `Session.call()` for robot abilities |
| `services.py` | replies to robot-originated services |
| `store.py` | SQLite: states, heartbeats, events, maps, floor plans, tracks, names, identities, log files |
| `uploads.py` | log files: which are expected, their URLs, receiving, keeping and deleting them |
| `journal.py` | reads the entries of a systemd journal file |
| `server.py` | TLS listener, one live session per robot, deleting a robot |
| `commands.py` | builds and checks what the web UI and Home Assistant send: commands, schedule events, settings, questions to a robot of itself, floor plans, zones and no-go lines |
| `mqtt.py` | Home Assistant over an MQTT broker |
| `web.py` | HTTP listener: static files, JSON API, POST endpoints |
| `static/` | the web UI: `index.html`, `app.css`, `app.js`, `map.js` (map binaries), `theme.js` (colour scheme), four USB binding helpers |
| `certs.py` | development certificate generator |

The robot protocol is not HTTP: a persistent TLS connection carrying frames of a 4-byte big-endian length plus a payload, a JSON object or one control byte (`0x06` heartbeat, `0x00` graceful close).

**Connection path.** `Server.serve_forever` accepts raw sockets and `Server._handle` does the TLS handshake itself through `loop.connect_accepted_socket`, because `asyncio.start_server(ssl=...)` swallows handshake failures and a robot rejecting the certificate is the likeliest first problem. `_handle` sets `TCP_NODELAY` itself (asyncio does so only for sockets whose `proto` is TCP, and `socket.create_server` gives 0). A session's address is the socket's peer, nothing in the protocol carrying it, so `docker-compose.yml` uses the host's network (user): Docker's port forwarding gave every robot the gateway's address. Docker Desktop owners publish the ports instead (README).

**Session lifecycle.** login → `Server.register` → heartbeat and `_identify` tasks → receive loop. `Session.run` is the one place that maps every way a connection ends to a logged disconnect reason; internal code raises `Disconnect(reason)`. `Server.sessions` holds at most one live session per robot; a newer login replaces the older through `Session.close`, which aborts the transport.

**Event log.** `Session` is the only writer: `login`, `disconnect` with its reason, `call` and `response` (with the ability, which `_pending` remembers since a response does not name it), and every robot message before its handler runs except `_UNLOGGED` (`peer.state`). Bodies go through `_redact`. A rejected login leaves `Session.robot` unset, so every `login` row was accepted.

**Two message directions.**

- Robot → server: `_on_service` looks `to.service` up in `SERVICES`; a handler gets `(server, robot, body)` and returns `(code, body)` or `None`. A reply goes only for envelope type `request`. Handled inline in arrival order, so no pending map: a robot reusing one request ID just works, and tests rely on the order to assert that a service got *no* reply.
- Server → robot: `Session.call(ability, params, origin=...)` sends a request and awaits a future in `_pending` by ID; responses may come in any order; pending calls fail with `ConnectionError` when the session closes.

**Identity and auth.** A robot is `RobotId(vendor, board serial)`, both lowercased, as it signs them. `Authenticator(keys=None)` accepts every well-formed login unverified; with a key registry it checks the RSA signature, clock skew and replay. Keys are loaded once into a dict, so no path is ever built from a serial off the wire; `delete_key` lists the directory as `load_keys` does for the same reason. `Authenticator.forget` refuses a deleted robot without a restart.

**Robot serial and model.** After every login `Session._identify` calls `info.robot` (spec section 4) and keeps `serial_number` and `firmware` in `identities`. No answer, a code other than 200 or no serial costs the session nothing and leaves what was kept. It is a task because the answer comes through the receive loop; `run` cancels it before it fails the pending calls, so a robot that leaves meanwhile gets no "no answer" line and a deleted one no late row. The board stays the identity (`RobotId`); the robot serial only informs. `auth.model` reads the model from it when asked, so nothing derived is stored: 17 letters and digits, the fifth `N`; an appliance the spec does not list gives the model code alone, any other format nothing. The hardware platform is not guessed, as the spec says.

**Configuration.** The `Config` dataclass is the single source of settings and defaults. `load` fills it from YAML by field name, converting by annotation, so a new field of type `Path`, `str`, `int`, `float` or `bool` needs no further code; relative paths resolve against the file. The only command-line option is `-c/--config`; a missing file is an error unless it is the default `./deorbit.yml`. `deorbit.yml` lists every setting at its default and the README's table repeats it: update both when adding a field. `load` refuses an `mqtt_topic` or `mqtt_discovery_prefix` with a wildcard or empty level, and an unknown `log_level`. `main` handles `generate_certs` (both of `cert`, `key` missing → generate for `orbital.deorbit`; one missing → exit, as generating would overwrite the other) and fills an empty `public_address` when `web` is on. A web port already taken stops the server at startup.

**Console output.** `log_level` (user): `error`, `warning`, `info` (default), `debug`, `trace` (`TRACE` = 5 in `config.py`). It sets the `deorbit` loggers only; `main` sets the root to WARNING (user), as aiomqtt has paho log every packet at DEBUG. The setting picks which lines show, never a line's level. `Session._trace` logs a summary and from DEBUG the message as compact JSON on the same line (user), `_REDACTED_KEYS` as their length below TRACE. Levels (user):

- INFO, news only, one line, no message: startup; how many old events were deleted, when any were; a login; a non-fault disconnect; a call's 200 answer with its `origin` (`the web UI`, `Home Assistant`); one line per handled service but `peer.state`; web UI renames and deletes; Home Assistant's connection and fan speed; a certificate `main` generates.
- WARNING: a call answered other than 200 or not at all; any robot alert (errors are the server's own); a fault disconnect (rejected login, invalid JSON, a frame no object or too large, an internal error); a failed TLS handshake; anything the robot or Home Assistant sent that the server does not take; no robot keys; no `public_address` found.
- ERROR: the server's own failures: the database, a session (with traceback), accepting.
- DEBUG: every frame each way, heartbeats, the TLS connection before login, every HTTP request (address, quoted request line, status, time), every MQTT message (topic, retained, size).

### Storage (`store.py`)

- One `Store`, one SQLite connection, synchronous and inline in the event loop, each statement autocommitted; busy timeout `_BUSY_TIMEOUT`; rollback journal, not WAL, so the file works on a Docker bind mount.
- `robots` keeps the whole last state in `state_json` and no column per field (which also preserves unknown fields, as the spec asks). `robots()`/`robot()` read shown fields with `json_extract` through `_STATE_FIELDS`; a new field is a line there and a row in the field table under "HTTP API". Nested field names come from what a real robot (1.7.0) sent. The `autonomy_states` (`_AUTONOMY_STATES`) are Unix seconds, -1 for a step not reached, also read off that robot.
- `state_json`, `body_json` and `map_json` have `CHECK (json_valid(...))`, since unreadable JSON would fail every read of its row; this refuses `Infinity`. `_json` keeps `ensure_ascii=False` so a lone surrogate fails to bind instead of passing as `\ud800`. Huge integers come back as floats, maybe infinite, hence `_finite` in `web.py`.
- No migration code, by decision: `CREATE TABLE IF NOT EXISTS` leaves an existing table alone, so changing a table means a new file, while a new table is just added. That is one reason names are tables (`names`, `map_names`, user) and not columns. `save_name`/`save_map_name` with `None` delete the row. Nothing keeps two robots or maps from one name.
- `events` is append-only; `kind` is the server's word (`login`, `disconnect`, `call`, or the envelope type) and `service` the robot's, separately, so a service named `login` cannot pass for a login.
- Events more than `keep_events_days` (365; 0 keeps all) days old are deleted by `delete_events` (user asked for pruning), which `Server._prune` runs at startup and every `_PRUNE_INTERVAL`, a day. One limit for every kind: a real robot in daily use made about 100 events a week, 1–2 MB a year. Maps are kept (about 5 a week, 6–7 MB a year, and the only copy). The file does not shrink: SQLite reuses the space.
- `events.id` has no `AUTOINCREMENT` either, so once the last events are deleted (a robot, or pruning) their `id`s are given again: whoever remembers one has to follow the log down, as `Mqtt._changed` does with `_seen`.
- `maps` (user: maps as JSON objects in a table of their own) gets a row per upload, binaries as the robot's Base64 (their only copy; events redact them). A real robot sends a map at every pause and at the end of a run, each under a new `rank_uuid` and the run's `timing.start`; and the spec has a robot resend an upload whose answer was lost (7.3). So a `rank_uuid` the robot already has a map of is not stored again but answered 201 (`has_map`, index `maps_by_rank_uuid` on the expression `_RANK_UUID`, written the same way in the query). A non-text `rank_uuid`, or a failed `has_map`, stores anyway: a map twice beats a map lost.
- `maps()` lists without the binaries (`_MAP`, `json_remove`), name by subquery. SQLite still reads each map whole on every poll, which is why the UI lists few at a time.
- `delete_map` (user) is the server's alone; no ability deletes a robot's upload. `maps` has no `AUTOINCREMENT` (no migration can add it), so a deleted last map's `id` goes to the next map: hence `_making` in `web.py` and `forgetMaps` in the page.
- `floorplans`: a row per `rank_uuid` a robot accepted from this server, with the `map_id` it was made of. `tracks`: a row per `track_uuid` accepted, with its floor plan, `type`, a zone's name and mode, and the drawn shape as `shape_json` (the robot only gets a picture). `tracks()` orders by `rowid`, which an upsert keeps, so a zone keeps its place and colour; nothing runs `VACUUM`. A promotion drops the floor plan's tracks; on a replacement the replaced floor plan's zones move to the new one, as a robot hands them on (6.3), its no-go lines too under the UUID they were sent again as (gone when none were sent), and the new one's own earlier tracks are dropped; a demotion drops them.
- Multi-statement writes are transactions: `delete` takes a robot out of every table in `_TABLES` (a test checks `_TABLES` against the schema, so add new tables there), and `save_floorplan`, `delete_floorplan` and `delete_map` go through `_change`. `secure_delete` is on.
- A failed write is logged and swallowed so storage never ends a session; `_write`, `_change` and `delete` return whether they wrote. `maps.create` answers 201 only for a map in the file, 500 otherwise, 400 for a body that is not an object (the spec says only that a non-201 is a failed upload the robot never resends). A failed read raises `StoreError`; failing to open the file is a startup error.
- `watch` registers a callback run inside every write of a robot (success or not); that is how `Mqtt` hears of changes. `last_event` and `alerts` are for `Mqtt` too.

### Log files (`uploads.py`, `commands.log_upload`, `Web._request_logs`, `Web._receive`)

- The user chose that the server receives them itself and not an S3 server (2026-12-27). Spec 7.4: `logs.request_upload`, then the robot's `logs.list_files`, answered with a URL per file, a `PUT` to each, and `logs.update_status` after each.
- `LogUploads` is `Server.uploads`. What is expected and the open URLs are in memory only: a restart ends the uploads under way, whose files then show as Not sent.
- `expect` is called before the robot is asked, as its list may be handled before the call returns; it is undone when the robot refuses, which leaves an earlier one be (a 400 means an earlier upload is still running). A robot that did not answer in time may still list, for `_LIST_TIMEOUT`. A list nobody asked for gets no URLs, and one request answers one list.
- A URL is `http://<public_address>:<web_port>/logs/<token>`, plain HTTP because the web listener speaks nothing else: the spec says HTTP `PUT` and shows an `https://` example. If a robot refuses, its `errors` in `logs.update_status` say why; they are kept and shown. The token is the only thing that lets a file in (no `Origin` check). It is good until its file has arrived whole, so a broken `PUT` can be tried again, and for `_URL_LIFETIME` after the robot last sent or gave up any file of its own, as a long list takes long. At `debug` the console shows URLs with their tokens.
- `_unreachable` refuses to ask (409) without a `public_address`, or with a loopback `web_host` and another `public_address`.
- The answer to a `PUT` is exactly 200, only once the file and its row are written. A file goes to `<log_id>.part`, then `<log_id>.log`, in the directory named after the database with `.logs`; no name comes from the wire. Leftover `.part` files are deleted at startup. At most `SIZE_MAX` (256 MB) a file, a larger one being listed as failed, and `_FILES_MAX` a list (mine). `Content-Length` is required, chunked refused. A refusal (`_Early`) is followed by reading and dropping the rest of the request, or the connection would be reset and the robot not see the status.
- A file that arrived is received whatever the robot says later: the spec has a lost answer followed by a failure report.
- Files are never deleted by age, only by hand or with the robot: `Server.delete` removes them before the rows, so a failure leaves the robot listed.

### Journals among the log files (`journal.py`, `Web._journal`, `journalView` in the page)

- The user asked for a journal log viewer in the Logs section. An opened row of a file that arrived and whose path ends in `.journal` or `.journal~` has it under its facts: a level, a search, and the entries oldest first and scrolled to the end, as `journalctl` has them, with Show older above them (the layout is mine).
- The spec says nothing of journals; the format is systemd's public one. Read on the server, as a browser has no XZ. Only the older format is read (the incompatible flag for XZ and no other): what a `system.journal` the user had on 2026-12-27 is in. Any other flag is refused with a 400, and the file can still be downloaded.
- That file's 765 entries were all read, checked by counts, times and priorities alone: a real journal may hold traces of the robot's software, so do not print or read its messages (clean-room rule). The tests make their own (`written` in `test_journal.py`).
- `read` goes back from the end: at most `ENTRIES` (200) entries an answer and `_SCAN_MAX` looked at, so a search may answer with none and a `before` to go on from. It runs in a thread on an `mmap`. Every offset is checked; an entry that cannot be read is counted in `unread`, which the page shows.
- An entry's time is when the journal took it, by the robot's clock. Entries without a priority are left out by any level.
- The viewer's node is kept in the view's `journals` by `log_id` and moved into each redrawn page, as a map's picture is, so it is no part of what `drawRobot` compares; `settle` puts its scroll place back.

### Web server (`web.py`)

- A second, plain-HTTP listener in the same loop, started by `_serve` beside the `Server` when `web` is on; `Server` knows nothing of it. It uses the `Store` (writing only names, floor plans and tracks, and deleting maps), `Server.sessions`, `Server.uploads`, `Server.delete`, and the `Mqtt` if any.
- HTTP by hand, no framework: `GET`, `HEAD`, and `POST` for `_posts`; one request per connection; no request body is read but that of a log file a robot `PUT`s, so every parameter is in the query string (bounded by `_MAX_HEAD`), robots named by query since a vendor or serial may hold `/` or be `..`. `_TIMEOUT` bounds receiving and sending; a call waits `_COMMAND_TIMEOUT`.
- `static/` is read once at startup into a table by path, so no file name is built from a request; `pyproject.toml` packages it. `_version` hashes every file of `_PAGES` (`mtp-fs.js` included, read only as bytes to serve); it replaces `{version}` in `index.html` and is returned with `/api/robots` and `/api/robot`, so an open page knows it is out of date.
- The JSON API gives what the store reads (booleans as 1/0, JSON as text); the page interprets it. `/api/robot` fetches one more event and map than asked to know `more`/`more_maps`, and adds `floorplan_maps` when there are more maps, since a floor plan's map may be old. `/api/map` 404s an `id` beyond 64 bits before the store (`OverflowError`). A robot has a page only once it has a `robots` row.
- `_call` serves every endpoint that calls a robot: invoke on the live session with origin `the web UI`, answer 200 with the robot's `code` and `body` or an error status. Its `noted` runs once the robot answers 200; that is how floor plans and tracks are recorded. An answer after `_COMMAND_TIMEOUT` is dropped and nothing noted.
- Names: `_name` makes one line of it and refuses over `_MAX_NAME` characters or a control character; empty removes it. Renames and map deletes need no connection, send the robot nothing and add no event. `_delete_map` refuses (409) a floor plan's map and a map `_floorplan` is promoting.
- No authentication (user). What stops another site commanding robots through a visitor's browser is `_own_page` on every `POST`: `Origin` must match `Host`'s host and port, and a request without `Origin` is refused (so `curl` needs `-H 'Origin: ...'` and a reverse proxy must pass `Host`). It does not stop DNS rebinding.

### Commands (`commands.py`, `Web._command`)

- `COMMANDS` maps command names (as `available_commands` names them) to ability and parameters; `command` returns them or raises `ValueError`, whose text is the 400's `error`. The `can_*` fields are not checked: the state may be stale and the robot answers for itself.
- Bodies follow spec 6.1, `find_me` 6.4. A start without `runs` is one run with `map` `null` in `eco`, `normal`. `runs` is a JSON list (user), checked by `_runs` through `cleaning` like a schedule event's and rebuilt; several runs must share one `rank_id` (6.1) and each has its own mode, navigation and no-go lines; `rank_id` is not held to `floorplans`. `force_floorplan` is never sent (a robot replaces it with its own setting).
- Spec 6.5: validate every body here, not by the robot's traceback. A test checks the constant bodies; `command` checks the built ones.
- Only 200 `{}` is success. A start on a floor plan or zone the robot lacks is 422. A 200 to a start only acknowledges it: a robot that cannot load the floor plan, zone or lines raises `pm_load_fail` (an error event, a notification, an error in its status). The page watches for it for `START_WATCH_MS` after a start (`startFailed`); the server does nothing of it.
- Find me (user): `utilities.find_me`, answered `{}`; no `can_` field; on the page it starts no status wait and drops no start watch.

### Schedule (`commands.scheduling`, `Web._schedule`)

- The robot keeps its schedule; the server stores none. It is read with `scheduling.show` from a live session (a `POST`, being a call).
- Everything is checked and the event rebuilt, since a robot may drop a malformed body silently (6.5); fields the spec does not give are refused, including `force_floorplan` and `auto_localization`, which `show` returns in an event's `command` and an update ignores, so the page sends back only `runs`. `json.loads` raises `RecursionError` for deep nesting.
- Choices where the spec leaves room (none met by a real robot): `add` never sends an `id`, `update` always does; no empty `days`; several runs share one `rank_id`. No command sets the schedule's own `enabled`, and `time` has no time zone.
- A real robot's `scheduling.show` matched 6.2: one event, `id` `"1"`, a run on a floor plan with `track_id` `null`.

### Settings (`commands.settings`, `Web._settings`)

- Three settings: `robot_language`, `cleaning_options`, `ota_updates`. Sounds are removed "completely" (user), server included; tried again on 2026-12-26, a real robot (1.7.0-2933) could neither give nor set them, its own database having no `VoiceEnabled` column, which nothing the server sends can mend; `settings.factory_reset` is left out (not a setting, irreversible, unknown effect on binding). The server stores none.
- `_SETTERS` checks each value: exactly the setter's fields, all of them. A `language` is any non-empty text; the robot matches it against `available_languages`.
- A real robot gave language `en` without `gender`, among `en`, `en-gb`, `de`, `es`, `fr-ca`, `fr-fr`, `it`, `ja`, `nl`, `pt-pt`, `sv`, `zh-hans`, `zh-hant`; `{"force_floorplan":false}`; `{"auto":true}`; and a 503 internal error to `settings.sounds` and `settings.set_sounds`.

### Diagnostics (`diagnostics`, `_DIAGNOSTICS` in `web.py`)

- A setting, off by default (user), for "advanced diagnostic features such as debug and logs tabs": which others count is open, and only those two tabs do. Events stay, being the features table's History.
- Off, the page has no Logs or Debug tab (`tabsOf`) and the endpoints of `_DIAGNOSTICS` answer 404, whatever the method. Log files already received are kept, not listed, and still go with the robot when it is deleted. A robot's `PUT` needs no check: it takes a URL, which only `/api/logs` leads to.

### Asking a robot of itself (`commands.question`, `Web._ask`)

- For the Debug tab (user). `QUERIES` is a fixed list of abilities that take nothing and only read. No free-form command (mine, agreed by the user): `settings.factory_reset` and `utilities.switch_env` would be a typo away.
- The answer is shown and logged as an event, not kept: a `state.show` answer does not replace the last state, so the two can be compared.
- A 503 to `cleaning.show` is the spec's answer when there is no run (6.1), which the page says under the answer. Asked here it is logged as an event, unlike the Activity tab's own.
- `info.wifi`: only `SSID` is real, `MAC` and `ip` being fixed (6.4), which the page says under the answer.

### The run under way (`Web._run`, `runPanel` in the page)

- The user asked for `cleaning.show` in the UI, with the floor plan's picture, and then for it and Last run to be one timeline ("the single timeline"), which is Activity's only panel. `POST /api/run` sends it and needs no `diagnostics`.
- It is a `quiet` call (`Session.call`): no event, and its answer on the console only at DEBUG whatever the code, as a page asks again and again. No answer at all is still a WARNING.
- What a real robot gave, which shapes the panel: a paused run stays `in_progress` with `paused` unmoved, so the pause is read from the robot's own state; `paused` is counted once the run is resumed; `start` of the run and of its zone then moved (from 11:19:18 to 11:22:13 with 132 s of pause, which fits the time of the resume), so no duration is worked out; `area` is 0 until a zone is done; between two zones (30 s) one is `done` and the next `not_started`; the run's `end` is set when the last zone is done, and the session is still there while the robot docks.
- A run on no floor plan (`non_persistent`, `floorplan_uuid`, `track_uuid` and `track_name` `null`) that was not done was still `in_progress`, with an `end` and `area` 0, while the robot returned to base. Unless the robot is cleaning or paused, the page has it as `ended` (a minus), as the answer does not say whether it was cancelled, and leaves its size out.
- After the run its areas come from its map (`runKnown`): the newest one whose `timing.end` is not before the state's `cleaning_start`. The start is not compared, as a pause may move it in one and not the other; not checked on a real robot. While the robot is cleaning or paused no map is taken, since it uploads one at every pause. In the run looked at (no pause) both starts were the same second and the map came 1 s after docking. Without such a map there are the steps alone.
- The first zone's `start` was that of the run, before the robot had left its base, so an area is shown from `active_cleaning_session` (else `undocking`) where its own start is earlier.
- Not shown: `pickup_count` (0 in this robot's maps), how long an area took (its start moves), and the no-go lines, as the answer does not say whether they are minded.

### Floor plans (`commands.floorplan`, `Web._floorplan`)

- Promote, update (replace) and demote (user). `update` keeps the zones (user, 2026-12-27): it sends `maps.promote_floorplan` with `old_rank_uuid`, never `maps.update_floorplan`, which deletes every zone (6.3). That promotion drops the no-go lines it is not given, so the server draws the old floor plan's again on the new map and sends them as a new track (a new UUID, my caution: the order in which a robot drops the old and adds the new is not given). Lines that do not fit on the new map are a 400. Zones and lines keep their cells: on the user's maps the base of a run on a floor plan was up to about 0.2 m from where that plan has it, and that of other runs about 0.5 m, so the page's question warns where the map's run was not on the floor plan replaced. The server sends back a map the robot uploaded: its `rank_uuid`, both binaries as uploaded, and of `robot.base` only `x`, `y`, `dir` (a robot refuses extra keys). `date_created` is the map's `timing.end` (my choice: 6.3 asks only for a valid UTC timestamp); one not `YYYY-MM-DDTHH:MM:SSZ` is refused (`_ended`). A promotion has `nogo_track` `null` and `cleaning_tracks` `[]`, as a robot's own (6.3).
- A robot changes its schedule with its floor plans (6.3's table): the page reads it again after each accepted or unsure change.
- Choices: `promote` names no `old_rank_uuid`, `update` always does; UUIDs must be 8-4-4-4-12 hex (a robot deletes by it); binaries strict Base64; a floor plan is not put in its own place. A map's run need not be complete.
- A real robot gave base `{"x":2147483647,"y":2147483647,"dir":0.0}` for maps whose `persistent_rank_uuid` was `null`: the spec's mark of an unplaced base, passed on as given. A map's `persistent_rank_uuid` is the `rank_id` of the floor plan its run was on.
- No ability lists a robot's floor plans; `floorplans` is all the server knows, and one from the maker's cloud is not in it, so `demote` and `old_rank_uuid` are not held to it. A row not written after a 200 is a 503 saying the robot accepted; asking again fixes it.

### Zones and no-go lines (`commands.track`, `Web._track`)

- The user asked for zones and no-go lines drawn on a floor plan's picture. Spec 6.3: `maps.save_track` creates or replaces tracks, `maps.delete_track` drops them; a zone is a `cleaning` track with `track_name` and `cleaning_mode`, no-go lines a `no-go` track. All of a floor plan's lines are one track (my reading of the single `nogo_track`), replaced whole; each zone is its own. A run names a zone as `track_id`; `nogo_enabled` says whether it minds the lines.
- Track file (spec 6.3.1): the floor plan's `real_binary` header (origin, resolution, `alignment`) with maxval 65535; the `rank_binary` must be the same size (`_grid`); a 16-bit little-endian binary PGM, a marked cell 1024 (`_MARKED`), others 0; zlib, Base64. The floor plan's own binaries must be 8-bit with maxval 129–255. A real robot accepted an 8-bit maxval-255 zone and then failed the start with `pm_load_fail`: a track's maxval must be 32769–65536. 1024 is given for a zone and only suggested for no-go lines (unverified).
- `alignment` is recorded, not applied: 90–97% of cleaned `real_binary` cells lie on clear floor of the `rank_binary` on five real maps, so a cell on the page is that cell of either.
- Saving a zone may overwrite the mode of its scheduled runs (6.3). So for a zone that is changed `_track` reads the schedule first, saves, reads it again and puts back what was lost (`commands.restored`): a run that had the zone's old mode follows it to the new one, any other keeps its own (my reading). The robot goes by the mode of one run, which one unsaid, and changes all or none, so a run it left behind is moved too. Each side has `_SCHEDULE_TIMEOUT`; a failure costs only `modes_kept: false` in the answer, which the page tells of.
- A 500 to a save or a delete may follow a change made, in whole or in part (6.3), and no ability reads tracks back. The database then keeps what it had, the runs of a changed zone get the modes they had, and the page says to try again and reads the schedule anew. A new zone the robot did not accept, or accepted with nothing written, may be on it unknown to the server, so the next zone added to that floor plan has its UUID and replaces it (`_unsure_zones`, in memory only: a restart, or a replaced floor plan, leaves such a zone on the robot).
- A 422 to a delete, which names one track, says the robot does not have it (6.3), so its row goes as after a 200 and the page says so.
- A robot stores a track unread and loads it only for a run using it, so a bad track fails only those runs; deleting it fixes them. `_pgm` inflates only the header (`_HEADER_MAX`) and refuses over `_CELLS_MAX` cells.
- A zone is any simple polygon (user): 3 to `CORNERS_MAX` (100) corners at points where cells meet, covering every cell it touches (`_covered`, exact integer arithmetic). `_corners` refuses repeated corners and sides touching except at shared corners, which keeps a zone one area (my caution: the spec says only that a zone needs usable cells of cleanable floor inside, 6.3.1, and nothing of several areas). A zone stored as a rectangle `[l, t, r, b]` before polygons is read as one (`polygonOf`), saved as a polygon once changed.
- Lines are Bresenham's, marking the corner cells of diagonal steps too (`_drawn`), so nothing slips through diagonally.
- Limits (mine): a zone name 1 to `ZONE_NAME_MAX` (32) characters; 1 to `LINES_MAX` (100) lines, none of zero length; at most `ZONES_MAX` (6) zones per floor plan, as many as the page has colours (user: a fixed palette), enforced for new zones only.
- `_track` 404s a floor plan not in `floorplans` or whose map is gone, and a zone `track_uuid` not in `tracks`. New zones get a v4 UUID; lines reuse the floor plan's no-go track UUID where there is one. `delete` is not held to the table.

### Deleting a robot (`Server.delete`, `Web._delete`)

- The user asked to delete a robot with all its data "from db and filesystem": its rows, its log files and its key file under `keys` (my reading; it keeps a deleted robot out when logins are verified). 404 for a robot without a `robots` row.
- Order, chosen for what a failure leaves: the key file and in-memory key first (an `OSError`, e.g. on a read-only mount, is a 503 with nothing touched, and the robot can no longer log in); then close every session of the robot and await their tasks, found in `_running` (from handshake to end of `run`, since a replaced session has already left `sessions` but still writes its `disconnect`); last, its log files and then `Store.delete`. If either fails, the 503 leaves the robot listed and asking again finishes. Without `keys` a deleted robot logs in again as new.

### Binding a robot (`/api/setup`, `static/` helpers)

- The user asked for "Bind a robot" (link icon) on the list, pointing a robot at this server; the first paragraph of the bind page is the user's wording.
- The user put four helpers in `static/`: `webusb-transport.js`, `mtp-client.js`, `mtp-fs.js` (the file system over MTP) and `neato-config.js` (`setOrbitalHosts`, `setVendorHost`, `uploadCert`, and `reconfigureNeato` doing all three). Everything happens in the browser over USB.
- `GET /api/setup` gives `public_address` and the text of `ca.crt` beside the certificate (`_ca`, read afresh; never `ca.key`). Both are public, so it is a plain GET.
- An empty `public_address` is detected at startup (user) by `local_address`: the listening address unless loopback; for a wildcard, the source address for a UDP "connect" to 192.0.2.1 (sends nothing). IPv4 only, may be wrong with several networks, a VPN, or a container with its own network (README says to set it with Docker Desktop). `Web` reports `Config`'s value, so web tests see no detected address.
- `mtp-fs.js` may be missing from a checkout, so the page imports the helpers dynamically only when the bind page opens (`loadHelpers`): the rest of the UI works without it, and the device prompt stays the first `await` of the press, as WebUSB's user-gesture rule needs.
- Flow: `WebUSBTransport.open` → `MtpClient.openSession` → `new MtpFileSystem(client)` (its `log` set to the page's) → `setOrbitalHosts`, `setVendorHost`, `uploadCert`, one call per step so the page knows which is under way; a result not `ok` fails the run. Without an `onConfirm` every write aborts, so `onConfirm` approves all, the press of Configure robot being the consent; no `onBackup`, so originals are kept in memory only. The `MtpFileSystem` line follows `neato-config.js`'s documented contract, `mtp-fs.js` being unread: it is the line to fix if the exports differ.
- The certificate is installed on every robot (user); without `ca.crt` that step is skipped and said.

### Home Assistant (`mqtt.py`)

- The user chose MQTT discovery with aiomqtt and, for a first version, the vacuum, its sensors, zones as rooms and alerts as events; not the map picture or settings.
- `_serve` makes an `Mqtt` when `mqtt_host` is set. One broker connection in its own task (`_run`), retried every `_RETRY` s; the failure reason is logged once until it changes. Nothing of it ends the server.
- Publishing derives from the database: `Store.watch` → `_changed` → `_update` builds each retained message (`_wanted`) and publishes those differing from `_sent`, so a heartbeat publishes nothing. A deleted robot's retained messages are cleared. On each connection and on Home Assistant's `online` birth, all robots are republished with `_sent` reset. A robot deleted while the server was down is not cleared (a gap).
- Topics under `mqtt_topic` (`deorbit`): `status` (online/offline, also the will); per robot under `_node` (vendor and serial sanitised plus a hash, so two robots cannot collide): `availability`, `vacuum` (`state`, `fan_speed`, `segments`), `state` (`battery`, `charging`, `docked`, `errors`, `connected`), unretained `alert` and `notification`. Commands come on `command`, `fan_speed` and `clean_segments`. QoS 1 for retained messages and events.
- One device per robot at `<prefix>/device/deorbit_<node>/config`: the vacuum, sensors Battery, Charging, Docked, Errors, Connected, events Alert and Notification; `availability_mode: all` except Connected. Manufacturer Neato for vendor `n`, Vorwerk for `1` and `2` (spec section 2); software version is the firmware of its last connection since startup, else the one in `identities`. Serial number is the robot serial once known, else the board serial; `model` and `model_id` are what it tells (`D10`, `N212`).
- Vacuum activity: `error`, `paused`; `cleaning` for busy cleaning or `cleaning_standby`; `returning` for busy docking; else `docked` or `idle`. Errors text cut to 255 characters.
- `start` resumes when the last state says it can, else starts on no floor plan in the fan speed's mode (`eco` until set, kept in memory only). `stop` is cancel, `locate` find me. Each runs as a task in `_calls`. Retained commands are ignored, as they would rerun at every connection.
- Segments are the zones in `tracks`, by `track_uuid`, named with their floor plan in brackets where there are several (written in the `timezone` setting's zone). `clean_segments` sends one `cleaning.start` of one run per zone, in the fan speed Home Assistant set, else each in its own mode (user), minding no-go lines only with `mqtt_nogo_lines` (user: a setting, off by default) and where there are some. A line may bar the way from the base: a real robot, started on such a zone with the lines on, stood before its base with the brush running and raised nothing but `recovering_location`. Refused: non-list or non-string segments, unknown zones, zones of several floor plans, a robot not docked.
- Alerts and notifications come from the event log after `Store.last_event` at connection, so nothing older is told. `_seen`, the last one looked at, is lowered in `_changed` to the last there is, or the alerts of a robot that was deleted and came back would be passed over; `_tell` sets it before it publishes, so a deletion meanwhile is not undone. `robots.error_codes` of severity `warning`, `error` or `critical` → Alert; `robots.notify` → Notification typed by its `message_code` where spec 7.1 lists it, else `other` (event types must be declared in advance).
- `Mqtt.status` (`connected`, `error`) is the broker connection only; Home Assistant's birth and will are not retained by default, so its own presence is unknown.
- `_connected` runs publishing and receiving as two tasks and cancels both when either ends, so the ending error reaches `_run` unwrapped (a `TaskGroup` would group it). `stop` re-cancels every `_STOP_TIMEOUT` because aiomqtt's exit can wait 10 s and replace the cancellation with an `MqttError`.

## Web page (`static/`)

### Conventions

- Plain JavaScript polling the API. A view is redrawn whole when its data changes, so anything a redraw must not undo (open rows, the tab, drafts) lives on the view object. The view keeps the last answer (`body`) so `drawRobot` can redraw for view-state changes; `refresh` drops a poll sent before a change.
- Lookups by robot-chosen names use a `Map`, not a plain object (a service named `constructor`).
- Everything a robot sent reaches the DOM as text nodes. The CSP forbids inline script, inline style and `data:` images: no `style` attributes in `index.html`; set `element.style`.
- `draw` does nothing while text is selected (`selecting`), an `input`/`select` has focus (`entering`) or a map is dragged (`dragging`), since a new page would take the canvas out. So a handler whose result must show clears the selection and moves focus to a button before drawing. The bind page is the exception (`drawBind`).
- A held-back button uses `aria-disabled` (keeps focus) with the reason in `title`, never `disabled`. `robotButton` is the shared button for a call to a connected robot.
- Must match the server, each checked by a test: `COMMANDS`, `COMMAND_TIMEOUT_MS` (longer than `_COMMAND_TIMEOUT`), `TRACK_TIMEOUT_MS` (longer than that and twice `_SCHEDULE_TIMEOUT`), `EVENTS_MAX`, `MAPS_MAX`, `LOGS_MAX`, `LOG_TYPES`, `NAME_MAX`, `DAYS`, `MODES`, `NAVIGATION_MODES`, `SETTINGS` and `QUERIES` (in order), `ZONES_MAX`.
- Shared styles are custom properties on `:root` in `app.css` (`--radius*`, `--control`, `--control-sm`, `--text-*`); rules use them, not numbers of their own. Buttons share one base and differ by colour: `.command` primary, `.button` secondary, `.button.tool` an icon, `.button.danger`. A panel's `h2` is sentence case; uppercase labels are for `h3` and table columns.
- The page asks for 25 events, 10 maps and 25 log files, that many more each time older ones are shown.
- No automated tests for the page: it is checked in a browser against a database of robots in several states. `map.js` touches no document and runs under Node, which is how it was checked against real maps.

### Look and behaviour the user decided

- Bootstrap-v6-like components, asked for by name: a switch (`yesNo`) for every yes/no field; a button group (`oneOf`) for a zone's mode; a toast for every operation result; a popover for every confirmation, rename and zone edit; a vertical stepper on the bind page. The switch knob is a `radial-gradient`, since the CSP keeps out Bootstrap's SVG.
- Colour scheme: Light, Dark, Auto (default) at the top right, kept in `localStorage` as `deorbit-theme`. `theme.js`, the one classic head script, sets `data-scheme` before first paint; the stylesheet is dark on `:root`, light on `[data-scheme="light"]`. Map canvases repaint in the other `PALETTES` on change.
- The bar: the name (link to the list), All robots after it with no arrow on every page but the list, the server's live indicator, the Home Assistant indicator (only with MQTT set; green without the beat when connected, red after a failed try), the scheme switch last.
- The list: a card per robot with the name alone, an arrow to its page, and its pills; Bind a robot in the heading, disabled without WebUSB.
- A robot's page: a top block of the name (with Info, Rename, Delete as icons alone at its right), the pills and the commands, then the tabs: Activity (the run under way, else the last one, alone), Schedule, Maps, Settings, Events, Logs (added with the log files, its place mine), Debug (user: one panel, Raw data, a button for the last state, shown first, and one per question to the robot, named as its ability (user), over what the pressed one gave: the state whole with when it was received, or the answer with its code and time taken; Copy). Logs and Debug are there only with `diagnostics` on. The tab is not in the address. No explanations over tables.
- A robot is called by its name, else its serial; the address stays vendor and serial. Info opens the Robot popover: vendor, model (`D10 (N212)`), serial (the robot's own), board serial (in capitals), firmware (the login's, else the last one kept), base type, and the cleaning centre's facts only for `base_type` `cleaning_center`.
- Pills, in order, on the card and the top block: presence (Offline with when last heard; on the robot page a button opening the Connection popover), state (tone and icon per state in `STATES`/`ACTIONS`, the action after a line unless `invalid`), one per error (yellow Warning for severity `warning`, red Error otherwise, the code after a line), Docked, the cleaning centre's (only for `cleaning_center`; a bag status of the text `"NULL"` is none), battery ("Battery: 90%", yellow from 40%, red from 15%, charging or quick boost after a line).
- The run, one timeline (user): "Current run", then "Last run", with the floor plan's name; Started by, Size (while it is under way of the finished areas), Duration (user; of the last run alone, by its map, as a floor plan's), Paused for; a pill when returning to base. In time order the `AUTONOMY` steps reached (those at -1 are left out; the first says whether on the base; Active cleaning session only where no areas are known), and the areas, each with its mode and navigation to the right of its name and its time, and with no size and no state pill (user). Every node has an icon; an area's is its state's (`next` an hourglass, words in the `title`) on its zone's colour (user). No start time in the heading, the timeline having it (user); so its first line has the date where that is not today. Hollow and with no time: areas not started and, while under way, the docking to come.
- Its picture: under way, the floor plan's with the zone being cleaned filled, those done faint with a ✓, those to come outlined, and of the map only floor, walls and base, as its own run's cleaned cells and robot would pass for this one's; afterwards the run's own map, whole.
- Times: `dated`, written by hand as `01.01.2000 12:30` (not locale), in events, maps and a map's start; `moment` (`when` then `dated`) in the Connection popover; `when` ("5 min ago") elsewhere; every time has `fullTime` as its `title`.
- Tables (`table`): one design with column names for events, maps and schedule. A row opens on a press anywhere but its buttons, with no arrow; its buttons are icons in a last column. In the table of log files one row is open at a time, and a row that opens is scrolled to the top of the window, under the bar (user), or as far as the page goes; the journal box is as high as that leaves (mine).
- Toasts: bottom right, newest lowest; success fades after `TOAST_MS`, failure stays until closed; one per key (`report`). The server out of reach is a single toast. A changed page version is a toast with Reload.
- Popovers: a confirmation has a heading naming the act, the question, Keep (focused) and the danger answer.
- Events: no explanation; `robots.error_codes` yellow Warning for `warning`, red Error for `error`/`critical`; an Answer green for a code 200–299, red otherwise.
- Maps tab: floor plans first, each a block with the picture left and zones and lines right, headed "Floor plan · <name>" with Size and Duration; then Other maps, the table of the rest, newest first, without a floor plan column. Map row: Name (else start time), Status (run state pill with icons from `RUN_STATES`), Size, Duration; opened, the facts (start, end, paused for, started by, complete, mode and navigation, or one line per run for several), the picture to the right, Promote and Replace as labelled buttons; no `rank_uuid` lines. Rename and Delete are a row's icons; Demote and Rename are buttons in a floor plan's block.
- A map is called by its name, else its start time, everywhere it is referred to (row, floor plan heading, schedule, Start menu, questions, toasts, upload events). Deleting a map removes it from this server only; a floor plan's map has no Delete.
- The map viewer: 4:3, half the width of its row or block (whole on a narrow screen), the same on Maps and in the schedule form; Zoom in, Zoom out, and Move the map pressed at first; no wheel or pinch zoom.
- Zones: each a colour of a fixed palette of `ZONES_MAX` tied to its index among its floor plan's zones; any polygon; edited in popovers that stay open while drawing on the map. Lines' popover has Undo and Clear with icons.
- Start is a split button: Start sends no `runs`; its arrow opens a menu choosing areas with "same UI and logic" as the schedule form (`areaRows`). The No-go lines switch is always there, disabled without a floor plan or when not docked. Opening focuses no field. Find me (a speaker) follows Return to base.
- The areas of a start and of an event (`areaRows`): one line each under the column headings Area, Mode, Navigation and No-go (user), with no label before a line; the no-go lines a bare switch, a ✕ at the end of each line after the first, and Add area a labelled button under them. Where they have less than 380px an area takes a line with its ✕ and its controls the next, the switch then named beside it (mine).
- Schedule: columns Time, Days (Mon to Sun), Area, Days and Area as wide as their contents (`table(..., fit)`); Area is the floor plan, then after a colon its zones, `Home: Kitchen · Hall`, or the floor plan alone, with no run settings (user); in the event's form a run's settings in brackets after its area, `Kitchen (eco · gentle · no-go lines)`. Turn off/on, Edit, Delete at the row's end; Add and Refresh beside the heading. A row opens on the event's form, edited in place; Edit focuses no field. Beside the form the floor plan's picture, showing only what the event uses. Floor plan and zone are one field, Area. Several zones per event, each with its own mode, navigation and no-go lines. Choosing a zone sets the mode it is kept with. A run naming a floor plan not in `floorplans` is marked ⚠.
- Words: a zone is drawn on a floor plan and named; an area is what a run cleans (none, a floor plan or a zone); Size is square metres.
- Settings: one always-open form with Save and Refresh, no Cancel; languages shown by `Intl.DisplayNames` name and code.
- Binding: a page of its own, `#/bind`: the user's paragraph; Configuration (an editable address prefilled with the detected one, Configure robot); Progress, steps "Update server name resolution", "Update Tron server configuration", "Install server certificate"; Debug log, collapsed, with Copy, opening on a failure.

### Behaviour that is not obvious from a glance

- After a command the robot accepted, the buttons stay held until its next status (`awaiting`): the answer's `sent` and the state's `state_at`, both server times, compared as text. A real robot sent that status 20–110 ms after each answer, so the page polls every `EAGER_POLL_MS` for up to `EAGER_FOR_MS`. A failed command and Find me hold nothing; leaving the page ends a hold.
- Pictures are kept in the view's `drawings` by map `id` and moved into each redrawn page, so a map is fetched and inflated once and keeps its zoom and pan. `forgetMaps` drops pictures of maps no longer listed, as a deleted map's `id` may return.
- The schedule is read once per connection the page sees, after each accepted change (the answer carries no new `id`), after an accepted change or deletion of a zone an event uses and after any change of a floor plan (the robot updates the events, 6.3), which also shuts a form open on an event. Setting `schedule.asked` to `null` has the next poll read it. An answer in `UNSURE` (none, 502, 503, 504) counts as a change that may have been made. Settings are read only once their tab is shown, then once per connection.
- The run under way is asked for only while Activity is on screen and the robot is paused, in error, or busy cleaning or docking (`running`): every `RUN_POLL_MS`, and at the next poll when its connection, state or action changed (`runDue`). It makes no toast. Any code but 200 is no run, and the panel goes; without an answer the last one stays.
- A bind run outlives its page (`binding`): a bind page opened meanwhile shows it, no second run starts, and `beforeunload` is refused while it runs, since a reload would cut a robot off mid-write.
- `ipAddress` checks the bind address (IPv4 without leading zeros, which a resolver may read as octal, or IPv6), as it goes into the hosts file as typed.
- Zone colours were chosen in OKLab per the dataviz skill: six hues (lime, orchid, rust, violet, pink, teal), at least 15.5 apart and 15 from every map colour; no seventh fit without two near-identical under colour-blindness.

### Map binaries (`map.js`)

The spec says only "compressed PGM"; the rest is read off a real robot's (1.7.0) uploads. zlib data inflating to a binary PGM (`P5`) of 2000 × 2000 one-byte cells, the header ending in a single `\r` and carrying `# Neato metadata: origin_x=-40000 origin_y=-40000 resolution=40 alignment=0.000000` in millimetres (80 m square, 0,0 in the middle). The first row is the far end of the y axis. `rank_binary`: 128 unexplored, 0 clear floor, 255 wall, values between. `real_binary`: 3 and 4 cleaned (59 cells at 40 mm made that run's `stats.area` 0.0944 m²), 6 a square of 256 cells around where the robot has been, 0 the rest; other values are named under the picture. `robot.pos` and `base` are in the same millimetres; `dir` is degrees anticlockwise from the x axis. Both samples were short runs. `readBinary` stops at `INFLATED_MAX` and `paint` refuses over `PIXELS_MAX`.

## Protocol constraints that are easy to break

- Never send an `event` to the robot — only `request` and `response`. An event makes it drop the connection.
- `robots.notify` arrives as a `request` but must not be answered. `peer.state` and `robots.error_codes` are events and are not answered either.
- A frame's header and payload go out in one write (`encode_frame` joins them), and writes must not interleave (`Session._send` holds a lock).
- The robot disconnects after 70 s without a frame and its requests time out after 30 s, so handlers reply promptly. Slow I/O could not run inline in the receive loop.
- The login response has no `type` or `id`; a non-200 `code` makes the robot disconnect and retry.

## HTTP API

What `web.py` answers besides `static/`, all JSON. The README does not mention it.

| `GET` | Content |
| --- | --- |
| `/api/robots` | every robot without its `state_json` |
| `/api/robot?vendor=V&serial=S` | `robot` with `state_json`; latest 25 `events`, 10 `maps` and 25 `logs`, newest first, or `events=N` (≤ 1000), `maps=N` (≤ 100) and `logs=N` (≤ 1000), with `more`/`more_maps`/`more_logs`; all `floorplans`, last accepted first; `floorplan_maps`, older maps those were made of (empty when `more_maps` is false); the `tracks`; `map_names` (`rank_uuid`, `name`); or 404 |
| `/api/map?vendor=V&serial=S&id=N` | one map whole as `map`, or 404 |
| `/api/log?vendor=V&serial=S&log_id=L` | the log file itself, as an attachment, or 404 |
| `/api/journal?vendor=V&serial=S&log_id=L` | the last 200 `entries` of a log file that is a systemd journal, oldest first (`at`, `priority`, `source`, `unit`, `pid`, `message`), with `before` (`null` at the start of the file), `total` and `unread`; `before=N` goes on from there, `priority=0`–`7` gives those at least that urgent, `search=TEXT` those with the text in message, source or unit; 400 for a file that is no such journal, 404, 503 |
| `/api/setup` | `address` (`public_address`, empty for none) and `ca` (text of `ca.crt` or `null`) |

`/api/robots` and `/api/robot` also give `now`, `version`, and `home_assistant`: `null` without `mqtt_host`, else `connected` and `error`. `/api/robot` gives `diagnostics` too: with it `false`, `logs` is empty and `/api/ask`, `/api/logs`, `/api/log`, `/api/log_delete` and `/api/journal` are 404.

A robot is its `robots` columns, its `name` or `null`, what `info.robot` gave (`robot_serial`, `firmware`) with the `model` and `model_code` read from it, each `null` when not known, the fields below, and `session`: `null` or `address`, `firmware`, `since`. Booleans are 1/0, objects and arrays JSON text, a missing field `null`.

| Field | Where in the state |
| --- | --- |
| `state`, `action`, `errors` | the fields of those names; `errors` is `null` when it reports none |
| `can_start`, `can_cancel`, `can_pause`, `can_resume`, `can_return_to_base` | `available_commands` |
| `is_charging`, `is_docked`, `charge`, `base_type`, `is_quickboost`, `quickboost_estimate` | `details` |
| `base_error`, `bag_status`, `is_extracting` | `cleaning_center` |
| `autonomy_states` | `autonomy_states`, whole |
| `autonomy_started_on_base` | its `started_on_base` |
| `autonomy_cleaning_start`, `autonomy_undocking`, `autonomy_active_cleaning_session`, `autonomy_docking_for_suspended`, `autonomy_docking_successful_suspended`, `autonomy_suspended_charging_start`, `autonomy_undocking_after_suspended`, `autonomy_active_cleaning_after_suspended`, `autonomy_docking`, `autonomy_docking_verify_base`, `autonomy_docking_successful` | its other fields: Unix seconds by the robot's clock, -1 for not reached |

Every `POST` names the robot as `vendor=V&serial=S`, has no body and needs a matching `Origin`:

```sh
curl -X POST -H 'Origin: http://localhost:8080' 'http://localhost:8080/api/command?vendor=n&serial=SERIAL&command=pause'
curl -X POST -G -H 'Origin: http://localhost:8080' 'http://localhost:8080/api/track?vendor=n&serial=SERIAL&action=zone&rank_uuid=414fb561-91a7-4a95-8fc7-200169d2d5af' \
  --data-urlencode 'zone={"name":"Kitchen","cleaning_mode":"eco","polygon":[[980,1010],[1061,1010],[1061,1040],[1020,1040],[1020,1076],[980,1076]]}'
```

| `POST` | Parameters | Invokes |
| --- | --- | --- |
| `/api/command` | `command`: `start`, `pause`, `resume`, `cancel`, `return_to_base` or `find_me`; a start may add `runs=JSON` | the ability of `COMMANDS` |
| `/api/schedule` | `action=show`; `add` with `event=JSON` without `id`; `update` with `event` with its `id`; `delete` with `id=N` | `scheduling.*` |
| `/api/settings` | `action=robot_language`, `cleaning_options` or `ota_updates` to read; `set_<name>` with `value=JSON` | `settings.*` |
| `/api/ask` | `ability=state.show`, `cleaning.show`, `info.abilities`, `info.wifi` or `ota_update.show` | that ability |
| `/api/run` | — | `cleaning.show`, with no event logged |
| `/api/floorplan` | `action=promote` with `map=N`; `update` with `map=N`, `old_rank_uuid=U`; `demote` with `rank_uuid=U` | `maps.promote_floorplan` for the first two, `maps.demote_floorplan` |
| `/api/track` | `action=zone` with `rank_uuid=U`, `zone=JSON`, and `track_uuid=T` to change one; `nogo` with `rank_uuid=U`, `lines=JSON`; `delete` with `track_uuid=T` | `maps.save_track`, `maps.delete_track` |
| `/api/logs` | `from=D`, `to=D` (`YYYY-MM-DD`, both included), `type=all`, `robot` or `system` | `logs.request_upload` |
| `/api/log_delete` | `log_id=L`, or `all=1` | nothing: deletes log files from the server |
| `/api/name` | `name=NAME` | nothing: names the robot |
| `/api/map_name` | `id=N`, `name=NAME` | nothing: names the map |
| `/api/map_delete` | `id=N` | nothing: deletes the map and its name |
| `/api/delete` | — | deletes the robot |

Calls to a robot answer 200 when it answers, with `ability`, the robot's `code` and `body`, `sent`, `took` (milliseconds until the robot answered), and for a changed zone the robot accepted `modes_kept` (whether its scheduled runs are known to have their modes; also after the robot's 500); otherwise an `error` with 400 (request refused, saying why), 403 (another site), 409 (not connected), 504 (no answer in 10 s), 502 (connection ended first). `/api/floorplan` and `/api/track` add 404 (map, floor plan or zone not in the database) and 503 (robot accepted, database not written; resend). Names: 200 with `name` as kept (`null` for none), 400 (over 64 characters or a control character), 404, 503. `/api/map_delete`: 200 `{}`, 404, 409 (a floor plan's map, or one being made one), 503. `/api/delete`: 200 `{}`, 404, 503 (still listed; resend). `/api/logs` adds 409 for a server robots cannot upload to. `/api/log_delete`: 200 `{}`, 400, 404, 503.

A log file is its `logs` row with a `state`: `received`, `failed` (`error` says why), `waiting` (its URL is still good) or `missing`. `PUT /logs/<token>` is for robots alone: 200, 400 (broke off), 404 (no such URL, or too old), 409 (being sent already), 411, 413, 500.

- A run: `settings` (`mode` `eco`/`turbo`/`auto`/`max`, `navigation_mode` `normal`/`gentle`) and `map`: `null`, or `rank_id`, `track_id` (`null` for the whole floor plan) and `nogo_enabled`.
- An event: `enabled`; `days`, one or more of `mon`–`sun`; `time` `00:00`–`23:59`; `command` with `ability` `cleaning.start` and `runs` of one floor plan; `id` a string of digits, given by the robot.
- Settings read as `language`, `available_languages` (and from some robots `gender`); `force_floorplan`; `auto`; and are set by `{"language": L}`, `{"force_floorplan": B}`, `{"auto": B}`, answered `{}`.
- A floor plan's map needs a `timing.end` written `YYYY-MM-DDTHH:MM:SSZ`. `U` must be a UUID but need not be in `floorplans`.
- Zones and lines are in cells of the floor plan's `rank_binary` from its top left. A `polygon` is 3–100 corners `[x, y]` where cells meet; the cell rectangle `[x0, y0]`–`[x1, y1]` is `[[x0, y0], [x1 + 1, y0], [x1 + 1, y1 + 1], [x0, y1 + 1]]`. `name` 1–32 characters; `lines` 1–100 of `[x0, y0, x1, y1]`; a seventh zone is a 400.

## Database

Created with its directory at first start. Times are UTC like `2026-10-08T13:55:37.511Z`.

| Table | Columns |
| --- | --- |
| `robots` | `vendor`, `serial` (lowercase, as logged `[<vendor>/<board serial>]`); `heartbeat_at`; `state_at`, `state_json` (last state, whole) |
| `names` | `vendor`, `serial`, `name` |
| `map_names` | `vendor`, `serial`, `map_id`, `name` |
| `identities` | `vendor`, `serial`; `robot_serial`, `firmware`: the last `info.robot` answer |
| `events` | `id` (order, reusable after a delete); `at`; `vendor`, `serial`; `kind` (`login`, `disconnect`, `call`, or `request`/`event`/`response`); `service`; `body_json`: a login's `address`, `firmware`, `verified`; a disconnect's `reason`; a call's sent body with `ability`; a response's `ability`, `code`, `body` |
| `maps` | `id` (arrival order, reusable after a delete); `at`; `vendor`, `serial`; `map_json`, the `maps.create` body whole with Base64 binaries |
| `floorplans` | `vendor`, `serial`, `rank_uuid`, `map_id`, `at` (accepted); only what this server gave |
| `tracks` | `vendor`, `serial`, `track_uuid`, `rank_uuid`, `type` (`cleaning` or `no-go`), `name`, `mode` (`NULL` for no-go), `shape_json` (`[[x, y], ...]`, an old zone's `[l, t, r, b]`, or lines `[[x, y, x, y], ...]`), `at` |
| `logs` | `vendor`, `serial`, `log_id`; `at` (listed); `path`, `type`, `modified` as the robot listed it; `size` (listed, then as it arrived); `received_at`; `error`. The files are in `data/deorbit.logs/<log_id>.log` |

Signatures and binaries in events are replaced by their length, like `<2048 chars>`. The file can be queried while the server runs (`->>` needs SQLite 3.38+):

```sh
sqlite3 data/deorbit.db "SELECT serial, state_json ->> '$.state', state_json ->> '$.details.charge', state_at FROM robots"
sqlite3 data/deorbit.db "SELECT map_json ->> '$.map.rank_binary' FROM maps WHERE id = 1" | base64 -d | python3 -c "import sys, zlib; sys.stdout.buffer.write(zlib.decompress(sys.stdin.buffer.read()))" > rank.pgm
```

## Tests

- `test_server.py` is end-to-end: a scripted `Robot` talks to a real `Server` over TLS on an ephemeral port, certificates and a robot key generated once per class. `ServerTestCase.start(**overrides)` takes `Config` overrides (e.g. short `heartbeat_interval`, `idle_timeout`); `login()` returns the wire-side `Robot` and server-side `Session`. Each test has its own database file. `start` silences `Session._identify` unless the class sets `IDENTIFY`, as `IdentityTests` does, so that `info.robot` is not the first thing every scripted robot is sent. `ConsoleTests` checks log lines through `assertLogs`.
- `test_config.py` calls `main()` through a helper that patches out `_serve`, `logging.basicConfig` and `local_address`; `LocalAddressTests` tests the latter with a mocked socket.
- `test_journal.py` reads journals it writes itself, whole, cut off and damaged.
- `test_store.py` drives a `Store` directly and checks the file through a second connection.
- `test_web.py` runs `Web` beside the `Server` and speaks raw HTTP, so it can send malformed requests and choose `Host` and `Origin`; `api()` fails on JSON a browser would refuse. Tests where the robot answers rely on in-order handling to show a refused request sent it nothing. A file that refuses writes is made with a trigger through a second connection. Tests that delete a robot use `registry()`, a copy of the shared key directory.
- `test_mqtt.py` connects an `Mqtt` to the test's own `Broker`, MQTT 3.1.1 as far as aiomqtt uses it, able to act as Home Assistant and drop connections, so no Mosquitto is needed.

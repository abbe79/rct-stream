# CLAUDE.md

Guidance for Claude Code (and other agents) working in this repository.

## Project

`rct_stream` is a Home Assistant custom integration for RCT Power inverters, installed via HACS.
It keeps one persistent TCP connection to the inverter and uses every response in the stream
(push based, `local_push`), unlike the core "RCT Power" integration which polls.

- `custom_components/rct_stream/`: the integration
  - `protocol.py`: stream parser and frame builder on top of `rctclient`
  - `client.py`: connection, reconnect, request scheduling (max ages, backoff, keepalive), setup probe
  - `hub.py`: per config entry; dispatches values to entities, foreign inverter and plant detection,
    repair issues
  - `sensor.py`, `binary_sensor.py`, `entity.py`: entity descriptions and base entity
  - `faults.py`, `device.py`, `diagnostics.py`, `config_flow.py`
  - `strings.json`, `translations/en.json`, `translations/de.json`: keep all three in sync
- `tests/`: pytest with `pytest-homeassistant-custom-component`; `fake_inverter.py` is a TCP fake
- `tools/rct_tool.py`: record, replay and analyse raw streams without Home Assistant

## Commands

```bash
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

CI (`.github/workflows/ci.yml`) runs these plus `hassfest` and the HACS validation.

## Workflow

- Never commit to `main` directly. `main` is protected: changes go through a branch and a pull
  request, and CI (`tests`, `hassfest`, `hacs`) must pass before merging.
- Branch names: `fix/...`, `feat/...`, `docs/...`, `chore/...`.
- PRs are merged with **rebase** (linear history, one commit per logical change); squash only for a PR
  with messy intermediate commits. Merge commits are disabled, merged branches are deleted
  automatically.
- Every behaviour change comes with a test. Run tests and ruff before pushing.
- Code, comments, docs, commit messages and PRs are in English. User-facing strings also get a
  German translation in `translations/de.json`.
- `rctclient` version: keep `pyproject.toml` and `manifest.json` in sync.

## Inverter safety

The integration talks to a real inverter of the user. Be conservative:

- Only READ requests. Never send WRITE commands unless explicitly asked for a specific change,
  and then only volatile values. The only writable objects are listed in `protocol.WRITABLE_OBJECTS`
  (behind the option "allow write access", off by default); `write_frame` refuses every other object.
- One exception: the event log can only be queried with a WRITE of a timestamp to
  `logger.error_log_time_stamp` (`protocol.event_log_frame`, sent only while the sensor "last event" is
  enabled). It is a query, not a setting. No other object may be added there without asking.
- Never trigger "write to flash" (`com_service` = 5), not even as an option.
- Never write `pas.period`, and do not use READ_PERIODICALLY: it stays active on the inverter for
  all clients.
- Keep the request rate low (currently about 0.6 requests per second). New sensors default to
  disabled; values that change slowly use the rare tier (`rare=True`, 10 min).
- Timestamps: `flash_rtc.time_stamp` is local time stored as if it were UTC; other timestamps such
  as `power_mng.bat_next_calib_date` are real UTC. Check each new timestamp against the RCT app.

## Privacy: never commit

This is a public repository.

- No secrets, IP addresses, host names, local paths, serial numbers or e-mail addresses.
  Tests use fake serials (e.g. `TEST000000000`) and documentation addresses (`192.0.2.x`).
- Git ignores private files on purpose; never add them: `PLAN.md` (private notes), `spec/`
  (protocol specification, copyright RCT Power), dumps and captures (contain serial numbers).
- Diagnostics must redact serial numbers (`*_sn`) and network settings (`wifi.*`, `net.*`).
- Check the diff for private data before every push.

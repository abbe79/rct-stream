# RCT Power Stream

Home Assistant integration for RCT Power inverters (Power Storage DC/AC with battery), talking
directly to the inverter over the local network (TCP port 8899).

## How it differs from the core "RCT Power" integration

- **Push instead of polling every 30 s.** The connection stays open; the inverter sends values on
  its own (`READ_PERIODICALLY`). Fast values (battery, PV, house consumption) are additionally
  read every 5 s.
- **Plays well with other clients.** The inverter sends its responses to every connected client.
  This integration uses all of them, including answers to requests of other devices (e.g. a heating
  rod controller or an EV charger), and only asks for what did not arrive anyway. It never changes
  the inverter's settings (not even `pas.period`, which is shared by all clients).
- **Writes only what changed.** Power values are rounded to 10 W and written at most every 5 s,
  energy counters are rounded to 10 Wh and ignore implausible drops to 0.
- **Faults in plain text** (work in progress) besides a problem binary sensor.

## Installation

1. HACS → three dots → *Custom repositories* → add this repository as *Integration*.
2. Install *RCT Power Stream*, restart Home Assistant.
3. *Settings → Devices & services → Add integration → RCT Power Stream*, enter the inverter's
   IP address. The name you enter becomes the device name and the prefix of the entity IDs.

## Entities

Enabled by default: battery state of charge, battery power (discharging positive), PV power and
energy per string, house consumption (power and energy), battery energy charged/discharged,
battery temperature, state of health and cycles, fault (binary) and faults (text).

Many more values (grid power and voltages, frequency, phase loads, battery voltage/current and
limits, daily counters, heat sink temperatures, raw fault bits) are available but disabled. Enable
them in the UI: the integration reloads and from then on requests those values too. Only values of
enabled entities are requested; the inverter accepts at most 64 periodic requests from all clients
together.

## Limits

The inverter handles only a few simultaneous connections; with too many clients (including the
RCT Power app) responses may get lost. The inverter closes connections on its own about every
5 minutes; the integration reconnects after 10 s.

## Development

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync                    # Python 3.14, Home Assistant test environment
uv run pytest              # tests
uv run ruff check .        # lint
uv run tools/rct_tool.py --help   # record/replay/analyse the raw stream without Home Assistant
```

Recordings (`*.dump`) contain the serial numbers of your devices: they are ignored by git, do not
publish them.

# RCT Power Stream

Home Assistant integration for RCT Power inverters (Power Storage DC/AC with battery), talking
directly to the inverter over the local network (TCP port 8899).

## How it differs from the core "RCT Power" integration

- **Push instead of polling every 30 s.** The connection stays open and every value the inverter
  sends is used, including the answers to requests of other devices (the inverter sends its
  responses to all connected clients, e.g. to a heating rod controller or an EV charger).
- **Asks only for what is missing.** A value is read actively only if nobody brought it within its
  maximum age: 5 s for battery, PV and house consumption power, 10 minutes for values that change
  over days or months (battery health and cycles, next calibration, insulation resistance), 45 s for
  everything else.
  A value the inverter does not answer (e.g. an unused PV string) is asked for ever more rarely,
  at most every 5 minutes.
- **Leaves the inverter alone.** No settings are written by default, and no periodic subscriptions
  (`READ_PERIODICALLY`) are made: the inverter keeps at most 64 of them for all clients together,
  and other devices may depend on them.
- **Writes only what changed.** Power values are rounded to 10 W and written at most every 5 s,
  energy counters are rounded to 10 Wh, ignore drops to 0 and take over a lower value only after it
  came three times in a row.
- **Faults in plain text** besides a problem binary sensor.

## Installation

1. HACS → three dots → *Custom repositories* → add this repository as *Integration*.
2. Install *RCT Power Stream*, restart Home Assistant.
3. *Settings → Devices & services → Add integration → RCT Power Stream*, enter the inverter's
   IP address. The name you enter becomes the device name and the prefix of the entity IDs.

## Entities

Enabled by default: battery state of charge, battery power (discharging positive), PV power and
energy per string, house consumption (power and energy), battery energy charged/discharged,
battery temperature, state of health and cycles, next battery calibration, operating state, fault
(binary) and fault message (text). The device shows the model derived from the serial number and the firmware version.

Many more values are available but disabled: grid power (total and per phase) and voltages, frequency,
phase loads, daily counters (PV, house, AC, grid import and feed-in), battery voltage/current and
limits, lowest/highest cell voltage and temperature, state of charge target and limits (also the island
minimum and the maintenance charge from the grid), state of charge strategy, efficiency, measured
capacity, cycles per battery module, calibration settings (interval, days in advance, early start
threshold, charge and discharge power), the voltage spread of the cells per battery module (with voltage
and temperature of all 24 cells as attributes), battery status words (raw value, with the names of the
set bits as attribute; the names are not official RCT names; 0 is shown as "Nothing reported") and
binary sensors for calibration, battery full, battery empty and balancing taken from them, insulation
resistance, heat sink temperatures, raw fault bits, the values an energy manager such as evcc sets
(power reduction, external battery target power), and island mode (binary sensor, taken from bit 0 of
`prim_sm.island_flag`; not yet verified in real island operation, so the raw value is an attribute).
Enable them in the UI: the integration reloads and from then on requests those values too. Only values
of enabled entities are requested.

**Last event** (disabled by default) shows the latest fault or reset in the inverter's event log in plain
text, with number, start and end as attributes. Changed settings, which the log holds too, are left out:
energy managers such as evcc change the minimum state of charge all the time. The protocol has no read
request for the log: while this sensor is enabled, the integration sends a write request with a time every
10 minutes, which the inverter answers with the log. It is a query and changes no setting.

### Write access (optional, off by default)

The integration changes no settings, unless you turn on **Allow write access** in the options of the
integration. Then it adds a few battery settings as number and select entities: minimum and maximum
state of charge, minimum state of charge in island mode, maintenance charge threshold and power, state
of charge strategy, the target for the strategy "constant", and a discharge power setting (see below).
Use cases: keep the battery for the evening, or stop the inverter from charging the battery to full in
the morning.

- **The discharge power setting is not a working limit as far as we know.** It is the app setting
  "Max. ins Last Batterie Entladeleistung", which the manual shows but does not explain. In a load test
  on a DC 10.0 the battery delivered more than 6 kW to the house with 3000 W set. Do not rely on it to
  protect the battery or to let load peaks come from the grid.
- Values are written to the inverter's RAM only, never to its flash. After a restart of the inverter
  its stored settings (those of the RCT Power app) apply again; the RCT Power app may also overwrite
  a value at any time.
- Every written value is checked. If the inverter still reports another one after about 10 seconds, or does
  not answer, the action fails with an error message. An automation stops there, unless the action has
  `continue_on_error: true`.
- Obvious mistakes are refused: the minimum must stay below the maximum and above the maintenance
  charge threshold. The strategy "external" cannot be chosen, the integration does not control the
  battery power.
- Nothing is written while the inverter seems to be part of a plant with several inverters.

## Limits

The inverter handles only a few simultaneous connections; with too many clients (including the
RCT Power app) responses may get lost. The inverter closes a connection over which nothing was sent
for about 5 minutes; the integration sends a read at least every 4 minutes and reconnects after 10 s
if the connection is lost anyway.

**One inverter only.** Plants with several inverters (e.g. master/slave with two DC 10.0) are not
supported. The integration takes over every response in the stream, and a response carries no sender:
if responses of a second inverter show up on the connection, values of both get mixed up. The
integration asks the inverter whether it is the master or a slave of such a plant, notices another
serial number in the stream, and shows a repair issue in Home Assistant in both cases.
If you have such a plant and can help with a recording of its traffic, please open an issue.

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

## License

MIT, see [LICENSE](LICENSE). Not affiliated with RCT Power GmbH. Protocol handling is based on
[rctclient](https://github.com/svalouch/python-rctclient).

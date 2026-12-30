"""Constants for rct_stream."""

from typing import Final

DOMAIN: Final = "rct_stream"
MANUFACTURER: Final = "RCT Power"

DEFAULT_PORT: Final = 8899
DEFAULT_NAME: Final = "RCT Power"

# Option: offer number and select entities that change a few volatile battery settings (off by default).
CONF_ALLOW_WRITE: Final = "allow_write"

CONNECT_TIMEOUT: Final = 10  # s
# The setup listens this long after the first serial number, for the rest of the device info and to notice
# serial numbers of further inverters in the stream.
PROBE_LISTEN: Final = 2  # s
# Without data for this long the connection is dropped. After half of it the client asks for the serial number,
# so a working connection stays open even if nobody asks for anything else.
READ_TIMEOUT: Final = 35  # s
# how long a write waits for the fresh values of the settings it is checked against
FRESH_READ_TIMEOUT: Final = 5  # s
# After a write the inverter may report the old value for a moment: pauses before each read that checks it.
WRITE_CHECK_PAUSES: Final = (0, 1, 2, 3, 4)  # s
# Pause before reconnecting; do not hammer the inverter with connection attempts.
RECONNECT_DELAY: Final = 10  # s
MAX_RECONNECT_DELAY: Final = 60  # s
# How often the client checks for objects that got too old (see client.RctClient).
CHECK_INTERVAL: Final = 1  # s
# The inverter closes a connection over which the client sent nothing for about 5 minutes, even while it
# keeps sending data. When the traffic of other clients keeps every wanted value fresh, the client would
# send nothing at all: after this long without sending, it reads the serial number as a keepalive.
KEEPALIVE_INTERVAL: Final = 240  # s
# Maximum age of a value before it is read actively (unless any client's traffic brought it).
MAX_AGE_FAST: Final = 5  # s, power values shown live
# Above pas.period (30 s, values arrive every ~31 s): values already sent periodically for other
# clients are not requested a second time.
MAX_AGE: Final = 45  # s, everything else
# Values that change over days or months (battery health, cycles, next calibration, insulation resistance).
MAX_AGE_RARE: Final = 600  # s
# An object the inverter does not answer (e.g. an unused PV string or an id unknown to the firmware) is
# asked again this many times at its normal interval, then ever more rarely, up to MAX_RETRY_INTERVAL.
FREE_RETRIES: Final = 3
MAX_RETRY_INTERVAL: Final = 300  # s

# A lifetime energy counter accepts a lower value only after it came this many times in a row: a single
# outlier is ignored, a real reset (e.g. new battery) is taken over instead of freezing the sensor.
STEP_BACK_CONFIRMATIONS: Final = 3

# Power values are written to the state machine at most this often (the last value wins).
THROTTLE_INTERVAL: Final = 5  # s
# An entity becomes unavailable without a value for this long (energy counters never expire).
UNAVAILABLE_AFTER: Final = 180  # s

# Objects read once per connection for the device info.
INFO_OBJECTS: Final = ("inverter_sn", "svnversion", "android_description")
# Objects read once per connection to tell whether the inverter is part of a plant with several inverters:
# network mode (0 standalone, 1 master, 2 slave) and number of slaves.
PLANT_OBJECTS: Final = ("wifi.sockb_protocol", "net.n_descendants")
FAULT_OBJECTS: Final = ("fault[0].flt", "fault[1].flt", "fault[2].flt", "fault[3].flt")

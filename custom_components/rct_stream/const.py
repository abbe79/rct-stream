"""Constants for rct_stream."""

from typing import Final

DOMAIN: Final = "rct_stream"
MANUFACTURER: Final = "RCT Power"

DEFAULT_PORT: Final = 8899
DEFAULT_NAME: Final = "RCT Power"

CONNECT_TIMEOUT: Final = 10  # s
# The inverter sends something every few seconds; without data for this long the connection is dropped.
READ_TIMEOUT: Final = 35  # s
# Pause before reconnecting. The inverter closes connections on its own about every 5 minutes;
# do not hammer it with connection attempts.
RECONNECT_DELAY: Final = 10  # s
MAX_RECONNECT_DELAY: Final = 60  # s
# How often the client checks for objects that got too old (see client.RctClient).
CHECK_INTERVAL: Final = 1  # s
# Maximum age of a value before it is read actively (unless any client's traffic brought it).
MAX_AGE_FAST: Final = 5  # s, power values shown live
# Above pas.period (30 s, values arrive every ~31 s): values already sent periodically for other
# clients are not requested a second time.
MAX_AGE: Final = 45  # s, everything else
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
FAULT_OBJECTS: Final = ("fault[0].flt", "fault[1].flt", "fault[2].flt", "fault[3].flt")

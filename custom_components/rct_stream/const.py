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
# Fast values are read actively at this interval unless someone else's request already brought them.
POLL_INTERVAL: Final = 5  # s

# Power values are written to the state machine at most this often (the last value wins).
THROTTLE_INTERVAL: Final = 5  # s
# An entity becomes unavailable without a value for this long (energy counters never expire).
UNAVAILABLE_AFTER: Final = 180  # s

# Objects read once per connection for the device info.
INFO_OBJECTS: Final = ("inverter_sn", "svnversion", "android_description")
FAULT_OBJECTS: Final = ("fault[0].flt", "fault[1].flt", "fault[2].flt", "fault[3].flt")

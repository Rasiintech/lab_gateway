"""
Protocol drivers. One driver per protocol FAMILY, not per analyzer.

Every driver is a class with:
    __init__(self, settings: dict)        # the analyzer's "driver_settings" from config.json
    feed(self, data: bytes) -> list[bytes]   # raw bytes in, complete frames out (keeps partial data)
    handle(self, frame: bytes) -> (list[dict], bytes)
        returns (records, reply)
        records: normalized results, each:
            {"sample_id": "64823",
             "tests": [{"code": "097", "value": 136.8, "raw": "136.8", "flags": ""}],
             "extra": {...driver specific...}}
        reply: bytes to send back to the analyzer (b"" for none)
    describe(self, frame: bytes) -> str   # short text for the log (e.g. "batch begin")

To support a new protocol family (ASTM, HL7...), add a module here and register it in DRIVERS.
"""
from .beckman_au import BeckmanAUDriver

DRIVERS = {
    "beckman_au": BeckmanAUDriver,
}


def get_driver(name: str, settings: dict):
    if name not in DRIVERS:
        raise ValueError(f"unknown driver {name!r}; available: {', '.join(DRIVERS)}")
    return DRIVERS[name](settings or {})

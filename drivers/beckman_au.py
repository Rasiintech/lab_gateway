"""
Beckman Coulter AU online protocol (AU480, AU680, AU400/640, AU5800 family).

Framing: <STX> text <ETX>, Class A (no ACK/NAK), BCC off.
Texts seen:  "DB" batch begin | "D ..." result | "DE" batch end | "R..." order query (bidirectional, later)

Result ("D") text layout, confirmed on real AU480 data 2026-12-02:
  pos  len  field
  0    1    'D'
  1    1    sub-type (' ' = normal; repeat/emergency values to confirm)
  2    4    rack no.
  6    2    cup position
  8    1    sample type (' ' = serum? to confirm)
  9    4    sample no.
  13   30   sample ID (padded; lab types "64823/NAME")
  43   2    sample info ("E0" seen)
  45   25   reserved
  70   30   test block, repeated per test:
              +0 3 online test no. | +3 16 reagent/dilution info | +19 9 result | +28 2 data marks

All positions can be overridden per analyzer in config.json -> driver_settings, so an
AU model with a different Format Configuration needs a config change, not new code.
"""
from __future__ import annotations

STX, ETX = 0x02, 0x03

DEFAULTS = {
    "rack": [2, 6],
    "cup": [6, 8],
    "sample_type": [8, 9],
    "sample_no": [9, 13],
    "sample_id": [13, 43],
    "sample_info": [43, 45],
    "first_block": 70,
    "block_len": 30,
    "test_no": [0, 3],
    "extra": [3, 19],
    "result": [19, 28],
    "marks": [28, 30],
    "id_separator": "/",
    "max_buffer": 65536,
}


def _cut(text: str, span) -> str:
    return text[span[0]:span[1]]


def _to_float(s: str):
    try:
        return float(s)
    except ValueError:
        return None


class BeckmanAUDriver:
    def __init__(self, settings: dict):
        self.f = {**DEFAULTS, **(settings or {})}
        self.buf = bytearray()

    # ---- framing -------------------------------------------------------
    def feed(self, data: bytes) -> list[bytes]:
        self.buf.extend(data)
        frames = []
        while True:
            s = self.buf.find(bytes([STX]))
            if s < 0:
                self.buf.clear()
                break
            e = self.buf.find(bytes([ETX]), s + 1)
            if e < 0:
                del self.buf[:s]
                if len(self.buf) > self.f["max_buffer"]:      # garbage protection
                    self.buf.clear()
                break
            frames.append(bytes(self.buf[s + 1:e]))
            del self.buf[:e + 1]
        return frames

    # ---- parsing -------------------------------------------------------
    def describe(self, frame: bytes) -> str:
        head = frame[:2]
        return {b"DB": "batch begin", b"DE": "batch end"}.get(head) or \
            ("result" if frame[:1] == b"D" else "query" if frame[:1] == b"R" else "unknown text")

    def handle(self, frame: bytes):
        body = frame.decode("ascii", errors="replace")
        if body[:1] != "D" or body[:2] in ("DB", "DE"):
            return [], b""            # batch markers, queries (later), unknown: nothing to store
        return [self._parse_result(body)], b""   # Class A: no reply

    def _parse_result(self, body: str) -> dict:
        f = self.f
        warnings = []
        sid_raw = _cut(body, f["sample_id"]).strip()
        sample_id, _, name_hint = sid_raw.partition(f["id_separator"])
        tests = []
        pos = f["first_block"]
        while pos < len(body):
            block = body[pos:pos + f["block_len"]].ljust(f["block_len"])
            pos += f["block_len"]
            if not block.strip():
                continue
            code = _cut(block, f["test_no"])
            if not code.isdigit():
                warnings.append(f"bad test block {block!r}")
                break
            raw = _cut(block, f["result"]).strip()
            value = _to_float(raw)
            if value is None:
                warnings.append(f"test {code}: non-numeric result {raw!r}")
            tests.append({"code": code, "value": value, "raw": raw,
                          "flags": _cut(block, f["marks"]).strip(),
                          "reagent_info": _cut(block, f["extra"]).strip()})
        if not sample_id.strip():
            warnings.append("empty sample ID")
        if not tests:
            warnings.append("no test blocks")
        return {
            "sample_id": sample_id.strip(),
            "tests": tests,
            "warnings": warnings,
            "extra": {
                "name_hint": name_hint.strip(),
                "sample_id_raw": sid_raw,
                "sub_type": body[1:2],
                "rack": _cut(body, f["rack"]),
                "cup": _cut(body, f["cup"]),
                "sample_type": _cut(body, f["sample_type"]),
                "sample_no": _cut(body, f["sample_no"]),
                "sample_info": _cut(body, f["sample_info"]),
            },
        }

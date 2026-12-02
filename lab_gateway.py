#!/usr/bin/env python3
"""
lab_gateway.py - one service for all lab analyzers -> ERPNext.

Everything is configured in config.json (ports, analyzers, ERP, test mapping).
For each enabled analyzer it opens a TCP port, lets that analyzer's protocol
driver cut and parse the data, stores every result locally, and sends it to ERPNext.

Run by hand (testing):      python lab_gateway.py
Check test mapping:         python lab_gateway.py --check-mapping AU480
Production:                 installed as a Windows service (install_service.bat)

Files written (relative to this folder):
  logs/gateway.log              what happened (rotates daily, 30 days kept)
  logs/<ANALYZER>_raw.log       every byte received, hex (rotates daily, 90 days kept)
  data/<ANALYZER>_results_YYYY-MM.jsonl   every parsed sample
  data/pending.jsonl            samples waiting because ERPNext was unreachable
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from logging.handlers import TimedRotatingFileHandler

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from drivers import get_driver          # noqa: E402

CONFIG_FILE = os.path.join(HERE, "config.json")
LOG_DIR = os.path.join(HERE, "logs")
DATA_DIR = os.path.join(HERE, "data")

log = logging.getLogger("gateway")


# --------------------------------------------------------------------------- setup
def load_config() -> dict:
    if not os.path.exists(CONFIG_FILE):
        sys.exit("config.json not found: copy config.example.json to config.json and fill in the ERPNext url and API keys")
    with open(CONFIG_FILE, encoding="utf-8") as f:
        return json.load(f)


def setup_logging():
    os.makedirs(LOG_DIR, exist_ok=True)
    os.makedirs(DATA_DIR, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = TimedRotatingFileHandler(os.path.join(LOG_DIR, "gateway.log"), when="midnight",
                                  backupCount=30, encoding="utf-8")
    fh.setFormatter(fmt)
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(ch)


def raw_logger(name: str) -> logging.Logger:
    lg = logging.getLogger(f"raw.{name}")
    lg.propagate = False                 # raw bytes go only to their own file
    if not lg.handlers:
        h = TimedRotatingFileHandler(os.path.join(LOG_DIR, f"{name}_raw.log"), when="midnight",
                                     backupCount=90, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        lg.addHandler(h)
        lg.setLevel(logging.INFO)
    return lg


# --------------------------------------------------------------------------- analyzer
class AnalyzerServer:
    def __init__(self, acfg: dict, sender, pool: ThreadPoolExecutor):
        self.cfg = acfg
        self.name = acfg["name"]
        self.sender = sender if acfg.get("send_to_erp", True) else None
        self.pool = pool
        self.raw = raw_logger(self.name)
        self.allowed = set(acfg.get("allowed_ips") or [])

    def store(self, record: dict):
        path = os.path.join(DATA_DIR, f"{self.name}_results_{dt.date.today():%Y-%m}.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    def push(self, record: dict):
        try:
            self.sender.push(self.name, record)
        except Exception:
            log.exception("%s %s: ERP push crashed", self.name, record.get("sample_id"))

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        peer = writer.get_extra_info("peername")
        ip = peer[0] if peer else "?"
        if self.allowed and ip not in self.allowed:
            log.warning("%s: rejected connection from %s (not in allowed_ips)", self.name, ip)
            writer.close()
            return
        log.info("%s: connected %s:%s", self.name, *peer)
        self.raw.info("CONNECTED %s", peer)
        driver = get_driver(self.cfg["driver"], self.cfg.get("driver_settings"))
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                self.raw.info("RX %s", data.hex(" "))
                for frame in driver.feed(data):
                    try:
                        records, reply = driver.handle(frame)
                    except Exception:
                        log.exception("%s: parse error on frame %r", self.name, frame)
                        continue
                    if reply:
                        writer.write(reply)
                        await writer.drain()
                        self.raw.info("TX %s", reply.hex(" "))
                    if not records:
                        log.debug("%s: %s", self.name, driver.describe(frame))
                    for rec in records:
                        rec.update(analyzer=self.name, received_at=dt.datetime.now().isoformat(timespec="seconds"),
                                   raw=frame.decode("ascii", errors="replace"))
                        self.store(rec)
                        summary = ", ".join(f"{t['code']}={t['raw']}{('(' + t['flags'] + ')') if t['flags'] else ''}"
                                            for t in rec["tests"])
                        log.info("%s: sample %s  %s", self.name, rec["sample_id"], summary)
                        for w in rec.get("warnings", []):
                            log.warning("%s %s: %s", self.name, rec["sample_id"], w)
                        if self.sender:
                            self.pool.submit(self.push, rec)
        except (ConnectionError, OSError) as exc:
            log.warning("%s: connection error %r", self.name, exc)
        except asyncio.CancelledError:      # gateway stopping (Ctrl+C / service stop)
            raise
        finally:
            log.info("%s: disconnected %s:%s", self.name, *peer)
            self.raw.info("DISCONNECTED %s", peer)
            writer.close()


# --------------------------------------------------------------------------- main
async def run(cfg: dict):
    sender = None
    if any(a.get("enabled", True) and a.get("send_to_erp", True) for a in cfg["analyzers"]):
        from erp_sender import ERPSender
        sender = ERPSender(cfg["erp"], DATA_DIR)
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="erp")   # in order, never blocks receiving

    servers = []
    for acfg in cfg["analyzers"]:
        if not acfg.get("enabled", True):
            log.info("%s: disabled in config", acfg["name"])
            continue
        get_driver(acfg["driver"], acfg.get("driver_settings"))   # fail fast on a bad driver name
        srv = AnalyzerServer(acfg, sender, pool)
        host, port = acfg.get("listen_host", "0.0.0.0"), int(acfg["listen_port"])
        servers.append(await asyncio.start_server(srv.handle, host, port))
        log.info("%s: listening on %s:%s (driver=%s, erp=%s)", acfg["name"], host, port,
                 acfg["driver"], "on" if srv.sender else "off")
    if not servers:
        log.error("no enabled analyzers in config.json")
        return
    await asyncio.gather(*(s.serve_forever() for s in servers))


def main():
    ap = argparse.ArgumentParser(description="Lab analyzer gateway -> ERPNext")
    ap.add_argument("--check-mapping", metavar="ANALYZER",
                    help="show which codes this analyzer has sent are mapped in ERPNext, then exit")
    args = ap.parse_args()
    setup_logging()
    cfg = load_config()

    if args.check_mapping:
        from erp_sender import ERPSender
        acfg = next((a for a in cfg["analyzers"] if a["name"] == args.check_mapping), None)
        if not acfg:
            sys.exit(f"analyzer {args.check_mapping!r} not in config.json")
        # codes the analyzer has actually sent so far (from stored results)
        codes = set()
        for fn in os.listdir(DATA_DIR):
            if fn.startswith(f"{acfg['name']}_results_") and fn.endswith(".jsonl"):
                with open(os.path.join(DATA_DIR, fn), encoding="utf-8") as f:
                    for line in f:
                        try:
                            codes.update(t["code"] for t in json.loads(line).get("tests", []))
                        except ValueError:
                            pass
        if not codes:
            sys.exit("no codes yet: let the analyzer send some results first")
        ERPSender(cfg["erp"], DATA_DIR).check_mapping(acfg["name"], sorted(codes))
        return

    log.info("lab gateway starting (config: %s)", CONFIG_FILE)
    try:
        asyncio.run(run(cfg))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    log.info("stopped")


if __name__ == "__main__":
    main()

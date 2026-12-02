"""
erp_sender.py - deliver analyzer results to ERPNext. Shared by ALL analyzers.

Two modes (config.json -> erp.mode):

  "api"    (recommended) one call per sample to the lab_integration app:
           lab_integration.api.post_results(analyzer, sample_id, results)
           Code -> template mapping lives in ERPNext (Lab Analyzer -> Test Codes).

  "legacy" for sites without the lab_integration app: the gateway itself searches
           Lab Result / Lab Test Template.machine_test (same logic as the old send_to_erp).

Delivery safety:
  - network problem (ERPNext down)  -> data/pending.jsonl, retried before the next sample
  - ERPNext rejected the sample (error from server) -> data/failed.jsonl + error in the log
"""
from __future__ import annotations

import json
import logging
import os
import threading

import requests

log = logging.getLogger("erp")

NETWORK_ERRORS = (requests.exceptions.ConnectionError, requests.exceptions.Timeout, ConnectionError)


class AuthError(Exception):
    """401/403 from ERPNext: session expired or wrong keys."""


class ERPError(Exception):
    """ERPNext returned an error (validation, permission, not found...)."""


class ERPClient:
    """Minimal Frappe REST client (only what the gateway needs). Only dependency: requests."""

    def __init__(self, url, api_key="", api_secret="", username="", password="", timeout=30):
        self.url = url.rstrip("/")
        self.timeout = timeout
        self.s = requests.Session()
        self.s.headers["Accept"] = "application/json"
        if api_key and api_secret:
            self.s.headers["Authorization"] = f"token {api_key}:{api_secret}"
        elif username:
            self._handle(self.s.post(f"{self.url}/api/method/login",
                                     data={"usr": username, "pwd": password}, timeout=timeout))
        else:
            raise ERPError("config.json: set api_key/api_secret (or username/password)")

    @staticmethod
    def _handle(r):
        if r.status_code in (401, 403):
            raise AuthError(f"HTTP {r.status_code}: {r.text[:300]}")
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 400 or "exc" in body or "exc_type" in body:
            msg = body.get("exception") or body.get("_server_messages") or body.get("exc_type") or r.text[:300]
            raise ERPError(f"HTTP {r.status_code}: {msg}")
        return body

    def post_api(self, method, params):
        r = self.s.post(f"{self.url}/api/method/{method}", data=params, timeout=self.timeout)
        return self._handle(r).get("message")

    def get_list(self, doctype, fields=None, filters=None, limit_page_length=20):
        params = {"fields": json.dumps(fields or ["name"]), "filters": json.dumps(filters or {}),
                  "limit_page_length": limit_page_length}
        r = self.s.get(f"{self.url}/api/resource/{doctype}", params=params, timeout=self.timeout)
        return self._handle(r).get("data", [])

    def get_doc(self, doctype, name):
        r = self.s.get(f"{self.url}/api/resource/{doctype}/{name}", timeout=self.timeout)
        return self._handle(r).get("data")

    def update(self, doc):
        r = self.s.put(f"{self.url}/api/resource/{doc['doctype']}/{doc['name']}",
                       json=doc, timeout=self.timeout)
        return self._handle(r).get("data")


def norm(s) -> str:
    return (s or "").strip().lower()


def to_payload(record: dict) -> tuple[list, list]:
    """normalized record -> ([{'code','value','flags'}], skipped notes)"""
    out, skipped = [], []
    for t in record.get("tests", []):
        if t.get("value") is None:
            skipped.append(f"{t['code']}: non-numeric {t.get('raw')!r}")
        else:
            out.append({"code": t["code"], "value": t["raw"], "flags": t.get("flags", "")})
    return out, skipped


class ERPSender:
    def __init__(self, erp_cfg: dict, data_dir: str):
        self.cfg = erp_cfg
        self.mode = erp_cfg.get("mode", "api")
        self.pending_file = os.path.join(data_dir, "pending.jsonl")
        self.failed_file = os.path.join(data_dir, "failed.jsonl")
        self.conn = None
        self.lock = threading.Lock()

    # ---- connection ----------------------------------------------------
    def _connect(self):
        c = self.cfg
        self.conn = ERPClient(c["url"], c.get("api_key", ""), c.get("api_secret", ""),
                              c.get("username", ""), c.get("password", ""), int(c.get("timeout", 30)))

    def _call(self, fn, *args, **kwargs):
        if self.conn is None:
            self._connect()
        try:
            return getattr(self.conn, fn)(*args, **kwargs)
        except AuthError:
            self._connect()                     # session expired: log in again once
            return getattr(self.conn, fn)(*args, **kwargs)

    # ---- api mode ------------------------------------------------------
    def _send_api(self, analyzer: str, sample_id: str, results: list) -> str:
        res = self._call("post_api", "lab_integration.api.post_results",
                         {"analyzer": analyzer, "sample_id": sample_id, "results": json.dumps(results)})
        status = (res or {}).get("status", "?")
        for u in res.get("updated", []):
            log.info("%s %s -> %s%s: %s", analyzer, sample_id, u["name"],
                     " (after submit)" if u.get("after_submit") else "", "; ".join(u["changes"]))
        for e in res.get("errors", []):
            log.error("%s %s: could not update %s: %s", analyzer, sample_id, e["name"], e["error"])
        if res.get("unmapped"):
            log.warning("%s %s: codes not mapped in ERPNext: %s", analyzer, sample_id, ", ".join(res["unmapped"]))
        if res.get("not_on_result"):
            log.info("%s %s: mapped but not ordered on the Lab Result: %s", analyzer, sample_id,
                     ", ".join(res["not_on_result"]))
        if res.get("submitted"):
            log.info("%s %s: submitted, not changed: %s", analyzer, sample_id, ", ".join(res["submitted"]))
        if status not in ("updated", "unchanged"):
            log.warning("%s %s: %s", analyzer, sample_id, status)
        return status

    # ---- legacy mode (old send_to_erp logic) -----------------------------
    def _send_legacy(self, analyzer: str, lab_ref: str, results: list) -> str:
        docs = self._call("get_list", "Lab Result", fields=["name", "type", "docstatus"],
                          filters={"lab_ref": lab_ref, "type": ["in", self.cfg.get("lab_result_types", ["Blood", "Group"])]},
                          limit_page_length=10)
        if not docs:
            log.warning("%s %s: Lab Result not found", analyzer, lab_ref)
            return "not_found"
        templates = {}
        for r in results:
            if r["code"] not in templates:
                rows = self._call("get_list", "Lab Test Template", fields=["name"],
                                  filters={"machine_test": r["code"]}, limit_page_length=200)
                templates[r["code"]] = {norm(x.get("name")) for x in rows}
        updated = False
        for d in docs:
            if int(d.get("docstatus") or 0) != 0:
                log.info("%s %s: %s is submitted - not changed", analyzer, lab_ref, d["name"])
                continue
            doc = self._call("get_doc", "Lab Result", d["name"])
            doc.setdefault("doctype", "Lab Result")
            changes = []
            for row in doc.get("normal_test_items") or []:
                rn = norm(row.get("lab_test_name"))
                for r in results:
                    if rn and rn in templates.get(r["code"], set()):
                        new, old = str(r["value"]).strip(), str(row.get("result_value") or "").strip()
                        if old != new:
                            row["result_value"] = new
                            changes.append(f"{row.get('lab_test_name')}: {old or '-'} -> {new}")
                        break
            if changes:
                self._call("update", doc)
                updated = True
                log.info("%s %s -> %s: %s", analyzer, lab_ref, d["name"], "; ".join(changes))
        if not updated:
            log.warning("%s %s: nothing updated (check machine_test codes)", analyzer, lab_ref)
        return "updated" if updated else "no_match"

    def _send(self, item: dict) -> str:
        fn = self._send_api if self.mode == "api" else self._send_legacy
        return fn(item["analyzer"], item["sample_id"], item["results"])

    # ---- queue ---------------------------------------------------------
    def _append(self, path: str, item: dict):
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")

    def _deliver(self, item: dict) -> bool:
        """True = done (sent or permanently failed). False = network problem, keep for retry."""
        try:
            self._send(item)
            return True
        except NETWORK_ERRORS as exc:
            self.conn = None
            item["error"] = repr(exc)
            return False
        except Exception as exc:
            self.conn = None
            item["error"] = repr(exc)
            self._append(self.failed_file, item)
            log.error("%s %s: ERPNext rejected it: %r (saved in failed.jsonl)", item["analyzer"], item["sample_id"], exc)
            return True

    def _retry_pending(self) -> bool:
        """Returns False if ERPNext is still unreachable."""
        if not os.path.exists(self.pending_file):
            return True
        with open(self.pending_file, encoding="utf-8") as f:
            items = [json.loads(x) for x in f if x.strip()]
        os.remove(self.pending_file)
        for i, item in enumerate(items):
            if not self._deliver(item):
                for rest in items[i:]:
                    self._append(self.pending_file, rest)
                return False
        if items:
            log.info("pending queue flushed (%d samples)", len(items))
        return True

    # ---- public --------------------------------------------------------
    def push(self, analyzer: str, record: dict):
        """Called from the gateway's worker thread for every result record."""
        with self.lock:
            sample_id = record.get("sample_id", "")
            results, skipped = to_payload(record)
            for s in skipped:
                log.info("%s %s: skipped %s", analyzer, sample_id, s)
            if not sample_id or not results:
                log.warning("%s %s: nothing to send", analyzer, sample_id or "(no sample id)")
                return
            item = {"analyzer": analyzer, "sample_id": sample_id, "results": results}
            if not self._retry_pending() or not self._deliver(item):
                self._append(self.pending_file, item)
                log.error("%s %s: ERPNext unreachable, queued (%s)", analyzer, sample_id, item.get("error", "earlier samples still queued"))

    def check_mapping(self, analyzer: str, codes: list):
        print(f"\n{analyzer}: mapping check against {self.cfg['url']} (mode={self.mode})\n")
        print(f"{'code':<8}{'source':<14}templates")
        missing = 0
        if self.mode == "api":
            rows = self._call("post_api", "lab_integration.api.check_codes",
                              {"analyzer": analyzer, "codes": json.dumps(codes)})
        else:
            rows = []
            for c in codes:
                t = self._call("get_list", "Lab Test Template", fields=["name"],
                               filters={"machine_test": c}, limit_page_length=50)
                rows.append({"code": c, "templates": [x["name"] for x in t], "source": "machine_test" if t else ""})
        for r in rows:
            missing += 0 if r["templates"] else 1
            print(f"{r['code']:<8}{r['source'] or '-':<14}{', '.join(r['templates']) or '-- NOT MAPPED --'}")
        print(f"\n{missing} of {len(rows)} code(s) not mapped.")

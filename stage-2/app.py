"""Exposure Stage 2 Backend Service."""
from __future__ import annotations

import json
import os
import re
import functools
import itertools
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ECOSYSTEMS = ("plain", "wren", "heron", "crane")
LONGEST = 64

# --- Version Parsers & Comparators (from world_2.py spec) ---

_N = r"(?:0|[1-9][0-9]{0,8})"
_WREN = re.compile(rf"({_N})\.({_N})\.({_N})(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
                   rf"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")
_HERON = re.compile(rf"(?:({_N})!)?({_N}(?:\.{_N}){{0,4}})(?:(a|b|rc)({_N})|\.(post|dev)({_N}))?")
_CRANE = re.compile(rf"(?:({_N}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?")
_RANK = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, "post": 5}
_END = ((0,), 0)


def _plain(text: str) -> tuple:
    if not re.fullmatch(rf"{_N}\.{_N}\.{_N}", text):
        raise ValueError(f"not a plain version: {text!r}")
    return tuple(int(n) for n in text.split("."))


def _wren(text: str) -> tuple:
    found = _WREN.fullmatch(text)
    if not found or any(len(p) > 9 and p.isdigit() for p in found.groups()[:3]):
        raise ValueError(f"not a wren version: {text!r}")
    core = tuple(int(n) for n in found.groups()[:3])
    if found[4] is None:
        return core, 1, ()
    ids = []
    for identifier in found[4].split("."):
        if not identifier:
            raise ValueError(f"not a wren version: {text!r}")
        if identifier.isdigit():
            if not re.fullmatch(_N, identifier):
                raise ValueError(f"not a wren version: {text!r}")
            ids.append((1, int(identifier)))
        else:
            if not all(c.isalnum() or c == '-' for c in identifier):
                raise ValueError(f"not a wren version: {text!r}")
            ids.append((0, identifier))
    return core, 0, tuple(ids)


def _heron(text: str) -> tuple:
    found = _HERON.fullmatch(text)
    if not found:
        raise ValueError(f"not a heron version: {text!r}")
    epoch, release, pre, pre_n, other, other_n = found.groups()
    numbers = [int(n) for n in release.split(".")]
    while numbers and numbers[-1] == 0:
        numbers.pop()
    kind, n = (pre, pre_n) if pre else (other, other_n)
    return int(epoch or 0), tuple(numbers), _RANK[kind], int(n or 0)


def _weight(char: str) -> int:
    return {"~": -1, ".": 300, "+": 301}.get(char, ord(char))


def _part(text: str) -> tuple:
    runs = [((*map(_weight, letters), 0), int(digits or 0))
            for letters, digits in re.findall(r"([^0-9]*)([0-9]*)", text) if letters or digits]
    return (*runs, _END)


def _crane(text: str) -> tuple:
    found = _CRANE.fullmatch(text)
    if not found or re.search(r"[0-9]{10}", text):
        raise ValueError(f"not a crane version: {text!r}")
    epoch, upstream, revision = found.groups()
    return int(epoch or 0), _part(upstream), _part(revision or "0")


_ORDERS = {"plain": _plain, "wren": _wren, "heron": _heron, "crane": _crane}


@functools.lru_cache(maxsize=None)
def order(ecosystem: str, text: str) -> tuple:
    if ecosystem not in _ORDERS or not isinstance(text, str) or not text.isascii() \
            or len(text) > LONGEST:
        raise ValueError(f"not a {ecosystem} version: {text!r}")
    return _ORDERS[ecosystem](text)


def same(ecosystem: str, a: str, b: str) -> bool:
    try:
        return order(ecosystem, a) == order(ecosystem, b)
    except ValueError:
        return False


def compare_versions(ecosystem: str, a: str, b: str) -> int:
    oa = order(ecosystem, a)
    ob = order(ecosystem, b)
    if oa < ob:
        return -1
    if oa > ob:
        return 1
    return 0


def version_in_range(ecosystem: str, v: str, r: dict) -> bool:
    try:
        at = order(ecosystem, v)
        intro = r["introduced"]
        fixed = r["fixed"]
        if intro is not None and at < order(ecosystem, intro):
            return False
        if fixed is not None and at >= order(ecosystem, fixed):
            return False
        return True
    except ValueError:
        return False


def version_in_ranges(ecosystem: str, v: str, ranges: list[dict]) -> bool:
    return any(version_in_range(ecosystem, v, r) for r in ranges)


def validate_name(name: str) -> bool:
    return bool(isinstance(name, str) and re.fullmatch(r"^[a-z0-9][a-z0-9-]{0,63}$", name))


def validate_id(id_str: str) -> bool:
    return bool(isinstance(id_str, str) and re.fullmatch(r"^[A-Za-z0-9_.:-]{1,64}$", id_str))


def validate_ecosystem(eco: str | None) -> str:
    if eco is None:
        return "plain"
    if eco not in ECOSYSTEMS:
        raise ValueError("invalid ecosystem")
    return eco


def validate_version(eco: str, ver: str) -> bool:
    if not isinstance(ver, str) or not ver.isascii() or len(ver) > LONGEST:
        return False
    try:
        order(eco, ver)
        return True
    except ValueError:
        return False


# Global State
STATE = {
    "day": 0,
    "teams": {},  # team_id -> token
    "deployments": {},  # deployment_id -> deployment dict
    "tokens": {},  # token -> {"role": ..., "team_id": ...}
    "releases": set(),  # set of (ecosystem, package, version)
    "release_records": [],  # list of release dicts
    "yanks": set(),  # set of (ecosystem, package, version)
    "yank_records": [],  # list of yank dicts
    "freezes": [],  # list of freeze dicts
    "advisories": {},  # advisory_id -> advisory dict
    "scans_history": [],
    "plans": {},
    "plans_history": [],
    "idempotency": {},
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def send_json(self, status: int, payload, extra_headers: dict | None = None) -> None:
        body = b"" if payload is None else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        if body:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def send_html(self, status: int, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def fail(self, status: int, code: str) -> None:
        self.send_json(status, {"error": {"code": code, "message": code}})

    def body(self) -> dict | None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else None
        except ValueError:
            return None

    def authenticate(self) -> tuple[str, str | None] | None:
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return None
        token = auth[7:].strip()
        tok_info = STATE["tokens"].get(token)
        if tok_info is None:
            return None
        return tok_info["role"], tok_info.get("team_id")

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def route(self, method: str) -> None:
        parsed_url = urlparse(self.path)
        path = parsed_url.path.rstrip("/") or "/"
        query_params = parse_qs(parsed_url.query)

        if method == "GET" and path == "/health":
            return self.send_json(200, {"status": "ok"})

        if method == "GET" and path == "/dashboard":
            return self.handle_dashboard()

        if method == "POST" and path == "/_test/reset":
            data = self.body()
            if data is None or not isinstance(data, dict):
                return self.fail(422, "validation_failed")
            teams = data.get("teams")
            deployments = data.get("deployments")
            feed_token = data.get("feed_token")
            scanner_token = data.get("scanner_token")
            ops_token = data.get("ops_token")
            if not isinstance(teams, list) or not isinstance(deployments, list) or not isinstance(feed_token, str) or not isinstance(scanner_token, str) or not isinstance(ops_token, str):
                return self.fail(422, "validation_failed")

            STATE["day"] = 0
            STATE["teams"] = {}
            STATE["deployments"] = {}
            STATE["tokens"] = {
                feed_token: {"role": "feed"},
                scanner_token: {"role": "scanner"},
                ops_token: {"role": "ops"},
            }
            STATE["releases"] = set()
            STATE["release_records"] = []
            STATE["yanks"] = set()
            STATE["yank_records"] = []
            STATE["freezes"] = []
            STATE["advisories"] = {}
            STATE["scans_history"] = []
            STATE["plans"] = {}
            STATE["plans_history"] = []
            STATE["idempotency"] = {}

            team_ids = set()
            for t in teams:
                if not isinstance(t, dict) or "team_id" not in t or "token" not in t:
                    return self.fail(422, "validation_failed")
                tid = t["team_id"]
                tkn = t["token"]
                if not validate_id(tid) or not isinstance(tkn, str):
                    return self.fail(422, "validation_failed")
                team_ids.add(tid)
                STATE["teams"][tid] = tkn
                STATE["tokens"][tkn] = {"role": "team", "team_id": tid}

            for d in deployments:
                if not isinstance(d, dict):
                    return self.fail(422, "validation_failed")
                did = d.get("deployment_id")
                tid = d.get("team_id")
                crit = d.get("criticality")
                wins = d.get("windows")
                if not validate_id(did) or tid not in team_ids or not isinstance(crit, int) or not (1 <= crit <= 5) or not isinstance(wins, list) or not wins or not all(isinstance(w, int) and 0 <= w <= 6 for w in wins):
                    return self.fail(422, "validation_failed")
                STATE["deployments"][did] = {
                    "deployment_id": did,
                    "team_id": tid,
                    "criticality": crit,
                    "windows": sorted(list(set(wins))),
                    "packages": {}, # (eco, pkg) -> ver
                    "last_scan_day": None,
                }
            return self.send_json(204, None)

        if method == "POST" and path == "/_test/export":
            auth = self.authenticate()
            if auth is None or auth[0] != "ops":
                return self.fail(403, "forbidden")
            export_data = {
                "day": STATE["day"],
                "teams": [{"team_id": tid, "token": tkn} for tid, tkn in STATE["teams"].items()],
                "deployments": [{"deployment_id": d["deployment_id"], "team_id": d["team_id"], "criticality": d["criticality"], "windows": d["windows"]} for d in STATE["deployments"].values()],
                "releases": [{"package": p, "version": v, "day": day} for eco, p, v, day in STATE["release_records"] if eco == "plain"],
                "advisories": [adv for adv in STATE["advisories"].values() if adv["ecosystem"] == "plain"],
                "scans": STATE["scans_history"],
            }
            return self.send_json(200, export_data)

        if method == "POST" and path == "/_test/import":
            auth = self.authenticate()
            if auth is None or auth[0] != "ops":
                return self.fail(403, "forbidden")
            data = self.body()
            if data is None or not isinstance(data, dict):
                return self.fail(422, "validation_failed")
            try:
                STATE["day"] = data.get("day", 0)
                STATE["releases"] = set()
                STATE["release_records"] = []
                for r in data.get("releases", []):
                    pkg = r["package"]
                    ver = r["version"]
                    day = r.get("day", 0)
                    STATE["releases"].add(("plain", pkg, ver))
                    STATE["release_records"].append(("plain", pkg, ver, day))
                for adv in data.get("advisories", []):
                    adv_id = adv["advisory_id"]
                    pkg = adv["package"]
                    ranges = adv["ranges"]
                    severity = adv["severity"]
                    likelihood = adv["likelihood"]
                    day = adv.get("day", adv.get("published_day", 0))
                    STATE["advisories"][adv_id] = {
                        "advisory_id": adv_id,
                        "ecosystem": "plain",
                        "package": pkg,
                        "ranges": ranges,
                        "severity": severity,
                        "likelihood": likelihood,
                        "published_day": day,
                    }
                for s in data.get("scans", []):
                    did = s["deployment_id"]
                    day = s["day"]
                    pkgs = s["packages"]
                    if did in STATE["deployments"]:
                        STATE["deployments"][did]["last_scan_day"] = day
                        for p in pkgs:
                            pkg_name = p["package"]
                            ver = p["version"]
                            STATE["deployments"][did]["packages"][("plain", pkg_name)] = ver
            except Exception:
                return self.fail(422, "validation_failed")
            return self.send_json(204, None)

        auth = self.authenticate()
        if auth is None:
            return self.fail(401, "unauthorized")
        role, team_id = auth

        # Handle mutations and queries
        if method == "POST" and path == "/releases":
            if role != "feed":
                return self.fail(403, "forbidden")
            data = self.body()
            if data is None or not isinstance(data, dict):
                return self.fail(422, "validation_failed")
            try:
                eco = validate_ecosystem(data.get("ecosystem"))
                pkg = data.get("package")
                ver = data.get("version")
                day = data.get("day")
                if not validate_name(pkg) or not isinstance(day, int) or day < 0:
                    return self.fail(422, "validation_failed")
                if not validate_version(eco, ver):
                    return self.fail(422, "validation_failed")
            except ValueError:
                return self.fail(422, "validation_failed")

            ikey = self.headers.get("Idempotency-Key")
            if ikey:
                cache_key = (self.headers.get("Authorization"), ikey)
                if cache_key in STATE["idempotency"]:
                    cached_status, cached_payload = STATE["idempotency"][cache_key]
                    return self.send_json(cached_status, cached_payload)

            already = any(e == eco and p == pkg and same(eco, v, ver) for e, p, v, _ in STATE["release_records"])
            if already:
                return self.fail(409, "already_released")

            STATE["releases"].add((eco, pkg, ver))
            STATE["release_records"].append((eco, pkg, ver, day))
            resp_payload = {"release": {"ecosystem": eco, "package": pkg, "version": ver, "day": day}}
            if ikey:
                STATE["idempotency"][(self.headers.get("Authorization"), ikey)] = (201, resp_payload)
            return self.send_json(201, resp_payload)

        if method == "POST" and path == "/yanks":
            if role != "feed":
                return self.fail(403, "forbidden")
            data = self.body()
            if data is None or not isinstance(data, dict):
                return self.fail(422, "validation_failed")
            try:
                eco = validate_ecosystem(data.get("ecosystem"))
                pkg = data.get("package")
                ver = data.get("version")
                day = data.get("day")
                if not validate_name(pkg) or not isinstance(day, int) or day < 0:
                    return self.fail(422, "validation_failed")
                if not validate_version(eco, ver):
                    return self.fail(422, "validation_failed")
            except ValueError:
                return self.fail(422, "validation_failed")

            ikey = self.headers.get("Idempotency-Key")
            if ikey:
                cache_key = (self.headers.get("Authorization"), ikey)
                if cache_key in STATE["idempotency"]:
                    cached_status, cached_payload = STATE["idempotency"][cache_key]
                    return self.send_json(cached_status, cached_payload)

            released_ver = None
            for e, p, v, _ in STATE["release_records"]:
                if e == eco and p == pkg and same(eco, v, ver):
                    released_ver = v
                    break
            if released_ver is None:
                return self.fail(409, "unknown_release")

            already_yanked = any(e == eco and p == pkg and same(eco, v, released_ver) for e, p, v in STATE["yanks"])
            if already_yanked:
                return self.fail(409, "already_yanked")

            STATE["yanks"].add((eco, pkg, released_ver))
            STATE["yank_records"].append({"ecosystem": eco, "package": pkg, "version": released_ver, "day": day})
            resp_payload = {"yank": {"ecosystem": eco, "package": pkg, "version": released_ver, "day": day}}
            if ikey:
                STATE["idempotency"][(self.headers.get("Authorization"), ikey)] = (200, resp_payload)
            return self.send_json(200, resp_payload)

        if method == "POST" and path == "/advisories":
            if role != "feed":
                return self.fail(403, "forbidden")
            data = self.body()
            if data is None or not isinstance(data, dict):
                return self.fail(422, "validation_failed")
            try:
                adv_id = data.get("advisory_id")
                eco = validate_ecosystem(data.get("ecosystem"))
                pkg = data.get("package")
                ranges = data.get("ranges")
                severity = data.get("severity")
                likelihood = data.get("likelihood")
                day = data.get("day")
                if not validate_id(adv_id) or not validate_name(pkg) or not isinstance(ranges, list) or not ranges:
                    return self.fail(422, "validation_failed")
                if not isinstance(severity, int) or not (0 <= severity <= 100) or not isinstance(likelihood, int) or not (0 <= likelihood <= 1000):
                    return self.fail(422, "validation_failed")
                if not isinstance(day, int) or day < 0:
                    return self.fail(422, "validation_failed")
                
                validated_ranges = []
                for r in ranges:
                    if not isinstance(r, dict) or set(r.keys()) != {"introduced", "fixed"}:
                        return self.fail(422, "validation_failed")
                    intro = r["introduced"]
                    fixed = r["fixed"]
                    iv = None
                    fv = None
                    if intro is not None:
                        if not validate_version(eco, intro):
                            return self.fail(422, "validation_failed")
                        iv = order(eco, intro)
                    if fixed is not None:
                        if not validate_version(eco, fixed):
                            return self.fail(422, "validation_failed")
                        fv = order(eco, fixed)
                    if iv is not None and fv is not None and iv >= fv:
                        return self.fail(422, "validation_failed")
                    validated_ranges.append({"introduced": intro, "fixed": fixed})
            except ValueError:
                return self.fail(422, "validation_failed")

            ikey = self.headers.get("Idempotency-Key")
            if ikey:
                cache_key = (self.headers.get("Authorization"), ikey)
                if cache_key in STATE["idempotency"]:
                    cached_status, cached_payload = STATE["idempotency"][cache_key]
                    return self.send_json(cached_status, cached_payload)

            if adv_id in STATE["advisories"]:
                return self.fail(409, "already_published")

            adv_record = {
                "advisory_id": adv_id,
                "ecosystem": eco,
                "package": pkg,
                "ranges": validated_ranges,
                "severity": severity,
                "likelihood": likelihood,
                "published_day": day,
            }
            STATE["advisories"][adv_id] = adv_record
            resp_payload = {"advisory": adv_record}
            if ikey:
                STATE["idempotency"][(self.headers.get("Authorization"), ikey)] = (201, resp_payload)
            return self.send_json(201, resp_payload)

        if method == "POST" and path == "/freezes":
            if role not in ("team", "ops"):
                return self.fail(403, "forbidden")
            data = self.body()
            if data is None or not isinstance(data, dict):
                return self.fail(422, "validation_failed")
            did = data.get("deployment_id")
            fr = data.get("from")
            until = data.get("until")
            day = data.get("day")
            if not validate_id(did) or not isinstance(fr, int) or not isinstance(until, int) or not isinstance(day, int):
                return self.fail(422, "validation_failed")
            if did not in STATE["deployments"] or fr < day or until < fr or day < 0:
                return self.fail(422, "validation_failed")
            dep = STATE["deployments"][did]
            if role == "team" and dep["team_id"] != team_id:
                return self.fail(404, "not_found")

            ikey = self.headers.get("Idempotency-Key")
            if ikey:
                cache_key = (self.headers.get("Authorization"), ikey)
                if cache_key in STATE["idempotency"]:
                    cached_status, cached_payload = STATE["idempotency"][cache_key]
                    return self.send_json(cached_status, cached_payload)

            freeze_record = {"deployment_id": did, "from": fr, "until": until, "day": day}
            STATE["freezes"].append(freeze_record)
            resp_payload = {"freeze": freeze_record}
            if ikey:
                STATE["idempotency"][(self.headers.get("Authorization"), ikey)] = (201, resp_payload)
            return self.send_json(201, resp_payload)

        # Scans: POST /deployments/{id}/scans
        m_scan = re.fullmatch(r"/deployments/([^/]+)/scans", path)
        if method == "POST" and m_scan:
            if role != "scanner":
                return self.fail(403, "forbidden")
            did = m_scan.group(1)
            if did not in STATE["deployments"]:
                return self.fail(404, "not_found")
            data = self.body()
            if data is None or not isinstance(data, dict):
                return self.fail(422, "validation_failed")
            scan_day = data.get("day")
            pkgs = data.get("packages")
            if not isinstance(scan_day, int) or scan_day < 0 or not isinstance(pkgs, list):
                return self.fail(422, "validation_failed")
            
            dep = STATE["deployments"][did]
            if dep["last_scan_day"] is not None and scan_day < dep["last_scan_day"]:
                return self.fail(422, "validation_failed")

            parsed_packages = {}
            for p_item in pkgs:
                if not isinstance(p_item, dict):
                    return self.fail(422, "validation_failed")
                try:
                    eco = validate_ecosystem(p_item.get("ecosystem"))
                    pkg_name = p_item.get("package")
                    ver = p_item.get("version")
                    if not validate_name(pkg_name):
                        return self.fail(422, "validation_failed")
                    if not validate_version(eco, ver):
                        return self.fail(422, "validation_failed")
                    parsed_packages[(eco, pkg_name)] = ver
                except ValueError:
                    return self.fail(422, "validation_failed")

            ikey = self.headers.get("Idempotency-Key")
            if ikey:
                cache_key = (self.headers.get("Authorization"), ikey)
                if cache_key in STATE["idempotency"]:
                    cached_status, cached_payload = STATE["idempotency"][cache_key]
                    return self.send_json(cached_status, cached_payload)

            dep["last_scan_day"] = scan_day
            dep["packages"] = parsed_packages
            STATE["scans_history"].append({"deployment_id": did, "day": scan_day, "packages": pkgs})

            sorted_pkgs = sorted(
                [{"ecosystem": e, "package": p, "version": v} for (e, p), v in dep["packages"].items()],
                key=lambda x: (x["ecosystem"], x["package"])
            )
            resp_deployment = {
                "deployment_id": dep["deployment_id"],
                "team_id": dep["team_id"],
                "criticality": dep["criticality"],
                "windows": dep["windows"],
                "packages": sorted_pkgs,
                "last_scan_day": dep["last_scan_day"],
            }
            resp_payload = {"deployment": resp_deployment}
            if ikey:
                STATE["idempotency"][(self.headers.get("Authorization"), ikey)] = (200, resp_payload)
            return self.send_json(200, resp_payload)

        # GET /deployments/{id}
        m_dep = re.fullmatch(r"/deployments/([^/]+)", path)
        if method == "GET" and m_dep:
            did = m_dep.group(1)
            if did not in STATE["deployments"]:
                return self.fail(404, "not_found")
            dep = STATE["deployments"][did]
            if role == "team" and dep["team_id"] != team_id:
                return self.fail(404, "not_found")
            sorted_pkgs = sorted(
                [{"ecosystem": e, "package": p, "version": v} for (e, p), v in dep["packages"].items()],
                key=lambda x: (x["ecosystem"], x["package"])
            )
            return self.send_json(200, {
                "deployment": {
                    "deployment_id": dep["deployment_id"],
                    "team_id": dep["team_id"],
                    "criticality": dep["criticality"],
                    "windows": dep["windows"],
                    "packages": sorted_pkgs,
                    "last_scan_day": dep["last_scan_day"],
                }
            })

        if method == "GET" and path == "/exposures":
            if role not in ("team", "ops"):
                return self.fail(403, "forbidden")
            eco_filter = query_params.get("ecosystem", [None])[0]
            if eco_filter is not None:
                if eco_filter not in ECOSYSTEMS:
                    return self.fail(422, "validation_failed")

            exposures = self.get_open_exposures(team_filter=team_id if role == "team" else None, ecosystem_filter=eco_filter)
            return self.send_json(200, {"exposures": exposures})

        if method == "GET" and path == "/summary":
            if role not in ("team", "ops"):
                return self.fail(403, "forbidden")
            day_param = query_params.get("day", [None])[0]
            d = int(day_param) if day_param is not None else STATE["day"]
            summary = self.compute_summary(d)
            return self.send_json(200, summary)

        if method == "POST" and path == "/plans":
            if role != "ops":
                return self.fail(403, "forbidden")
            data = self.body()
            if data is None or not isinstance(data, dict):
                return self.fail(422, "validation_failed")
            day = data.get("day")
            slots = data.get("slots")
            if not isinstance(day, int) or day < 0 or not isinstance(slots, int) or slots < 0:
                return self.fail(422, "validation_failed")

            ikey = self.headers.get("Idempotency-Key")
            if ikey:
                cache_key = (self.headers.get("Authorization"), ikey)
                if cache_key in STATE["idempotency"]:
                    cached_status, cached_payload = STATE["idempotency"][cache_key]
                    return self.send_json(cached_status, cached_payload)

            plan_result = self.generate_plan(day, slots)
            STATE["plans"][day] = plan_result
            STATE["plans_history"].append({"day": day, "slots": slots, "upgrades": plan_result["upgrades"]})
            resp_payload = {"plan": plan_result}
            if ikey:
                STATE["idempotency"][(self.headers.get("Authorization"), ikey)] = (201, resp_payload)
            return self.send_json(201, resp_payload)

        return self.fail(404, "not_found")

    def calculate_fix_by(self, opened_day: int, severity: int) -> int:
        if severity >= 90:
            return opened_day + 7
        if severity >= 75:
            return opened_day + 14
        if severity >= 50:
            return opened_day + 30
        return opened_day + 90

    def is_deployment_frozen(self, deployment_id: str, day: int) -> bool:
        for f in STATE["freezes"]:
            if f["deployment_id"] == deployment_id and f["from"] <= day <= f["until"]:
                return True
        return False

    def get_open_exposures(self, team_filter: str | None = None, deployment_filter: str | None = None, ecosystem_filter: str | None = None) -> list[dict]:
        exposures = []
        for adv_id, adv in sorted(STATE["advisories"].items(), key=lambda x: x[0]):
            eco = adv["ecosystem"]
            if ecosystem_filter is not None and eco != ecosystem_filter:
                continue
            pkg = adv["package"]
            ranges = adv["ranges"]
            published_day = adv["published_day"]
            severity = adv["severity"]
            fix_by = self.calculate_fix_by(published_day, severity)

            for did, dep in sorted(STATE["deployments"].items(), key=lambda x: x[0]):
                if team_filter is not None and dep["team_id"] != team_filter:
                    continue
                if deployment_filter is not None and did != deployment_filter:
                    continue
                
                running_ver = dep["packages"].get((eco, pkg))
                if running_ver is None:
                    continue
                
                if version_in_ranges(eco, running_ver, ranges):
                    exposures.append({
                        "deployment_id": did,
                        "advisory_id": adv_id,
                        "ecosystem": eco,
                        "package": pkg,
                        "version": running_ver,
                        "opened_day": published_day,
                        "fix_by": fix_by,
                    })
        exposures.sort(key=lambda x: (x["opened_day"], x["advisory_id"], x["deployment_id"]))
        return exposures

    def compute_summary(self, d: int) -> dict:
        exposures = self.get_open_exposures()
        open_exposures_count = len(exposures)
        overdue_count = sum(1 for e in exposures if d > e["fix_by"])
        exploited_open_count = sum(1 for e in exposures if e["advisory_id"] in STATE.get("exploited", []))
        
        total_risk = 0
        for e in exposures:
            did = e["deployment_id"]
            adv_id = e["advisory_id"]
            crit = STATE["deployments"][did]["criticality"]
            sev = STATE["advisories"][adv_id]["severity"]
            total_risk += crit * sev

        return {
            "day": d,
            "open_exposures": open_exposures_count,
            "overdue": overdue_count,
            "exploited_open": exploited_open_count,
            "risk": total_risk,
        }

    def generate_plan(self, day: int, slots: int) -> dict:
        open_exposures = self.get_open_exposures()
        upgrades = []
        
        def compute_slots(upgs):
            plain_count = 0
            shared_slots = set()
            for u in upgs:
                e = u["ecosystem"]
                p = u["package"]
                v = u["version"]
                if e == "plain":
                    plain_count += 1
                else:
                    shared_slots.add((e, p, v))
            return plain_count + len(shared_slots)

        for exp in open_exposures:
            did = exp["deployment_id"]
            eco = exp["ecosystem"]
            pkg = exp["package"]
            dep = STATE["deployments"][did]
            
            if (day % 7) not in dep["windows"] or self.is_deployment_frozen(did, day):
                continue
            
            if any(u["deployment_id"] == did and u["ecosystem"] == eco and u["package"] == pkg for u in upgrades):
                continue

            adv_id = exp["advisory_id"]
            adv = STATE["advisories"][adv_id]
            ranges = adv["ranges"]
            running_ver = exp["version"]

            released_versions = [v for e, p, v, _ in STATE["release_records"] if e == eco and p == pkg]
            released_versions = [v for v in released_versions if (eco, pkg, v) not in STATE["yanks"]]
            released_versions.sort(key=functools.cmp_to_key(lambda a, b: compare_versions(eco, a, b)))

            chosen_ver = None
            for rv in released_versions:
                if not version_in_ranges(eco, rv, ranges):
                    candidate_upgrade = {"deployment_id": did, "ecosystem": eco, "package": pkg, "version": rv}
                    if compute_slots(upgrades + [candidate_upgrade]) <= slots:
                        chosen_ver = rv
                        break
            
            if chosen_ver is not None:
                upgrades.append({"deployment_id": did, "ecosystem": eco, "package": pkg, "version": chosen_ver})

        upgrades.sort(key=lambda x: (x["deployment_id"], x["ecosystem"], x["package"]))
        return {"day": day, "slots": slots, "upgrades": upgrades}

    def handle_dashboard(self):
        html = """<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><title>Exposure Ops Dashboard</title></head>
<body>
<h1>Exposure Ops Dashboard</h1>
<div>
  <input type="text" id="dashboard-token" data-testid="dashboard-token" placeholder="Ops Token">
  <button id="dashboard-open" data-testid="dashboard-open">Open</button>
  <button id="dashboard-refresh" data-testid="dashboard-refresh">Refresh</button>
  <div id="dashboard-error" data-testid="dashboard-error" style="display:none; color:red;"></div>
</div>
<div id="summary-section" style="display:none;">
  <p>Day: <span id="summary-day" data-testid="summary-day">0</span></p>
  <p>Open Exposures: <span id="summary-open-exposures" data-testid="summary-open-exposures">0</span></p>
  <p>Overdue: <span id="summary-overdue" data-testid="summary-overdue">0</span></p>
  <p>Exploited Open: <span id="summary-exploited-open" data-testid="summary-exploited-open">0</span></p>
  <p>Risk: <span id="summary-risk" data-testid="summary-risk">0</span></p>
</div>
<div id="exposures-section" style="display:none;">
  <label for="exposures-ecosystem">Ecosystem:</label>
  <select id="exposures-ecosystem" data-testid="exposures-ecosystem">
    <option value="">All</option>
    <option value="plain">plain</option>
    <option value="wren">wren</option>
    <option value="heron">heron</option>
    <option value="crane">crane</option>
  </select>
  <div id="exposures" data-testid="exposures"></div>
</div>
<script>
async function loadFleet() {
  const token = document.getElementById('dashboard-token').value;
  const eco = document.getElementById('exposures-ecosystem').value;
  const headers = { 'Authorization': 'Bearer ' + token };
  
  try {
    const sumRes = await fetch('/summary', { headers });
    if (!sumRes.ok) {
      document.getElementById('dashboard-error').innerText = 'Unauthorized or error';
      document.getElementById('dashboard-error').style.display = 'block';
      document.getElementById('summary-section').style.display = 'none';
      document.getElementById('exposures-section').style.display = 'none';
      return;
    }
    const sumData = await sumRes.json();
    document.getElementById('dashboard-error').style.display = 'none';
    document.getElementById('summary-section').style.display = 'block';
    document.getElementById('exposures-section').style.display = 'block';
    
    document.getElementById('summary-day').innerText = sumData.day;
    document.getElementById('summary-open-exposures').innerText = sumData.open_exposures;
    document.getElementById('summary-overdue').innerText = sumData.overdue;
    document.getElementById('summary-exploited-open').innerText = sumData.exploited_open;
    document.getElementById('summary-risk').innerText = sumData.risk;

    let expUrl = '/exposures';
    if (eco) expUrl += '?ecosystem=' + eco;
    const expRes = await fetch(expUrl, { headers });
    if (expRes.ok) {
      const expData = await expRes.json();
      const container = document.getElementById('exposures');
      container.innerHTML = '';
      const list = expData.exposures.slice(0, 50);
      for (const e of list) {
        const rowId = 'exposure-' + e.deployment_id + '/' + e.advisory_id;
        const div = document.createElement('div');
        div.id = rowId;
        div.setAttribute('data-testid', rowId);
        
        const pkgSpan = document.createElement('span');
        pkgSpan.setAttribute('data-testid', rowId + '-package');
        pkgSpan.innerText = e.ecosystem + ' ' + e.package;
        
        const verSpan = document.createElement('span');
        verSpan.setAttribute('data-testid', rowId + '-version');
        verSpan.innerText = e.version;

        const dueSpan = document.createElement('span');
        dueSpan.setAttribute('data-testid', rowId + '-due');
        dueSpan.innerText = e.fix_by;

        const stateSpan = document.createElement('span');
        stateSpan.setAttribute('data-testid', rowId + '-state');
        stateSpan.innerText = 'open';

        div.appendChild(pkgSpan);
        div.appendChild(verSpan);
        div.appendChild(dueSpan);
        div.appendChild(stateSpan);
        container.appendChild(div);
      }
    }
  } catch (err) {
    document.getElementById('dashboard-error').innerText = err.message;
    document.getElementById('dashboard-error').style.display = 'block';
  }
}

document.getElementById('dashboard-open').addEventListener('click', loadFleet);
document.getElementById('dashboard-refresh').addEventListener('click', loadFleet);
document.getElementById('exposures-ecosystem').addEventListener('change', loadFleet);
</script>
</body>
</html>
"""
        return self.send_html(200, html)


def main():
    port = int(os.environ.get("PORT", 8080))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"Exposure Stage 2 service running on port {port}")
    server.serve_forever()


if __name__ == "__main__":
    main()

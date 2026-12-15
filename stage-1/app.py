"""Exposure Stage 1 Backend Service."""
from __future__ import annotations

import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

# Global State
STATE = {
    "day": 0,
    "teams": {},  # team_id -> token
    "deployments": {},  # deployment_id -> {deployment_id, team_id, criticality, windows, packages (pkg->ver), last_scan_day}
    "tokens": {},  # token -> {"role": ..., "team_id": ...}
    "releases": set(),  # set of (package, version) tuples
    "release_records": [],  # list of {"package": ..., "version": ..., "day": ...}
    "advisories": {},  # advisory_id -> {advisory_id, package, ranges, severity, likelihood, published_day, exploited_day}
    "scans_history": [],  # list of {"deployment_id": ..., "day": ..., "packages": {...}}
    "plans": {},  # day -> plan dict
    "plans_history": [],  # list of {"day": ..., "slots": ..., "upgrades": [...]}
    "idempotency": {},  # (token, key) -> cached response
}


def parse_version(v: str) -> tuple[int, int, int] | None:
    if not isinstance(v, str):
        return None
    if not re.fullmatch(r"(?:0|[1-9]\d{0,8})\.(?:0|[1-9]\d{0,8})\.(?:0|[1-9]\d{0,8})", v):
        return None
    parts = v.split(".")
    return (int(parts[0]), int(parts[1]), int(parts[2]))


def compare_versions(v1: str, v2: str) -> int:
    t1 = parse_version(v1)
    t2 = parse_version(v2)
    if t1 < t2:
        return -1
    if t1 > t2:
        return 1
    return 0


def validate_name(name: str) -> bool:
    return bool(isinstance(name, str) and re.fullmatch(r"^[a-z0-9][a-z0-9-]{0,63}$", name))


def validate_id(id_str: str) -> bool:
    return bool(isinstance(id_str, str) and re.fullmatch(r"^[A-Za-z0-9_.:-]{1,64}$", id_str))


def validate_range(r: dict) -> bool:
    if not isinstance(r, dict) or set(r.keys()) != {"introduced", "fixed"}:
        return False
    intro = r["introduced"]
    fixed = r["fixed"]
    iv = None
    fv = None
    if intro is not None:
        iv = parse_version(intro)
        if iv is None:
            return False
    if fixed is not None:
        fv = parse_version(fixed)
        if fv is None:
            return False
    if iv is not None and fv is not None and iv >= fv:
        return False
    return True


def version_in_range(v: str, r: dict) -> bool:
    intro = r["introduced"]
    fixed = r["fixed"]
    if intro is not None and compare_versions(v, intro) < 0:
        return False
    if fixed is not None and compare_versions(v, fixed) >= 0:
        return False
    return True


def version_in_ranges(v: str, ranges: list[dict]) -> bool:
    return any(version_in_range(v, r) for r in ranges)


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
                    "packages": {},
                    "last_scan_day": None,
                }
            return self.send_json(204, None)

        if method == "GET" and path == "/_test/export":
            export_data = {
                "day": STATE["day"],
                "teams": STATE["teams"],
                "deployments": STATE["deployments"],
                "tokens": STATE["tokens"],
                "releases": list(STATE["releases"]),
                "release_records": STATE["release_records"],
                "advisories": STATE["advisories"],
                "scans_history": STATE["scans_history"],
                "plans": {str(k): v for k, v in STATE["plans"].items()},
                "plans_history": STATE["plans_history"],
                "idempotency": {str(k): v for k, v in STATE["idempotency"].items()},
            }
            return self.send_json(200, export_data)

        if method == "POST" and path == "/_test/import":
            data = self.body()
            if data is None or not isinstance(data, dict):
                return self.fail(422, "validation_failed")
            try:
                STATE["day"] = data["day"]
                STATE["teams"] = data["teams"]
                STATE["deployments"] = data["deployments"]
                STATE["tokens"] = data["tokens"]
                STATE["releases"] = {tuple(x) for x in data["releases"]}
                STATE["release_records"] = data["release_records"]
                STATE["advisories"] = data["advisories"]
                STATE["scans_history"] = data["scans_history"]
                STATE["plans"] = {int(k): v for k, v in data.get("plans", {}).items()}
                STATE["plans_history"] = data["plans_history"]
                STATE["idempotency"] = {}
                for k, v in data["idempotency"].items():
                    if k.startswith("('") and k.endswith("')"):
                        inner = k[2:-2]
                        parts = inner.split("', '")
                        if len(parts) == 2:
                            STATE["idempotency"][(parts[0], parts[1])] = v
                    else:
                        STATE["idempotency"][k] = v
            except Exception:
                return self.fail(422, "validation_failed")
            return self.send_json(204, None)

        auth_res = self.authenticate()
        if auth_res is None:
            return self.fail(401, "unauthenticated")
        role, team_id = auth_res

        is_mutation = method == "POST"
        idem_key = self.headers.get("Idempotency-Key")
        if is_mutation:
            if not idem_key or not isinstance(idem_key, str) or not (1 <= len(idem_key) <= 200):
                return self.fail(422, "validation_failed")

        if method == "GET" and path == "/summary":
            if role != "ops":
                return self.fail(403, "forbidden")
            return self.send_json(200, self.compute_summary(STATE["day"]))

        if method == "GET" and path == "/exposures":
            if role not in ("team", "ops"):
                return self.fail(403, "forbidden")
            q_dep = query_params.get("deployment_id", [None])[0]
            q_limit = query_params.get("limit", ["100"])[0]
            q_after = query_params.get("after", [None])[0]

            try:
                limit = int(q_limit)
            except ValueError:
                return self.fail(422, "validation_failed")
            if not (1 <= limit <= 500):
                return self.fail(422, "validation_failed")

            if q_dep is not None:
                if q_dep not in STATE["deployments"]:
                    return self.fail(404, "not_found")
                dep = STATE["deployments"][q_dep]
                if role == "team" and dep["team_id"] != team_id:
                    return self.fail(404, "not_found")

            after_dep, after_adv = None, None
            if q_after is not None:
                if "/" not in q_after:
                    return self.fail(422, "validation_failed")
                parts = q_after.split("/", 1)
                after_dep, after_adv = parts[0], parts[1]

            exposures = self.get_open_exposures(team_id if role == "team" else None, q_dep)
            exposures.sort(key=lambda x: (x["deployment_id"], x["advisory_id"]))

            if after_dep is not None and after_adv is not None:
                filtered = []
                for e in exposures:
                    if (e["deployment_id"], e["advisory_id"]) > (after_dep, after_adv):
                        filtered.append(e)
                exposures = filtered

            has_more = len(exposures) > limit
            page = exposures[:limit]
            return self.send_json(200, {"exposures": page, "has_more": has_more})

        if method == "GET" and re.fullmatch(r"/deployments/([A-Za-z0-9_.:-]{1,64})", path):
            m = re.fullmatch(r"/deployments/([A-Za-z0-9_.:-]{1,64})", path)
            did = m.group(1)
            if did not in STATE["deployments"]:
                return self.fail(404, "not_found")
            dep = STATE["deployments"][did]
            if role == "team" and dep["team_id"] != team_id:
                return self.fail(404, "not_found")
            if role not in ("team", "ops"):
                return self.fail(403, "forbidden")
            packages_list = [{"package": pkg, "version": ver} for pkg, ver in sorted(dep["packages"].items())]
            resp_dep = {
                "deployment_id": dep["deployment_id"],
                "team_id": dep["team_id"],
                "criticality": dep["criticality"],
                "windows": dep["windows"],
                "packages": packages_list,
                "last_scan_day": dep["last_scan_day"],
            }
            return self.send_json(200, {"deployment": resp_dep})

        if method == "GET" and re.fullmatch(r"/advisories/([A-Za-z0-9_.:-]{1,64})", path):
            if role != "ops":
                return self.fail(403, "forbidden")
            m = re.fullmatch(r"/advisories/([A-Za-z0-9_.:-]{1,64})", path)
            aid = m.group(1)
            if aid not in STATE["advisories"]:
                return self.fail(404, "not_found")
            return self.send_json(200, {"advisory": STATE["advisories"][aid]})

        data = self.body()
        if data is None or not isinstance(data, dict):
            return self.fail(422, "validation_failed")

        auth_token = self.headers.get("Authorization", "")[7:].strip()
        idem_cache_key = (auth_token, idem_key)
        if idem_cache_key in STATE["idempotency"]:
            cached = STATE["idempotency"][idem_cache_key]
            if cached["path"] != path or cached["body"] != data:
                return self.fail(409, "idempotency_key_reuse")
            return self.send_json(cached["status"], cached["body_resp"])

        req_day = data.get("day")
        if not isinstance(req_day, int) or req_day < 0:
            return self.fail(422, "validation_failed")

        if req_day < STATE["day"]:
            return self.fail(409, "stale_time")

        resp_status, resp_body = self.handle_mutation(role, team_id, path, data, req_day)

        STATE["idempotency"][idem_cache_key] = {
            "path": path,
            "body": data,
            "status": resp_status,
            "body_resp": resp_body,
        }
        return self.send_json(resp_status, resp_body)

    def handle_mutation(self, role: str, team_id: str | None, path: str, data: dict, req_day: int):
        if path == "/tokens":
            if role != "ops":
                return 403, {"error": {"code": "forbidden", "message": "forbidden"}}
            keys = set(data.keys()) - {"day"}
            has_team_id = "team_id" in keys
            role_val = data.get("role")
            new_token = data.get("token")
            if not isinstance(new_token, str) or not new_token:
                return 422, {"error": {"code": "validation_failed", "message": "validation_failed"}}

            target_role = None
            target_team_id = data.get("team_id")
            if "role" in data:
                if data["role"] in ("feed", "scanner"):
                    target_role = data["role"]
                elif data["role"] == "team":
                    target_role = "team"
            elif "feed" in keys:
                target_role = "feed"
            elif "scanner" in keys:
                target_role = "scanner"
            elif has_team_id:
                target_role = "team"

            if target_role not in ("feed", "scanner", "team"):
                return 422, {"error": {"code": "validation_failed", "message": "validation_failed"}}

            if target_role == "team":
                if not target_team_id or target_team_id not in STATE["teams"]:
                    return 404, {"error": {"code": "not_found", "message": "not_found"}}
            else:
                if target_team_id is not None:
                    return 422, {"error": {"code": "validation_failed", "message": "validation_failed"}}

            if new_token in STATE["tokens"]:
                return 409, {"error": {"code": "token_taken", "message": "token_taken"}}

            old_token_to_remove = None
            for tkn, info in STATE["tokens"].items():
                if target_role in ("feed", "scanner") and info["role"] == target_role:
                    old_token_to_remove = tkn
                    break
                elif target_role == "team" and info["role"] == "team" and info.get("team_id") == target_team_id:
                    old_token_to_remove = tkn
                    break

            if old_token_to_remove:
                del STATE["tokens"][old_token_to_remove]

            if target_role == "team":
                STATE["teams"][target_team_id] = new_token
                STATE["tokens"][new_token] = {"role": "team", "team_id": target_team_id}
                resp = {"token": {"team_id": target_team_id, "day": req_day}}
            else:
                STATE["tokens"][new_token] = {"role": target_role}
                resp = {"token": {target_role: True, "day": req_day}}

            STATE["day"] = max(STATE["day"], req_day)
            return 200, resp

        if path == "/releases":
            if role != "feed":
                return 403, {"error": {"code": "forbidden", "message": "forbidden"}}
            pkg = data.get("package")
            ver = data.get("version")
            if not validate_name(pkg) or parse_version(ver) is None:
                return 422, {"error": {"code": "validation_failed", "message": "validation_failed"}}
            rel_key = (pkg, ver)
            if rel_key in STATE["releases"]:
                return 409, {"error": {"code": "already_released", "message": "already_released"}}
            STATE["releases"].add(rel_key)
            STATE["release_records"].append({"package": pkg, "version": ver, "day": req_day})
            STATE["day"] = max(STATE["day"], req_day)
            return 201, {"release": {"package": pkg, "version": ver, "day": req_day}}

        if path == "/advisories":
            if role != "feed":
                return 403, {"error": {"code": "forbidden", "message": "forbidden"}}
            aid = data.get("advisory_id")
            pkg = data.get("package")
            ranges = data.get("ranges")
            severity = data.get("severity")
            likelihood = data.get("likelihood")
            if not validate_id(aid) or not validate_name(pkg) or not isinstance(ranges, list) or not (1 <= len(ranges) <= 10) or not all(validate_range(r) for r in ranges) or not isinstance(severity, int) or not (0 <= severity <= 100) or not isinstance(likelihood, int) or not (0 <= likelihood <= 1000):
                return 422, {"error": {"code": "validation_failed", "message": "validation_failed"}}
            if aid in STATE["advisories"]:
                return 409, {"error": {"code": "already_exists", "message": "already_exists"}}
            adv = {
                "advisory_id": aid,
                "package": pkg,
                "ranges": ranges,
                "severity": severity,
                "likelihood": likelihood,
                "published_day": req_day,
                "exploited_day": None,
            }
            STATE["advisories"][aid] = adv
            STATE["day"] = max(STATE["day"], req_day)
            return 201, {"advisory": adv}

        if re.fullmatch(r"/advisories/([A-Za-z0-9_.:-]{1,64})/exploited", path):
            if role != "feed":
                return 403, {"error": {"code": "forbidden", "message": "forbidden"}}
            m = re.fullmatch(r"/advisories/([A-Za-z0-9_.:-]{1,64})/exploited", path)
            aid = m.group(1)
            if aid not in STATE["advisories"]:
                return 404, {"error": {"code": "not_found", "message": "not_found"}}
            adv = STATE["advisories"][aid]
            if adv["exploited_day"] is not None:
                return 409, {"error": {"code": "already_exploited", "message": "already_exploited"}}
            adv["exploited_day"] = req_day
            STATE["day"] = max(STATE["day"], req_day)
            return 200, {"advisory": adv}

        if re.fullmatch(r"/deployments/([A-Za-z0-9_.:-]{1,64})/scans", path):
            if role != "scanner":
                return 403, {"error": {"code": "forbidden", "message": "forbidden"}}
            m = re.fullmatch(r"/deployments/([A-Za-z0-9_.:-]{1,64})/scans", path)
            did = m.group(1)
            if did not in STATE["deployments"]:
                return 404, {"error": {"code": "not_found", "message": "not_found"}}
            pkgs_input = data.get("packages")
            if not isinstance(pkgs_input, list):
                return 422, {"error": {"code": "validation_failed", "message": "validation_failed"}}

            new_packages = {}
            seen_pkgs = set()
            for p_item in pkgs_input:
                if not isinstance(p_item, dict):
                    return 422, {"error": {"code": "validation_failed", "message": "validation_failed"}}
                pkg = p_item.get("package")
                ver = p_item.get("version")
                if not validate_name(pkg) or parse_version(ver) is None:
                    return 422, {"error": {"code": "validation_failed", "message": "validation_failed"}}
                if pkg in seen_pkgs:
                    return 422, {"error": {"code": "validation_failed", "message": "validation_failed"}}
                seen_pkgs.add(pkg)
                if (pkg, ver) not in STATE["releases"]:
                    return 409, {"error": {"code": "unknown_release", "message": "unknown_release"}}
                new_packages[pkg] = ver

            dep = STATE["deployments"][did]
            dep["packages"] = new_packages
            dep["last_scan_day"] = req_day
            STATE["scans_history"].append({"deployment_id": did, "day": req_day, "packages": dict(new_packages)})
            STATE["day"] = max(STATE["day"], req_day)

            packages_list = [{"package": pkg, "version": ver} for pkg, ver in sorted(dep["packages"].items())]
            resp_dep = {
                "deployment_id": dep["deployment_id"],
                "team_id": dep["team_id"],
                "criticality": dep["criticality"],
                "windows": dep["windows"],
                "packages": packages_list,
                "last_scan_day": dep["last_scan_day"],
            }
            return 200, {"deployment": resp_dep}

        if re.fullmatch(r"/deployments/([A-Za-z0-9_.:-]{1,64})/changes", path):
            if role != "ops":
                return 403, {"error": {"code": "forbidden", "message": "forbidden"}}
            m = re.fullmatch(r"/deployments/([A-Za-z0-9_.:-]{1,64})/changes", path)
            did = m.group(1)
            if did not in STATE["deployments"]:
                return 404, {"error": {"code": "not_found", "message": "not_found"}}
            crit = data.get("criticality")
            wins = data.get("windows")
            if crit is None and wins is None:
                return 422, {"error": {"code": "validation_failed", "message": "validation_failed"}}
            dep = STATE["deployments"][did]
            if crit is not None:
                if not isinstance(crit, int) or not (1 <= crit <= 5):
                    return 422, {"error": {"code": "validation_failed", "message": "validation_failed"}}
                dep["criticality"] = crit
            if wins is not None:
                if not isinstance(wins, list) or not wins or not all(isinstance(w, int) and 0 <= w <= 6 for w in wins):
                    return 422, {"error": {"code": "validation_failed", "message": "validation_failed"}}
                dep["windows"] = sorted(list(set(wins)))

            STATE["day"] = max(STATE["day"], req_day)
            packages_list = [{"package": pkg, "version": ver} for pkg, ver in sorted(dep["packages"].items())]
            resp_dep = {
                "deployment_id": dep["deployment_id"],
                "team_id": dep["team_id"],
                "criticality": dep["criticality"],
                "windows": dep["windows"],
                "packages": packages_list,
                "last_scan_day": dep["last_scan_day"],
            }
            return 200, {"deployment": resp_dep}

        if path == "/plans":
            if role != "ops":
                return 403, {"error": {"code": "forbidden", "message": "forbidden"}}
            slots = data.get("slots")
            if not isinstance(slots, int) or not (0 <= slots <= 1000):
                return 422, {"error": {"code": "validation_failed", "message": "validation_failed"}}
            if req_day in STATE["plans"]:
                return 409, {"error": {"code": "already_planned", "message": "already_planned"}}

            plan = self.generate_plan(req_day, slots)
            STATE["plans"][req_day] = plan
            STATE["plans_history"].append(plan)
            STATE["day"] = max(STATE["day"], req_day)
            return 201, {"plan": plan}

        return 404, {"error": {"code": "not_found", "message": "not_found"}}

    def calculate_fix_by(self, opened_day: int, severity: int) -> int:
        if severity >= 90:
            return opened_day + 7
        elif severity >= 70:
            return opened_day + 30
        elif severity >= 40:
            return opened_day + 90
        else:
            return opened_day + 180

    def get_open_exposures(self, team_filter: str | None = None, deployment_filter: str | None = None) -> list[dict]:
        current_d = STATE["day"]
        advisories = STATE["advisories"]
        current_dep_pkgs = {did: {} for did in STATE["deployments"]}
        events = []
        for sc in STATE["scans_history"]:
            events.append(("scan", sc["day"], sc))
        for pl in STATE["plans_history"]:
            events.append(("plan", pl["day"], pl))
        events.sort(key=lambda x: x[1])

        event_idx = 0
        current_open = {} # (did, aid) -> exposure object

        for d in range(current_d + 1):
            while event_idx < len(events) and events[event_idx][1] == d:
                ev_type, ev_day, ev_data = events[event_idx]
                event_idx += 1
                if ev_type == "scan":
                    did = ev_data["deployment_id"]
                    current_dep_pkgs[did] = dict(ev_data["packages"])

            for did, dep in STATE["deployments"].items():
                if team_filter and dep["team_id"] != team_filter:
                    continue
                if deployment_filter and did != deployment_filter:
                    continue
                
                pkgs = current_dep_pkgs[did]
                for aid, adv in advisories.items():
                    if d < adv["published_day"]:
                        continue
                    pkg = adv["package"]
                    ver = pkgs.get(pkg)
                    is_exposed = False
                    if ver is not None and version_in_ranges(ver, adv["ranges"]):
                        is_exposed = True

                    key = (did, aid)
                    if is_exposed:
                        if key not in current_open:
                            opened_day = d
                            fix_by = self.calculate_fix_by(opened_day, adv["severity"])
                            current_open[key] = {
                                "deployment_id": did,
                                "advisory_id": aid,
                                "package": pkg,
                                "version": ver,
                                "opened_day": opened_day,
                                "fix_by": fix_by,
                                "exploited": adv["exploited_day"] is not None and adv["exploited_day"] <= current_d,
                                "overdue": current_d > fix_by,
                            }
                        else:
                            current_open[key]["version"] = ver
                            current_open[key]["exploited"] = adv["exploited_day"] is not None and adv["exploited_day"] <= current_d
                            current_open[key]["overdue"] = current_d > current_open[key]["fix_by"]
                    else:
                        if key in current_open:
                            del current_open[key]

        result = []
        for key, exp in current_open.items():
            adv = STATE["advisories"][key[1]]
            exp["exploited"] = adv["exploited_day"] is not None and adv["exploited_day"] <= current_d
            exp["overdue"] = current_d > exp["fix_by"]
            result.append(exp)
        return result

    def compute_summary(self, d: int) -> dict:
        open_exps = self.get_open_exposures(None, None)
        overdue_count = sum(1 for e in open_exps if d > e["fix_by"])
        exploited_open_count = sum(1 for e in open_exps if e["exploited"])
        
        total_risk = 0
        for e in open_exps:
            did = e["deployment_id"]
            aid = e["advisory_id"]
            crit = STATE["deployments"][did]["criticality"]
            sev = STATE["advisories"][aid]["severity"]
            exploited_day = STATE["advisories"][aid]["exploited_day"]
            mult_exp = 10 if (exploited_day is not None and exploited_day <= d) else 1
            mult_over = 5 if d > e["fix_by"] else 1
            weight = crit * sev * mult_exp * mult_over
            total_risk += weight

        return {
            "day": d,
            "open_exposures": len(open_exps),
            "overdue": overdue_count,
            "exploited_open": exploited_open_count,
            "risk": total_risk,
        }

    def generate_plan(self, day: int, slots: int) -> dict:
        # Policy §14:
        # For a plan, list each open exposure on a deployment whose windows include the plan's day (day mod 7 in windows)
        # and which some released version newer than the one the deployment runs would close.
        # Rank them by weight on that day, highest first; on a tie, lower deployment_id, then lower advisory_id.
        # Take them in order: if the plan has no upgrade yet for that deployment and package,
        # add one to the oldest released version newer than the one the deployment runs that lies outside every range of that advisory.
        # Stop when the plan has `slots` upgrades or the list ends.

        upgrades = []
        if slots <= 0:
            return {"day": day, "slots": slots, "upgrades": upgrades}

        # Check which deployments have windows including day
        day_mod = day % 7
        eligible_deployments = {}
        for did, dep in STATE["deployments"].items():
            if day_mod in dep["windows"]:
                eligible_deployments[did] = dep

        if not eligible_deployments:
            return {"day": day, "slots": slots, "upgrades": upgrades}

        open_exps = self.get_open_exposures(None, None)
        # Filter for eligible deployments
        candidate_exps = [e for e in open_exps if e["deployment_id"] in eligible_deployments]

        # Calculate weight for each open exposure on this day
        scored_exps = []
        for e in candidate_exps:
            did = e["deployment_id"]
            aid = e["advisory_id"]
            crit = STATE["deployments"][did]["criticality"]
            sev = STATE["advisories"][aid]["severity"]
            exploited_day = STATE["advisories"][aid]["exploited_day"]
            mult_exp = 10 if (exploited_day is not None and exploited_day <= day) else 1
            mult_over = 5 if day > e["fix_by"] else 1
            weight = crit * sev * mult_exp * mult_over

            # Check if some released version newer than current version would close it (i.e. outside advisory ranges)
            current_ver = e["version"]
            pkg = e["package"]
            adv = STATE["advisories"][aid]

            # Find released versions newer than current_ver
            newer_releases = []
            for (rel_pkg, rel_ver) in STATE["releases"]:
                if rel_pkg == pkg and compare_versions(rel_ver, current_ver) > 0:
                    newer_releases.append(rel_ver)
            # Sort newer releases from oldest to newest (or as needed)
            newer_releases.sort(key=lambda v: parse_version(v))

            # Find one that lies outside every range of that advisory (closes exposure)
            closing_ver = None
            for rv in newer_releases:
                if not version_in_ranges(rv, adv["ranges"]):
                    closing_ver = rv
                    break

            if closing_ver is not None:
                scored_exps.append({
                    "exposure": e,
                    "weight": weight,
                    "deployment_id": did,
                    "advisory_id": aid,
                    "package": pkg,
                    "current_version": current_ver,
                    "closing_version": closing_ver,
                })

        # Rank by weight highest first; on tie, lower deployment_id, then lower advisory_id
        scored_exps.sort(key=lambda x: (-x["weight"], x["deployment_id"], x["advisory_id"]))

        planned_deployments_packages = set() # (did, pkg)
        for item in scored_exps:
            if len(upgrades) >= slots:
                break
            did = item["deployment_id"]
            pkg = item["package"]
            if (did, pkg) in planned_deployments_packages:
                continue

            # Add upgrade to oldest released version newer than current version that lies outside every range of that advisory
            current_ver = item["current_version"]
            adv = STATE["advisories"][item["advisory_id"]]
            
            newer_releases = []
            for (rel_pkg, rel_ver) in STATE["releases"]:
                if rel_pkg == pkg and compare_versions(rel_ver, current_ver) > 0:
                    newer_releases.append(rel_ver)
            newer_releases.sort(key=lambda v: parse_version(v))

            chosen_ver = None
            for rv in newer_releases:
                if not version_in_ranges(rv, adv["ranges"]):
                    chosen_ver = rv
                    break

            if chosen_ver is not None:
                upgrades.append({
                    "deployment_id": did,
                    "package": pkg,
                    "version": chosen_ver,
                })
                planned_deployments_packages.add((did, pkg))

        return {"day": day, "slots": slots, "upgrades": upgrades}


class Server(ThreadingHTTPServer):
    request_queue_size = 256
    daemon_threads = True


def main():
    port = int(os.environ.get("PORT", "8080"))
    print(f"Exposure Stage 1 listening on 0.0.0.0:{port}", flush=True)
    Server(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()

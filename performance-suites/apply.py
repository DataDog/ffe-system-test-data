#!/usr/bin/env python3
"""Creates or updates the benchmark flags in the Datadog staging org through the public Feature Flags API.

The script reads build/<profile>.flags.json (run generate.py first) and, for each flag:
  1. creates the flag with its variants, or updates its tags and variants,
  2. overwrites its allocations in the target environment (PUT .../allocations),
  3. enables the flag in the target environment.

Rules:
  - The script writes only flags whose key starts with "bench-". Other flags are never touched.
  - Every flag has the tag "bench:<profile>".
  - It is idempotent. A second run with the same input makes no changes. A local state file
    (build/apply-state-<env>.json) skips flags already applied with the same content; --force ignores it.
  - --delete archives the profile's flags (the public API has no flag delete). A later apply unarchives them.

Credentials come from the environment: DD_API_KEY and DD_APP_KEY for the staging org.
DD_SITE defaults to datad0g.com. The script never prints a key.

Usage:
  python3 apply.py --env bench-small --profile small --profile workflows
  python3 apply.py --env bench-large --profile large --profile workflows --workers 8
  python3 apply.py --env bench-small --profile small --delete
  python3 apply.py --env bench-small --ensure-env           # create the environment only
  python3 apply.py --env bench-large --profile large --dry-run   # no API calls, no credentials
"""
import argparse
import concurrent.futures
import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
BUILD = ROOT / "build"
KEY_PREFIX = "bench-"
FLAGS = "/api/v2/feature-flags"
ENVIRONMENTS = "/api/v2/feature-flags/environments"


# The staging org allows 100 writes per minute for all users together (ffe_feature_flags_write).
WRITES_PER_MINUTE = 90


class Api:
    def __init__(self, site, api_key, app_key, writes_per_minute=WRITES_PER_MINUTE):
        self.base = f"https://dd.{site}"
        self.local = threading.local()
        self.write_interval = 60.0 / writes_per_minute
        self.write_lock = threading.Lock()
        self.next_write = 0.0
        self.headers = {"DD-API-KEY": api_key, "DD-APPLICATION-KEY": app_key, "Content-Type": "application/json"}

    def session(self):
        if not hasattr(self.local, "session"):
            self.local.session = requests.Session()
            self.local.session.headers.update(self.headers)
        return self.local.session

    def throttle_write(self):
        """Spaces writes from all threads evenly, so workers do not hit the limit together."""
        with self.write_lock:
            now = time.monotonic()
            wait = self.next_write - now
            self.next_write = max(now, self.next_write) + self.write_interval
        if wait > 0:
            time.sleep(wait)

    def call(self, method, path, body=None, params=None, ok=(200, 201, 204)):
        for attempt in range(30):
            if method != "GET":
                self.throttle_write()
            response = self.session().request(method, self.base + path, json=body, params=params, timeout=120)
            if response.status_code in ok:
                return response.json() if response.content else None
            if response.status_code == 429 or response.status_code >= 500:
                reset = response.headers.get("x-ratelimit-reset")
                time.sleep(float(reset) + 0.5 if reset and reset.isdigit() else min(60, 2 ** min(attempt, 6)))
                continue
            raise ApiError(method, path, response)
        raise ApiError(method, path, response)


class ApiError(Exception):
    def __init__(self, method, path, response):
        self.status = response.status_code
        super().__init__(f"{method} {path} -> {response.status_code}: {response.text[:600]}")


def paginate(api, path, params):
    offset, items = 0, []
    while True:
        page = api.call("GET", path, params={**params, "page[limit]": 100, "page[offset]": offset})
        data = page.get("data", [])
        items.extend(data)
        nxt = (page.get("meta") or {}).get("page", {}).get("next_offset")
        if not data or nxt is None or nxt <= offset:
            return items
        offset = nxt


def ensure_environment(api, name):
    if not name.startswith(KEY_PREFIX):
        sys.exit(f"refusing environment {name!r}: the name must start with {KEY_PREFIX!r}")
    for env in api.call("GET", ENVIRONMENTS, params={"name": name}).get("data", []):
        if env["attributes"]["name"] == name:
            return env["id"]
    body = {"data": {"type": "environments", "attributes": {
        "name": name, "queries": [name], "is_production": False, "require_feature_flag_approval": False}}}
    env = api.call("POST", ENVIRONMENTS, body)["data"]
    print(f"created environment {name} ({env['id']})")
    return env["id"]


def existing_flags(api):
    """All flags with the bench- prefix, archived or not, by key."""
    found = {}
    for archived in ("false", "true"):
        for flag in paginate(api, FLAGS, {"search": KEY_PREFIX, "is_archived": archived}):
            key = flag["attributes"]["key"]
            if key.startswith(KEY_PREFIX):
                found[key] = flag
    return found


def allocation_key(env_name, flag, alloc):
    """Allocation keys must be unique across flags and environments, so they carry both."""
    return f"{flag['key']}--{env_name}--{alloc['key']}"


def allocation_body(env_name, flag, variant_ids, allocation_ids):
    """The allocations endpoint takes variant IDs, not variant keys.

    A re-sent allocation must carry its existing ID, or the overwrite fails with 409.
    """
    data = []
    for alloc in flag["allocations"]:
        key = allocation_key(env_name, flag, alloc)
        attributes = {
            "name": alloc["key"], "key": key, "type": alloc["type"],
            "targeting_rules": alloc.get("targeting_rules", []),
            "variant_weights": [{"variant_id": variant_ids[k], "value": v} for k, v in alloc["variant_weights"].items() if v > 0],
        }
        if key in allocation_ids:
            attributes["id"] = allocation_ids[key]
        data.append({"type": "allocations", "attributes": attributes})
    return {"data": data}


def digest(flag):
    return hashlib.sha256(json.dumps(flag, sort_keys=True).encode()).hexdigest()


def apply_flag(api, env_id, env_name, flag, current):
    key = flag["key"]
    assert key.startswith(KEY_PREFIX), key
    created = current is None
    if created:
        body = {"data": {"type": "feature-flags", "attributes": {
            "key": key, "name": flag["name"], "value_type": flag["value_type"], "variants": flag["variants"],
            "default_variant_key": flag["default_variant_key"], "tags": flag["tags"]}}}
        current = api.call("POST", FLAGS, body)["data"]
    else:
        attrs = current["attributes"]
        if attrs.get("archived_at"):
            api.call("POST", f"{FLAGS}/{current['id']}/unarchive")
        if sorted(attrs.get("tags") or []) != sorted(flag["tags"]) or attrs.get("name") != flag["name"]:
            api.call("PUT", f"{FLAGS}/{current['id']}", {"data": {"type": "feature-flags", "attributes": {
                "name": flag["name"], "tags": flag["tags"]}}})
        have = {v["key"]: v for v in attrs.get("variants", [])}
        for v in flag["variants"]:
            if v["key"] not in have:
                api.call("POST", f"{FLAGS}/{current['id']}/variants", {"data": {"type": "variants", "attributes": v}})
            elif have[v["key"]]["value"] != v["value"]:
                api.call("PUT", f"{FLAGS}/{current['id']}/variants/{have[v['key']]['id']}",
                         {"data": {"type": "variants", "attributes": {"name": v["name"], "value": v["value"]}}})
    flag_id = current["id"]
    if created:
        detail = current
    else:
        detail = api.call("GET", f"{FLAGS}/{flag_id}")["data"]
    variant_ids = {v["key"]: v["id"] for v in detail["attributes"].get("variants", [])}
    allocation_ids = {a["key"]: a["id"]
                      for fe in detail["attributes"].get("feature_flag_environments") or []
                      if fe["environment_id"] == env_id for a in fe.get("allocations") or []}
    api.call("PUT", f"{FLAGS}/{flag_id}/environments/{env_id}/allocations",
             allocation_body(env_name, flag, variant_ids, allocation_ids))
    enabled = any(fe["environment_id"] == env_id and fe.get("status") == "ENABLED"
                  for fe in detail["attributes"].get("feature_flag_environments") or [])
    if not enabled:
        api.call("POST", f"{FLAGS}/{flag_id}/environments/{env_id}/enable")
    return flag_id


def load_flags(profile):
    path = BUILD / f"{profile}.flags.json"
    if not path.exists():
        sys.exit(f"{path} is missing: run generate.py first")
    flags = json.loads(path.read_text())
    bad = [f["key"] for f in flags if not f["key"].startswith(KEY_PREFIX)]
    if bad:
        sys.exit(f"refusing keys without the {KEY_PREFIX!r} prefix: {bad[:5]}")
    return flags


def dry_run(args):
    """Checks the input and prints the planned requests. Needs no credentials."""
    if not args.env.startswith(KEY_PREFIX):
        sys.exit(f"refusing environment {args.env!r}: the name must start with {KEY_PREFIX!r}")
    flags = [f for p in args.profile for f in load_flags(p)]
    fake_ids = {}
    total_bytes = 0
    for flag in flags:
        ids = {v["key"]: f"<variant {v['key']}>" for v in flag["variants"]}
        missing = {k for a in flag["allocations"] for k in a["variant_weights"]} - set(ids)
        if missing:
            sys.exit(f"{flag['key']}: allocation weights name unknown variants {sorted(missing)}")
        body = allocation_body(args.env, flag, ids, fake_ids)
        total_bytes += len(json.dumps(body))
    action = "archive" if args.delete else "create or update, overwrite allocations, enable"
    print(f"environment {args.env}: {len(flags)} flags to {action}")
    print(f"requests: up to {len(flags) * (1 if args.delete else 4)}; allocation payload {total_bytes} bytes")
    for flag in flags[:5]:
        print(f"  {flag['key']} {flag['value_type']} variants={len(flag['variants'])} allocations={len(flag['allocations'])}")
    return 0


def main():
    sys.stdout.reconfigure(line_buffering=True)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env", required=True, help="environment name, for example bench-small")
    parser.add_argument("--profile", action="append", default=[], choices=["small", "large", "workflows"])
    parser.add_argument("--ensure-env", action="store_true", help="create the environment and stop")
    parser.add_argument("--delete", action="store_true", help="archive the profile's flags")
    parser.add_argument("--force", action="store_true", help="ignore the local state file")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--writes-per-minute", type=int, default=WRITES_PER_MINUTE)
    parser.add_argument("--dry-run", action="store_true", help="print the planned requests; make no API calls")
    args = parser.parse_args()

    if args.dry_run:
        return dry_run(args)

    api_key, app_key = os.environ.get("DD_API_KEY"), os.environ.get("DD_APP_KEY")
    if not api_key or not app_key:
        sys.exit("DD_API_KEY and DD_APP_KEY must be set for the staging org")
    site = os.environ.get("DD_SITE", "datad0g.com")
    if site != "datad0g.com" and not os.environ.get("BENCH_ALLOW_NON_STAGING"):
        sys.exit(f"refusing DD_SITE={site}: this script writes to staging only")
    api = Api(site, api_key, app_key, args.writes_per_minute)

    env_id = ensure_environment(api, args.env)
    if args.ensure_env:
        print(f"environment {args.env}: {env_id}")
        return 0

    current = existing_flags(api)
    flags = [f for p in args.profile for f in load_flags(p)]

    if args.delete:
        for flag in flags:
            found = current.get(flag["key"])
            if found and not found["attributes"].get("archived_at"):
                api.call("POST", f"{FLAGS}/{found['id']}/archive")
        print(f"archived {len(flags)} flags")
        return 0

    state_path = BUILD / f"apply-state-{args.env}.json"
    state = {} if args.force or not state_path.exists() else json.loads(state_path.read_text())
    todo = [f for f in flags if args.force or f["key"] not in current or state.get(f["key"]) != digest(f)
            or current[f["key"]]["attributes"].get("archived_at")]
    print(f"{len(flags)} flags, {len(todo)} to apply, {len(flags) - len(todo)} unchanged")

    lock = threading.Lock()
    errors = []
    done = 0

    def work(flag):
        nonlocal done
        try:
            apply_flag(api, env_id, args.env, flag, current.get(flag["key"]))
            with lock:
                state[flag["key"]] = digest(flag)
                done += 1
                if done % 100 == 0:
                    print(f"  applied {done}/{len(todo)}", flush=True)
                    state_path.write_text(json.dumps(state, sort_keys=True))
        except ApiError as error:
            with lock:
                errors.append((flag["key"], str(error)))

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(work, todo))
    state_path.parent.mkdir(exist_ok=True)
    state_path.write_text(json.dumps(state, sort_keys=True))
    print(f"applied {done}, failed {len(errors)}")
    for key, error in errors[:20]:
        print(f"  {key}: {error}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())

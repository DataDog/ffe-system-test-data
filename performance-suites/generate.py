#!/usr/bin/env python3
"""Generates the FFE performance-suite inputs from a profile spec and its seed.

A profile (profiles/<name>.yaml) and its seed give the flags, variants, allocations, rules and
conditions. The same seed always gives the same output, byte for byte.

Outputs:
  build/<profile>.flags.json  Flag model in the public Feature Flags API shape. apply.py reads it.
  build/<profile>.ufc.json    Local UFC file. Shard ranges come from local math, not from the backend,
                              so a local assignment can differ from staging. Use it for offline parsing tests.
  build/<profile>.stats.json  Counts: flags, allocations, conditions, operators, list sizes, bytes.
  ufc/<profile>.json          Copy of the UFC file when it is 512 KiB or smaller (committed).
  contexts/<profile>.jsonl    1,000 evaluation contexts (small and large only).

Usage:
  python3 generate.py                 # all profiles, workflows and contexts
  python3 generate.py --profile large # one profile
  python3 generate.py --check         # fail if the committed files differ from the generator
"""
import argparse
import hashlib
import json
import random
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
BUILD = ROOT / "build"
PROFILES = ("small", "large")
COMMIT_LIMIT_BYTES = 512 * 1024
TOTAL_SHARDS = 10_000
CREATED_AT = "2026-12-11T00:00:00.000Z"
CONTEXT_COUNT = 1000

COUNTRIES = ["US", "CA", "GB", "IE", "DE", "FR", "ES", "IT", "NL", "BE", "SE", "NO", "DK", "FI", "PL",
             "BR", "MX", "AR", "JP", "KR", "IN", "AU", "NZ", "SG", "ZA", "AT", "CH", "PT", "CZ", "TR"]
PLATFORMS = ["ios", "android", "web", "tvos", "roku", "xbox", "playstation", "windows", "macos"]
TIERS = ["free", "trial", "pro", "business", "enterprise"]
LANGUAGES = ["en", "es", "de", "fr", "pt", "ja", "ko", "it", "nl", "sv", "pl", "tr"]
WORDS = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel", "india", "juliet",
         "kilo", "lima", "mike", "november", "oscar", "papa", "quebec", "romeo", "sierra", "tango"]

# Attribute catalog. Large contexts carry the first 40; rules use all 70.
# kind: id (unique per subject), enum (from a value list), int, float, semver, bool, email.
CATALOG = [
    ("user_id", "id"), ("email", "email"), ("account_tier", "enum:tiers"), ("country", "enum:countries"),
    ("platform", "enum:platforms"), ("app_version", "semver"), ("device_id", "id"), ("language", "enum:languages"),
    ("os_version", "semver"), ("account_id", "id"), ("org_id", "id"), ("session_count", "int:0:5000"),
    ("days_since_signup", "int:0:3650"), ("subscriber", "bool"), ("partner", "bool"), ("channel_id", "id"),
    ("region", "enum:regions"), ("browser", "enum:browsers"), ("device_model", "enum:models"),
    ("connection_type", "enum:connections"), ("ltv_usd", "float:0:5000"), ("age_bucket", "enum:ages"),
    ("plan_id", "enum:plans"), ("billing_country", "enum:countries"), ("cohort", "enum:cohorts"),
    ("referral_source", "enum:referrals"), ("is_employee", "bool"), ("is_beta_tester", "bool"),
    ("stream_quality", "enum:qualities"), ("followers", "int:0:1000000"), ("avg_watch_minutes", "float:0:600"),
    ("timezone", "enum:timezones"), ("currency", "enum:currencies"), ("sdk_version", "semver"),
    ("build_number", "int:1000:99999"), ("screen_width", "int:320:3840"), ("dark_mode", "bool"),
    ("notifications_enabled", "bool"), ("purchases_30d", "int:0:50"), ("experiment_group", "enum:cohorts"),
    # Present only in rules: contexts do not carry these, which gives realistic misses.
    ("team_id", "id"), ("workspace_id", "id"), ("store_id", "id"), ("merchant_tier", "enum:tiers"),
    ("loyalty_level", "enum:loyalty"), ("carrier", "enum:carriers"), ("ip_country", "enum:countries"),
    ("content_rating", "enum:ratings"), ("category", "enum:categories"), ("game_id", "id"),
    ("creator_tier", "enum:tiers"), ("payout_country", "enum:countries"), ("risk_score", "float:0:1"),
    ("kyc_status", "enum:kyc"), ("ads_opt_in", "bool"), ("household_size", "int:1:8"),
    ("cart_value", "float:0:2000"), ("shipping_zone", "enum:regions"), ("marketing_segment", "enum:cohorts"),
    ("support_plan", "enum:plans"), ("seat_count", "int:1:5000"), ("integration", "enum:integrations"),
    ("tenant", "id"), ("cluster", "enum:regions"), ("feature_bundle", "enum:plans"), ("manager_id", "id"),
    ("department", "enum:departments"), ("office", "enum:offices"), ("hardware_class", "enum:models"),
    ("network_asn", "int:1:65000"),
]
ENUMS = {
    "tiers": TIERS, "countries": COUNTRIES, "platforms": PLATFORMS, "languages": LANGUAGES,
    "regions": ["us-east", "us-west", "eu-west", "eu-central", "ap-south", "ap-northeast", "sa-east"],
    "browsers": ["chrome", "safari", "firefox", "edge", "opera", "samsung"],
    "models": ["iphone15", "iphone16", "pixel8", "pixel9", "galaxy-s24", "ipad-pro", "fire-tv", "shield"],
    "connections": ["wifi", "cellular", "ethernet", "offline"],
    "ages": ["13-17", "18-24", "25-34", "35-44", "45-54", "55+"],
    "plans": [f"plan-{i:02d}" for i in range(1, 21)],
    "cohorts": [f"cohort-{i:03d}" for i in range(1, 101)],
    "referrals": ["organic", "search", "social", "email", "partner", "ads"],
    "qualities": ["160p", "360p", "480p", "720p", "1080p", "1440p", "2160p"],
    "timezones": ["UTC", "America/New_York", "America/Los_Angeles", "Europe/London", "Europe/Berlin", "Asia/Tokyo"],
    "currencies": ["USD", "EUR", "GBP", "JPY", "BRL", "CAD", "AUD"],
    "loyalty": ["bronze", "silver", "gold", "platinum"],
    "carriers": ["verizon", "att", "tmobile", "vodafone", "orange", "docomo"],
    "ratings": ["everyone", "teen", "mature"],
    "categories": [f"category-{i:02d}" for i in range(1, 41)],
    "kyc": ["none", "pending", "verified", "rejected"],
    "integrations": ["slack", "github", "jira", "pagerduty", "okta", "salesforce"],
    "departments": ["eng", "sales", "support", "finance", "legal", "marketing"],
    "offices": ["nyc", "sfo", "lon", "par", "tyo", "syd"],
}
CONTEXT_ATTRIBUTES = {"small": ["country", "platform", "account_tier"], "large": [n for n, _ in CATALOG[:40]]}


# ---------------------------------------------------------------- helpers

def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def bucket_draw(rng, buckets):
    """Draws an integer from [[upper, cumulative fraction], ...]. Uniform inside a bucket."""
    r = rng.random()
    low = 1
    for upper, cumulative in buckets:
        if r <= cumulative:
            return rng.randint(low, upper)
        low = upper + 1
    return buckets[-1][0]


def semver(rng):
    return f"{rng.randint(18, 27)}.{rng.randint(0, 12)}.{rng.randint(0, 9)}"


def attribute_value(rng, kind, subject_index):
    if kind == "id":
        return None  # Filled by the caller from the subject index.
    if kind == "email":
        return None
    if kind == "semver":
        return semver(rng)
    if kind == "bool":
        return rng.random() < 0.3
    if kind.startswith("enum:"):
        return rng.choice(ENUMS[kind[5:]])
    _, low, high = kind.split(":")
    if kind.startswith("int:"):
        return rng.randint(int(low), int(high))
    return round(rng.uniform(float(low), float(high)), 2)


def id_value(name, index):
    prefix = name[:-3] if name.endswith("_id") else name
    return f"{prefix.replace('_', '-')}-{index:06d}"


def shard(salt, targeting_key):
    digest = hashlib.md5(f"{salt}-{targeting_key}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % TOTAL_SHARDS


# ---------------------------------------------------------------- contexts

def generate_contexts(profile_name, seed):
    rng = random.Random(seed + 1)
    names = CONTEXT_ATTRIBUTES[profile_name]
    kinds = dict(CATALOG)
    lines = []
    for i in range(1, CONTEXT_COUNT + 1):
        attributes = {}
        for name in names:
            kind = kinds[name]
            if kind == "id":
                # user_id overlaps ONE_OF lists (user-000001..user-020000), so some rules match.
                attributes[name] = id_value(name, rng.randint(1, 20000) if name != "device_id" else i)
            elif kind == "email":
                domain = rng.choice(["example.com", "mail.example", "yourcompany.com", "partner.example"])
                attributes[name] = f"subject{i:05d}@{domain}"
            else:
                attributes[name] = attribute_value(rng, kind, i)
        if "user_id" in attributes:
            targeting_key = attributes["user_id"]
        else:
            targeting_key = f"user-{rng.randint(1, 20000):06d}"
        lines.append(compact({"targetingKey": targeting_key, "attributes": attributes}))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- profile flags

class ProfileGenerator:
    def __init__(self, spec):
        self.spec = spec
        self.rng = random.Random(spec["seed"])
        attrs = spec["attributes"]
        if "rule_attributes" in attrs:
            self.rule_attributes = list(attrs["rule_attributes"])
        else:
            self.rule_attributes = [n for n, _ in CATALOG[: attrs["distinct_rule_attributes"]]]
        self.kinds = dict(CATALOG)
        self.patterns = self._patterns()

    # Values ---------------------------------------------------------

    def _patterns(self):
        cfg = self.spec.get("matches")
        if not cfg:
            return []
        rng = random.Random(self.spec["seed"] + 7)
        patterns = []
        for i in range(cfg["alternation_patterns"]):
            names = sorted({f"{rng.choice(WORDS)}{rng.randint(1, 99999)}" for _ in range(cfg["alternation_names"])})
            patterns.append({"attribute": "email", "value": "^(" + "|".join(names) + r")@example\.com$"})
        templates = [
            ("email", r"@{}\.example$"), ("email", r"^qa\+.*@{}\.com$"), ("device_model", r"^{}"),
            ("app_version", r"^2[5-7]\.{}\."), ("user_id", r"^user-0{}"), ("region", r"^{}-"),
        ]
        while len(patterns) < cfg["distinct_patterns"]:
            attribute, template = templates[len(patterns) % len(templates)]
            token = {"app_version": str(rng.randint(0, 12)), "user_id": str(rng.randint(0, 9)),
                     "region": rng.choice(["us", "eu", "ap"])}.get(attribute, f"{rng.choice(WORDS)}{len(patterns)}")
            patterns.append({"attribute": attribute, "value": template.format(token)})
        return patterns

    def _list_values(self, attribute, size):
        kind = self.kinds[attribute]
        if kind == "id":
            return [id_value(attribute, j) for j in sorted(self.rng.sample(range(1, 20001), size))]
        if kind.startswith("enum:"):
            pool = ENUMS[kind[5:]]
            return sorted(self.rng.sample(pool, min(size, len(pool))))
        if kind == "email":
            return sorted({f"subject{self.rng.randint(1, 1000):05d}@example.com" for _ in range(size)})
        if kind == "bool":
            return ["true"]
        if kind == "semver":
            return sorted({semver(self.rng) for _ in range(size)})
        return sorted({str(attribute_value(self.rng, kind, 0)) for _ in range(size)})

    def _id_attributes(self):
        return [a for a in self.rule_attributes if self.kinds[a] == "id"] or self.rule_attributes

    def _condition(self, operator):
        rng = self.rng
        if operator == "SEMVER":
            op = rng.choice(["SEMVER_GTE", "SEMVER_GTE", "SEMVER_GT", "SEMVER_LT", "SEMVER_LTE", "SEMVER_EQ"])
            return {"attribute": "app_version", "operator": op, "value": [semver(rng)]}
        if operator in ("MATCHES", "NOT_MATCHES"):
            pattern = rng.choice(self.patterns)
            return {"attribute": pattern["attribute"], "operator": operator, "value": [pattern["value"]]}
        if operator == "NUMERIC":
            numeric = [a for a in self.rule_attributes if self.kinds[a].startswith(("int:", "float:"))]
            attribute = rng.choice(numeric)
            return {"attribute": attribute, "operator": rng.choice(["GT", "GTE", "LT", "LTE"]),
                    "value": [str(attribute_value(rng, self.kinds[attribute], 0))]}
        if operator == "IS_NULL":
            return {"attribute": rng.choice(self.rule_attributes), "operator": "IS_NULL",
                    "value": [rng.choice(["true", "false"])]}
        # ONE_OF / NOT_ONE_OF
        cfg = self.spec["one_of_list_size"]
        size = bucket_draw(rng, cfg["buckets"])
        attribute = rng.choice(self._id_attributes() if size > 30 else self.rule_attributes)
        return {"attribute": attribute, "operator": operator, "value": self._list_values(attribute, size)}

    def _operator(self):
        ops = self.spec["operators"]
        r = self.rng.random()
        cumulative = 0.0
        for op, fraction in ops.items():
            cumulative += fraction
            if r <= cumulative:
                return op
        return "ONE_OF"

    def _rules(self, rules_count, conditions_range):
        rules = []
        for _ in range(rules_count):
            n = self.rng.randint(*conditions_range)
            rules.append({"conditions": [self._condition(self._operator()) for _ in range(n)]})
        return rules

    # Variants -------------------------------------------------------

    def _json_value(self, target_bytes, index):
        rng = random.Random(self.spec["seed"] * 31 + index)
        value = {"version": index, "layout": rng.choice(WORDS), "items": []}
        while len(compact(value)) < target_bytes:
            value["items"].append({"id": rng.randint(1, 10 ** 6), "label": rng.choice(WORDS),
                                   "weight": round(rng.random(), 3), "enabled": rng.random() < 0.5})
        return compact(value)

    def _variants(self, value_type, index, json_bytes, experiment=False):
        rng = self.rng
        if value_type == "BOOLEAN":
            return [("on", "true"), ("off", "false")]
        if value_type == "STRING":
            n = 4 if experiment else rng.randint(2, 4)
            return [(f"v{j}", f"{rng.choice(WORDS)}-{j}") for j in range(n)]
        if value_type == "INTEGER":
            return [(f"v{j}", str(rng.randint(1, 1000) * (j + 1))) for j in range(rng.randint(2, 3))]
        if value_type == "NUMERIC":
            return [(f"v{j}", str(round(rng.uniform(0, 100), 2))) for j in range(rng.randint(2, 3))]
        return [(f"v{j}", self._json_value(json_bytes if j == 0 else 300, index * 10 + j)) for j in range(2)]

    # Flags ----------------------------------------------------------

    def allocation_counts(self, n_flags):
        cfg = self.spec["allocations"]
        total = cfg["total"]
        if "per_flag_buckets" in cfg:
            counts = [bucket_draw(self.rng, cfg["per_flag_buckets"]) for _ in range(n_flags)]
        else:
            counts = [1] * n_flags
        counts[0] = cfg["max_per_flag"] if "per_flag_buckets" in cfg else counts[0]
        # Adjust to the exact total. Add to or remove from flags in the middle of the distribution.
        order = list(range(1, n_flags))
        while sum(counts) != total:
            i = self.rng.choice(order)
            if sum(counts) < total and counts[i] < min(cfg["max_per_flag"], 8):
                counts[i] += 1
            elif sum(counts) > total and counts[i] > 1:
                counts[i] -= 1
        return counts

    def generate(self):
        spec = self.spec
        cfg = spec["allocations"]
        types = [t for t, n in spec["flags"].items() for _ in range(n)]
        self.rng.shuffle(types)
        n = len(types)
        counts = self.allocation_counts(n)
        indices = list(range(n))
        n_canary = round(n * cfg["canary_flag_fraction"])
        n_experiment = round(n * cfg["experiment_flag_fraction"])
        n_holdout = round(n * cfg["holdout_flag_fraction"])
        # Experiments run on STRING flags with 4 variants. Holdouts are a subset of experiments.
        string_flags = [i for i, t in enumerate(types) if t == "STRING"]
        experiment = set(self.rng.sample(string_flags, min(n_experiment, len(string_flags))))
        canary = set(self.rng.sample([i for i in indices if i not in experiment], n_canary))
        holdout = set(self.rng.sample(sorted(experiment), min(n_holdout, len(experiment))))
        rule_heavy = set(self.rng.sample(indices, round(n * cfg["rule_heavy_flag_fraction"])))

        jcfg = spec["json_variant_bytes"]
        json_indices = [i for i, t in enumerate(types) if t == "JSON"]
        huge_json = set(json_indices[: jcfg["huge_flags"]])
        large_json = set(json_indices[jcfg["huge_flags"]: jcfg["huge_flags"] + round(len(json_indices) * jcfg["large_fraction"])])

        # Catch-all allocations already have no rules. Draw the rest so the total meets the target.
        forced = sum(1 for c in counts if c > 1)
        no_rules_p = max(0.0, (cfg["no_rules_fraction"] * cfg["total"] - forced) / (cfg["total"] - forced))

        flags = []
        for i, value_type in enumerate(types):
            key = f"{spec['key_prefix']}{i + 1:04d}"
            if i in huge_json:
                json_bytes = self.rng.randint(*jcfg["huge_bytes"])
            elif i in large_json:
                json_bytes = jcfg["large_bytes"]
            else:
                json_bytes = max(120, int(self.rng.gauss(jcfg["p50"], 60)))
            variants = self._variants(value_type, i, json_bytes, i in experiment)
            variant_keys = [k for k, _ in variants]
            allocations = []
            for a in range(counts[i]):
                last = a == counts[i] - 1
                alloc = {"key": f"alloc-{a + 1:02d}", "type": "FEATURE_GATE"}
                # The last allocation of a multi-allocation flag is a catch-all without rules.
                no_rules = (last and counts[i] > 1) or self.rng.random() < no_rules_p
                if i in rule_heavy and a == 0:
                    per_rule = 3
                    alloc["targeting_rules"] = self._rules(cfg["rule_heavy_conditions"] // per_rule, (per_rule, per_rule))
                elif not no_rules:
                    alloc["targeting_rules"] = self._rules(cfg["rules_per_allocation"], tuple(cfg["conditions_per_rule"]))
                if i in canary and a == 0:
                    alloc["type"] = "CANARY"
                    alloc["variant_weights"] = {variant_keys[0]: 5, variant_keys[1]: 95}
                elif i in experiment and (last or counts[i] == 1):
                    # Experiment arms share the traffic. A holdout keeps 5% on its own variant.
                    alloc["key"] = f"experiment-{a + 1:02d}"
                    arms = variant_keys[:-1] if i in holdout else variant_keys
                    share = 95.0 if i in holdout else 100.0
                    base = int(share / len(arms) * 100) / 100
                    weights = {vk: base for vk in arms[:-1]}
                    weights[arms[-1]] = round(share - base * (len(arms) - 1), 2)
                    if i in holdout:
                        weights[variant_keys[-1]] = 5.0
                    alloc["variant_weights"] = weights
                else:
                    alloc["variant_weights"] = {self.rng.choice(variant_keys): 100}
                allocations.append(alloc)
            flags.append({
                "key": key,
                "name": key,
                "value_type": value_type,
                "variants": [{"key": k, "name": k, "value": v} for k, v in variants],
                "default_variant_key": variant_keys[-1] if value_type == "BOOLEAN" else variant_keys[0],
                "tags": [f"bench:{spec['name']}"],
                "allocations": allocations,
            })
        self._add_huge_lists(flags)
        return flags

    def _add_huge_lists(self, flags):
        """Replaces some user_id ONE_OF lists with very large lists (production has a few of 10,000)."""
        cfg = self.spec["one_of_list_size"]
        if not cfg.get("huge_lists"):
            return
        candidates = [c for f in flags for a in f["allocations"] for r in a.get("targeting_rules", [])
                      for c in r["conditions"] if c["operator"] == "ONE_OF"]
        for c in self.rng.sample(candidates, cfg["huge_lists"]):
            c["attribute"] = "user_id"
            c["value"] = self._list_values("user_id", cfg["huge_list_size"])


def expand_workflow_values(condition):
    if "values_from" in condition:
        src = condition["values_from"]
        return [src["pattern"].format(i) for i in range(src["start"], src["start"] + src["count"])]
    return [str(v) for v in condition["values"]]


def generate_workflows(spec):
    flags = []
    for wf in spec["flags"]:
        allocations = []
        for alloc in wf["allocations"]:
            out = {"key": alloc["key"], "type": alloc.get("type", "FEATURE_GATE"),
                   "variant_weights": alloc["variant_weights"]}
            if alloc.get("rules"):
                out["targeting_rules"] = [
                    {"conditions": [{"attribute": c["attribute"], "operator": c["operator"],
                                     "value": expand_workflow_values(c)} for c in rule]}
                    for rule in alloc["rules"]]
            allocations.append(out)
        flags.append({
            "key": wf["key"], "name": wf["key"], "value_type": wf["value_type"],
            "variants": [{"key": k, "name": k, "value": v} for k, v in wf["variants"].items()],
            "default_variant_key": wf["default_variant_key"],
            "tags": ["bench:workflows"],
            "allocations": allocations,
        })
    return flags


# ---------------------------------------------------------------- UFC rendering and stats

UFC_TYPES = {"BOOLEAN": "BOOLEAN", "STRING": "STRING", "JSON": "JSON", "INTEGER": "INTEGER", "NUMERIC": "NUMERIC"}


def ufc_value(value_type, raw):
    if value_type == "BOOLEAN":
        return raw == "true"
    if value_type == "INTEGER":
        return int(raw)
    if value_type == "NUMERIC":
        return float(raw)
    if value_type == "JSON":
        return json.loads(raw)
    return raw


def ufc_condition(c):
    op = c["operator"]
    values = c["value"]
    if op in ("ONE_OF", "NOT_ONE_OF"):
        return {"attribute": c["attribute"], "operator": op, "value": values}
    if op == "IS_NULL":
        return {"attribute": c["attribute"], "operator": op, "value": values[0] == "true"}
    if op in ("GT", "GTE", "LT", "LTE"):
        return {"attribute": c["attribute"], "operator": op, "value": float(values[0])}
    return {"attribute": c["attribute"], "operator": op, "value": values[0]}


def render_ufc(flags, env_name):
    out = {}
    for flag in flags:
        variations = {v["key"]: {"key": v["key"], "value": ufc_value(flag["value_type"], v["value"])} for v in flag["variants"]}
        allocations = []
        for alloc in flag["allocations"]:
            weights = [(k, w) for k, w in alloc["variant_weights"].items() if w > 0]
            salt = f"{flag['key']}-{alloc['key']}"
            if len(weights) == 1:
                splits = [{"variationKey": weights[0][0], "shards": []}]
            else:
                splits, start = [], 0
                for j, (k, w) in enumerate(weights):
                    end = TOTAL_SHARDS if j == len(weights) - 1 else start + round(w * TOTAL_SHARDS / 100)
                    splits.append({"variationKey": k, "shards": [
                        {"salt": salt, "totalShards": TOTAL_SHARDS, "ranges": [{"start": start, "end": end}]}]})
                    start = end
            item = {"key": alloc["key"], "splits": splits, "doLog": True}
            if alloc.get("targeting_rules"):
                item["rules"] = [{"conditions": [ufc_condition(c) for c in r["conditions"]]} for r in alloc["targeting_rules"]]
            allocations.append(item)
        allocations.append({"key": "default-allocation", "splits": [{"variationKey": flag["default_variant_key"], "shards": []}], "doLog": False})
        out[flag["key"]] = {"key": flag["key"], "enabled": True, "variationType": UFC_TYPES[flag["value_type"]],
                            "variations": variations, "allocations": allocations}
    lines = [f"  {compact(k)}:{compact(v)}" for k, v in out.items()]
    header = f'{{"createdAt":{compact(CREATED_AT)},"format":"SERVER","environment":{{"name":{compact(env_name)}}},"flags":{{\n'
    return header + ",\n".join(lines) + "\n}}\n"


def percentile(values, p):
    if not values:
        return 0
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p / 100 * (len(values) - 1))))]


def stats(flags):
    ops, list_sizes, attrs, rule_alloc = {}, [], set(), 0
    alloc_counts, conditions, variant_bytes = [], 0, {}
    types = {}
    for f in flags:
        types[f["value_type"]] = types.get(f["value_type"], 0) + 1
        alloc_counts.append(len(f["allocations"]))
        for v in f["variants"]:
            variant_bytes.setdefault(f["value_type"], []).append(len(v["value"].encode()))
        for a in f["allocations"]:
            if a.get("targeting_rules"):
                rule_alloc += 1
            for r in a.get("targeting_rules", []):
                for c in r["conditions"]:
                    conditions += 1
                    ops[c["operator"]] = ops.get(c["operator"], 0) + 1
                    attrs.add(c["attribute"])
                    if c["operator"] in ("ONE_OF", "NOT_ONE_OF"):
                        list_sizes.append(len(c["value"]))
    total_alloc = sum(alloc_counts)
    json_bytes = variant_bytes.get("JSON", [])
    return {
        "flags": len(flags), "flags_by_type": types, "allocations": total_alloc,
        "allocations_per_flag": {"p50": percentile(alloc_counts, 50), "p99": percentile(alloc_counts, 99), "max": max(alloc_counts)},
        "allocations_without_rules_fraction": round(1 - rule_alloc / total_alloc, 3),
        "allocation_types": {t: sum(1 for f in flags for a in f["allocations"] if a["type"] == t) for t in ("FEATURE_GATE", "CANARY")},
        "conditions": conditions, "operators": dict(sorted(ops.items())),
        "distinct_attributes": len(attrs),
        "one_of_list_size": {"p50": percentile(list_sizes, 50), "p90": percentile(list_sizes, 90),
                             "p99": percentile(list_sizes, 99), "max": max(list_sizes or [0]),
                             "lists_of_10000_or_more": sum(1 for s in list_sizes if s >= 10000)},
        "json_variant_bytes": {"p50": percentile(json_bytes, 50), "max": max(json_bytes or [0]),
                               "at_least_30000": sum(1 for b in json_bytes if b >= 30000)},
    }


# ---------------------------------------------------------------- main

def build_profile(name):
    if name == "workflows":
        spec = yaml.safe_load((ROOT / "workflows.yaml").read_text())
        return generate_workflows(spec), spec
    spec = yaml.safe_load((ROOT / "profiles" / f"{name}.yaml").read_text())
    return ProfileGenerator(spec).generate(), spec


def outputs(name):
    """Returns {path: content} for one profile."""
    flags, spec = build_profile(name)
    ufc = render_ufc(flags, f"bench-{name}")
    files = {
        BUILD / f"{name}.flags.json": compact(flags) + "\n",
        BUILD / f"{name}.ufc.json": ufc,
        BUILD / f"{name}.stats.json": json.dumps({**stats(flags), "ufc_bytes": len(ufc.encode())}, indent=2) + "\n",
    }
    if len(ufc.encode()) <= COMMIT_LIMIT_BYTES:
        files[ROOT / "ufc" / f"{name}.json"] = ufc
    if name in PROFILES:
        files[ROOT / "contexts" / f"{name}.jsonl"] = generate_contexts(name, spec["seed"])
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", choices=PROFILES + ("workflows",), action="append")
    parser.add_argument("--check", action="store_true", help="fail if committed files differ")
    args = parser.parse_args()
    failed = False
    for name in args.profile or PROFILES + ("workflows",):
        for path, content in outputs(name).items():
            committed = BUILD not in path.parents
            if args.check:
                if committed and (not path.exists() or path.read_text() != content):
                    print(f"out of date: {path.relative_to(ROOT)}")
                    failed = True
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        if not args.check:
            print(f"{name}: {(BUILD / f'{name}.stats.json').read_text()}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

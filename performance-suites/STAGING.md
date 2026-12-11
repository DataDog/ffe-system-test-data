# Staging benchmark environments

This file tells SDK benchmark sessions where the benchmark flags are and how to get credentials.
It does not contain secrets. Do not add secrets to this file or to the repository.

## Environments

The flags are in the Datadog staging org (org 2, `dd.datad0g.com`).

| Environment   | Environment ID                         | `dd_env` value | Flags                                     |
|---------------|----------------------------------------|----------------|-------------------------------------------|
| `bench-small` | `462ba190-f76e-4fe4-9bd7-0bce402ebf42` | `bench-small`  | Small profile (`bench-s-*`, 15) and the 6 workflows (`bench-wf-*`) |
| `bench-large` | `942ede10-b997-4842-ad93-98b000078565` | `bench-large`  | Large profile (`bench-l-*`, 2,500) and the 6 workflows (`bench-wf-*`) |

Flags are org-wide. Allocations are per environment. A flag of one profile has no allocations
and is not enabled in the other environment, so it is not in that environment's configuration.

## Credentials

### Client tokens (precompute clients)

There is one client token for each environment:

| Variable                   | Environment   | Token name in staging |
|----------------------------|---------------|-----------------------|
| `BENCH_CLIENT_TOKEN_SMALL` | `bench-small` | `bench-small`         |
| `BENCH_CLIENT_TOKEN_LARGE` | `bench-large` | `bench-large`         |

The tokens are in `~/.config/ffe-bench/staging.env` on `workspace-leo-romanovsky`. The file has mode 600
and is not in git. A client token is not bound to an environment: the `dd_env` query parameter selects
the environment. Use the matching token for each environment so that usage stays separate.

Load the tokens in a shell on the workspace:

```bash
set -a; . ~/.config/ffe-bench/staging.env; set +a
```

Sessions on a Mac copy only the client-token lines. Do not copy other lines:

```bash
mkdir -p ~/.config/ffe-bench && chmod 700 ~/.config/ffe-bench
ssh workspace-leo-romanovsky "grep '^BENCH_CLIENT_TOKEN_' ~/.config/ffe-bench/staging.env" > ~/.config/ffe-bench/client-tokens.env
chmod 600 ~/.config/ffe-bench/client-tokens.env
```

Then pass a token to the app by name, for example as an Xcode scheme environment variable, a
Gradle property or a `--dart-define`. Do not write a token in source, logs or result files.

### Feature Flags API (apply.py, verify.py)

Use `dd-auth`. It gives the command Leo's staging credentials and does not write them to disk:

```bash
dd-auth --domain dd.datad0g.com -- python3 performance-suites/apply.py --env bench-small --profile small --profile workflows
```

Rules:
- Do not use `dd-auth -v`, `--verbose`, `-o` or `--output`. They print secrets.
- Do not echo the variables or write them to files, logs or commits.
- On the workspace, `dd-auth` gives a personal access token for `dd.datad0g.com`, not an API key.
  `dd-auth --api-key` fails with "the laptop projects only a PAT". The token works for the
  Feature Flags API. It does not work for the server rules CDN or for agent intake.

### API key (server SDKs, agentless CDN)

Server SDKs fetch rules from the agentless CDN with an API key. The `dd-auth` credentials get HTTP 403 there.

Status: **not available yet.** Leo approved one dedicated staging API key, `ffe-bench-perf`. It will be
stored as `DD_API_KEY` and `DD_SITE` in `~/.config/ffe-bench/staging.env` on the workspace. Until the
key exists, server sessions can do only offline runs with the local UFC files (see "Local UFC files").

When the key exists, pass it into a container by variable name only:

```bash
set -a; . ~/.config/ffe-bench/staging.env; set +a
docker run -e DD_API_KEY -e DD_SITE -e DD_ENV=bench-large -e DD_FEATURE_FLAGS_CONFIGURATION_SOURCE=agentless ...
```

## Endpoints

| Use | Method and URL | Authentication |
|-----|----------------|----------------|
| Flags | `GET/POST /api/v2/feature-flags`, `GET/PUT /api/v2/feature-flags/{id}` on `https://dd.datad0g.com` | API key and app key or PAT |
| Variants | `POST /api/v2/feature-flags/{id}/variants`, `PUT .../variants/{variant_id}` | same |
| Allocations | `PUT /api/v2/feature-flags/{id}/environments/{env_id}/allocations` (overwrite all) | same |
| Enable | `POST /api/v2/feature-flags/{id}/environments/{env_id}/enable` | same |
| Archive | `POST /api/v2/feature-flags/{id}/archive`, `.../unarchive` (no delete endpoint) | same |
| Environments | `GET/POST /api/v2/feature-flags/environments` | same |
| Client tokens | `GET/POST /api/v1/public_api_key` (body: `name`, `origin_urls`) | same |
| Precompute | `POST https://preview.ff-cdn.datad0g.com/precompute-assignments?dd_env=<env>` | header `dd-client-token` |
| Server rules | `GET https://ufc-server.ff-cdn.datad0g.com/api/v2/feature-flagging/config/rules-based/server?dd_env=<env>` | header `DD-API-KEY` |

API behavior that `apply.py` handles:
- Allocation `variant_weights` take `variant_id`. A variant key in that field gets HTTP 400.
- An allocation key must be unique across flags and environments. `apply.py` uses
  `<flag key>--<environment>--<allocation key>`.
- An allocation overwrite that re-sends an existing key must include the allocation `id`, or it gets HTTP 409.
- The org write limit is 100 requests per minute for all users together (`ffe_feature_flags_write`).
  `apply.py` spaces writes at 90 per minute. A full Large apply makes about 7,500 writes, so it takes
  about 85 minutes. A second run with the same input makes no writes.
- `SEMVER_*` operators are accepted in allocation rules, although the public API spec lists them only
  for saved filters.

## Verified sizes

Measured with `verify.py` on 2026-12-11. The precompute subject is the first line of `contexts/<profile>.jsonl`.

### bench-small

| Item | Spec | Measured |
|------|------|----------|
| Precompute response | — | 5,454 B (1,267 B gzip), 21 flags (15 Small, 6 workflows) |
| Flags (generator) | 15 (10 Boolean, 3 String, 2 JSON) | 15 (10 Boolean, 3 String, 2 JSON) |
| Allocations | 18, 50% without rules | 18, 50% without rules |
| Conditions | 1 per rule, `ONE_OF` only, lists of 1–5 | 9, `ONE_OF` only, list size p50 1, max 5 |
| Distinct attributes | 3 | 3 |
| JSON variant size | about 300 B | p50 341 B |
| Local UFC file | — | 7,772 B |
| Server rules response | — | not measured: HTTP 403 without an API key |

### bench-large

Pending. The Large apply runs at the write limit. This section gets the measured values when it ends.

### Workflow checks (precompute)

All 12 checks pass in `bench-small` and `bench-large`: each workflow flag returns the expected variant
for its matching and non-matching context in `workflows.yaml`.

The shard salt is different in each environment. The contexts of `bench-wf-percentage-rollout` and
`bench-wf-ab-holdout` were selected so that they give the expected variant in both environments.

### Exposure logging

Staging sets `doLog: true` only for allocations that split traffic (reason `SPLIT`). In `bench-small`,
only `bench-wf-percentage-rollout` and `bench-wf-ab-holdout` have `doLog: true`. The other flags have
`doLog: false`, so they make no exposure events, even when exposure logging is enabled in the SDK.

## Local UFC files

`generate.py` writes `build/<profile>.ufc.json`. The shard ranges in these files come from local math.
A local assignment for a shard-based flag can be different from staging. Use the local files to measure
parsing and evaluation cost offline, not to check assignments. `ufc/small.json` and `ufc/workflows.json`
are committed. The Large file is about 8.6 MB, so it is not committed: run `python3 generate.py --profile large`.

## Limits of the first pass

- The public API cannot set shard ranges. The backend makes them from variant weights, so the Large
  shard targets (average 2 per flag, p99 16, max 100) are not controlled.
- The public API has no holdout object, and an experiment needs an experiment ID. Experiments and
  holdouts are `FEATURE_GATE` allocations with split variant weights. A holdout is a 5% variant.
- Large contexts carry 40 attributes. Rules use 70, so some conditions refer to attributes that a
  context does not have. Production traffic has the same pattern.

---
name: vboard-ops
description: >
  V-Board Ops Core — deterministic 8-step routing pipeline, cost guard, 10 safety
  gates, work orders (L1–L4), finance/CFO stack, and the HTTP API that routes
  business tasks to the right department. Zero LLM cost on steps 1-3, 5-7.
version: 1.0.0
author: AZZCO
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [routing, ops, safety, work-orders, finance, cfo, cost-guard, vboard]
    related_skills: [vboard-council, vboard-front-desk, vboard-back-office]
prerequisites:
  env:
    - VBOARD_COUNCIL_TOKEN
    - VBOARD_API_TOKEN
    - VBOARD_DAILY_BUDGET_USD
  npm:
    - node >= 18
---

# V-Board Ops Core

This skill runs V-Board's deterministic operations layer on top of Hermes. It gives Hermes a
complete routing pipeline, cost governance, safety gate enforcement, and a durable work-order
system for every business task.

## Source location

All source code lives in `vboard/ops-core/` in this repo.

```
vboard/ops-core/
  src/
    core/           routePolicy.js · workOrderStore.js · compactEvidence.js · safeFs.js
    finance/        bankApi.js · cfoStack.js
    mcp/            server.js (MCP tool bridge)
    observability/  logStore.js · logger.js · restEventSink.js
    router/         task_router.js (in council package — see vboard-council)
    server/         httpServer.js · auth.js · apiKeys.js · dashboard.js
    config/         defaults.js
  docs/             API.md · CFO_STACK.md · MCP.md · ARCHITECTURE.md
```

## Starting ops-core

```bash
cd vboard/ops-core
npm install
node src/server/httpServer.js
# Binds to OPS_CORE_HOST:OPS_CORE_PORT (default 127.0.0.1:8788)
```

Or via Docker:

```bash
docker compose -f vboard/docker-compose.yml up ops-core
```

## 8-Step Routing Pipeline

Every `POST /route` runs this fixed sequence. Steps marked (det) are deterministic — zero LLM cost.

```
Step 1  TaskRouter.classify()        (det) keyword/regex category, urgency, restriction flags
Step 2  CostGuard.evaluate()         (det) daily/monthly budget check; selects model plan or hard-stops
Step 3  buildWorkflow()              (det) D_fast prospect score, mail policy, lead structuring
Step 4  applyKitchenWorkers()              parallel mail classifier — hot / warm / cold / spam
Step 5  evaluateDealRoom()           (det) 0-100 deal score; activates deal captain at 82, owner-pass at 92
Step 6  enforceSafetyGates()         (det) 10 named gates; any trigger blocks all send/CRM actions
Step 7  buildWorkOrder()             (det) L1 Draft → L4 Hard Block automation level
Step 8  CouncilRuntime.run()               model call + judge decision + evidence write
```

## Work Order Levels

| Level | Name | Meaning |
|---|---|---|
| L1 | DRAFT | Candidate for auto-send; cold compliance not yet confirmed |
| L2 | AUTO_SEND_COLD | Auto-send allowed; compliance passed (conf ≥ 0.75) |
| L3 | OWNER_GATE | Owner must approve before any send |
| L4 | HARD_BLOCK | No automated action; blocked reason logged |

## 10 Safety Gates

Any triggered gate sets `autoSendBlocked = true` and injects `owner_whatsapp:notify_owner`:

`NON_OWNER_RESTRICTED_REFUSAL` | `OWNER_ONLY_RESTRICTED_DATA` | `HOT_MAIL_OWNER_APPROVAL` |
`WARM_MAIL_OWNER_APPROVAL` | `RESTRICTED_MAIL_OWNER_ONLY` | `SPAM_NO_REPLY` |
`DEAL_ROOM_OWNER_REVIEW` | `COLD_REJECT_BLOCKS_AUTOSEND` | `BUDGET_FORCE_CHEAP_MODE` |
`BUDGET_HARD_STOP`

## D_fast Prospect Score

Deterministic lead qualification computed before any model call:

```
D_fast = (S × T × Psi) × Phi − (1 − E)   [normalized 0–1]

S   Structure     contact reachability    (8 if email/site/phone, else 5)
T   Timing        urgency signals         (8 if keyword match, else 6)
Psi   Upside        pain points             (5 if discovery needed, else 8)
Phi   Connectivity  sector fit              (8 for saas/agency/edu/recruiting, else 6)
E   Exposure      risk level              (5 if restricted keywords, else 9)
```

## Finance / CFO Stack

`vboard/ops-core/src/finance/cfoStack.js` — full bank reconciliation with Beancount ledger generation.

```bash
# From runner container or workspace
node vboard/runner/bin/vboard_finance_run.js build    # full reconciliation
node vboard/runner/bin/vboard_finance_run.js status   # read-only summary
```

Fails closed: no partial report if bank validation is missing or inconsistent.

## HTTP API

See `vboard/ops-core/docs/API.md` for the full endpoint reference.

Key endpoints:
- `POST /route` — main pipeline entry point
- `GET  /health` — liveness probe
- `GET  /work-orders` — work order store
- `GET  /status` — ops status summary

## MCP Tools

The ops-core MCP server (`vboard/ops-core/src/mcp/server.js`) exposes V-Board routing as
MCP tools that Hermes can call natively during agent tasks.

See `vboard/ops-core/docs/MCP.md` for tool schemas.

## Environment Variables

```bash
# Bearer token for ops-core HTTP API
VBOARD_API_TOKEN=              # min 32 random bytes

# Bearer token for council calls
VBOARD_COUNCIL_TOKEN=          # min 32 random bytes

# Daily AI spend cap in USD (hard ceiling)
VBOARD_DAILY_BUDGET_USD=3.00

# Force all LLM calls to cheapest model
VBOARD_FORCE_CHEAP_MODE=0

# Log level
VBOARD_LOG_LEVEL=info

# Bind address
OPS_CORE_HOST=127.0.0.1
OPS_CORE_PORT=8788
```

---
name: vboard-council
description: >
  V-Board Council — a 5-stage AIWorkerCollective with weighted consensus voting.
  Specialist departments (CFO, CTO, COO, Legal, CRM, Product) prepare analysis,
  two independent reviewers score it, a chairman synthesizes when consensus fails,
  and a behavioral overlay runs keyword patterns with no extra LLM cost.
  The council prepares — it never sends, mutates CRM records, or executes payments.
version: 1.0.0
author: AZZCO
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [council, consensus, ai-workers, routing, safety, deal-room, vboard]
    related_skills: [vboard-ops, vboard-front-desk]
prerequisites:
  env:
    - VBOARD_COUNCIL_TOKEN
    - PRIMARY_LLM_API_KEY
    - REVIEWER_LLM_API_KEY
  npm:
    - node >= 18
---

# V-Board Council

This skill runs V-Board's specialist AI council on top of Hermes. The council receives routed
work from ops-core, prepares specialist analysis through a 5-stage consensus process, and
returns a durable decision with evidence — but it cannot act.

## Source location

All source code lives in `vboard/council/` in this repo.

```
vboard/council/
  src/
    config/       departments.js · model_registry.js · task_matrix.js · worker_architecture.js
    council/      council_runtime.js
    deal_room/    deal_room.js
    judges/       executive_judge.js
    kitchen/      kitchen_runtime.js
    ops/          budget_store.js · cost_guard.js · route_logger.js
    policy/       safety_gates.js
    providers/    provider_registry.js · remote_chat_provider.js · classifier_provider.js
    router/       task_router.js
    signals/      company_signal_engine.js
    work_orders/  work_order_kernel.js
    workflows/    company_workflows.js
    server.js     HTTP entrypoint (port 8789)
    index.js
```

## Starting council

```bash
cd vboard/council
npm install
node src/server.js
# Binds to 127.0.0.1:8789 by default
```

Or via Docker:

```bash
docker compose -f vboard/docker-compose.yml up council
```

## 5-Stage AIWorkerCollective

```
Stage 1  Primary model          role-specialist answer                   weight 1.5
Stage 2  2× Reviewers parallel  independent scoring (0–100)              weights 1.3, 1.2
Stage 3  Weighted consensus     agreement ≥ 0.66 required for approval
Stage 4  Chairman synthesis     invoked only when consensus fails        weight 2.0
Stage 5  Behavioral overlay     6 keyword patterns — no extra LLM call
```

Reviewer scoring dimensions: `relevance · accuracy · risk_assessment · tone · overall`.
A reviewer approves when `overall ≥ 70`. Three independent model families prevent bias collapse.

## Departments

| Dept | Trigger keywords | Role |
|---|---|---|
| CFO | budget · invoice · cost · payment · revenue | Financial risk, ROI, cash-flow |
| CTO | architecture · deployment · security · API · database | Technical risk, infrastructure |
| COO | process · deadline · resource · operations | Operational efficiency |
| Legal | contract · GDPR · compliance · liability · NDA | Legal risk, commitment gates |
| CRM | lead · prospect · follow-up · pipeline · deal | Customer relationship signals |
| Product | feature · UX · roadmap · MVP · user story | Product fit, roadmap impact |

## Deal Room

Activated when the combined deal score reaches 82/100.

```
score ≥ 82  → Deal Room active: 6 team briefs computed, deal captain role injected
score ≥ 92  → Owner-pass flag: skips captain overhead, direct owner approval path
```

All auto-send and CRM writes are blocked while Deal Room is active.
DEAL_ROOM_OWNER_REVIEW safety gate fires automatically.

## The Hard Invariant

The council output **cannot**:
- Send any email or chat message
- Write to CRM
- Execute a payment or financial transaction
- Make any legal commitment
- Mutate external records

The runner layer (see `vboard-back-office` skill) is the only execution path.

## Evidence Contracts

Every council response carries:
- `[EMP]` — empirical facts, verified from evidence
- `[EST]` — estimates or projections, clearly labeled
- `facts_emp` — array of verified facts
- `estimates_est` — array of estimates with confidence
- `risks` — identified risk signals

## Environment Variables

```bash
PRIMARY_LLM_API_KEY=            # main council model
PRIMARY_LLM_API_BASE_URL=       # optional, defaults to OpenAI-compatible

REVIEWER_LLM_API_KEY=           # reviewer models (can differ from primary)
REVIEWER_LLM_API_BASE_URL=

CHAIR_LLM_API_KEY=              # chairman synthesis model
CHAIR_LLM_API_BASE_URL=

VBOARD_COUNCIL_TOKEN=           # bearer token for council HTTP API
VBOARD_DAILY_BUDGET_USD=3.00    # hard spend cap
VBOARD_FORCE_CHEAP_MODE=0       # set 1 to route all calls to cheapest model
```

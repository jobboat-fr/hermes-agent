---
name: vboard-front-desk
description: >
  V-Board Front Desk — public-facing operator policies and communication modules.
  Teaches the agent how to handle the approval queue, enforce cost guardrails,
  manage CRM memory, run deal desk workflows, index the document vault, trigger
  incident mode, follow up on invoices, produce the weekly board brief, and
  run deep analysis protocols for accounting, legal, and risk.
version: 1.0.0
author: AZZCO
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [front-desk, operator, approval, crm, deal-desk, invoice, weekly-brief, vboard]
    related_skills: [vboard-ops, vboard-council, vboard-back-office]
---

# V-Board Front Desk

This skill teaches Hermes the operator-level policies for V-Board's front-facing workflows.
All modules live in `vboard/front-desk/`. Reference them when the user or a cron trigger
invokes any of the workflows below.

## Modules (operational policies)

| Module | File | When to use |
|---|---|---|
| Approval Queue | `modules/approval_queue.md` | Owner has pending L3 work orders to approve or reject |
| Cost Guardrail | `modules/cost_guardrail.md` | Daily/monthly budget nearing limits; force-cheap or hard-stop decisions |
| CRM Memory | `modules/crm_memory.md` | Lead or company data needs to be read, updated, or cross-referenced |
| Deal Desk | `modules/deal_desk.md` | High-score deal (≥ 82) requires team brief prep and owner review |
| Document Vault Index | `modules/document_vault_index.md` | Accounting, legal, or ops documents need indexing or retrieval |
| Incident Mode | `modules/incident_mode.md` | Service disruption, urgent escalation, or owner emergency alert |
| Invoice Follow-up | `modules/invoice_followup.md` | Overdue invoice needs chasing; owner-approved reminder flow |
| Weekly Board Brief | `modules/weekly_board_brief.md` | Sunday/Monday morning brief: finance, leads, ops, open decisions |

## Deep Analysis Protocols

| Protocol | File | When to use |
|---|---|---|
| Deep Accounting Scan | `protocols/deep_accounting_scan.md` | Full bank + ledger reconciliation pass |
| Deep Legal + Accounting Pipeline | `protocols/deep_legal_accounting_pipeline.md` | Combined legal + financial due diligence |
| Deep Legal Scan | `protocols/deep_legal_scan.md` | Contract, compliance, liability audit |
| Deep Risk Synthesis | `protocols/deep_risk_synthesis.md` | Cross-domain risk report before a major decision |
| Model Routing Policy | `protocols/model_routing_policy.md` | Override LLM routing for specific task types |

## Usage pattern

When a front-desk workflow is triggered:

1. Identify the module or protocol from the request type.
2. Read the corresponding `.md` file in `vboard/front-desk/`.
3. Follow the workflow steps defined there.
4. Route to ops-core (`POST /route`) or council as instructed by the module.
5. All owner-gated actions require approval before execution.

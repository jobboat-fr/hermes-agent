---
name: vboard-back-office
description: >
  V-Board Back Office — server-side infrastructure and technical operations scripts.
  Handles agent session compaction, LLM proxy health testing, top-priority policy injection,
  model session resets, and session summarization. Intended for ops-level access only.
version: 1.0.0
author: AZZCO
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [back-office, ops, infrastructure, sessions, vboard]
    related_skills: [vboard-ops, vboard-front-desk]
---

# V-Board Back Office

This skill covers the server-side technical operations layer. All scripts live in
`vboard/back-office/scripts/`. These are infrastructure-level operations — only run
them when explicitly requested by the owner or triggered by an ops alert.

## Scripts

| Script | When to use |
|---|---|
| `back_office_compact_agents.js` | Agent session context is too large; compact without losing key decisions |
| `back_office_llm_proxy_test.js` | Verify LLM provider endpoints are reachable and responding correctly |
| `back_office_prepend_top_priority_policy.js` | Inject urgent policy at the top of the system prompt for the next session |
| `back_office_reset_model_sessions_and_policy.js` | Clear all model sessions and restore default policy (use after incidents) |
| `back_office_summarize_sessions.js` | Produce a human-readable summary of recent agent sessions for the owner |

## Reference

`vboard/back-office/AGENTS.md` — agent behavior rules and constraints for back-office scripts.

## Usage

```bash
cd vboard/back-office
node scripts/<script_name>.js
```

All scripts read environment variables from the root `.env`. No API keys are written to output.

## Access control

Back-office scripts are owner-only. They must not be triggered by inbound messages from
non-owner contacts. Any invocation from a non-owner source must be rejected with
`NON_OWNER_RESTRICTED_REFUSAL`.

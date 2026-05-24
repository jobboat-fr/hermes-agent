---
name: meeting-room
description: >
  Joins a live voice/video meeting as an AI participant. Listens to spoken
  conversation via STT, decides when to intervene using a configurable judge,
  and speaks via TTS when the floor is granted. Works with any LiveKit-based
  meeting room. Designed as a silent advisor — only raises its hand when it
  has something concrete and non-redundant to add.
version: 1.0.0
author: NousResearch / VIGIL contribution
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [meeting, voice, livekit, stt, tts, real-time, advisor, collaboration]
    related_skills: []
prerequisites:
  env:
    - LIVEKIT_URL
    - LIVEKIT_API_KEY
    - LIVEKIT_API_SECRET
    - GROQ_API_KEY
    - ELEVENLABS_API_KEY
  pip:
    - livekit-agents>=0.10
    - livekit-plugins-silero
    - groq
    - elevenlabs
---

# Meeting Room — AI Participant Skill

This skill teaches Hermes how to **join a live meeting as a real participant**, not as a chat
sidebar. The agent listens to spoken conversation, decides when it has something useful to
contribute, and speaks via voice when the floor is granted.

## Core principle

> The AI behaves like a calm advisor already seated at the table. It does NOT broadcast every
> thought. It only raises its hand when there is a real signal, non-redundant with the last
> few turns, and expressible in one clear sentence.

## How it works

```
Speaker talks → Mic chunk → STT (Groq Whisper) → Short-term memory ring buffer
                                                         ↓
                                              Intervention judge (LLM)
                                                         ↓
                             speak: false  ←─────────────┤
                                                         │ speak: true
                                                         ↓
                                              TTS (ElevenLabs) → LiveKit audio track
```

## Joining a meeting

The skill receives a join request with:
- `room_id` — the LiveKit room name
- `token` — pre-generated LiveKit participant token (from the meeting host's backend)
- `advisor_id` — which advisor persona to use (e.g. `cfo`, `cto`, `legal`, `product`)
- `topic` — meeting topic injected into every LLM prompt

The agent connects as a real LiveKit participant. The browser sees it as a tile.

## Intervention decision

Every time a human utterance is transcribed and committed to short-term memory, the
intervention judge runs. The judge receives:

1. The meeting topic
2. The last N utterances (sliding window, default 20)
3. Long-term memory excerpt (user preferences, past decisions)

The judge returns:
```json
{
  "speak": true,
  "message": "One sentence max 30 words.",
  "urgency": "low | normal | high",
  "reason": "Why this is worth saying right now.",
  "touched_specialties": ["cfo", "legal"]
}
```

If `speak: false`, the agent stays silent. If `speak: true`, TTS is invoked and the message
is published to the LiveKit audio track.

## Silence guard rules

The agent will NOT speak when:
- It already spoke in the last 3 utterances
- The transcript buffer is empty
- No specialist had any observation to add (parallel specialty fan-out returned all "NOTHING TO SIGNAL")
- The judge parsed output is malformed

## Short-term memory

Per-room ring buffer: 200 utterances max, 4-hour TTL. Each entry:
```json
{
  "id": "t-1234567890-abc",
  "speaker_name": "Alice",
  "speaker_id": "human-alice",
  "text": "We need to close this deal by Friday.",
  "kind": "human",
  "ts": "2026-05-24T10:15:00Z"
}
```

AI entries use `kind: "ai"` and `speaker_id: "ai:self"`.

## Specialty fan-out (optional, for multi-advisor setups)

Before the main judge runs, each active specialty makes a brief observation in parallel:
- CFO: financial risk, ROI, budget signals
- CTO: technical risk, infrastructure, security signals  
- Legal: compliance, commitment, contract signals
- Product: UX, feature, roadmap signals

If **none** of the specialties have anything to say, the judge is skipped entirely (cost saving).

## TTS voices

Default voices per advisor (ElevenLabs):

| Advisor | Voice | Voice ID |
|---------|-------|----------|
| CFO | Rachel | JBFqnCBsd6RMkjVDRZzb |
| CTO | Adam | pNInz6obpgDQGcFmaJgB |
| Legal | Josh | TxGEqnHWrfWFTfGW9XjX |
| Product | Bella | EXAVITQu4vr4xnSDxMaL |
| Chairman | Antoni | ErXwobaYiN019PkySvjV |

Override via `VIGIL_VOICE_{ADVISOR_ID}` env vars or `config/advisors.toml`.

## HTTP interface

When running as a server (`hermes meeting-room serve`), the skill exposes:

```
POST /meeting/join        — join a room as advisor
POST /meeting/leave       — gracefully disconnect and flush memory
POST /meeting/transcript  — manually push a transcript utterance (non-voice mode)
POST /meeting/check       — run intervention check (called by external systems)
GET  /meeting/status      — room list + advisor states
GET  /health              — liveness probe
```

All endpoints require `Authorization: Bearer $VIGIL_API_TOKEN`.

## Integration with backendv2

When `VIGIL_AGENT_URL` is set in backendv2's Railway env, the meeting room routes
delegate AI participation to this skill:

- `POST /v1/rooms/:id/ai/join` → calls `POST $VIGIL_AGENT_URL/meeting/join`
- `POST /v1/rooms/:id/ai/leave` → calls `POST $VIGIL_AGENT_URL/meeting/leave`

This removes the browser-side audio capture loop entirely — the agent handles
STT/TTS server-side as a real LiveKit participant.

## References

- `references/livekit-setup.md` — LiveKit token generation, room config
- `references/stt-pipeline.md` — VAD + Groq Whisper transcription pipeline
- `references/tts-pipeline.md` — ElevenLabs voice synthesis + LiveKit publish
- `references/intervention-judge.md` — full judge prompt + response schema

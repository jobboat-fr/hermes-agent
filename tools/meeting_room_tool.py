#!/usr/bin/env python3
"""
Meeting Room Tool — Native hermes integration.

Registers meeting-room capabilities as first-class hermes tools so the
agent can join live meetings, push transcript utterances, run the
intervention judge, synthesize speech, and orchestrate the AI advisor
council — all in-process, with no HTTP round-trips to a separate server.

Architecture
────────────
Core logic lives in adapters/meeting_room/:
  short_term_memory   — per-room ring buffer (200 utterances, 4-hour TTL)
  intervention        — "should I speak?" judge (fan-out + LLM)
  council/advisors    — CFO / CTO / COO / CRM advisor profiles
  council/collective  — 5-stage AIWorkerCollective (Primary→Review→Verdict)
  stt                 — Groq Whisper transcription
  tts                 — ElevenLabs voice synthesis (REST, no SDK)
  livekit_agent       — LiveKit media-worker control plane

This module wraps those modules as registry-registered tools.  The
optional HTTP server (adapters/meeting_room/server.py) can run alongside
and shares the same in-memory rooms state via room_registry.py.

Availability
────────────
check_fn requires at least one LLM key (ANTHROPIC_API_KEY preferred).
STT tools additionally require GROQ_API_KEY.
TTS tools additionally require ELEVENLABS_API_KEY.

Usage (via hermes agent)
────────────────────────
  meeting_join      room_id="abc123" advisor_id="cfo" topic="Q3 planning"
  meeting_transcript room_id="abc123" text="Alice: ..." speaker_name="Alice"
  meeting_check     room_id="abc123"
  meeting_council   room_id="abc123" question="What is the financial risk?"
  meeting_tts       room_id="abc123" text="Watch the burn rate." advisor_id="cfo"
  meeting_stt       room_id="abc123" audio_base64="..." speaker_name="Alice"
  meeting_status
  meeting_leave     room_id="abc123"
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from typing import Any

from tools.registry import registry

logger = logging.getLogger("tools.meeting_room")


# ─── Lazy core imports ────────────────────────────────────────────────────────

def _stm():
    from adapters.meeting_room import short_term_memory
    return short_term_memory


def _advisors():
    from adapters.meeting_room.council.advisors import ADVISORS, get_advisor
    return ADVISORS, get_advisor


def _rooms():
    from adapters.meeting_room.room_registry import active_rooms
    return active_rooms


# ─── Availability check ───────────────────────────────────────────────────────

def check_meeting_requirements() -> bool:
    """Return True when the intervention judge has at least one LLM backend."""
    return bool(
        os.getenv("ANTHROPIC_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or os.getenv("GOOGLE_API_KEY")
        or os.getenv("OPENROUTER_API_KEY")
    )


def _stt_available() -> bool:
    return bool(os.getenv("GROQ_API_KEY"))


def _tts_available() -> bool:
    return bool(os.getenv("ELEVENLABS_API_KEY"))


# ─── Tool handlers ────────────────────────────────────────────────────────────

async def _meeting_join(args: dict, **kw) -> str:
    """Join a room as an AI advisor (Phase 1: memory registry; Phase 2: LiveKit)."""
    room_id         = args["room_id"]
    advisor_id      = args.get("advisor_id", "cfo")
    topic           = args.get("topic", "")
    livekit_token   = args.get("livekit_token")
    active_advisors = args.get("active_advisors", ["cfo", "cto", "coo", "crm"])

    stm = _stm()
    _, get_advisor = _advisors()
    rooms = _rooms()

    advisor = get_advisor(advisor_id)
    if not advisor:
        return json.dumps({"ok": False, "error": f"Unknown advisor_id: {advisor_id}"})

    rooms[room_id] = {
        "room_id":        room_id,
        "advisor_id":     advisor_id,
        "advisor_name":   advisor["name"],
        "topic":          topic,
        "active_advisors": active_advisors,
        "status":         "joined",
        "livekit":        bool(livekit_token),
        "transcript_size": stm.size(room_id),
    }
    logger.info("room %s joined by advisor=%s", room_id, advisor_id)

    livekit_result = None
    if livekit_token:
        try:
            from adapters.meeting_room.livekit_agent import join_as_advisor

            class _Body:  # lightweight stand-in for the Pydantic JoinBody
                pass
            b = _Body()
            b.room_id = room_id
            b.advisor_id = advisor_id
            b.livekit_token = livekit_token
            livekit_result = await join_as_advisor(b)
        except Exception as exc:
            livekit_result = {"status": "error", "error": str(exc)}

    return json.dumps({
        "ok":           True,
        "room_id":      room_id,
        "advisor_id":   advisor_id,
        "advisor_name": advisor["name"],
        "livekit":      livekit_result,
    })


async def _meeting_leave(args: dict, **kw) -> str:
    """Leave a room and flush the transcript buffer."""
    room_id = args["room_id"]
    stm = _stm()
    rooms = _rooms()

    room = rooms.pop(room_id, None)
    transcript = stm.recent(room_id, 200)
    stm.clear(room_id)
    logger.info("room %s left, flushed %d utterances", room_id, len(transcript))

    return json.dumps({
        "ok":            True,
        "room_id":       room_id,
        "was_active":    room is not None,
        "flushed_count": len(transcript),
    })


async def _meeting_transcript(args: dict, **kw) -> str:
    """Push a transcript utterance into the room's short-term memory."""
    stm = _stm()
    room_id = args["room_id"]
    utterance = stm.append(room_id, {
        "text":         args["text"],
        "speaker_name": args["speaker_name"],
        "speaker_id":   args.get("speaker_id") or f"human-{args['speaker_name']}",
        "kind":         args.get("kind", "human"),
    })
    return json.dumps({
        "utterance":      utterance,
        "transcript_size": stm.size(room_id),
    })


async def _meeting_check(args: dict, **kw) -> str:
    """
    Run the intervention judge: should the AI speak right now?

    Returns { speak, message, urgency, reason, touched_advisors }.
    Fast-exits with speak=false when the transcript is empty or the AI
    just spoke in the last 3 turns.
    """
    from adapters.meeting_room.intervention import check_intervention
    stm = _stm()
    rooms = _rooms()

    room_id = args["room_id"]
    room = rooms.get(room_id, {})

    result = await check_intervention({
        "room_id":          room_id,
        "topic":            args.get("topic") or room.get("topic", ""),
        "active_advisors":  (
            args.get("active_advisors")
            or room.get("active_advisors", ["cfo", "cto", "coo", "crm"])
        ),
        "long_term_memory": args.get("long_term_memory", ""),
        "window_size":      args.get("window_size", 20),
    })
    return json.dumps(result)


async def _meeting_council(args: dict, **kw) -> str:
    """
    Run the full 5-stage AIWorkerCollective council.

    Stages: Primary(Claude) → Reviewer-A(GPT-4o) → Reviewer-B(Gemini) →
            Consensus → Chairman (if reviewers disagree).

    Use meeting_check for the lightweight single-judge path.
    Use meeting_council when you need a multi-model deliberated verdict.
    """
    from adapters.meeting_room.council.collective import AIWorkerCollective
    stm = _stm()
    rooms = _rooms()
    _, get_advisor = _advisors()

    room_id    = args["room_id"]
    advisor_id = args.get("advisor_id", "cfo")
    advisor    = get_advisor(advisor_id) or {"name": advisor_id, "specialty": "General"}

    transcript = args.get("transcript")
    if not transcript:
        window = stm.recent(room_id, 20)
        transcript = "\n".join(f"{u['speaker_name']}: {u['text']}" for u in window)

    room = rooms.get(room_id, {})
    topic = args.get("topic") or room.get("topic", "")

    system_prompt = (
        f"You are the {advisor['name']} advisor ({advisor['specialty']}) "
        f"in a live business meeting. "
        f"{'Topic: ' + topic + '.' if topic else ''} "
        f"Be concise, practical, and collegial. "
        f"Focus on what matters most from a {advisor['specialty']} perspective. "
        f"Keep responses under 3 sentences unless asked for more."
    )

    collective = AIWorkerCollective()
    record = await collective.orchestrate(
        task_type="meeting_support",
        scenario={
            "topic":                 topic,
            "transcript":            transcript,
            "advisor_id":            advisor_id,
            "primary_system_prompt": system_prompt,
            "primary_user_prompt":   (
                args.get("question")
                or f"What is your {advisor['specialty']} perspective on this discussion?"
            ),
        },
    )

    final = record["verdict"].get("final_output", "")
    if final and room_id:
        stm.append(room_id, {
            "text":         final[:500],
            "speaker_name": advisor["name"],
            "speaker_id":   f"ai:{advisor_id}",
            "kind":         "ai",
        })

    return json.dumps({
        "ok":      True,
        "room_id": room_id,
        "verdict": record["verdict"],
        "totals":  record["totals"],
        "run_id":  record["run_id"],
    })


async def _meeting_status(args: dict, **kw) -> str:
    """List all active meeting rooms and their advisor states."""
    stm = _stm()
    rooms = _rooms()
    return json.dumps({
        "ok":           True,
        "active_rooms": len(rooms),
        "rooms": [
            {**info, "transcript_size": stm.size(rid)}
            for rid, info in rooms.items()
        ],
    })


async def _meeting_tts(args: dict, **kw) -> str:
    """Synthesize advisor speech with ElevenLabs and return base64 audio."""
    from adapters.meeting_room.tts import synthesize, is_configured
    if not is_configured():
        return json.dumps({"ok": False, "error": "tts_unavailable: ELEVENLABS_API_KEY not set"})

    result = await synthesize(
        args["text"],
        advisor_id=args.get("advisor_id", "cfo"),
        voice_id=args.get("voice_id"),
        output_format=args.get("output_format", "mp3_44100_128"),
    )
    return json.dumps({
        "ok":           True,
        "audio_base64": base64.b64encode(result["audio"]).decode(),
        "mime_type":    result["mime_type"],
        "voice_id":     result["voice_id"],
        "chars":        result["chars"],
        "cost_usd":     result["cost_usd"],
        "ms":           result["ms"],
    })


async def _meeting_stt(args: dict, **kw) -> str:
    """Transcribe an audio chunk via Groq Whisper and append to the room transcript."""
    from adapters.meeting_room.stt import transcribe, is_configured
    stm = _stm()

    if not is_configured():
        return json.dumps({"ok": False, "error": "stt_unavailable: GROQ_API_KEY not set"})

    try:
        audio = base64.b64decode(args["audio_base64"])
    except Exception:
        return json.dumps({"ok": False, "error": "invalid_audio_base64"})

    if len(audio) < 1024:
        return json.dumps({"ok": False, "error": "audio_too_small"})

    result = await transcribe(
        audio,
        filename=args.get("filename", "chunk.webm"),
        mime_type=args.get("mime_type"),
        language=args.get("language"),
    )

    if result["empty"]:
        return json.dumps({"ok": True, "transcript": "", "empty": True})

    room_id = args["room_id"]
    speaker_name = args["speaker_name"]
    utterance = stm.append(room_id, {
        "text":         result["text"],
        "speaker_name": speaker_name,
        "speaker_id":   args.get("speaker_id") or f"human-{speaker_name}",
        "kind":         "human",
    })
    return json.dumps({
        "ok":         True,
        "transcript": result["text"],
        "duration_s": result.get("duration_s"),
        "utterance":  utterance,
        "cost_usd":   result.get("cost_usd"),
    })


# ─── Schemas ──────────────────────────────────────────────────────────────────

_MEETING_JOIN_SCHEMA = {
    "name": "meeting_join",
    "description": (
        "Join a live meeting room as an AI advisor (CFO, CTO, COO, or CRM). "
        "Registers the room in the agent's active-rooms registry and optionally "
        "connects as a LiveKit media participant. Call before pushing transcript "
        "utterances or running intervention checks."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "room_id": {
                "type": "string",
                "description": "Unique identifier for the meeting room.",
            },
            "advisor_id": {
                "type": "string",
                "enum": ["cfo", "cto", "coo", "crm", "legal", "product"],
                "description": "Which AI advisor persona to use. Default: 'cfo'.",
            },
            "topic": {
                "type": "string",
                "description": "Meeting topic — injected into every LLM prompt.",
            },
            "active_advisors": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Which advisor specialties run in the fan-out. "
                    "Default: ['cfo', 'cto', 'coo', 'crm']."
                ),
            },
            "livekit_token": {
                "type": "string",
                "description": (
                    "Pre-generated LiveKit participant token from the meeting host's "
                    "backend. Provide only when MEETING_ROOM_LIVEKIT_MODE=realtime "
                    "and a media worker is available."
                ),
            },
        },
        "required": ["room_id"],
    },
}

_MEETING_LEAVE_SCHEMA = {
    "name": "meeting_leave",
    "description": (
        "Leave a meeting room, flush the transcript buffer, and remove the room "
        "from the active registry. Call this at the end of every meeting."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "room_id": {"type": "string", "description": "Room to leave."},
        },
        "required": ["room_id"],
    },
}

_MEETING_TRANSCRIPT_SCHEMA = {
    "name": "meeting_transcript",
    "description": (
        "Push a transcript utterance into the room's short-term memory ring buffer "
        "(200 utterances max, 4-hour TTL). Use this when audio is captured outside "
        "hermes (e.g. browser MediaRecorder transcribed by a separate service). "
        "For in-process transcription use meeting_stt instead."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "room_id":      {"type": "string"},
            "text":         {"type": "string", "description": "Transcribed utterance."},
            "speaker_name": {"type": "string", "description": "Human-readable speaker label."},
            "speaker_id":   {"type": "string", "description": "Stable speaker identifier. Auto-derived if omitted."},
            "kind": {
                "type": "string",
                "enum": ["human", "ai", "system"],
                "description": "Utterance source. Default: 'human'.",
            },
        },
        "required": ["room_id", "text", "speaker_name"],
    },
}

_MEETING_CHECK_SCHEMA = {
    "name": "meeting_check",
    "description": (
        "Run the intervention judge: 'Should I raise my hand right now?' "
        "Fans out to specialty advisors (CFO/CTO/COO/CRM) in parallel, then "
        "asks an LLM judge whether to speak and what to say. "
        "Returns { speak, message, urgency, reason, touched_advisors }. "
        "Fast-exits with speak=false when the transcript is empty or the AI "
        "spoke in the last 3 turns (silence guard)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "room_id":          {"type": "string"},
            "topic":            {"type": "string", "description": "Override room topic."},
            "active_advisors":  {
                "type": "array",
                "items": {"type": "string"},
                "description": "Override active advisors for this check.",
            },
            "long_term_memory": {
                "type": "string",
                "description": "Relevant long-term memory excerpt about the participants.",
            },
            "window_size": {
                "type": "integer",
                "description": "How many recent utterances the judge sees. Default: 20.",
            },
        },
        "required": ["room_id"],
    },
}

_MEETING_COUNCIL_SCHEMA = {
    "name": "meeting_council",
    "description": (
        "Run the full 5-stage AIWorkerCollective deliberation: "
        "Primary(Claude) → Reviewer-A(GPT-4o) → Reviewer-B(Gemini) → "
        "Consensus → Chairman (tie-breaker). "
        "Use this for heavyweight analysis; use meeting_check for lightweight "
        "'should I speak?' decisions."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "room_id":    {"type": "string"},
            "advisor_id": {
                "type": "string",
                "enum": ["cfo", "cto", "coo", "crm", "legal", "product"],
                "description": "Advisor persona for the council. Default: 'cfo'.",
            },
            "topic":    {"type": "string"},
            "question": {
                "type": "string",
                "description": "Specific question for the council to answer.",
            },
            "transcript": {
                "type": "string",
                "description": "Override transcript text. Uses room buffer if omitted.",
            },
        },
        "required": ["room_id"],
    },
}

_MEETING_STATUS_SCHEMA = {
    "name": "meeting_status",
    "description": "List all active meeting rooms with advisor states and transcript sizes.",
    "parameters": {
        "type": "object",
        "properties": {},
        "required": [],
    },
}

_MEETING_TTS_SCHEMA = {
    "name": "meeting_tts",
    "description": (
        "Synthesize advisor speech with ElevenLabs and return base64-encoded audio. "
        "Each advisor has a default voice (CFO=Rachel, CTO=Adam, COO=Josh, CRM=Bella). "
        "Requires ELEVENLABS_API_KEY. Keep text under 30 words for live meetings."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "room_id":    {"type": "string"},
            "text":       {"type": "string", "description": "Text to synthesize (max 30 words recommended)."},
            "advisor_id": {
                "type": "string",
                "enum": ["cfo", "cto", "coo", "crm", "legal", "product", "chairman"],
                "description": "Advisor whose voice to use. Default: 'cfo'.",
            },
            "voice_id": {
                "type": "string",
                "description": "Override ElevenLabs voice ID.",
            },
            "output_format": {
                "type": "string",
                "description": "ElevenLabs output format. Default: 'mp3_44100_128'.",
            },
        },
        "required": ["room_id", "text"],
    },
}

_MEETING_STT_SCHEMA = {
    "name": "meeting_stt",
    "description": (
        "Transcribe a raw audio chunk via Groq Whisper and automatically append "
        "the result to the room transcript. Accepts WebM, MP3, WAV, OGG, M4A. "
        "Requires GROQ_API_KEY."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "room_id":      {"type": "string"},
            "audio_base64": {"type": "string", "description": "Base64-encoded audio bytes."},
            "speaker_name": {"type": "string", "description": "Human speaker label."},
            "speaker_id":   {"type": "string", "description": "Stable speaker ID."},
            "filename": {
                "type": "string",
                "description": "Filename hint for MIME detection (e.g. 'chunk.webm'). Default: 'chunk.webm'.",
            },
            "mime_type":    {"type": "string", "description": "Override MIME type."},
            "language": {
                "type": "string",
                "description": "BCP-47 language code hint (e.g. 'fr', 'en'). Auto-detected if omitted.",
            },
        },
        "required": ["room_id", "audio_base64", "speaker_name"],
    },
}


# ─── Registry ────────────────────────────────────────────────────────────────

registry.register(
    name="meeting_join",
    toolset="meeting_room",
    schema=_MEETING_JOIN_SCHEMA,
    handler=lambda args, **kw: _meeting_join(args, **kw),
    check_fn=check_meeting_requirements,
    is_async=True,
    emoji="🎙️",
    description=_MEETING_JOIN_SCHEMA["description"],
)

registry.register(
    name="meeting_leave",
    toolset="meeting_room",
    schema=_MEETING_LEAVE_SCHEMA,
    handler=lambda args, **kw: _meeting_leave(args, **kw),
    check_fn=check_meeting_requirements,
    is_async=True,
    emoji="🎙️",
    description=_MEETING_LEAVE_SCHEMA["description"],
)

registry.register(
    name="meeting_transcript",
    toolset="meeting_room",
    schema=_MEETING_TRANSCRIPT_SCHEMA,
    handler=lambda args, **kw: _meeting_transcript(args, **kw),
    check_fn=check_meeting_requirements,
    is_async=True,
    emoji="📝",
    description=_MEETING_TRANSCRIPT_SCHEMA["description"],
)

registry.register(
    name="meeting_check",
    toolset="meeting_room",
    schema=_MEETING_CHECK_SCHEMA,
    handler=lambda args, **kw: _meeting_check(args, **kw),
    check_fn=check_meeting_requirements,
    is_async=True,
    emoji="🤔",
    description=_MEETING_CHECK_SCHEMA["description"],
)

registry.register(
    name="meeting_council",
    toolset="meeting_room",
    schema=_MEETING_COUNCIL_SCHEMA,
    handler=lambda args, **kw: _meeting_council(args, **kw),
    check_fn=check_meeting_requirements,
    is_async=True,
    emoji="🏛️",
    description=_MEETING_COUNCIL_SCHEMA["description"],
)

registry.register(
    name="meeting_status",
    toolset="meeting_room",
    schema=_MEETING_STATUS_SCHEMA,
    handler=lambda args, **kw: _meeting_status(args, **kw),
    check_fn=check_meeting_requirements,
    is_async=True,
    emoji="📊",
    description=_MEETING_STATUS_SCHEMA["description"],
)

registry.register(
    name="meeting_tts",
    toolset="meeting_room",
    schema=_MEETING_TTS_SCHEMA,
    handler=lambda args, **kw: _meeting_tts(args, **kw),
    check_fn=_tts_available,
    requires_env=["ELEVENLABS_API_KEY"],
    is_async=True,
    emoji="🔊",
    description=_MEETING_TTS_SCHEMA["description"],
)

registry.register(
    name="meeting_stt",
    toolset="meeting_room",
    schema=_MEETING_STT_SCHEMA,
    handler=lambda args, **kw: _meeting_stt(args, **kw),
    check_fn=_stt_available,
    requires_env=["GROQ_API_KEY"],
    is_async=True,
    emoji="🎤",
    description=_MEETING_STT_SCHEMA["description"],
)

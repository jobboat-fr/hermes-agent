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


def _policy():
    from adapters.meeting_room import policy
    return policy


def _evidence():
    from adapters.meeting_room import evidence_store
    return evidence_store


def _escalation():
    from adapters.meeting_room import escalation
    return escalation


def _tavus():
    from adapters.meeting_room import tavus
    return tavus


def _security():
    from adapters.meeting_room import security
    return security


def _error(exc: Exception) -> str:
    code = getattr(exc, "code", str(exc))
    return json.dumps({"ok": False, "error": code})


def _append_utterance(room_id: str, payload: dict) -> tuple[dict, list[dict]]:
    stm = _stm()
    evidence = _evidence()
    utterance = stm.append(room_id, payload)
    evidence.ensure_manifest(room_id)
    evidence.log_transcript(room_id, utterance)
    commitments = evidence.extract_commitments(room_id, utterance)
    if commitments:
        evidence.log_commitments(room_id, commitments)
    return utterance, commitments


# ─── Availability check ───────────────────────────────────────────────────────

def check_meeting_requirements() -> bool:
    """Return True when the intervention judge has at least one LLM backend."""
    return bool(
        os.getenv("ANTHROPIC_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or os.getenv("GOOGLE_API_KEY")
        or os.getenv("OPENROUTER_API_KEY")
    )


def _core_available() -> bool:
    """Core meeting-room state/evidence tools do not require provider keys."""
    return True


def _stt_available() -> bool:
    return bool(os.getenv("GROQ_API_KEY"))


def _tts_available() -> bool:
    return bool(os.getenv("ELEVENLABS_API_KEY"))


# ─── Tool handlers ────────────────────────────────────────────────────────────

async def _meeting_join(args: dict, **kw) -> str:
    """Join a room as an AI advisor (Phase 1: memory registry; Phase 2: LiveKit)."""
    security = _security()
    try:
        room_id = security.checked_room_id(args["room_id"])
        topic = security.checked_text(
            args.get("topic", ""),
            field="topic",
            max_chars=security.MAX_CONTEXT_CHARS,
        )
    except Exception as exc:
        return _error(exc)
    advisor_id      = args.get("advisor_id", "cfo")
    livekit_token   = args.get("livekit_token")
    active_advisors = args.get("active_advisors", ["cfo", "cto", "coo", "crm"])

    stm = _stm()
    _, get_advisor = _advisors()
    rooms = _rooms()
    policy = _policy()
    evidence = _evidence()

    advisor = get_advisor(advisor_id)
    if not advisor:
        return json.dumps({"ok": False, "error": f"Unknown advisor_id: {advisor_id}"})

    preflight = policy.preflight(room_id, topic, active_advisors, args.get("policy"))
    rooms[room_id] = {
        "room_id":        room_id,
        "advisor_id":     advisor_id,
        "advisor_name":   advisor["name"],
        "topic":          topic,
        "active_advisors": preflight["active_advisors"],
        "policy":         preflight["policy"],
        "preflight":      preflight,
        "status":         "joined",
        "livekit":        bool(livekit_token),
        "transcript_size": stm.size(room_id),
    }
    evidence.ensure_manifest(room_id, {
        "topic": topic,
        "advisor_id": advisor_id,
        "advisor_name": advisor["name"],
        "active_advisors": preflight["active_advisors"],
        "preflight": preflight,
        "status": "joined",
    })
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

    avatar_result = None
    avatar_cfg = args.get("avatar") or {}
    if avatar_cfg.get("provider") == "tavus":
        try:
            avatar_result = await _tavus().create_conversation(
                room_id=room_id,
                advisor=advisor,
                api_key=avatar_cfg.get("tavus_api_key"),
                replica_id=avatar_cfg.get("replica_id"),
                persona_id=avatar_cfg.get("persona_id"),
                pipeline_mode=avatar_cfg.get("pipeline_mode", "echo"),
                conversation_name=avatar_cfg.get("conversation_name"),
                conversational_context=security.checked_text(
                    avatar_cfg.get("conversational_context", topic),
                    field="conversational_context",
                    max_chars=security.MAX_CONTEXT_CHARS,
                ),
                custom_greeting=avatar_cfg.get("custom_greeting"),
                test_mode=bool(avatar_cfg.get("test_mode", False)),
                require_auth=bool(avatar_cfg.get("require_auth", False)),
                max_participants=avatar_cfg.get("max_participants"),
            )
            rooms[room_id]["avatar"] = {k: v for k, v in avatar_result.items() if k != "meeting_token"}
        except Exception as exc:
            avatar_result = {"ok": False, "provider": "tavus", "error": str(exc)}

    return json.dumps({
        "ok":           True,
        "room_id":      room_id,
        "advisor_id":   advisor_id,
        "advisor_name": advisor["name"],
        "preflight":    preflight,
        "livekit":      livekit_result,
        "avatar":       avatar_result,
        "evidence":     evidence.record_paths(room_id),
    })


async def _meeting_leave(args: dict, **kw) -> str:
    """Leave a room and flush the transcript buffer."""
    try:
        room_id = _security().checked_room_id(args["room_id"])
    except Exception as exc:
        return _error(exc)
    stm = _stm()
    rooms = _rooms()

    room = rooms.pop(room_id, None)
    transcript = stm.recent(room_id, 200)
    stm.clear(room_id)
    evidence = _evidence()
    evidence.ensure_manifest(room_id, {
        "status": "ended",
        "ended_at": evidence.now_iso(),
        "flushed_count": len(transcript),
    })
    logger.info("room %s left, flushed %d utterances", room_id, len(transcript))

    return json.dumps({
        "ok":            True,
        "room_id":       room_id,
        "was_active":    room is not None,
        "flushed_count": len(transcript),
        "evidence":      evidence.record_paths(room_id),
    })


async def _meeting_transcript(args: dict, **kw) -> str:
    """Push a transcript utterance into the room's short-term memory."""
    stm = _stm()
    security = _security()
    try:
        room_id = security.checked_room_id(args["room_id"])
        text = security.checked_text(
            args["text"],
            field="transcript",
            max_chars=security.MAX_TRANSCRIPT_CHARS,
        )
    except Exception as exc:
        return _error(exc)
    utterance, commitments = _append_utterance(room_id, {
        "text":         text,
        "speaker_name": args["speaker_name"],
        "speaker_id":   args.get("speaker_id") or f"human-{args['speaker_name']}",
        "kind":         args.get("kind", "human"),
    })
    return json.dumps({
        "utterance":      utterance,
        "transcript_size": stm.size(room_id),
        "commitments":    commitments,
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

    security = _security()
    try:
        room_id = security.checked_room_id(args["room_id"])
        topic = security.checked_text(
            args.get("topic", ""),
            field="topic",
            max_chars=security.MAX_CONTEXT_CHARS,
        )
        long_term_memory = security.checked_text(
            args.get("long_term_memory", ""),
            field="long_term_memory",
            max_chars=security.MAX_CONTEXT_CHARS,
        )
    except Exception as exc:
        return _error(exc)
    room = rooms.get(room_id, {})

    result = await check_intervention({
        "room_id":          room_id,
        "topic":            topic or room.get("topic", ""),
        "active_advisors":  (
            args.get("active_advisors")
            or room.get("active_advisors", ["cfo", "cto", "coo", "crm"])
        ),
        "long_term_memory": long_term_memory,
        "window_size":      args.get("window_size", 20),
    })
    gate = _policy().gate_intervention(result, room)
    if gate["action"] == "escalate":
        esc = _escalation().create(
            room_id,
            proposed=result,
            gate=gate,
            context={
                "topic": topic or room.get("topic", ""),
                "recent": stm.recent(room_id, args.get("window_size", 20)),
            },
        )
        response = {
            **result,
            "speak": False,
            "escalation_required": True,
            "paused": True,
            "gate": gate,
            "escalation_id": esc["id"],
            "proposed_message": result.get("message", ""),
            "resume_with_context": True,
        }
        _evidence().log_decision(room_id, {"type": "intervention", "result": response})
        return json.dumps(response)

    response = {**result, "escalation_required": False, "gate": gate}
    _evidence().log_decision(room_id, {"type": "intervention", "result": response})
    return json.dumps(response)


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

    security = _security()
    try:
        room_id = security.checked_room_id(args["room_id"])
    except Exception as exc:
        return _error(exc)
    advisor_id = args.get("advisor_id", "cfo")
    advisor    = get_advisor(advisor_id) or {"name": advisor_id, "specialty": "General"}

    transcript = args.get("transcript")
    if not transcript:
        window = stm.recent(room_id, 20)
        transcript = "\n".join(f"{u['speaker_name']}: {u['text']}" for u in window)
    try:
        transcript = security.checked_text(
            transcript,
            field="transcript",
            max_chars=security.MAX_CONTEXT_CHARS,
        )
        question = security.checked_text(
            args.get("question", ""),
            field="question",
            max_chars=security.MAX_TRANSCRIPT_CHARS,
        )
    except Exception as exc:
        return _error(exc)

    room = rooms.get(room_id, {})
    topic = security.checked_text(
        args.get("topic") or room.get("topic", ""),
        field="topic",
        max_chars=security.MAX_CONTEXT_CHARS,
    )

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
                question
                or f"What is your {advisor['specialty']} perspective on this discussion?"
            ),
        },
    )

    final = record["verdict"].get("final_output", "")
    if final and room_id:
        _append_utterance(room_id, {
            "text":         final[:500],
            "speaker_name": advisor["name"],
            "speaker_id":   f"ai:{advisor_id}",
            "kind":         "ai",
        })

    _evidence().log_decision(room_id, {
        "type": "council",
        "advisor_id": advisor_id,
        "question": question,
        "verdict": record["verdict"],
        "totals": record["totals"],
        "run_id": record["run_id"],
    })
    return json.dumps({
        "ok":      True,
        "room_id": room_id,
        "verdict": record["verdict"],
        "totals":  record["totals"],
        "run_id":  record["run_id"],
        "evidence": _evidence().record_paths(room_id),
    })


async def _meeting_status(args: dict, **kw) -> str:
    """List all active meeting rooms and their advisor states."""
    stm = _stm()
    rooms = _rooms()
    return json.dumps({
        "ok":           True,
        "active_rooms": len(rooms),
        "rooms": [
            {
                **info,
                "transcript_size": stm.size(rid),
                "pending_escalations": _escalation().list_for_room(rid, include_resolved=False),
                "evidence": _evidence().record_paths(rid),
            }
            for rid, info in rooms.items()
        ],
    })


async def _meeting_tts(args: dict, **kw) -> str:
    """Synthesize advisor speech with ElevenLabs and persist generated audio."""
    from adapters.meeting_room.tts import synthesize, is_configured
    if not is_configured():
        return json.dumps({"ok": False, "error": "tts_unavailable: ELEVENLABS_API_KEY not set"})

    security = _security()
    try:
        room_id = security.checked_room_id(args["room_id"])
        text = security.checked_text(
            args["text"],
            field="tts_text",
            max_chars=security.MAX_TTS_CHARS,
        )
    except Exception as exc:
        return _error(exc)

    result = await synthesize(
        text,
        advisor_id=args.get("advisor_id", "cfo"),
        voice_id=args.get("voice_id"),
        output_format=args.get("output_format", "mp3_44100_128"),
    )
    audio_ref = _evidence().write_audio(
        room_id,
        result["audio"],
        prefix=f"tts-{args.get('advisor_id', 'cfo')}",
        suffix=".mp3" if result["mime_type"] == "audio/mpeg" else ".bin",
    )
    _evidence().log_decision(room_id, {
        "type": "tts",
        "advisor_id": args.get("advisor_id", "cfo"),
        "text": text,
        "voice_id": result["voice_id"],
        "audio": audio_ref,
        "cost_usd": result["cost_usd"],
    })
    return json.dumps({
        "ok":           True,
        "mime_type":    result["mime_type"],
        "voice_id":     result["voice_id"],
        "chars":        result["chars"],
        "cost_usd":     result["cost_usd"],
        "ms":           result["ms"],
        "audio":        audio_ref,
    })


async def _meeting_stt(args: dict, **kw) -> str:
    """Transcribe an audio chunk via Groq Whisper and append to the room transcript."""
    from adapters.meeting_room.stt import transcribe, is_configured
    stm = _stm()

    if not is_configured():
        return json.dumps({"ok": False, "error": "stt_unavailable: GROQ_API_KEY not set"})

    security = _security()
    try:
        room_id = security.checked_room_id(args["room_id"])
        audio = security.decode_audio_base64(args["audio_base64"])
    except Exception as exc:
        return _error(exc)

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

    speaker_name = args["speaker_name"]
    utterance, commitments = _append_utterance(room_id, {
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
        "commitments": commitments,
    })


# ─── Schemas ──────────────────────────────────────────────────────────────────

async def _meeting_preflight(args: dict, **kw) -> str:
    """Run pre-meeting owner/host policy gates and persist them to evidence."""
    security = _security()
    try:
        room_id = security.checked_room_id(args["room_id"])
        topic = security.checked_text(
            args.get("topic", ""),
            field="topic",
            max_chars=security.MAX_CONTEXT_CHARS,
        )
    except Exception as exc:
        return _error(exc)
    result = _policy().preflight(
        room_id,
        topic,
        args.get("active_advisors"),
        args.get("policy"),
    )
    evidence = _evidence()
    evidence.ensure_manifest(room_id, {"preflight": result})
    evidence.log_decision(room_id, {"type": "preflight", "result": result})
    return json.dumps({
        "ok": True,
        "preflight": result,
        "evidence": evidence.record_paths(room_id),
    })


async def _meeting_escalations(args: dict, **kw) -> str:
    """List intervention escalations for a room."""
    try:
        room_id = _security().checked_room_id(args["room_id"])
    except Exception as exc:
        return _error(exc)
    include_resolved = bool(args.get("include_resolved", True))
    return json.dumps({
        "ok": True,
        "room_id": room_id,
        "escalations": _escalation().list_for_room(
            room_id,
            include_resolved=include_resolved,
        ),
    })


async def _meeting_escalation_respond(args: dict, **kw) -> str:
    """Approve or reject a pending intervention and resume with context."""
    security = _security()
    try:
        room_id = security.checked_room_id(args["room_id"])
        note = security.checked_text(
            args.get("note", ""),
            field="note",
            max_chars=security.MAX_TRANSCRIPT_CHARS,
        )
    except Exception as exc:
        return _error(exc)
    try:
        record = _escalation().respond(
            args["escalation_id"],
            approved=bool(args["approved"]),
            approver=args.get("approver", "host"),
            note=note,
        )
    except KeyError:
        return json.dumps({"ok": False, "error": "escalation_not_found"})

    proposed = record.get("proposed", {})
    message = ""
    utterance = None
    if args["approved"] and proposed.get("message"):
        try:
            message = security.checked_text(
                proposed["message"],
                field="message",
                max_chars=security.MAX_TRANSCRIPT_CHARS,
            )
        except Exception as exc:
            return _error(exc)
        room = _rooms().get(room_id, {})
        utterance, _commitments = _append_utterance(room_id, {
            "text": message,
            "speaker_name": room.get("advisor_name", "AI Advisor"),
            "speaker_id": f"ai:{room.get('advisor_id', 'advisor')}",
            "kind": "ai",
        })

    return json.dumps({
        "ok": True,
        "room_id": room_id,
        "escalation": record,
        "speak": bool(args["approved"] and proposed.get("message")),
        "message": message if args["approved"] else "",
        "utterance": utterance,
    })


async def _meeting_tavus_avatar(args: dict, **kw) -> str:
    """Create a Tavus avatar conversation for a room/advisor."""
    _, get_advisor = _advisors()
    security = _security()
    try:
        room_id = security.checked_room_id(args["room_id"])
        conversational_context = security.checked_text(
            args.get("conversational_context", ""),
            field="conversational_context",
            max_chars=security.MAX_CONTEXT_CHARS,
        )
        custom_greeting = security.checked_text(
            args.get("custom_greeting", ""),
            field="custom_greeting",
            max_chars=security.MAX_TRANSCRIPT_CHARS,
        ) or None
    except Exception as exc:
        return _error(exc)
    advisor_id = args.get("advisor_id", "cfo")
    advisor = get_advisor(advisor_id)
    if not advisor:
        return json.dumps({"ok": False, "error": f"Unknown advisor_id: {advisor_id}"})

    try:
        result = await _tavus().create_conversation(
            room_id=room_id,
            advisor=advisor,
            api_key=args.get("tavus_api_key"),
            replica_id=args.get("replica_id"),
            persona_id=args.get("persona_id"),
            pipeline_mode=args.get("pipeline_mode", "echo"),
            conversation_name=args.get("conversation_name"),
            conversational_context=conversational_context,
            custom_greeting=custom_greeting,
            test_mode=bool(args.get("test_mode", False)),
            require_auth=bool(args.get("require_auth", False)),
            max_participants=args.get("max_participants"),
        )
    except Exception as exc:
        return json.dumps({"ok": False, "provider": "tavus", "error": str(exc)})

    room = _rooms().setdefault(room_id, {"room_id": room_id})
    room["avatar"] = {k: v for k, v in result.items() if k != "meeting_token"}
    return json.dumps(result)


async def _meeting_tavus_echo(args: dict, **kw) -> str:
    """Build a Tavus echo payload so Hermes can remain the meeting brain."""
    if not args.get("text") and not args.get("audio_base64"):
        return json.dumps({"ok": False, "error": "text_or_audio_required"})

    security = _security()
    try:
        room_id = security.checked_room_id(args["room_id"])
        conversation_id = security.checked_text(
            args["conversation_id"],
            field="conversation_id",
            max_chars=256,
            required=True,
        )
        text = (
            security.checked_text(
                args.get("text"),
                field="text",
                max_chars=security.MAX_TTS_CHARS,
            )
            if args.get("text") is not None
            else None
        )
        audio_base64 = args.get("audio_base64")
        if audio_base64 is not None:
            security.decode_audio_base64(audio_base64)
    except Exception as exc:
        return _error(exc)

    payload = _tavus().echo_payload(
        conversation_id,
        text=text,
        audio_base64=audio_base64,
        sample_rate=args.get("sample_rate", 24000),
        inference_id=args.get("inference_id"),
    )
    _evidence().log_avatar(room_id, {
        "type": "tavus_echo_payload",
        "conversation_id": conversation_id,
        "modality": payload["properties"]["modality"],
        "text": text,
    })
    return json.dumps({"ok": True, "payload": payload})


# Tool schemas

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
            "policy": {
                "type": "object",
                "description": (
                    "Owner/host authority policy. Use owner_scope=autonomous for "
                    "low-friction meetings, host_approval for async gates, or "
                    "observe_only to prevent unsolicited speech."
                ),
            },
            "avatar": {
                "type": "object",
                "description": (
                    "Optional avatar config. Set provider='tavus' plus a Tavus key, "
                    "persona_id, or replica_id when the user wants video presence."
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
        "Synthesize advisor speech with ElevenLabs and persist generated audio. "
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

# Additional tool schemas

_MEETING_PREFLIGHT_SCHEMA = {
    "name": "meeting_preflight",
    "description": (
        "Run the pre-meeting authority gates and persist the owner/host policy "
        "for audit. Use before join when deciding whether workers can speak "
        "autonomously, need host approval, or must stay observe-only."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "room_id": {"type": "string"},
            "topic": {"type": "string"},
            "active_advisors": {
                "type": "array",
                "items": {"type": "string"},
            },
            "policy": {
                "type": "object",
                "description": (
                    "Optional authority policy: owner_scope, worker_can_decide_alone, "
                    "requires_legal_review, token_budget_usd, response_sla_ms."
                ),
            },
        },
        "required": ["room_id"],
    },
}

_MEETING_ESCALATIONS_SCHEMA = {
    "name": "meeting_escalations",
    "description": "List pending or resolved escalation gates for a meeting room.",
    "parameters": {
        "type": "object",
        "properties": {
            "room_id": {"type": "string"},
            "include_resolved": {
                "type": "boolean",
                "description": "Include approved/rejected escalations. Default: true.",
            },
        },
        "required": ["room_id"],
    },
}

_MEETING_ESCALATION_RESPOND_SCHEMA = {
    "name": "meeting_escalation_respond",
    "description": (
        "Approve or reject a paused AI intervention. If approved, the proposed "
        "message is appended as an AI utterance so the worker can resume with "
        "context."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "room_id": {"type": "string"},
            "escalation_id": {"type": "string"},
            "approved": {"type": "boolean"},
            "approver": {"type": "string", "description": "Host or owner label."},
            "note": {"type": "string"},
        },
        "required": ["room_id", "escalation_id", "approved"],
    },
}

_MEETING_TAVUS_AVATAR_SCHEMA = {
    "name": "meeting_tavus_avatar",
    "description": (
        "Create a Tavus avatar conversation for an AI advisor. The user can pass "
        "their Tavus API key per request; the key is not stored in evidence."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "room_id": {"type": "string"},
            "advisor_id": {
                "type": "string",
                "enum": ["cfo", "cto", "coo", "crm", "legal", "product"],
            },
            "tavus_api_key": {"type": "string"},
            "replica_id": {"type": "string"},
            "persona_id": {"type": "string"},
            "pipeline_mode": {
                "type": "string",
                "enum": ["echo", "full"],
                "description": "echo keeps Hermes as the brain; full lets Tavus run the persona.",
            },
            "conversation_name": {"type": "string"},
            "conversational_context": {"type": "string"},
            "custom_greeting": {"type": "string"},
            "test_mode": {"type": "boolean"},
            "require_auth": {"type": "boolean"},
            "max_participants": {"type": "integer"},
        },
        "required": ["room_id"],
    },
}

_MEETING_TAVUS_ECHO_SCHEMA = {
    "name": "meeting_tavus_echo",
    "description": (
        "Build a Tavus conversation.echo payload from Hermes text or audio. Use "
        "this when Tavus renders the avatar while Hermes controls reasoning."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "room_id": {"type": "string"},
            "conversation_id": {"type": "string"},
            "text": {"type": "string"},
            "audio_base64": {"type": "string"},
            "sample_rate": {"type": "integer"},
            "inference_id": {"type": "string"},
        },
        "required": ["room_id", "conversation_id"],
    },
}


# Registry

registry.register(
    name="meeting_join",
    toolset="meeting_room",
    schema=_MEETING_JOIN_SCHEMA,
    handler=lambda args, **kw: _meeting_join(args, **kw),
    check_fn=_core_available,
    is_async=True,
    emoji="🎙️",
    description=_MEETING_JOIN_SCHEMA["description"],
)

registry.register(
    name="meeting_leave",
    toolset="meeting_room",
    schema=_MEETING_LEAVE_SCHEMA,
    handler=lambda args, **kw: _meeting_leave(args, **kw),
    check_fn=_core_available,
    is_async=True,
    emoji="🎙️",
    description=_MEETING_LEAVE_SCHEMA["description"],
)

registry.register(
    name="meeting_transcript",
    toolset="meeting_room",
    schema=_MEETING_TRANSCRIPT_SCHEMA,
    handler=lambda args, **kw: _meeting_transcript(args, **kw),
    check_fn=_core_available,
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
    check_fn=_core_available,
    is_async=True,
    emoji="📊",
    description=_MEETING_STATUS_SCHEMA["description"],
)

registry.register(
    name="meeting_preflight",
    toolset="meeting_room",
    schema=_MEETING_PREFLIGHT_SCHEMA,
    handler=lambda args, **kw: _meeting_preflight(args, **kw),
    check_fn=_core_available,
    is_async=True,
    emoji="",
    description=_MEETING_PREFLIGHT_SCHEMA["description"],
)

registry.register(
    name="meeting_escalations",
    toolset="meeting_room",
    schema=_MEETING_ESCALATIONS_SCHEMA,
    handler=lambda args, **kw: _meeting_escalations(args, **kw),
    check_fn=_core_available,
    is_async=True,
    emoji="",
    description=_MEETING_ESCALATIONS_SCHEMA["description"],
)

registry.register(
    name="meeting_escalation_respond",
    toolset="meeting_room",
    schema=_MEETING_ESCALATION_RESPOND_SCHEMA,
    handler=lambda args, **kw: _meeting_escalation_respond(args, **kw),
    check_fn=_core_available,
    is_async=True,
    emoji="",
    description=_MEETING_ESCALATION_RESPOND_SCHEMA["description"],
)

registry.register(
    name="meeting_tavus_avatar",
    toolset="meeting_room",
    schema=_MEETING_TAVUS_AVATAR_SCHEMA,
    handler=lambda args, **kw: _meeting_tavus_avatar(args, **kw),
    check_fn=_core_available,
    is_async=True,
    emoji="",
    description=_MEETING_TAVUS_AVATAR_SCHEMA["description"],
)

registry.register(
    name="meeting_tavus_echo",
    toolset="meeting_room",
    schema=_MEETING_TAVUS_ECHO_SCHEMA,
    handler=lambda args, **kw: _meeting_tavus_echo(args, **kw),
    check_fn=_core_available,
    is_async=True,
    emoji="",
    description=_MEETING_TAVUS_ECHO_SCHEMA["description"],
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

"""
Meeting Room HTTP Server
========================
FastAPI server that exposes the meeting-room adapter over HTTP.

Endpoints:
  POST /meeting/join           Join a room as an AI advisor
  POST /meeting/leave          Disconnect + flush memory
  POST /meeting/transcript     Push a transcript utterance (text mode fallback)
  POST /meeting/check          Run intervention check
  POST /council/analyze        Run full council analysis (CFO/CTO/COO/CRM)
  GET  /meeting/status         List active rooms and advisor states
  GET  /health                 Liveness probe
  GET  /ready                  Readiness probe (checks provider keys)

Authentication: Bearer token via MEETING_ROOM_API_TOKEN env var.
If MEETING_ROOM_API_TOKEN is not set, the server runs open only in explicit
local development mode. Production refuses protected requests without a token.

Usage:
  python -m adapters.meeting_room.server
  uvicorn adapters.meeting_room.server:app --host 0.0.0.0 --port 8790
"""

import os
import logging
import base64
import hmac
from typing import Any

from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import short_term_memory as stm
from .intervention import check_intervention
from .council.advisors import ADVISORS, get_advisor

logger = logging.getLogger("meeting_room.server")

API_TOKEN = os.getenv("MEETING_ROOM_API_TOKEN", "")
HOST      = os.getenv("MEETING_ROOM_HOST", "0.0.0.0")
PORT      = int(os.getenv("MEETING_ROOM_PORT", "8790"))
PROD_ENV_VALUES = {"production", "prod", "railway", "render", "fly", "vercel"}

app = FastAPI(
    title="Hermes Meeting Room",
    description="AI advisor that joins live meetings as a voice participant (CFO/CTO/COO/CRM).",
    version="1.0.0",
    docs_url="/docs",
)

security = HTTPBearer(auto_error=False)

# ─── Active rooms registry (in-memory) ───────────────────────────────────────
# room_id → { advisor_id, topic, joined_at, status }
_active_rooms: dict[str, dict] = {}


# ─── Auth ─────────────────────────────────────────────────────────────────────

def is_production_mode() -> bool:
    """Return True when protected endpoints must never run tokenless."""
    explicit = os.getenv("MEETING_ROOM_REQUIRE_TOKEN", "").lower()
    if explicit in {"1", "true", "yes", "on"}:
        return True
    if explicit in {"0", "false", "no", "off"}:
        return False
    env_values = [
        os.getenv("ENVIRONMENT", ""),
        os.getenv("APP_ENV", ""),
        os.getenv("NODE_ENV", ""),
        os.getenv("HERMES_ENV", ""),
        os.getenv("RAILWAY_ENVIRONMENT_NAME", ""),
    ]
    return any(value.lower() in PROD_ENV_VALUES for value in env_values if value)


def verify_token(credentials: HTTPAuthorizationCredentials | None = Depends(security)):
    if not API_TOKEN:
        if is_production_mode():
            raise HTTPException(status_code=503, detail="MEETING_ROOM_API_TOKEN_REQUIRED")
        return "dev_open"
    if credentials is None or not hmac.compare_digest(credentials.credentials, API_TOKEN):
        raise HTTPException(status_code=401, detail="INVALID_TOKEN")
    return credentials.credentials


# ─── Request models ───────────────────────────────────────────────────────────

class JoinBody(BaseModel):
    room_id:           str
    advisor_id:        str                     = "cfo"
    topic:             str | None              = None
    livekit_token:     str | None              = None
    active_advisors:   list[str]               = Field(default_factory=lambda: ["cfo", "cto", "coo", "crm"])


class LeaveBody(BaseModel):
    room_id:    str
    advisor_id: str | None = None


class TranscriptBody(BaseModel):
    room_id:      str
    text:         str
    speaker_name: str
    speaker_id:   str | None = None
    kind:         str        = "human"   # human | ai | system


class CheckBody(BaseModel):
    room_id:          str
    topic:            str | None       = None
    active_advisors:  list[str]        = Field(default_factory=lambda: ["cfo", "cto", "coo", "crm"])
    long_term_memory: str | None       = None
    window_size:      int              = 20


class CouncilBody(BaseModel):
    """Full council analysis request — runs AIWorkerCollective."""
    room_id:     str
    advisor_id:  str        = "cfo"
    topic:       str | None = None
    question:    str        = ""          # specific question to analyze
    context:     str | None = None        # additional context
    transcript:  str | None = None        # override transcript (else uses room buffer)


class STTBody(BaseModel):
    room_id:      str
    audio_base64: str
    speaker_name: str
    speaker_id:   str | None  = None
    mime_type:    str | None  = None
    filename:     str         = "chunk.webm"
    language:     str | None  = None


class TTSBody(BaseModel):
    room_id:       str
    text:          str
    advisor_id:    str    = "cfo"
    voice_id:      str | None = None
    output_format: str    = "mp3_44100_128"


# ─── Probes ───────────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {"ok": True, "service": "hermes-meeting-room", "version": "1.0.0"}


@app.get("/ready")
async def ready():
    from .stt import is_configured as stt_ok
    from .tts import is_configured as tts_ok
    from .livekit_agent import readiness as livekit_readiness
    livekit = livekit_readiness()
    return {
        "ok":                    True,
        "production_mode":       is_production_mode(),
        "auth_required":         bool(API_TOKEN) or is_production_mode(),
        "token_configured":      bool(API_TOKEN),
        "stt_configured":        stt_ok(),
        "tts_configured":        tts_ok(),
        "anthropic_configured":  bool(os.getenv("ANTHROPIC_API_KEY")),
        "openai_configured":     bool(os.getenv("OPENAI_API_KEY")),
        "google_configured":     bool(os.getenv("GOOGLE_API_KEY")),
        "livekit_configured":    livekit["configured"],
        "livekit_agent":         livekit,
        "active_rooms":          len(_active_rooms),
    }


# ─── Meeting lifecycle ────────────────────────────────────────────────────────

@app.post("/meeting/join")
async def meeting_join(body: JoinBody, token: str = Depends(verify_token)):
    """
    Join a meeting room as an AI advisor.

    In Phase 1 (text-only): registers the room in the active registry.
    In Phase 2 (LiveKit): also connects as a real LiveKit participant.
    """
    advisor = get_advisor(body.advisor_id)
    if not advisor:
        raise HTTPException(status_code=400, detail=f"Unknown advisor_id: {body.advisor_id}")

    _active_rooms[body.room_id] = {
        "room_id":        body.room_id,
        "advisor_id":     body.advisor_id,
        "advisor_name":   advisor["name"],
        "topic":          body.topic or "",
        "active_advisors": body.active_advisors,
        "status":         "joined",
        "livekit":        bool(body.livekit_token),
        "transcript_size": stm.size(body.room_id),
    }

    # Phase 2: LiveKit presence (stub — returns 501 until livekit-agents is wired)
    livekit_result = None
    if body.livekit_token:
        livekit_result = await _livekit_join(body)

    logger.info("room %s joined by advisor=%s", body.room_id, body.advisor_id)
    return {
        "ok":           True,
        "room_id":      body.room_id,
        "advisor_id":   body.advisor_id,
        "advisor_name": advisor["name"],
        "livekit":      livekit_result,
    }


@app.post("/meeting/leave")
async def meeting_leave(body: LeaveBody, token: str = Depends(verify_token)):
    """Disconnect from a room and flush transcript to evidence chain."""
    room = _active_rooms.pop(body.room_id, None)
    transcript = stm.recent(body.room_id, 200)
    stm.clear(body.room_id)
    logger.info("room %s left, flushed %d utterances", body.room_id, len(transcript))
    return {
        "ok":              True,
        "room_id":         body.room_id,
        "flushed_count":   len(transcript),
        "summary_available": False,  # Phase 6: post-meeting summary
    }


# ─── Transcript ───────────────────────────────────────────────────────────────

@app.post("/meeting/transcript", status_code=201)
async def push_transcript(body: TranscriptBody, token: str = Depends(verify_token)):
    """Push a transcript utterance (text mode — no STT)."""
    utterance = stm.append(body.room_id, {
        "text":         body.text,
        "speaker_name": body.speaker_name,
        "speaker_id":   body.speaker_id or f"human-{body.speaker_name}",
        "kind":         body.kind,
    })
    return {"utterance": utterance, "transcript_size": stm.size(body.room_id)}


# ─── STT ──────────────────────────────────────────────────────────────────────

@app.post("/meeting/stt", status_code=201)
async def speech_to_text(body: STTBody, token: str = Depends(verify_token)):
    """Transcribe an audio chunk and append the result to the room transcript."""
    from .stt import transcribe, is_configured
    if not is_configured():
        raise HTTPException(status_code=503, detail="stt_unavailable: GROQ_API_KEY not set")

    try:
        audio = base64.b64decode(body.audio_base64)
    except Exception:
        raise HTTPException(status_code=400, detail="invalid_audio_base64")

    if len(audio) < 1024:
        raise HTTPException(status_code=400, detail="audio_too_small")

    result = await transcribe(
        audio,
        filename=body.filename,
        mime_type=body.mime_type,
        language=body.language,
    )

    if result["empty"]:
        return {"ok": True, "transcript": "", "utterance": None, "empty": True}

    utterance = stm.append(body.room_id, {
        "text":         result["text"],
        "speaker_name": body.speaker_name,
        "speaker_id":   body.speaker_id or f"human-{body.speaker_name}",
        "kind":         "human",
    })
    return {
        "ok":          True,
        "transcript":  result["text"],
        "duration_s":  result["duration_s"],
        "utterance":   utterance,
        "cost_usd":    result["cost_usd"],
    }


# ─── TTS ──────────────────────────────────────────────────────────────────────

@app.post("/meeting/tts")
async def text_to_speech(body: TTSBody, token: str = Depends(verify_token)):
    """Synthesize text to speech for an advisor."""
    from .tts import synthesize, is_configured
    if not is_configured():
        raise HTTPException(status_code=503, detail="tts_unavailable: ELEVENLABS_API_KEY not set")

    result = await synthesize(
        body.text,
        advisor_id=body.advisor_id,
        voice_id=body.voice_id,
        output_format=body.output_format,
    )
    return {
        "audio_base64": base64.b64encode(result["audio"]).decode(),
        "mime_type":    result["mime_type"],
        "voice_id":     result["voice_id"],
        "chars":        result["chars"],
        "cost_usd":     result["cost_usd"],
        "ms":           result["ms"],
        "model":        result["model"],
    }


# ─── Intervention check ───────────────────────────────────────────────────────

@app.post("/meeting/check")
async def intervention_check(body: CheckBody, token: str = Depends(verify_token)):
    """
    Ask the AI: should I speak right now?
    Returns { speak, message, urgency, reason, touched_advisors }.
    """
    room = _active_rooms.get(body.room_id, {})
    result = await check_intervention({
        "room_id":         body.room_id,
        "topic":           body.topic or room.get("topic", ""),
        "active_advisors": body.active_advisors or room.get("active_advisors", ["cfo", "cto", "coo", "crm"]),
        "long_term_memory": body.long_term_memory or "",
        "window_size":     body.window_size,
    })
    return result


# ─── Council analysis ─────────────────────────────────────────────────────────

@app.post("/council/analyze")
async def council_analyze(body: CouncilBody, token: str = Depends(verify_token)):
    """
    Run the full 5-stage AIWorkerCollective council for a meeting scenario.

    This is the heavyweight endpoint — runs Primary + 2 Reviewers + Chairman (if needed).
    Use /meeting/check for the lightweight intervention-only path.
    """
    from .council.collective import AIWorkerCollective
    from .council.advisors import get_advisor

    advisor = get_advisor(body.advisor_id) or {"name": body.advisor_id, "specialty": "General"}

    # Build the transcript from room buffer if not provided
    transcript = body.transcript
    if not transcript:
        window = stm.recent(body.room_id, 20)
        transcript = "\n".join(f"{u['speaker_name']}: {u['text']}" for u in window)

    system_prompt = _build_advisor_system(advisor, body.topic or "")
    user_prompt   = body.question or f"What is your {advisor['specialty']} perspective on the current discussion?"

    collective = AIWorkerCollective()
    record = await collective.orchestrate(
        task_type="meeting_support",
        scenario={
            "topic":                 body.topic or "",
            "transcript":            transcript,
            "advisor_id":            body.advisor_id,
            "primary_system_prompt": system_prompt,
            "primary_user_prompt":   user_prompt,
        },
    )

    # Append the council's final message to the room transcript
    final = record["verdict"].get("final_output", "")
    if final and body.room_id:
        stm.append(body.room_id, {
            "text":         final[:500],
            "speaker_name": advisor["name"],
            "speaker_id":   f"ai:{body.advisor_id}",
            "kind":         "ai",
        })

    return {
        "ok":       True,
        "room_id":  body.room_id,
        "verdict":  record["verdict"],
        "totals":   record["totals"],
        "run_id":   record["run_id"],
    }


# ─── Status ───────────────────────────────────────────────────────────────────

@app.get("/meeting/status")
async def meeting_status(token: str = Depends(verify_token)):
    rooms = []
    for room_id, info in _active_rooms.items():
        rooms.append({**info, "transcript_size": stm.size(room_id)})
    return {"ok": True, "active_rooms": len(rooms), "rooms": rooms}


# ─── Advisor list ─────────────────────────────────────────────────────────────

@app.get("/advisors")
async def list_advisors():
    """Returns the available advisor roles (public — no auth required)."""
    return {
        "advisors": [
            {k: v for k, v in a.items() if k != "triggers"}  # omit triggers from public listing
            for a in ADVISORS.values()
        ]
    }


# ─── Internals ────────────────────────────────────────────────────────────────

def _build_advisor_system(advisor: dict, topic: str) -> str:
    return (
        f"You are the {advisor['name']} advisor ({advisor['specialty']}) "
        f"participating in a live business meeting. "
        f"{'Meeting topic: ' + topic + '.' if topic else ''} "
        f"Be concise, practical, and collegial. "
        f"Focus on what matters most from a {advisor['specialty']} perspective. "
        f"Keep responses under 3 sentences unless asked for more detail."
    )


async def _livekit_join(body: JoinBody) -> dict | None:
    """Phase 2 — LiveKit participant join/control-plane handoff."""
    try:
        from .livekit_agent import join_as_advisor
        return await join_as_advisor(body)
    except Exception as exc:
        logger.exception("livekit join failed for room=%s advisor=%s", body.room_id, body.advisor_id)
        return {"status": "error", "phase": 2, "error": str(exc)}


# ─── Entrypoint ───────────────────────────────────────────────────────────────

def run():
    import uvicorn
    logging.basicConfig(level=logging.INFO)
    logger.info("Starting Hermes Meeting Room server on %s:%d", HOST, PORT)
    uvicorn.run(
        "adapters.meeting_room.server:app",
        host=HOST,
        port=PORT,
        reload=False,
        log_level="info",
    )


if __name__ == "__main__":
    run()

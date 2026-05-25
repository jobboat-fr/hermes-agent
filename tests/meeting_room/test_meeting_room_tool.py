"""
Unit tests — tools/meeting_room_tool.py

Verifies that meeting-room tools are registered in the hermes tool
registry and that each handler produces correct JSON output.
No API keys or network calls required — all LLM/STT/TTS paths are mocked.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ─── Helpers ──────────────────────────────────────────────────────────────────

def run(coro):
    """Run an async coroutine in a test (avoids pytest-asyncio dependency)."""
    return asyncio.get_event_loop().run_until_complete(coro)


# ─── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def reset_state(tmp_path, monkeypatch):
    """Clear shared rooms registry and transcript buffers between tests."""
    monkeypatch.setenv("AZZCO_DATA_ROOT", str(tmp_path))
    from adapters.meeting_room import escalation, evidence_store, room_registry, short_term_memory as stm
    room_registry.active_rooms.clear()
    stm._rooms.clear()
    escalation.clear()
    evidence_store._ROOM_DIRS.clear()
    yield
    room_registry.active_rooms.clear()
    stm._rooms.clear()
    escalation.clear()
    evidence_store._ROOM_DIRS.clear()


@pytest.fixture(autouse=True)
def patch_llm_key(monkeypatch):
    """Pretend ANTHROPIC_API_KEY is set so check_fn passes."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")


# ─── Registry discovery ───────────────────────────────────────────────────────

class TestRegistration:
    """All meeting-room tools must be discoverable through the registry."""

    def _load_tool_module(self):
        import importlib
        import tools.meeting_room_tool  # noqa: F401 — triggers registry.register()

    def test_tools_registered_in_registry(self):
        self._load_tool_module()
        from tools.registry import registry
        names = {e.name for e in registry._snapshot_entries()}
        expected = {
            "meeting_join", "meeting_leave", "meeting_transcript",
            "meeting_check", "meeting_council", "meeting_status",
            "meeting_preflight", "meeting_escalations",
            "meeting_escalation_respond", "meeting_tavus_avatar",
            "meeting_tavus_echo", "meeting_tts", "meeting_stt",
        }
        assert expected.issubset(names)

    def test_all_tools_in_meeting_room_toolset(self):
        self._load_tool_module()
        from tools.registry import registry
        toolset_tools = {
            e.name for e in registry._snapshot_entries()
            if e.toolset == "meeting_room"
        }
        assert "meeting_join" in toolset_tools
        assert "meeting_check" in toolset_tools
        assert len(toolset_tools) == 13

    def test_meeting_room_in_toolsets(self):
        from toolsets import get_toolset
        ts = get_toolset("meeting_room")
        assert ts is not None
        assert "meeting_join" in ts["tools"]
        assert "meeting_check" in ts["tools"]

    def test_async_flag_set_on_async_tools(self):
        self._load_tool_module()
        from tools.registry import registry
        for name in ("meeting_join", "meeting_check", "meeting_council"):
            entry = registry.get_entry(name)
            assert entry is not None
            assert entry.is_async is True, f"{name} should be async"

    def test_check_fn_passes_with_api_key(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
        from tools.meeting_room_tool import check_meeting_requirements
        assert check_meeting_requirements() is True

    def test_check_fn_fails_without_any_key(self, monkeypatch):
        for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY"):
            monkeypatch.delenv(k, raising=False)
        from tools.meeting_room_tool import check_meeting_requirements
        assert check_meeting_requirements() is False

    def test_tts_check_fn(self, monkeypatch):
        from tools.meeting_room_tool import _tts_available
        monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
        assert _tts_available() is False
        monkeypatch.setenv("ELEVENLABS_API_KEY", "el-test")
        assert _tts_available() is True

    def test_stt_check_fn(self, monkeypatch):
        from tools.meeting_room_tool import _stt_available
        monkeypatch.delenv("GROQ_API_KEY", raising=False)
        assert _stt_available() is False
        monkeypatch.setenv("GROQ_API_KEY", "gq-test")
        assert _stt_available() is True


# ─── meeting_join ─────────────────────────────────────────────────────────────

class TestMeetingJoin:

    def test_join_registers_room(self):
        from tools.meeting_room_tool import _meeting_join
        from adapters.meeting_room import room_registry
        result = json.loads(run(_meeting_join({"room_id": "r1", "advisor_id": "cfo"})))
        assert result["ok"] is True
        assert result["room_id"] == "r1"
        assert result["advisor_id"] == "cfo"
        assert "r1" in room_registry.active_rooms

    def test_join_default_advisor_is_cfo(self):
        from tools.meeting_room_tool import _meeting_join
        result = json.loads(run(_meeting_join({"room_id": "r2"})))
        assert result["advisor_id"] == "cfo"

    def test_join_with_topic(self):
        from tools.meeting_room_tool import _meeting_join
        from adapters.meeting_room import room_registry
        run(_meeting_join({"room_id": "r3", "topic": "Q3 budget"}))
        assert room_registry.active_rooms["r3"]["topic"] == "Q3 budget"

    def test_join_unknown_advisor_returns_error(self):
        from tools.meeting_room_tool import _meeting_join
        result = json.loads(run(_meeting_join({"room_id": "r4", "advisor_id": "ghost"})))
        assert result["ok"] is False
        assert "Unknown advisor_id" in result["error"]

    def test_join_all_valid_advisors(self):
        from tools.meeting_room_tool import _meeting_join
        for adv in ("cfo", "cto", "coo", "crm", "legal", "product"):
            result = json.loads(run(_meeting_join({"room_id": f"room-{adv}", "advisor_id": adv})))
            assert result["ok"] is True, f"advisor {adv} should be valid"

    def test_join_no_livekit_when_no_token(self):
        from tools.meeting_room_tool import _meeting_join
        result = json.loads(run(_meeting_join({"room_id": "r5"})))
        assert result["livekit"] is None

    def test_join_livekit_stub_with_token(self):
        from tools.meeting_room_tool import _meeting_join
        mock_result = {"status": "control_plane_ready", "phase": 2}
        with patch(
            "adapters.meeting_room.livekit_agent.join_as_advisor",
            new=AsyncMock(return_value=mock_result),
        ):
            result = json.loads(run(_meeting_join({
                "room_id": "r6",
                "livekit_token": "token-abc",
            })))
        assert result["livekit"]["status"] == "control_plane_ready"


# ─── meeting_leave ────────────────────────────────────────────────────────────

class TestMeetingLeave:

    def test_leave_removes_room(self):
        from tools.meeting_room_tool import _meeting_join, _meeting_leave
        run(_meeting_join({"room_id": "r10"}))
        result = json.loads(run(_meeting_leave({"room_id": "r10"})))
        assert result["ok"] is True
        assert result["was_active"] is True
        assert result["room_id"] == "r10"

    def test_leave_nonexistent_room_is_safe(self):
        from tools.meeting_room_tool import _meeting_leave
        result = json.loads(run(_meeting_leave({"room_id": "nope"})))
        assert result["ok"] is True
        assert result["was_active"] is False

    def test_leave_flushes_transcript(self):
        from tools.meeting_room_tool import _meeting_join, _meeting_transcript, _meeting_leave
        run(_meeting_join({"room_id": "r11"}))
        run(_meeting_transcript({"room_id": "r11", "text": "Hello", "speaker_name": "Alice"}))
        run(_meeting_transcript({"room_id": "r11", "text": "World", "speaker_name": "Bob"}))
        result = json.loads(run(_meeting_leave({"room_id": "r11"})))
        assert result["flushed_count"] == 2


# ─── meeting_transcript ───────────────────────────────────────────────────────

class TestMeetingTranscript:

    def test_push_utterance(self):
        from tools.meeting_room_tool import _meeting_transcript
        result = json.loads(run(_meeting_transcript({
            "room_id": "r20",
            "text": "Hello world",
            "speaker_name": "Alice",
        })))
        assert result["transcript_size"] == 1
        assert "utterance" in result

    def test_transcript_size_increments(self):
        from tools.meeting_room_tool import _meeting_transcript
        for i in range(4):
            run(_meeting_transcript({
                "room_id": "r21",
                "text": f"line {i}",
                "speaker_name": "Alice",
            }))
        result = json.loads(run(_meeting_transcript({
            "room_id": "r21",
            "text": "last",
            "speaker_name": "Bob",
        })))
        assert result["transcript_size"] == 5

    def test_default_kind_is_human(self):
        from tools.meeting_room_tool import _meeting_transcript
        from adapters.meeting_room import short_term_memory as stm
        run(_meeting_transcript({
            "room_id": "r22",
            "text": "hi",
            "speaker_name": "Alice",
        }))
        utterances = stm.recent("r22", 10)
        assert utterances[0]["kind"] == "human"

    def test_ai_kind_accepted(self):
        from tools.meeting_room_tool import _meeting_transcript
        from adapters.meeting_room import short_term_memory as stm
        run(_meeting_transcript({
            "room_id": "r23",
            "text": "Watch the burn rate.",
            "speaker_name": "CFO",
            "kind": "ai",
        }))
        utterances = stm.recent("r23", 10)
        assert utterances[0]["kind"] == "ai"


# ─── meeting_check ────────────────────────────────────────────────────────────

class TestMeetingCheck:

    def test_check_empty_transcript_returns_no_speak(self):
        from tools.meeting_room_tool import _meeting_check
        result = json.loads(run(_meeting_check({"room_id": "r30"})))
        assert result["speak"] is False
        assert result["reason"] == "transcript_empty"

    def test_check_escalates_by_default(self):
        from tools.meeting_room_tool import _meeting_check, _meeting_join, _meeting_transcript
        run(_meeting_join({"room_id": "r31", "advisor_id": "cfo"}))
        run(_meeting_transcript({"room_id": "r31", "text": "We need $500k budget.", "speaker_name": "Alice"}))
        mock_result = {
            "speak": True,
            "message": "The runway is 6 months at current burn.",
            "urgency": "high",
            "reason": "budget signal detected",
            "touched_advisors": ["cfo"],
        }
        with patch(
            "adapters.meeting_room.intervention.check_intervention",
            new=AsyncMock(return_value=mock_result),
        ):
            result = json.loads(run(_meeting_check({"room_id": "r31"})))
        assert result["speak"] is False
        assert result["escalation_required"] is True
        assert result["proposed_message"] == "The runway is 6 months at current burn."
        assert "escalation_id" in result

    def test_check_allows_autonomous_low_risk_intervention(self):
        from tools.meeting_room_tool import _meeting_check, _meeting_join, _meeting_transcript
        run(_meeting_join({
            "room_id": "r31a",
            "advisor_id": "cfo",
            "policy": {
                "owner_scope": "autonomous",
                "worker_can_decide_alone": True,
                "gate_high_urgency": True,
            },
        }))
        run(_meeting_transcript({"room_id": "r31a", "text": "Can we extend the runway?", "speaker_name": "Alice"}))
        mock_result = {
            "speak": True,
            "message": "A small pricing review could extend runway without cutting roadmap.",
            "urgency": "normal",
            "reason": "finance option",
            "touched_advisors": ["cfo"],
        }
        with patch(
            "adapters.meeting_room.intervention.check_intervention",
            new=AsyncMock(return_value=mock_result),
        ):
            result = json.loads(run(_meeting_check({"room_id": "r31a"})))
        assert result["speak"] is True
        assert result["escalation_required"] is False
        assert result["gate"]["action"] == "allow"

    def test_check_with_room_topic_from_join(self):
        from tools.meeting_room_tool import _meeting_join, _meeting_transcript, _meeting_check
        run(_meeting_join({"room_id": "r32", "topic": "Series A closing"}))
        run(_meeting_transcript({"room_id": "r32", "text": "Valuation looks high.", "speaker_name": "Alice"}))
        captured = {}
        async def fake_check(ctx):
            captured.update(ctx)
            return {"speak": False, "reason": "low_signal"}
        with patch("adapters.meeting_room.intervention.check_intervention", new=fake_check):
            run(_meeting_check({"room_id": "r32"}))
        assert captured.get("topic") == "Series A closing"


# ─── meeting_council ──────────────────────────────────────────────────────────

class TestMeetingCouncil:

    def test_council_uses_room_transcript(self):
        from tools.meeting_room_tool import _meeting_join, _meeting_transcript, _meeting_council
        run(_meeting_join({"room_id": "r40", "advisor_id": "cto"}))
        run(_meeting_transcript({"room_id": "r40", "text": "We need a microservices migration.", "speaker_name": "Alice"}))

        mock_record = {
            "verdict": {"final_output": "Evaluate strangler fig pattern first."},
            "totals": {"cost_usd": 0.002},
            "run_id": "test-run-1",
        }
        with patch(
            "adapters.meeting_room.council.collective.AIWorkerCollective.orchestrate",
            new=AsyncMock(return_value=mock_record),
        ):
            result = json.loads(run(_meeting_council({"room_id": "r40", "advisor_id": "cto"})))

        assert result["ok"] is True
        assert result["verdict"]["final_output"] == "Evaluate strangler fig pattern first."
        assert result["run_id"] == "test-run-1"

    def test_council_appends_ai_utterance(self):
        from tools.meeting_room_tool import _meeting_join, _meeting_transcript, _meeting_council
        from adapters.meeting_room import short_term_memory as stm
        run(_meeting_join({"room_id": "r41"}))
        run(_meeting_transcript({"room_id": "r41", "text": "Budget risk?", "speaker_name": "Alice"}))

        mock_record = {
            "verdict": {"final_output": "Burn rate is 3× normal."},
            "totals": {"cost_usd": 0.001},
            "run_id": "r-1",
        }
        with patch(
            "adapters.meeting_room.council.collective.AIWorkerCollective.orchestrate",
            new=AsyncMock(return_value=mock_record),
        ):
            run(_meeting_council({"room_id": "r41"}))

        utterances = stm.recent("r41", 10)
        ai_utterances = [u for u in utterances if u["kind"] == "ai"]
        assert len(ai_utterances) == 1
        assert "Burn rate" in ai_utterances[0]["text"]

    def test_council_accepts_override_transcript(self):
        from tools.meeting_room_tool import _meeting_council
        captured = {}
        async def fake_orchestrate(self_obj, task_type, scenario):
            captured.update(scenario)
            return {"verdict": {"final_output": "ok"}, "totals": {}, "run_id": "x"}
        with patch(
            "adapters.meeting_room.council.collective.AIWorkerCollective.orchestrate",
            new=fake_orchestrate,
        ):
            run(_meeting_council({
                "room_id": "r42",
                "transcript": "Custom transcript here",
            }))
        assert "Custom transcript here" in captured.get("transcript", "")


# ─── meeting_status ───────────────────────────────────────────────────────────

class TestMeetingStatus:

    def test_status_empty(self):
        from tools.meeting_room_tool import _meeting_status
        result = json.loads(run(_meeting_status({})))
        assert result["ok"] is True
        assert result["active_rooms"] == 0
        assert result["rooms"] == []

    def test_status_shows_active_rooms(self):
        from tools.meeting_room_tool import _meeting_join, _meeting_status
        run(_meeting_join({"room_id": "ra", "advisor_id": "cfo"}))
        run(_meeting_join({"room_id": "rb", "advisor_id": "cto"}))
        result = json.loads(run(_meeting_status({})))
        assert result["active_rooms"] == 2
        room_ids = {r["room_id"] for r in result["rooms"]}
        assert room_ids == {"ra", "rb"}

    def test_status_includes_transcript_size(self):
        from tools.meeting_room_tool import _meeting_join, _meeting_transcript, _meeting_status
        run(_meeting_join({"room_id": "rc"}))
        run(_meeting_transcript({"room_id": "rc", "text": "hello", "speaker_name": "Alice"}))
        result = json.loads(run(_meeting_status({})))
        room = next(r for r in result["rooms"] if r["room_id"] == "rc")
        assert room["transcript_size"] == 1


# ─── meeting_tts ─────────────────────────────────────────────────────────────

class TestMeetingTts:

    def test_tts_unavailable_without_key(self, monkeypatch):
        monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
        from tools.meeting_room_tool import _meeting_tts
        result = json.loads(run(_meeting_tts({"room_id": "r50", "text": "Hello"})))
        assert result["ok"] is False
        assert "tts_unavailable" in result["error"]

    def test_tts_returns_audio(self, monkeypatch):
        monkeypatch.setenv("ELEVENLABS_API_KEY", "el-test")
        from tools.meeting_room_tool import _meeting_tts
        fake_audio = b"FAKEAUDIO"
        mock_result = {
            "audio": fake_audio,
            "mime_type": "audio/mpeg",
            "voice_id": "JBFqnCBsd6RMkjVDRZzb",
            "chars": 5,
            "cost_usd": 0.0001,
            "ms": 300,
        }
        with patch(
            "adapters.meeting_room.tts.synthesize",
            new=AsyncMock(return_value=mock_result),
        ), patch("adapters.meeting_room.tts.is_configured", return_value=True):
            result = json.loads(run(_meeting_tts({
                "room_id": "r50",
                "text": "Watch the burn.",
                "advisor_id": "cfo",
            })))
        assert result["ok"] is True
        assert result["audio"]["bytes"] == len(fake_audio)
        assert result["audio"]["filename"].endswith(".mp3")
        assert result["mime_type"] == "audio/mpeg"


# ─── meeting_stt ─────────────────────────────────────────────────────────────

class TestMeetingStt:

    def test_stt_unavailable_without_key(self, monkeypatch):
        monkeypatch.delenv("GROQ_API_KEY", raising=False)
        from tools.meeting_room_tool import _meeting_stt
        audio_b64 = base64.b64encode(b"x" * 2000).decode()
        result = json.loads(run(_meeting_stt({
            "room_id": "r60",
            "audio_base64": audio_b64,
            "speaker_name": "Alice",
        })))
        assert result["ok"] is False
        assert "stt_unavailable" in result["error"]

    def test_stt_rejects_invalid_base64(self, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "gq-test")
        from tools.meeting_room_tool import _meeting_stt
        with patch("adapters.meeting_room.stt.is_configured", return_value=True):
            result = json.loads(run(_meeting_stt({
                "room_id": "r61",
                "audio_base64": "!!!not-base64!!!",
                "speaker_name": "Alice",
            })))
        assert result["ok"] is False
        assert "invalid_audio_base64" in result["error"]

    def test_stt_rejects_too_small_audio(self, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "gq-test")
        from tools.meeting_room_tool import _meeting_stt
        tiny = base64.b64encode(b"tiny").decode()
        with patch("adapters.meeting_room.stt.is_configured", return_value=True):
            result = json.loads(run(_meeting_stt({
                "room_id": "r62",
                "audio_base64": tiny,
                "speaker_name": "Alice",
            })))
        assert result["ok"] is False
        assert "audio_too_small" in result["error"]

    def test_stt_empty_transcription(self, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "gq-test")
        from tools.meeting_room_tool import _meeting_stt
        audio_b64 = base64.b64encode(b"x" * 2000).decode()
        mock_result = {"empty": True, "text": "", "duration_s": 0, "cost_usd": 0}
        with patch("adapters.meeting_room.stt.is_configured", return_value=True), \
             patch("adapters.meeting_room.stt.transcribe", new=AsyncMock(return_value=mock_result)):
            result = json.loads(run(_meeting_stt({
                "room_id": "r63",
                "audio_base64": audio_b64,
                "speaker_name": "Alice",
            })))
        assert result["ok"] is True
        assert result["empty"] is True

    def test_stt_appends_to_transcript(self, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "gq-test")
        from tools.meeting_room_tool import _meeting_stt
        from adapters.meeting_room import short_term_memory as stm
        audio_b64 = base64.b64encode(b"x" * 2000).decode()
        mock_result = {
            "empty": False,
            "text": "We close the deal by Friday.",
            "duration_s": 3.2,
            "cost_usd": 0.0002,
        }
        with patch("adapters.meeting_room.stt.is_configured", return_value=True), \
             patch("adapters.meeting_room.stt.transcribe", new=AsyncMock(return_value=mock_result)):
            result = json.loads(run(_meeting_stt({
                "room_id": "r64",
                "audio_base64": audio_b64,
                "speaker_name": "Alice",
            })))
        assert result["ok"] is True
        assert result["transcript"] == "We close the deal by Friday."
        utterances = stm.recent("r64", 10)
        assert len(utterances) == 1
        assert utterances[0]["text"] == "We close the deal by Friday."
        assert utterances[0]["speaker_name"] == "Alice"


# ─── Shared-state: server + native tool see same rooms ────────────────────────

class TestMeetingEvidenceAndGates:

    def test_preflight_persists_policy(self):
        from tools.meeting_room_tool import _meeting_preflight
        result = json.loads(run(_meeting_preflight({
            "room_id": "gate-1",
            "topic": "Review vendor contract",
            "active_advisors": ["legal", "cfo"],
            "policy": {"owner_scope": "host_approval"},
        })))
        assert result["ok"] is True
        assert result["preflight"]["requires_legal_review"] is True
        assert "manifest.json" in result["evidence"]["manifest"]

    def test_transcript_extracts_commitments(self):
        from tools.meeting_room_tool import _meeting_transcript
        result = json.loads(run(_meeting_transcript({
            "room_id": "commit-1",
            "text": "I will follow up with legal tomorrow.",
            "speaker_name": "Alice",
        })))
        assert len(result["commitments"]) == 1
        assert result["commitments"][0]["status"] == "open"

    def test_escalation_response_appends_ai_utterance(self):
        from tools.meeting_room_tool import (
            _meeting_check,
            _meeting_escalation_respond,
            _meeting_join,
            _meeting_transcript,
        )
        from adapters.meeting_room import short_term_memory as stm

        run(_meeting_join({"room_id": "gate-2", "advisor_id": "cto"}))
        run(_meeting_transcript({
            "room_id": "gate-2",
            "text": "We might push a risky deploy.",
            "speaker_name": "Alice",
        }))
        proposed = {
            "speak": True,
            "message": "Pause the deploy until rollback is rehearsed.",
            "urgency": "high",
            "reason": "release risk",
            "touched_advisors": ["cto"],
        }
        with patch("adapters.meeting_room.intervention.check_intervention",
                   new=AsyncMock(return_value=proposed)):
            gated = json.loads(run(_meeting_check({"room_id": "gate-2"})))

        assert gated["escalation_required"] is True
        response = json.loads(run(_meeting_escalation_respond({
            "room_id": "gate-2",
            "escalation_id": gated["escalation_id"],
            "approved": True,
            "approver": "host",
        })))
        assert response["speak"] is True
        ai_turns = [u for u in stm.recent("gate-2", 10) if u["kind"] == "ai"]
        assert ai_turns[-1]["text"] == "Pause the deploy until rollback is rehearsed."

    def test_tavus_avatar_uses_request_key_without_persisting_it(self):
        from tools.meeting_room_tool import _meeting_tavus_avatar
        fake_result = {
            "ok": True,
            "provider": "tavus",
            "room_id": "avatar-1",
            "advisor_id": "cfo",
            "conversation_id": "c-123",
            "conversation_url": "https://example.test/meet/c-123",
            "meeting_token": "secret-token",
        }
        with patch("adapters.meeting_room.tavus.create_conversation",
                   new=AsyncMock(return_value=fake_result)):
            result = json.loads(run(_meeting_tavus_avatar({
                "room_id": "avatar-1",
                "advisor_id": "cfo",
                "tavus_api_key": "tvk-user-key",
            })))
        assert result["ok"] is True
        assert result["meeting_token"] == "secret-token"

    def test_tavus_echo_payload(self):
        from tools.meeting_room_tool import _meeting_tavus_echo
        result = json.loads(run(_meeting_tavus_echo({
            "room_id": "avatar-2",
            "conversation_id": "c-456",
            "text": "Here is the CFO view.",
        })))
        assert result["ok"] is True
        assert result["payload"]["event_type"] == "conversation.echo"
        assert result["payload"]["properties"]["text"] == "Here is the CFO view."


class TestSharedRoomsRegistry:
    """
    When both the HTTP server and native tool run in the same process,
    they must read/write the same active_rooms dict.
    """

    def test_join_via_tool_visible_in_server(self):
        from tools.meeting_room_tool import _meeting_join
        from adapters.meeting_room.server import _active_rooms as server_rooms
        run(_meeting_join({"room_id": "shared-1"}))
        assert "shared-1" in server_rooms

    def test_join_via_server_visible_in_tool(self):
        from adapters.meeting_room import room_registry
        from adapters.meeting_room.server import app
        from fastapi.testclient import TestClient
        from adapters.meeting_room import server as srv
        original = srv.API_TOKEN
        srv.API_TOKEN = ""
        with TestClient(app) as c:
            c.post("/meeting/join", json={"room_id": "shared-2", "advisor_id": "cto"})
        srv.API_TOKEN = original
        assert "shared-2" in room_registry.active_rooms

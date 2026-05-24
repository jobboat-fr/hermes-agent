# TTS Pipeline

The meeting-room worker speaks only after the intervention judge returns
`speak: true` and the meeting host grants or allows the floor.

## Flow

1. Build a short French-first message from the advisor result.
2. Call `POST /meeting/tts` with `room_id`, `advisor_id`, and `text`.
3. Synthesize with ElevenLabs using the advisor voice map.
4. Return base64 audio to the caller for browser playback, or hand the audio
   to the LiveKit media worker when `MEETING_ROOM_LIVEKIT_MODE=realtime`.
5. Append the spoken line to the transcript with `kind: "ai"` so later turns
   can avoid repetition.

## Production Guardrails

- Never synthesize unbounded text. Keep live meeting speech under 30 words by
  default.
- Use French by default unless the room explicitly requests another language.
- If ElevenLabs is unavailable, return `tts_unavailable` and keep the worker in
  text-note mode instead of blocking the meeting.
- Do not claim the AI spoke unless audio was actually generated or published.

## Required Environment

```bash
ELEVENLABS_API_KEY=...
ELEVENLABS_MODEL=eleven_flash_v2_5
```

Optional per-advisor overrides can be configured by the host backend before it
calls Hermes.

# STT Pipeline — Reference

## Flow

```
Browser mic → MediaRecorder (3s chunks) → base64 → POST /meeting/stt
                                                          ↓
                                                  Groq Whisper API
                                                          ↓
                                            transcript text (>2 chars)
                                                          ↓
                                       stm.append(room_id, utterance)
```

## API call

```python
# POST /meeting/stt
{
  "room_id":      "room-abc123",
  "audio_base64": "<base64 encoded webm/opus bytes>",
  "speaker_name": "Alice",
  "mime_type":    "audio/webm;codecs=opus",
  "filename":     "chunk.webm",
  "language":     "fr"           # BCP-47 — omit to auto-detect
}

# Response (201)
{
  "ok":         true,
  "transcript": "We need to close the Acme deal by Friday.",
  "duration_s": 2.8,
  "utterance":  { "id": "u-...", "speaker_name": "Alice", ... },
  "cost_usd":   0.000086
}

# Empty audio (silence, below threshold)
{
  "ok":    true,
  "empty": true,
  "transcript": ""
}
```

## Browser capture loop (JavaScript)

```js
const recorder = new MediaRecorder(micStream, { mimeType: "audio/webm;codecs=opus" });
const chunks = [];
recorder.ondataavailable = (e) => { if (e.data.size > 0) chunks.push(e.data); };
recorder.onstop = async () => {
  const blob = new Blob(chunks, { type: "audio/webm;codecs=opus" });
  if (blob.size < 1500) { setTimeout(captureChunk, 200); return; }  // skip silence
  const ab = await blob.arrayBuffer();
  const audio_base64 = btoa(String.fromCharCode(...new Uint8Array(ab)));
  await fetch("/meeting/stt", {
    method: "POST",
    headers: { "Content-Type": "application/json", "Authorization": "Bearer <token>" },
    body: JSON.stringify({ room_id, audio_base64, speaker_name: displayName })
  });
};
recorder.start();
setTimeout(() => recorder.stop(), 3000);  // 3-second chunks
```

## Supported formats

webm/opus (recommended), mp3, mp4, ogg, wav, flac, m4a

## Cost (Groq)

~$0.111 / hour of audio. A 3-second chunk costs ~$0.000093.

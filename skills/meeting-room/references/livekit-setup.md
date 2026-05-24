# LiveKit Setup — Reference

## Required env vars

```bash
LIVEKIT_URL=wss://your-livekit-server.livekit.cloud
LIVEKIT_API_KEY=APIxxxxxxxx
LIVEKIT_API_SECRET=your_secret_here
```

## Generating a participant token (Python)

```python
from livekit import api
import os

def create_advisor_token(room_name: str, advisor_id: str, advisor_name: str) -> str:
    token = api.AccessToken(
        api_key=os.environ["LIVEKIT_API_KEY"],
        api_secret=os.environ["LIVEKIT_API_SECRET"],
    )
    token.with_identity(f"ai:{advisor_id}")
    token.with_name(advisor_name)
    token.with_grants(api.VideoGrants(
        room_join=True,
        room=room_name,
        can_publish=True,       # publishes audio (TTS)
        can_subscribe=True,     # subscribes to human audio tracks
        can_publish_data=True,  # for text transcript events
    ))
    return token.to_jwt()
```

## Room join flow

```python
from livekit import rtc

async def join_room(url: str, token: str) -> rtc.Room:
    room = rtc.Room()
    await room.connect(url, token, options=rtc.RoomOptions(
        auto_subscribe=True,
        dynacast=True,
    ))
    return room
```

## Subscribing to human audio tracks

```python
@room.on("track_subscribed")
def on_track_subscribed(track, publication, participant):
    if track.kind == rtc.TrackKind.KIND_AUDIO and not participant.identity.startswith("ai:"):
        # This is a human audio track — feed it to the STT pipeline
        audio_stream = rtc.AudioStream(track)
        asyncio.create_task(stt_pipeline(audio_stream, participant.name))
```

## Publishing AI audio (TTS output)

```python
source = rtc.AudioSource(sample_rate=16000, num_channels=1)
track = rtc.LocalAudioTrack.create_audio_track("ai-voice", source)
await room.local_participant.publish_track(track)

# Push PCM frames:
frame = rtc.AudioFrame(
    data=pcm_bytes,
    sample_rate=16000,
    num_channels=1,
    samples_per_channel=len(pcm_bytes) // 2,
)
await source.capture_frame(frame)
```

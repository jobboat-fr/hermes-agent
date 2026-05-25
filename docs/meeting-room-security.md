# Hermes Meeting Room Security

The meeting-room adapter is a production API surface: it receives transcript text, optional audio, optional provider keys, and writes legal/accounting evidence records. Treat it as an internal service behind TLS and an API gateway, not as a public unauthenticated port.

## Production Defaults

- `MEETING_ROOM_REQUIRE_TOKEN=true` is required for any hosted deployment.
- `MEETING_ROOM_API_TOKEN` must be a long random bearer token and must never be committed.
- The standalone Docker Compose file binds `127.0.0.1:8790:8790`; expose it through nginx or Traefik with HTTPS.
- OpenAPI docs are disabled automatically in production mode.
- Evidence is written under `AZZCO_DATA_ROOT`, with room ids and media paths constrained to that root.

## Provider Keys

Users may bring their own Tavus or ElevenLabs keys for avatar and voice customization. Those keys are request-scoped inputs:

- Do not store user-supplied provider keys in evidence logs.
- Do not echo provider error bodies back to clients.
- Do not log generated meeting tokens.
- Keep provider HTTP clients bounded by timeouts and connection limits.

## Request Boundaries

The adapter enforces shared limits in `adapters/meeting_room/security.py`:

- room id length and control-character checks
- transcript/context/TTS text limits
- strict base64 decoding for audio
- maximum decoded audio bytes
- maximum request body size at the FastAPI middleware layer

Tune these with `MEETING_ROOM_MAX_*` environment variables only after load testing.

## Host Firewall

Docker published ports can bypass simple host-firewall assumptions. For legacy deployments that still publish a service port publicly, install the DOCKER-USER guard:

```bash
sudo AZZCO_BLOCK_PUBLIC_PORT=63118 ./scripts/security/harden-docker-published-port.sh
```

Persist it with a systemd oneshot that runs after `docker.service`, or move the service behind a private network and remove the public published port.

## CI/CD Gates

The meeting-room workflow runs on PRs and pushes that touch the adapter, tool wrapper, tests, or container files:

- Python syntax and focused meeting-room tests
- static security guardrails
- Docker image build
- container smoke test for health, auth rejection, and authenticated status
- GHCR publish for `main` and tags

Do not merge changes that weaken token enforcement, public binding, path containment, BYOK redaction, or container runtime restrictions without a new security note and tests.

## Operational Checklist

- Rotate `MEETING_ROOM_API_TOKEN` after any deployment-team change.
- Keep `AZZCO_DATA_ROOT` on an encrypted or access-controlled volume.
- Keep JSON logs retained and rotated, but never ship raw provider keys.
- Monitor `/health` publicly only if it is exposed through the proxy; keep `/ready` protected.
- Run host-level checks after Docker or Traefik changes: listening ports, DOCKER-USER rules, container health, and proxy TLS.

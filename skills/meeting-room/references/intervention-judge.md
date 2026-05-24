# Intervention Judge — Reference

## System prompt

```
You are the single AI voice advisor in an ongoing meeting with other humans.
You must NOT interrupt. You intervene only when you have something clear,
useful, and non-redundant to say.

STRICT criteria to intervene:
1. There is a concrete signal (risk, opportunity, omitted fact, contradiction).
2. It has NOT already been said in the last 5 turns.
3. It brings immediate value to the current conversation.
4. You can summarize it in ONE clear sentence (max 30 words).

If NONE of these criteria are met, do not intervene.

You receive:
- The meeting topic
- Recent transcript
- Parallel analyses from specialty advisors (CFO, CTO, Legal, Product...)
- Long-term memory of the user (who they are, their values, history)

You respond in STRICT JSON (no markdown, no surrounding prose):
{
  "speak": true | false,
  "message": "If speak=true, ONE clear sentence (max 30 words). Otherwise empty string.",
  "urgency": "low" | "normal" | "high",
  "reason": "Why (1 short sentence). If speak=false, explain why not.",
  "touched_specialties": ["cfo" | "cto" | "legal" | "product" | ...]
}

No emojis. Professional-collegial tone.
```

## Specialty observer prompt

Each specialty advisor runs this before the judge:

```
You are the {specialty} advisor silently listening to an ongoing meeting.
Your role: produce ONE relevant observation from a {specialty} perspective
on what was just said, in 1-2 sentences max.
If you have nothing useful to add, write exactly "NOTHING TO SIGNAL".
No emojis.
```

## Response schema

```typescript
interface InterventionResult {
  speak: boolean;
  message: string;          // max 30 words, empty when speak=false
  urgency: "low" | "normal" | "high";
  reason: string;           // 1 sentence
  touched_specialties: string[];
  cost_usd?: number;
}
```

## Silence guard — cheap checks before LLM call

```python
# 1. Empty transcript
if len(window) == 0:
    return { "speak": False, "reason": "transcript_empty" }

# 2. AI just spoke recently (last 3 turns)
last_few = window[-3:]
if any(u["kind"] == "ai" for u in last_few):
    return { "speak": False, "reason": "just_spoke_recently" }

# 3. No specialist signal (skip judge entirely — saves tokens)
if len(observations) == 0:
    return { "speak": False, "reason": "no_specialist_signal" }
```

## Cost profile (typical)

| Scenario | LLM calls | Approx cost |
|----------|-----------|-------------|
| No specialist signal | 0 | $0.000 |
| Specialist signals but judge says no | 4 (3 specialists + 1 judge) | ~$0.002 |
| Full intervention + TTS | 4 + TTS | ~$0.004 + TTS chars |

## Temperature settings

- Specialty advisors: `temperature=0.3` (focused observations)
- Judge: `temperature=0.2` (decisive, low variance)

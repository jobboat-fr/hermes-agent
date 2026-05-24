# Advisor Roles — Reference

Four advisor roles are shipped by default. Each listens silently and speaks
only when it has a concrete, non-redundant observation.

## Default roles

| ID      | Name   | Specialty                        | Color     | Voice     |
|---------|--------|----------------------------------|-----------|-----------|
| `cfo`   | CFO    | Finance, ROI & Budget            | `#e8b544` | Rachel    |
| `cto`   | CTO    | Technology & Architecture        | `#06b6d4` | Adam      |
| `coo`   | COO    | Operations & Execution           | `#f97316` | Domi      |
| `crm`   | CRM    | Customer Relations & Pipeline    | `#22c55e` | Elli      |

Optional extras (load as needed):

| ID        | Name    | Specialty             |
|-----------|---------|-----------------------|
| `legal`   | Legal   | Compliance & Risk     |
| `product` | Product | UX & Roadmap          |
| `chair`   | Chair   | Synthesis arbiter     |

## Configuring advisors via env vars

```bash
# Override voices (ElevenLabs voice IDs)
MEETING_VOICE_CFO=JBFqnCBsd6RMkjVDRZzb
MEETING_VOICE_CTO=pNInz6obpgDQGcFmaJgB
MEETING_VOICE_COO=AZnzlk1XvdvUeBnXmlld
MEETING_VOICE_CRM=MF3mGyEYCl7XYWbV9V6O

# Override council models
COUNCIL_PRIMARY_MODEL=claude-sonnet-4-5-20250929
COUNCIL_REVIEWER_1_MODEL=gpt-4o
COUNCIL_REVIEWER_2_MODEL=gemini-2.5-flash
```

## Trigger detection

The server automatically selects relevant advisors for a given text using
keyword matching (`advisors_for_text()`). Example:

```python
from adapters.meeting_room.council.advisors import advisors_for_text
advisors_for_text("budget is too high and we need better infrastructure")
# → ["cto", "cfo"]   (ranked by trigger keyword count)
```

This is used in `/meeting/check` to select which advisors to fan out to.

## Adding a custom advisor

Extend `ADVISORS` in `adapters/meeting_room/council/advisors.py`:

```python
ADVISORS["hr"] = {
    "id":        "hr",
    "name":      "HR",
    "specialty": "People, Culture & Talent",
    "color":     "#ec4899",
    "voice_id":  os.getenv("MEETING_VOICE_HR", "your-voice-id"),
    "triggers":  ["hire", "team", "culture", "performance", "onboarding", "salary"],
}
```

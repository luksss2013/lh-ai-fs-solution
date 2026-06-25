# CLAUDE.md

Guidance for working in this repository (the "BS Detector" multi-agent legal-brief
verification pipeline).

## Tech Stack

Default stack for this project: **Python** (backend) and **JavaScript/React**
(frontend). Match the existing language and framework choices in each directory
rather than introducing new ones.

- `backend/` — Python 3.14, FastAPI + uvicorn, LangChain 1.x / LangChain-Core /
  LangGraph (note: the 1.x line, not the 0.x most tutorials assume — the API
  surface differs), OpenAI SDK, Pydantic v2. Tests via pytest.
- `frontend/` — React 18 + Vite, plain JS/JSX (no TypeScript). Keep new
  components in `.jsx` to match.

## API Integration

When sending message history to LLM/chat endpoints, ensure all content blocks are
serialized to strings before the request, and validate the payload shape against
the API schema before sending. A 422 here means the message history carried
non-string content blocks the endpoint could not parse — catch it as a clear local
validation error rather than a runtime 422 from the live API.

## Testing

After implementing a feature, run the end-to-end live test against the real
endpoint (`POST /analyze`) as the final step — not just the keyless pytest
plumbing/metric suites. Treat a passing live run as the definition of done. The
unit suites verify logic and wiring; only the live run confirms the API contract.

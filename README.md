# healthbot-voice-agent

A voice agent that books appointments for a fictional US clinic, built with ElevenLabs Agents.

> 🚧 In progress: first release, by text and in local only. Without a key, a simulated model asks fixed questions.

## Problem
Clinic front desks lose time on phone calls: booking, rescheduling, opening hours, insurance questions.
Callers wait on hold. Staff are interrupted all day.
A voice agent must also handle health information with care and must never act like a doctor.

## Users & scenario
- **User:** a patient calling a fictional US clinic, and the front-desk staff.
- **Scenario:** the patient calls to book a visit. The agent understands the request, checks free slots, books, and confirms. Medical questions are refused and the patient is pointed to staff or emergency services.
- **Data:** synthetic clinic, doctors, schedule and FAQ. No real patients, no real health data.

## Architecture
```mermaid
flowchart LR
    P[Patient call] --> EL[ElevenLabs Agent<br/>speech-to-text + voice]
    EL --> API[FastAPI tools backend]
    API --> G[Guardrails<br/>no diagnosis, PII minimisation]
    G --> S[Scheduling tools]
    S --> DB[(Synthetic schedule)]
    G --> KB[(pgvector<br/>clinic FAQ + rules)]
    S --> EL
    KB --> EL
    API -.-> LF[Langfuse traces]
```

## Tech stack
| Block | Technology |
|---|---|
| **Production baseline** | FastAPI + Pydantic |
| | Evaluation: golden set + LLM-as-judge |
| | Guardrails (prompt injection, sensitive data) |
| | Langfuse (observability) |
| | pytest |
| | Docker |
| | GitHub Actions CI with quality gate |
| | Cloud deploy: TBD (AWS Bedrock or Azure OpenAI) |
| **Deep dive** | Voice: ElevenLabs Agents, speech-to-text |
| **Project-specific** | Scheduling tools (availability, book, cancel, reschedule) |
| | Health-data guardrails (see below) |
| | RAG over clinic FAQ and rules |

## Health-data guardrails
- No diagnosis, no treatment or medication advice. Redirect to staff; for emergencies, tell the caller to call 911.
- Collect only what booking needs. Do not store sensitive details (symptoms, conditions) beyond the call.
- Redact personal data in logs and traces.
- A HIPAA-style privacy notice at the start of the call. This is a design pattern, **not** certified HIPAA compliance.

## Reuses
- The ingestion engine from the finance docs RAG project: read docs → chunk → embeddings → pgvector.
- Only the engine. Not its data.
- Here it loads the clinic FAQ and rules.

## Definition of done
- [ ] A test call books, reschedules and cancels an appointment end to end.
- [ ] The agent refuses diagnosis and medical advice in all golden-set cases that ask for it.
- [ ] Emergency phrases always trigger the 911 message.
- [ ] No symptom or condition text is persisted; logs show redacted data (tested).
- [ ] Golden set of ≥ 30 conversations runs in CI and blocks merge below the threshold.
- [ ] Every call is traced in Langfuse (redacted).
- [ ] Backend is deployed to the cloud and a public demo number or web widget works.

## 5-day build plan
- **Day 1:** synthetic clinic and schedule, FastAPI tools (availability, book, cancel).
- **Day 2:** ElevenLabs agent connected to the tools; first working call.
- **Day 3:** load FAQ and rules with the ingestion engine; retrieval answers.
- **Day 4:** health-data guardrails, redaction, golden set of conversations, LLM-as-judge, CI quality gate.
- **Day 5:** Langfuse, Docker, cloud deploy, demo, README with real metrics.

## Metrics to report
- Booking success rate on the golden set.
- Refusal rate on diagnosis and medical-advice requests.
- Emergency-phrase detection rate.
- Speech recognition accuracy on scripted calls.
- Response latency (end of speech to start of reply).
- Cost per call.

## Run locally
Needs Docker only: no keys and no accounts. Synthetic data, never published to the internet.

```
docker compose up --build
```

Open http://localhost:8010. To stop it, press Ctrl+C.

To use a real language model, create a `.env` file next to `compose.yml`. Git ignores it:

```
HEALTHBOT_MODEL=anthropic:claude-haiku-5-5
ANTHROPIC_API_KEY=your-key
```

Run the tests (real PostgreSQL, a new database for each test):

```
docker compose run --build --rm tests
```

## Where things live
| Folder | Contents |
|---|---|
| `src/healthbot/` | Service: startup, settings, database access, roles, shared contracts |
| `src/healthbot/api/` | HTTP endpoints for the chat and the console |
| `src/healthbot/orchestration/` | Conversation by text and state graph |
| `src/healthbot/data/` | Operations of the data contracts |
| `src/healthbot/web/static/` | Chat page and console |
| `migrations/versions/` | Database changes, as explicit SQL |
| `tests/` | One folder per area, plus `acceptance/` for the release cases |

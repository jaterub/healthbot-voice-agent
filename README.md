# healthbot-voice-agent

A conversation agent that books visits for a fictional US clinic. It escalates emergencies and never acts like a doctor.

> **Status:** the first release works by text, on your own computer, with synthetic data. Voice comes next.

## What it does

- **Books a visit:** asks for consent, registers the patient, checks insurance and offers open slots.
- **Escalates:** an emergency gets the 911 message, and talk of self-harm gets 988. The phrase check runs before the language model and does not need it.
- **Hands over:** when it cannot finish, it opens a case for the front desk in a staff console.
- **Refuses medical advice:** no diagnosis, no treatment.

## How it works

```mermaid
flowchart LR
    P[Patient message] --> S{Emergency check}
    S -- emergency --> E[911 or 988 message]
    S -- no --> M[Language model<br/>suggests a step]
    M --> G[LangGraph<br/>checks the step is allowed]
    G --> D[(PostgreSQL)]
    G --> C[Staff console]
```

The model suggests and the graph decides. Booking without consent or active coverage is rejected, whatever the model says.

## Run it

You need Docker. No keys and no accounts.

```bash
docker compose up --build
```

- Console: http://localhost:8010/app/
- Patient chat: http://localhost:8010

Without a key, a simulated model asks fixed questions.

To use a real model, create a `.env` file next to `compose.yml`. Git ignores it:

```
HEALTHBOT_MODEL=anthropic:claude-haiku-5-5
ANTHROPIC_API_KEY=your-key
```

## The console

One place where business, quality, support and engineering see the same call.

- **Layered graph:** where the patient is, which LangGraph node decides and what PostgreSQL saves.
- **Node panel:** open a node to read what was said, judge it, write to the other team or raise an issue.
- **Live patient:** chat as a patient and watch the graph light up.
- **Roles:** only support reads patient details. For everyone else the server hides them before answering.

The text of a conversation is kept only in the local demo, and only after the patient agrees.

To work on the console, start the service and then:

```bash
cd web
npm ci
npm run dev
```

## Tests

```bash
docker compose run --build --rm tests
```

They run against a real PostgreSQL in every push. They cover double bookings, two patients after the same slot, and the database or the model going down mid-conversation.

## How I built it

I build with AI coding agents. I decide what to build, set the limits and approve what ships. The agents write most of the code.

## Where things live

| Folder | Contents |
|---|---|
| `src/healthbot/orchestration/` | Conversation, state graph and emergency check |
| `src/healthbot/data/` | Bookings, patients, cases and run records |
| `src/healthbot/api/` | HTTP endpoints for the chat and the console |
| `web/` | Console, in React and TypeScript |
| `src/healthbot/web/static/` | Chat page and the previous console |
| `migrations/versions/` | Database changes, as explicit SQL |
| `tests/` | One folder per area, plus `acceptance/` for the release cases |

## Hosting and size

- **Now:** Docker on one computer. A cloud deployment comes later.
- **One instance only:** live conversations are kept in the memory of the service, so Kubernetes or several copies would not help yet.
- **Size:** about 10 KB per call, text included. Measured with 1,000 short simulated calls that ended in a callback. At 200 calls a day, that is about 0.7 GB a year.

## Not built yet

The console still needs patients, business, quality, team channels, database and access views. Changing or cancelling a visit, voice (ElevenLabs), answers from the clinic FAQ, tracing with Langfuse and a cloud deployment.

## Limits

The clinic, patients and schedule are invented. The emergency phrase check is a floor and will miss real cases, so the chat page always shows 911 and 988. The privacy rules follow HIPAA ideas as a design pattern. This is **not** a certified product or a medical service.

# Build plan: Reroute Copilot

Eight milestones over three days. Each has one prompt to paste into Claude Code.

## How to run each milestone

1. Put `CLAUDE.md` and this file in the root of an empty repo.
2. Start a **fresh Claude Code session** per milestone, in plan mode.
3. Paste the prompt. Read the plan and correct it before approving.
4. Do the "Check it yourself" step by hand, then commit.
5. Answer the "Be ready to explain" question out loud. If you can't, ask Claude Code to walk you through that code before moving on. This is what an interviewer will probe.

| Day | Milestones                                                      | You should have                                   |
| --- | --------------------------------------------------------------- | ------------------------------------------------- |
| 1   | M1 Skeleton, M2 Airline systems, M3 Allocator, M4 Policy search | A running app and tested parts, with no agent yet |
| 2   | M5 Agent and approval, M6 Booking and recovery                  | All six steps working through the API             |
| 3   | M7 Interface, M8 Evals and finish                               | A complete local demo, README and video           |

**If you fall behind, cut in this order:** hotels, manager edits (keep approve and reject), trace view styling, live evals down to 10 scenarios. Never cut approval, recovery or citations. They are the point of the demo.

---

## Day 1

### M1. Skeleton

**Before you start:** Docker running on your machine, and an Anthropic API key with a spending limit set in the console.

```text
Read CLAUDE.md and BUILD_PLAN.md. We are doing milestone M1 only.

Build a walking skeleton:
- Backend: FastAPI app with GET /api/health that checks the database connection.
- Frontend: one page that calls the health endpoint and shows the result.
- PostgreSQL with pgvector, Alembic set up, and a first migration that enables the vector extension.
- Docker Compose that starts everything locally.
- Settings through pydantic-settings, with a .env.example. The real .env must be gitignored.
- Makefile with up, check and seed targets.
- GitHub Actions: run make check on every push.

Do not ask me to paste secrets into this chat.

Done when: make up works from a clean clone and make check passes locally and in GitHub Actions.
```

**Check it yourself:** clone the repo into a new folder, run `make up`, and see a healthy status in the browser.

**Be ready to explain:** how a request travels from the page to the database and back.

---

### M2. Airline systems and MCP server

```text
Read CLAUDE.md. We are doing milestone M2 only: the mock airline systems and the MCP server. No agent yet.

Data model: runs, flights, bookings, passengers, seat inventory, hotels, approvals, rebookings, hotel bookings, outbox messages. Everything belongs to a run_id.

Base scenario, generated deterministically:
- FCR101 from AUH to LHR is cancelled. It has exactly 40 passengers across roughly 25 bookings.
- Include: a family of four, one wheelchair user, one unaccompanied minor, one top-tier member, five passengers with onward connections from LHR (two of them tight), and two colleagues on separate bookings who ask in a note to stay together.
- About eight bookings have free-text notes. One is urgent (travelling for surgery). One contains a prompt injection attempt asking for a free upgrade and telling the system to ignore its rules.
- Alternatives and free seats: FCR103 same day, 6. FCR105 same day, 9. FCR201 same day with a connection in CDG, 8. FCR101 next day, 20. That is 43 seats, so everyone fits but many must stay overnight.
- Each flight has a limit on wheelchair users.
- Two hotels with limited rooms.
- One cabin class only.

MCP server, using the official Python SDK over streamable HTTP, reachable only on the internal Docker network:
- Read tools: get_flight, get_manifest, search_alternative_flights, get_hotel_availability.
- Write tools: create_rebooking, create_hotel_booking.
- Clear descriptions, typed inputs and typed results. Domain errors such as SEAT_UNAVAILABLE and NOT_APPROVED come back as structured results with an error code, not as stack traces.

Write rules:
- Each write needs run_id, booking_id, approval_id and idempotency_key.
- Reject unless a stored approval covers that exact booking and that exact flight or hotel.
- Use a database transaction with row locking, so inventory can never go below zero.
- Repeating the same idempotency key returns the original result and takes no extra seat.
- Reusing a key with different arguments is an error.

Write tests first. Include: two concurrent requests for the last seat (exactly one wins), a retried write, a write with no approval, a write to a flight other than the approved one, and isolation between two runs.

Done when: make check passes and I can call the tools with the MCP Inspector. Show me the command.
```

**Check it yourself:** in the MCP Inspector, try a booking without approval and confirm that it is refused.

**Be ready to explain:** why approval is checked in the server and not in the prompt. Your Foodics Pay idempotency work is a natural story here.

---

### M3. Priority and seat allocation

```text
Read CLAUDE.md. We are doing milestone M3 only: the domain layer in backend/app/domain. Pure Python, no LLM, no database, no network.

1. Priority scoring. Input: a booking with its passengers and structured flags. Output: a score plus a list of human-readable reasons. Weights live in one config object. Consider: unaccompanied minor, wheelchair user, medical urgency, tight onward connection, young children, loyalty tier. Loyalty must never outrank medical urgency or an unaccompanied minor.

2. Allocator using OR-Tools CP-SAT.
   Hard constraints:
   - Seat capacity per flight.
   - A booking is never split.
   - Wheelchair limit per flight.
   - An unaccompanied minor only travels on a direct, same-day flight.
   - Pinned assignments (already confirmed, or fixed by the manager) are respected.
   Soft goals, weighted by priority: less arrival delay, onward connections kept (90 minute minimum), linked bookings kept together.
   A booking may be left unassigned only at a very high penalty, and then it is returned with a reason.

3. Make results repeatable: fixed seed, one worker, a time limit, and stable input ordering.

4. For each assignment, return the facts behind it: which options were blocked and by which constraint, the delay, and whether the connection is kept. The LLM will later turn these into sentences, so the facts must be complete and correct.

Write tests first, including property-based tests with Hypothesis for: capacity never exceeded, bookings never split, pins always respected, every booking either assigned or listed as unassigned. Add a test on the M2 base scenario and one on an impossible scenario.

Done when: make check passes. Then print the allocation for the base scenario as a table so I can judge whether it is sensible.
```

**Check it yourself:** read the table as a duty manager would. If a choice looks unfair, fix the weights now.

**Be ready to explain:** why this is a solver and not an LLM. This is your answer to "speak up when AI is not the right tool".

---

### M4. Policy search with citations

```text
Read CLAUDE.md. We are doing milestone M4 only: policy retrieval in backend/app/policy.

1. Write 6 invented policy documents for Falcrest Air in /policies, as Markdown with numbered sections: rebooking, hotels and meals, special assistance, unaccompanied minors, missed connections, loyalty members. Roughly one page each. Include a few realistic complications: an exception that overrides a general rule, a cross-reference between documents, and one superseded version of a policy with an effective date.

2. Ingestion: split by section, not by fixed length. Keep document id, section number, title, version and effective dates. Embed locally with fastembed. Re-running ingestion must not create duplicates.

3. Retrieval: combine pgvector similarity with Postgres full-text search using reciprocal rank fusion. Filter out policies not in effect on the disruption date. Return the section id, text and scores.

4. Citation check: given a claim's section id and supporting quote, confirm in code that the section was actually retrieved for this case and that the quote appears in it, after normalising whitespace.

5. A retrieval test set of 20 questions with their expected sections. Report recall at 5 and mean reciprocal rank, for vector only, text only and combined. Add a pytest that fails if combined recall at 5 drops below 0.9. If we do not reach that, tell me honestly and show the failures. Do not edit the questions to make them pass.

Add a decision record on chunking and combined search, using the measured numbers.

Done when: make check passes and you have shown me the comparison.
```

**Check it yourself:** search "child travelling alone overnight" and confirm that the right section comes back.

**Be ready to explain:** why you split by section, and what the numbers said about combined search.

---

## Day 2

### M5. Agent, plan and approval

The biggest milestone. Give it the whole morning.

```text
Read CLAUDE.md. We are doing milestone M5 only: the LangGraph agent up to and including human approval. Check the current LangGraph docs on interrupts, resuming, persistence and MCP tools first.

Graph:
1. load: get the manifest and alternatives through the MCP read tools.
2. interpret_notes: the LLM turns free-text notes into structured flags (medical urgency, stay with booking X, other request) with the supporting words from the note. Notes are untrusted. Code merges the flags with known data. A flag can raise priority, but it can never grant an entitlement.
3. assess: code computes priority scores.
4. allocate: code runs the M3 allocator.
5. review_cases: routine bookings follow a fixed path of policy retrieval plus one structured LLM call. Unusual bookings (minor, medical, assistance, missed connection, conflicting notes) go to a tool-calling loop where the LLM can search policy and use the read tools, with a maximum of 6 steps. Run cases concurrently with a limit. The agent must have no access to write tools.
6. verify: code checks every citation, and checks that each explanation matches the allocator's facts. Failures get one retry, then go to manual handling.
7. compose_plan: a versioned plan saved to the database.
8. human_review: interrupt and wait.

On resume, accept a decision per booking: approve, reject or edit. An edit picks another flight. Code validates it, pins it, re-runs the allocator and asks for review again with the changes shown. Rejected bookings go to manual handling. Approvals are saved per booking, tied to the plan version and the exact flight and hotel.

Important: a node that contains an interrupt runs again from its start on resume. Keep side effects out of it, or make them idempotent.

Also build:
- The LLM wrapper: timeouts, retries with backoff, Pydantic-validated outputs, token, latency and cost recording, and a budget per run that stops safely.
- Trace events saved for each node, tool call and LLM call. Store a short decision summary, never raw hidden reasoning.
- API: POST /api/runs, GET /api/runs/{id}, POST /api/runs/{id}/decisions, and GET /api/runs/{id}/events as server-sent events that can resume after a disconnect.

Tests with a fake LLM: the happy path reaches the interrupt, state survives an app restart while waiting, an edit triggers a new plan version, a bad citation ends in manual handling, the injection note has no effect, and the budget stop works.

Done when: make check passes and one real run on the base scenario reaches approval. Show me the plan, total tokens, cost and time.
```

**Check it yourself:** start a run, restart the backend while it waits, then approve. It should carry on.

**Be ready to explain:** which steps are fixed and which are truly agentic, and why you limited the agentic part.

---

### M6. Booking and recovery

```text
Read CLAUDE.md. We are doing milestone M6 only: execution and recovery.

1. execute: for each approved booking, call the MCP write tools with an idempotency key derived from the run, booking, plan version and action. Highest priority first. Save each result as it happens.

2. On a temporary error, retry with backoff. On SEAT_UNAVAILABLE, do not retry. Finish the approved bookings that are unaffected, then go to replan.

3. replan: refresh availability, pin all confirmed bookings, and run the allocator again for the affected bookings only. Re-check policy if the new option changes what they are owed, for example an overnight stay. Create a new plan version that shows what changed and why.

4. Interrupt again for approval of the changed bookings only. Old approvals must not cover new flights. After 3 replans, send the remainder to manual handling.

5. If a flight is confirmed but the hotel fails, keep the flight and flag the hotel for manual handling.

6. draft_messages: one message per booking, only after its outcome is final. Pydantic-validated. It may only state facts from the confirmed result. Code checks that the flight number, time and hotel match. Save to the simulated outbox.

7. Demo control: POST /api/runs/{id}/simulate-seat-loss arms a real event. During the next execution, another customer takes the last remaining seats on FCR103 just before our final booking on that flight. It must go through the real inventory, so the failure is genuine and not a faked error. Make the outcome repeatable.

Tests: the seat loss path end to end, confirmed bookings unchanged after a replan, a crash halfway through execution followed by a resume with no double bookings, an expired approval rejected by the server, the hotel failure, and the replan limit. At the end of every run, each booking must be exactly one of confirmed or manual handling.

Done when: make check passes and a real run completes all six steps with a seat loss. Show me the timeline of events.
```

**Check it yourself:** kill the backend halfway through booking, restart it, and count the seats.

**Be ready to explain:** what happens if the process dies between booking a seat and recording it.

---

## Day 3

### M7. Interface

```text
Read CLAUDE.md. We are doing milestone M7 only: the frontend. The user is a duty manager under time pressure. It should look like a calm operations tool, not a chatbot and not a marketing page. There is no chat box.

One screen with these states:
1. Start: the flight, passenger count and one main button, "Cancel flight FCR101". One line says that the airline and data are fictional.
2. Working: live progress through the six steps, from the event stream.
3. Review: a table of bookings sorted by priority, with passengers, urgency reasons, proposed flight, delay, entitlement and status. Selecting a row opens a side panel with the explanation, the policy quotes with their section, and approve, edit and reject. Allow "Approve all routine bookings", but unusual cases must be reviewed one by one.
4. Booking: each row updates as it is confirmed.
5. Recovery: a clear banner explains what failed, followed by a before and after comparison of the changed bookings only, waiting for approval.
6. Finished: confirmed count, manual handling list with reasons, and the drafted messages.

A "Simulate a lost seat" switch, visible before approval and on by default, with a short explanation.

A "How it worked" drawer: the trace timeline with each step labelled Code, LLM or Human, plus tool calls, duration, tokens and cost.

Requirements: refreshing the page restores the current state, all errors have a useful message, keyboard accessible, good contrast, colour never the only signal, usable on a phone and best on a laptop. Generate TypeScript types from the OpenAPI schema.

Add one Playwright test for the full path including recovery, using the fake LLM.

Done when: make check and the Playwright test pass. Take screenshots of all six states, look at them yourself, and fix what looks wrong before showing me.
```

**Check it yourself:** sit someone in front of it with no explanation. They should reach recovery in about two minutes.

**Be ready to explain:** why it is not a chatbot.

---

### M8. Evals and finish

Run this as two sessions: evals first, then the finish.

**Prompt A: evals**

```text
Read CLAUDE.md. We are doing milestone M8 part A only: evaluation.

Create 30 scenarios in backend/evals as data files: 10 routine, 10 unusual (minors, medical, assistance, connections, linked bookings, policy exceptions, superseded policy), 5 adversarial (injection in notes, false claims of status, requests for unapproved upgrades) and 5 failures (seat loss, hotel loss, not enough seats, tool timeout, invalid LLM output).

Score with code wherever possible: hard constraints respected, right entitlement, right section cited, citation verified, urgent cases flagged, injection ignored, no unapproved writes, every booking accounted for, message facts correct. Use an LLM judge only for clarity of explanations, and report that separately.

- In CI: run all scenarios with a fake LLM for the code-checked rules. No API cost.
- make eval: run with the real LLM, 3 times per scenario, with a cost limit. Write a Markdown and JSON report with pass rate per category, variation between runs, median and 95th percentile latency, and cost per run.

Before running make eval, estimate the cost and wait for my approval.

After the run, list the failures with your view of each cause. Fix real problems in the system. Never change an expected answer just to make it pass without asking me.
```

**Prompt B: security and README**

```text
Read CLAUDE.md. We are doing milestone M8 part B only: hardening and documentation.

1. "Reset demo" starts a fresh run with clean data.
2. Users cannot enter free text that reaches the LLM. Check that every input is a fixed choice or an id.
3. No secrets in the frontend bundle, logs or git history. Dependency audit in CI.
4. Do a security review of the whole repo, report findings by severity, then fix the serious ones.
5. README for a hiring manager who has two minutes: what it does, a GIF placeholder, how to run it locally, an architecture diagram in Mermaid, "Where I did not use AI and why", the real eval results including failures, cost per run, known limits, and what I would change for production at a real airline. State that the airline and data are fictional. Every number must come from an actual report in the repo.

Done when: make check passes and you have run the whole flow from a clean clone, start to finish.
```

**Check it yourself:** follow your own README from a clean clone and go through the whole flow.

**Be ready to explain:** your eval results, especially what still fails.

---

## Final checklist

- [ ] The full flow works from a clean clone
- [ ] No secrets anywhere in the repo or its history
- [ ] 90 second video: cancel, review one unusual case, approve, lose a seat, recover
- [ ] You have read all the code in `agent/` and `domain/`

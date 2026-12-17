# Drive Memory: plan

A memory agent for an in-car assistant. It learns about a driver from chat, car signals and
calendar entries, keeps that knowledge up to date, and uses it to help. The goal is to
**prove by measurement** that it remembers correctly, forgets on request, and never mixes drivers.

## How it works

```
chat ----------> LLM extractor ---+
car signals ---> habit detector --+--> decide: add / update / delete / ignore --> memory store
calendar ------> pattern finder --+                                              (with history)
                                                                                      |
driver's question --> assistant agent <-- find relevant memories <--------------------+
                        |-- MCP tools: navigation, climate, media (simulated car)
                        +-- A2A: separate trip-planner agent
```

Design choices:
- **Habits are found with statistics, not an LLM.** This is cheaper, repeatable and testable.
- **Old facts are closed, not overwritten.** Each memory stores when it was valid and which
  events support it, so "what did I like before?" works and every answer can show its reason.
- **A deletion really deletes** the content, including the text in the search index.
- **Driver separation is enforced in the database query**, never left to the prompt.

## Data

1. **Simulated drivers (main).** A script invents hidden preferences, then generates the events
   that reveal them. The hidden truth gives the correct answer to every question.
   Traps: one-time wishes, other people's preferences, passengers changing the temperature.
   20 development drivers for tuning, 30 test drivers with *different sentence templates*.
2. **LongMemEval (public, MIT licence).** 500 questions over long chats, to show that the memory
   also works on data we did not write.

Known limit: simulated chats are simpler than real ones. The README must say so.

## Stages

| # | Stage | Done when |
|---|---|---|
| 1 ✅ | Simulated drivers and questions | Same seed gives identical data; tests prove answers match events |
| 2 ✅ | Memory store and writing pipeline | Facts are added, updated, deleted; habits found; measured on dev drivers |
| 3 ✅ | Assistant and evaluation | Compared with two baselines: no memory, and full history in the prompt |
| 4 ✅ | MCP car tools and A2A trip planner | Assistant plans a trip through the second agent using only needed memories |
| 5 ✅ | API and web page | FastAPI chat; GraphQL to view, correct and delete memories; login per driver |
| 6 | AWS | Bedrock model, S3 event storage, EC2 host, least-privilege IAM, Terraform, CI |
| 7 | Final proof | Test drivers, LongMemEval, load test, attack tests, README and demo video |

## What we measure

- Correct answers per question type, with confidence intervals
- Stale answers (old value given as current) and false memories (traps believed)
- Deletion: deleted facts must never reappear
- Leaks between drivers: target 0
- Attacks: text in a calendar entry that tries to plant a false memory
- Latency (median and 95th percentile) and cost per question
- Agent tasks: car set up right, trips planned right, needed preferences sent, unneeded or
  personal memories sent to the other agent, actions nobody asked for, cost per task

## Technology

Python 3.12, LangGraph, MCP SDK, A2A SDK, FastAPI, Strawberry GraphQL, PostgreSQL + pgvector,
Amazon Bedrock, S3, EC2, IAM, Terraform, Docker, GitHub Actions, pytest.

## Rules learned in stage 2

- Rules that matter are enforced in code, not only asked for in the prompt: whose fact it is,
  one-time wishes, same topic for an update, one current memory per topic.
- Every prompt change is measured on all dev drivers; a change can make one metric worse.
- The test drivers are not used until the final measurement.

## Learned in stage 3

- Answers carry structured values and cited entries, so code can score them and trace each
  answer to its events; the friendly sentence is never scored on its own.
- The dev questions separate memory from the baselines but are too easy to show where memory
  fails (memory and perfect memory both score 100%). Harder evidence must come from the test
  drivers and LongMemEval in stage 7.
- All memories of a driver fit in the prompt today (about 700 tokens). Retrieval (choosing
  which memories to show) is only needed when memories grow, for example on LongMemEval;
  build it then, and measure it.

## Learned in stage 4

- Sharing rules belong in code where possible. The model kept asking to send car habits to the
  planner after being told not to; code now keeps sensor and calendar memories in the car.
  Personal chat facts (the partner's name) still depend on the model's choice; measured at 0.
- Tool descriptions are part of the prompt: an example value ("jazz") became the default.
- Measure side effects, not only the requested result. Every trip plan was right while the
  assistant changed car settings nobody asked for.
- Three sharing policies on the same trips show the trade-off in one table: share everything
  (right plans, private data sent), share nothing (wrong plans), let the assistant choose.
- Next: serve the planner and the MCP servers as real network services (stage 5/6), and test
  a planner that asks for more data than it needs (stage 7 attack tests).

## Learned in stage 5

- A chat needs a router, and the router needs its own measurement: preferences that mention
  the car ("from now on I prefer the fastest route") were first sent to the agent as commands.
  Labels come from the simulator's templates; three prompt versions reached 178/178 on dev.
- The write path runs on every message whatever the route, so a routing mistake changes the
  reply, never what is remembered.
- Replies that confirm memory changes are written by code from the real changes, so they
  cannot claim something was saved when it was not.
- Raw messages are now stored and deleted together with the memories learned from them; a test
  checks that the deleted text is gone from the database file.
- Browser pop-ups (confirm, alert) were replaced by in-page confirmation: clearer, and they
  work with automated browser tests.
- For stage 6: the daily message limit, login pause and simulated car live in one process;
  with several servers they must move to the database or a cache. The API refuses to start
  without a JWT secret.

## Known gaps

- A deletion removes the memory and the messages it was learned from, but not a message that
  only repeated it or a question that mentioned it.
- PostgreSQL keeps deleted rows on disk until VACUUM; needs a plan when moving off SQLite.
- Topic names are free text, so two different names for one subject can still slip through.
- Which chat memories may leave the car is decided by the model (sensor and calendar memories
  never leave). A code allow-list by topic would need fixed topic names.
- Trip tasks are simple (two wordings per split, six cities); harder multi-step tasks would
  show more agent errors.

## What is needed from the project owner

- Stage 2: an LLM API key in `.env`.
- Stage 6: an AWS account with a payment method and a budget alert. Costs are estimated and
  approved before anything is started.
- Before each commit and push: approval.

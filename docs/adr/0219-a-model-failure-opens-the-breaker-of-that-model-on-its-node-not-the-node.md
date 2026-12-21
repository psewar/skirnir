---
status: accepted
date: 2026-12-21
decision-makers: maintainer (asked for a breaker per node and model after one model's failures took a whole node out; proposed by Claude)
---

# A model's failure opens the breaker of that model on its node, not the node's

> Refines [ADR-0012](0012-scheduling-and-admission-in-the-router.md) in one point: which breaker a failure counts for.
> The breaker's states, thresholds and probe stay as they are. Test: `test/selftest_model_breaker.py`.

## Context and Problem Statement

Each node had one circuit breaker (ADR-0012). Every failure before the first byte counted for it: a refused connection,
a timeout, a lost tunnel, and every HTTP 5xx the node's server answered with. A request whose attempt failed also left
the whole node out of its remaining selection.

A model returned HTTP 500 for a request-shape problem: its chat template refused a certain kind of message, and a client
sent that kind several times a second. The node, its server and its other models were healthy. Three failures in the
window opened the node's breaker, and from then on every role on the node got 503 with `node_failing`. That included
roles whose first tier was another model on the same node, which would have answered. One model's fault, triggered by
one request shape, took the whole node out. The same request could not even fall back to the next tier on the same
node, because its failed attempt had left the node out.

The breaker has to tell a fault of the node from a fault of one model. It must decide from facts it has, not from the
text of the error (AGENTS.md: exceptions and error texts are not control flow).

## Decision Drivers

* A fault of one model must not take the node's other models out.
* A fault of the node itself must still take the node out quickly, as before: a dead server, a broken GPU, a lost
  tunnel, a network fault.
* The decision rests on facts only: the model of the attempt, the HTTP status, the phase (before the first byte), and
  whether the node answered other models well in the meantime. No error text is parsed.
* No new configuration key; an existing configuration keeps working and means the same.
* The operator sees which model is failing on which node, apart from the node's own state.

## Considered Options

1. **A breaker per (node, model) beside the node's breaker.** An error status the node's server answers with counts for
   the model, except the server-wide statuses; failures of several models without a good answer between them count for
   the node.
2. **Only a breaker per (node, model).** The node's breaker goes away; a node is out when all its models are.
3. **Keep the node's breaker and raise its threshold.**
4. **Classify by the error text** of the upstream answer.

## Decision Outcome

Chosen option: 1, because it keeps the node's breaker for faults of the node and gives a model's fault its own breaker,
deciding only from the status and from what the node did meanwhile.

* **Whose failure.** A connection failure, a timeout, a lost tunnel and a stream cut belong to the node. An HTTP error
  status the node's server answered with before the first byte means that the node and the way to it work, so it belongs
  to the model the request named. Three statuses are the exception, because they speak for the whole server: 502 and 504
  (a gateway that could not reach the server) and 503 (a server unavailable as a whole), RFC 9110 sections 15.6.3 to
  15.6.5. A 404 still means the node does not have the model (no breaker case), and 4xx and 501 still go to the client.
* **The model's breaker.** `ModelBreaker` has the node's states and the node's thresholds (`modes.breaker`: failures,
  window, open time). It is created when a model first fails on a node. While it is open, the selection leaves out that
  model on that node (`assess` returns the new code `model_failing` with the breaker's state), and the node's other
  models stay candidates, so the role takes its next tier, on the same node too. After the open time one request of the
  model probes it (`half_open`, the score's probe penalty); a good answer closes it. The selection judges the node's
  breaker first, so an open node breaker still reads `node_failing`.
* **When the node is at fault after all.** Failures of two or more models on one node within the window, with no answer
  of the node ending well between them, speak against the node. Then the node's breaker counts each of those failures,
  once, with its usual threshold. A good answer of any model on the node clears this count. A failure outside the window
  does not add up with a later one.
* **The same request.** After an attempt that failed for its model, the request leaves out only that model on that node
  and may take its next tier on the same node at once. After a failure of the node, or a model failure the node's breaker
  counted (several models failing), it leaves out the node, as before. `Node.failed` returns whose failure it counted,
  and the request takes that as a fact.
* **Cloud providers** keep one breaker each: their models share the account, the endpoint and the budget, and a cloud
  failure leaves the provider out of the request as before.
* **Views.** The journal gets the event `model_breaker` (node, model, state, reason) beside `breaker`, so tools that read
  `breaker` as the node's breaker stay right; `skirnir_events_total` counts it without a model label. The node snapshot
  in `/admin/state` lists `model_breakers` (state and seconds until the probe) apart from `breaker`. The problem
  `model_failing` (warning, model as subject) appears in `/admin/problems`, Home Assistant and `/metrics` while a model's
  breaker is open or probing. A refused request names the model in its blocker and detail. A node coming online again
  starts without old failures, its models' included.

### Consequences

* Good, because a model that fails for one request shape no longer takes the node's other models out; the role's next
  tier answers, in the same request as well.
* Good, because the operator sees the failing model by name, apart from the node's state.
* Good, because a dead server, a lost tunnel or a broken card still opens the node's breaker: a connection failure, a
  server-wide status, or failures of two models.
* Bad, because a node whose server fails every request with 500 now takes one more failed attempt before the node's
  breaker opens: the second model's failure has to arrive. A node that only ever serves one model never opens its own
  breaker for 500s; that model's breaker does the same work there.
* Bad, because a request that fails for its model may now try another model on the same node; if the fault was the
  request's shape, the next model may fail the same way. Each attempt counts; once a second model has failed, the node's
  breaker counts it and the request leaves the node.
* Neutral: a model's breaker uses the node's thresholds; separate thresholds would need new keys and can follow when a
  case needs them.

### Security

No new endpoint, configuration key or write path. The router derives the scope from what it already receives (the
status of an answer, the kind of network fault). A node's server could answer 500 on purpose to keep one model's
breaker open; it could already refuse every request and open the node's breaker, so this adds no capability. The reason
recorded for a breaker is the router's own text (`HTTP 500`, `connect: <error class>`), never upstream text; the problem
record and the journal carry no response content.

### Confirmation

`test/selftest_model_breaker.py` (in CI):

* the scope per status (500 and other server statuses: model; 502, 503, 504: node);
* three failures of one model open that model's breaker on the node, the node's stays closed and the node's next tier
  is no blocker; journal `model_breaker`, no `breaker` event;
* failures of two models without a good answer between them count for the node, each once, and open it; the second is
  reported as the node's, so the request leaves the node out; a good answer in between, or a failure outside the window,
  keeps them apart (rejected case);
* through the whole request path: a 500 moves to the next tier on the same node in the same request; with the model's
  breaker open the role goes there at once; a role without another tier gets 503 `model_failing`; a 502 and a refused
  connection leave the node out and open its breaker (rejected cases);
* `half_open`: one probe of the model, the probe penalty, `probe_breakers` waits for the node's breaker, a good answer
  closes it;
* the views: the node snapshot, the problem `model_failing`, the event counter, the reset when the node comes online, and
  a cloud provider's single breaker.

`test/selftest_availability.py` covers the code `model_failing` and the per-model exclusion in the 503 explanation,
`test/selftest_problems.py` the problem record and its texts, and the end-to-end suite the breaker of a model on a fake
node with its probe, its problem and its event counter. Without the change these checks fail.

## Pros and Cons of the Options

### 1. A breaker per (node, model) beside the node's breaker

* Good, because each kind of fault takes out exactly what it concerns.
* Good, because it needs no new configuration and keeps the meaning of `modes.breaker`.
* Bad, because there are two breakers to explain, and a fault of the whole server that only shows as 500 needs a second
  model's failure before the node's breaker counts it.

### 2. Only a breaker per (node, model)

* Good, because there is one kind of breaker.
* Bad, because a dead node would need a failure of every model before it is out; requests would keep trying it model by
  model. A connection failure says nothing about one model.

### 3. Keep the node's breaker, raise its threshold

* Good, because nothing changes in the code.
* Bad, because the node is still taken out by one model, only later, and a real fault of the node is noticed later too.

### 4. Classify by the error text

* Good, because the text often says what failed.
* Bad, because error texts are not control flow (AGENTS.md): they change with versions and templates, differ between
  servers, and an upstream controls them.

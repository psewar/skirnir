---
status: proposed
date: 2026-12-14
decision-makers: maintainer
---

# The privacy classifier keeps one long-lived HTTP session

> Follows ADR-0038 (the opt-in content check before a cloud tier) and TM-05. Router 0.73.2.

## Context and Problem Statement

A request of a client with `privacy_check: true` that is about to go to a cloud tier asks the classifier on the router
host (`POST /privacy`, decision-embed by default) whether its text is personal (`privacy.classify`). That function opened
a new `aiohttp.ClientSession`, with its own connector and connection, for every checked request and closed it again.
The Hindsight client, by contrast, keeps one session for the router's life (`hindsight.HindsightClient`).

The classifier is the gate of the cloud path: whatever goes wrong while asking it must keep the request local (fail
closed, ADR-0038). A shared session adds states a session per call never had: it can be closed underneath a caller, it
belongs to the event loop it was made in, and it outlives configuration reloads that change `endpoint` or `timeout_s`.

## Decision Drivers

* Less work per checked request: no session, connector and resolver set up and torn down each time; with an endpoint
  that keeps connections alive, no new TCP connection either.
* Fail closed stays exactly as it is: every failure, including the new states of a shared session, yields "no usable
  answer" and the request stays local; nothing raises into the request path.
* A configuration reload needs no extra step and cannot leave a session pointing at an old endpoint or timeout.
* No cookies, proxies or other state carried from one check to the next, as with a session per call.
* The checked text goes to the configured endpoint and nowhere else, and only that endpoint's answer decides.

## Considered Options

1. Keep a session per call.
2. One session per configuration, built with the endpoint and timeout, replaced when a reload changes them.
3. One session without configuration for the router process (and its event loop); endpoint and `timeout_s` given per
   call; created on first use, closed by a cleanup context of the API app at shutdown.
4. Use the router's general `state.SESSION`.

## Decision Outcome

Chosen option: 3. The session carries nothing from the configuration, so a reload changes nothing about it: the next call
uses the new endpoint and timeout, and the connector closes an idle connection to a former endpoint by itself. Option 2
would need the reload paths (SIGHUP and the web UI's save) to know about the classifier and would have to close a session
that a running check may still use, turning a reload into a failed check. Option 4 shares a pool and a cookie jar with
the traffic to nodes and providers; a check would wait behind that traffic and the classifier could set cookies that
other requests carry. Option 1 is the cost this decision removes.

Before each call the transport checks the session it holds: none yet, closed, or made in another event loop means a new
one. So a closed or foreign session never reaches the request, and the remaining failures are network faults at the
existing boundary, which return `(None, None)` as before. The session has no connection limit (each check holds at most
one connection, as before) and a `DummyCookieJar`.

The call follows no redirect (`allow_redirects=False`). aiohttp follows redirects of a POST by default, and a
307 or 308 keeps method and body: until router 0.73.2 an answer of the classifier endpoint that pointed
elsewhere resent the checked text to that place, and the router took the verdict it got there, so a redirect
could both carry personal text off the router host and open the cloud path with a "not personal". Now any
status but 200, a redirect included, is no usable answer and the request stays local. Found while reviewing
this change; it applies to the session per call before as well.

### Consequences

* Good: a checked request no longer builds a session and connector; where the endpoint keeps connections alive, it also
  skips the TCP connect.
* Good: reloads need no code; the shutdown closes the session with the API app's other resources.
* Good: a redirect from the classifier endpoint can no longer send the checked text elsewhere or decide the check.
* Neutral: decision-embed's server answers HTTP/1.0 and closes each connection, so with the default endpoint each check
  still opens a TCP connection; making the service keep connections alive is a separate change to that image.
* Bad: with an endpoint that keeps connections alive and closes idle ones, a check can, rarely, be sent on a connection
  the server is closing at that moment; aiohttp does not retry a POST, so that check keeps its request local (fail
  closed, the client gets the configured refusal). A session per call could not hit this.

### Confirmation

`test/selftest_request_overhead.py` runs `privacy.classify` against a local server: two calls make one session and come
over one connection; an error status, nonsense, a late answer, an unreachable endpoint and a session closed underneath
yield `(None, None)`, and `privacy.check` then keeps the request local; another endpoint after a reload uses the same
session; the cleanup context closes it, and `app.build_apps` registers that context; a 301, 302, 303, 307 or 308
answer yields `(None, None)` and the redirect target receives nothing. The session tests and the redirect test
fail against the code before router 0.73.2 (with redirects followed, 307 and 308 delivered the text and the
target's verdict was used).

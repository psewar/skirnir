#!/usr/bin/env python3
"""Self-test (Router 0.64.1): a request's options and sampling parameters that are not numbers are refused with 400.
- Native API: `options` must be an object; `options.num_ctx` and `options.num_predict` must be whole numbers (num_ctx not
  negative). Numeric text and 4096.0 become ints, so the context fit, the answer check, the cloud adapters and the node
  all read the same number; 0 stays "no wish".
- OpenAI API: temperature, top_p, seed, frequency_penalty, presence_penalty, max_tokens and max_completion_tokens must
  be numbers (seed and the token counts whole numbers); stop is text or a list of texts.
- Anthropic API: max_tokens, temperature, top_p and top_k must be numbers (max_tokens and top_k whole numbers);
  stop_sequences is a list of texts.
Trigger: a non-numeric `options.num_ctx` reached `int()` in the proxy and ended in a 500, as did `temperature: "warm"`
on /v1 and /v1/messages; `options` as a list broke every reader that calls `.get` on it. Runs without router, network or
any inference server; synthetic model names only."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import proxy  # noqa: E402  (load order as in the router)
from skirnir_router import anthropic_api, config, openai_api, request, state  # noqa: E402
from skirnir_router.outcome import failed  # noqa: E402

EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")
MODEL = "example-dense:8b"
FAILS = []


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


def refused(p, *words):
    return failed(p) and p.status == 400 and all(w in p.message for w in words)


def parse(options):
    body = {"model": MODEL, "messages": [{"role": "user", "content": "hello"}], "options": options}
    return request.parse(body, "/api/chat", {}), body


cfg = config.Config.load(EXAMPLE, use_overrides=False)
check("example configuration loads", not failed(cfg), getattr(cfg, "message", ""))
state.CFG = cfg

# --- native: options and its whole numbers ----------------------------------------------------------------------------
for bad in (["num_ctx", 4096], "num_ctx=4096", 4096):
    r, _ = parse(bad)
    check(f"native: options {bad!r} is refused", refused(r, "options must be an object"), getattr(r, "message", r))
r, body = parse(None)
check("native: options null is no wish", not failed(r) and proxy._client_num_ctx(body) is None)

for key in ("num_ctx", "num_predict"):
    for bad in ("large", True, 1.5, [4096], {"n": 1}, float("inf")):
        r, _ = parse({key: bad})
        check(f"native: {key} {bad!r} is refused", refused(r, f"options.{key}"), getattr(r, "message", r))
    for given, expect in (("8192", 8192), (8192.0, 8192), (8192, 8192), ("1e3", 1000)):
        r, body = parse({key: given, "temperature": 0.2})
        got = body["options"][key]
        check(f"native: {key} {given!r} becomes {expect}", not failed(r) and got == expect and type(got) is int, repr(got))
        check(f"native: {key} {given!r} leaves the other options alone", body["options"]["temperature"] == 0.2)

r, _ = parse({"num_ctx": -1})
check("native: a negative num_ctx is refused", refused(r, "options.num_ctx must not be negative"), getattr(r, "message", r))
for n in (-1, -2):
    r, body = parse({"num_predict": n})
    check(f"native: num_predict {n} (until the context is full) is kept", not failed(r) and body["options"]["num_predict"] == n)
r, body = parse({"num_ctx": 0})
check("native: num_ctx 0 stays no wish", not failed(r) and proxy._client_num_ctx(body) is None)
r, body = parse({"num_ctx": "16384"})
check("native: the proxy reads the parsed num_ctx", proxy._client_num_ctx(body) == 16384)
r, body = parse({"top_k": "anything"})
check("native: other options pass unchanged (the server judges them)", not failed(r) and body["options"]["top_k"] == "anything")

# --- OpenAI API ----------------------------------------------------------------------------------------------------
base = {"model": MODEL, "messages": [{"role": "user", "content": "hello"}]}
for key, bad in (("temperature", "warm"), ("top_p", [0.9]), ("seed", 1.5), ("seed", "lucky"), ("max_tokens", "many"),
                 ("max_completion_tokens", 10.5), ("frequency_penalty", {}), ("presence_penalty", True)):
    got = openai_api.oa_options({**base, key: bad})
    check(f"openai: {key} {bad!r} is refused", refused(got, key), getattr(got, "message", got))
    native = openai_api.oa_chat_to_native({**base, key: bad})
    check(f"openai: chat with {key} {bad!r} is a Problem 400", refused(native, key))
for stop in (5, ["ok", 3], {"s": "x"}):
    got = openai_api.oa_options({**base, "stop": stop})
    check(f"openai: stop {stop!r} is refused", refused(got, "stop must be text or a list of texts"))
got = openai_api.oa_options({**base, "temperature": "0.5", "seed": 7, "max_tokens": "64", "stop": "END"})
check("openai: numeric values are converted", got == {"temperature": 0.5, "seed": 7, "num_predict": 64, "stop": ["END"]}, got)
got = openai_api.oa_options({**base, "max_tokens": 10, "max_completion_tokens": 20, "stop": ["a", "b"]})
check("openai: max_completion_tokens wins over max_tokens", got == {"num_predict": 20, "stop": ["a", "b"]}, got)
got = openai_api.oa_options({**base, "max_tokens": 10, "max_completion_tokens": None})
check("openai: a null max_completion_tokens leaves max_tokens", got == {"num_predict": 10}, got)
native = openai_api.oa_chat_to_native({**base, "temperature": 0.1})
check("openai: a valid chat still translates", not failed(native) and native["options"] == {"temperature": 0.1}, native)

# --- Anthropic API -------------------------------------------------------------------------------------------------
abase = {"model": MODEL, "max_tokens": 64, "messages": [{"role": "user", "content": "hello"}]}
for key, bad in (("temperature", "warm"), ("top_p", "most"), ("top_k", 2.5), ("top_k", [3])):
    native, err = anthropic_api.to_native({**abase, key: bad})
    check(f"anthropic: {key} {bad!r} is refused", native is None and err and key in err, err)
for stops in ("END", ["END", 1]):
    native, err = anthropic_api.to_native({**abase, "stop_sequences": stops})
    check(f"anthropic: stop_sequences {stops!r} is refused", native is None and err == "stop_sequences must be a list of texts", err)
native, err = anthropic_api.to_native({**abase, "temperature": "0.3", "top_k": "40", "stop_sequences": ["END"]})
check("anthropic: numeric values are converted", err is None and native["options"] == {
    "num_predict": 64, "temperature": 0.3, "top_k": 40, "stop": ["END"]}, err or native["options"])
native, err = anthropic_api.to_native({**abase, "max_tokens": "64"})
check("anthropic: max_tokens as text stays refused as before", native is None and err == "max_tokens must be an integer", err)

print(f"\n{'OK' if not FAILS else 'FAILED'}: {len(FAILS)} failure(s)")
sys.exit(1 if FAILS else 0)

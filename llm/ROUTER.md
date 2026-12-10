# openjail-llm router: design notes

Status: **design only, nothing here is implemented.** This file records the intended shape so that the first,
small step does not close doors the later ones need.

## Why

Today a client picks a model by picking a port: each `[instances.*]` block serves its own models on its own port,
and a client that lists several providers (one per port) can send each agent to either model. The request's
`model` field is ignored on purpose (API.md): switching the loaded model on it lets clients swap a model out from
under each other.

That covers the main use case. What it does not give:

- one endpoint that serves every model by name;
- requests answered by something other than a local llama-server (another openjail-llm host, any
  OpenAI-compatible service, a paid API);
- knowing what each of those costs, and stopping spending that has stopped being useful.

## Three kinds of thing

| | Owns GPUs, has a lifecycle (load, unload, pause, leases) | Answers requests |
|---|---|---|
| **instance** (exists) | yes | a local llama-server |
| **upstream** (new) | no | a remote endpoint the gate forwards to |
| **router** (new) | no | nobody: it maps a name to an instance or an upstream |

The router is not an instance: it cannot be loaded, paused or leased. Pausing stays per instance (that is what
frees GPUs); refusing traffic for a route is a router decision (see Handbrake).

## Routes

An explicit table, name to target. Conflicts are impossible by construction (a name appears once), and a name is
free to differ from the target's own model name, so aliases come at no cost.

```toml
[router]
port = 11435                       # the front door; instances keep their own ports

[upstreams.other-host]             # forwarding target (see Forwarding)
url = "https://<host>:11435/v1"
key_file = "/etc/openjail-llm/keys/other-host"

[router.routes]
"qwen4"   = { instance = "big" }
"qwen3.8" = { instance = "small" }
"fast"    = { instance = "big", model = "qwen4" }
"remote"  = { upstream = "other-host", model = "some-model" }
```

- Unknown name: **404** (catches typos in a client's config; no silent fallback to a default).
- `GET /v1/models` on the router port: every route, with the target's `meta` where it is known.
- A route to an instance never makes that instance switch models: the route names one of its models; if
  another one is loaded, the request waits for, or is refused by, the instance exactly as today.
- Later, a route may name a policy instead of a target (see Dynamic dispatch); the table's shape does not change.

## Forwarding

The router sends a request to an upstream and streams the answer back unchanged, as the gate already does for
llama-server.

- Streaming passthrough, no buffering; client disconnect closes the upstream request.
- The upstream's credentials come from a file on the gate's side and are injected by it. A client never sees them,
  and a client's own `Authorization` header is never passed through.
- The request's `model` is rewritten to the route's `model` (the name the upstream knows).
- Errors map to the existing ones: before any byte, 502 with the cause; after bytes, the connection is closed so a
  truncated answer never looks complete.
- No upstreams unless configured: an air-gapped host gets none, and nothing reaches the network by default.
- Another openjail-llm gate is a valid upstream, which is also the cheapest way to test (see Testing).

## Metering: keyed by target

What matters is **whom** a request is billed to, not who sent it: the bill comes from the target. Each
request is counted against its route's target (instance or upstream), from the usage the answer reports:

- prompt, cached and generated tokens, request count, errors, time;
- for an upstream, optional prices (per million prompt / cached / generated tokens), giving a cost;
- for an instance, time on its GPUs (the gate already has per-request timings and statistics per instance).

The sender can be recorded as a tag (from a client key or header) for breakdowns, but it is not the key.
Totals per target per period (hour, day, month) are what a budget is checked against.

## Handbrake

Two kinds of trigger, one mechanism.

**Budgets**: a target's spending per period passes its limit (tokens, cost, GPU time).

**Sanity checks**: requests that are burning resources without doing useful work, for example:

- repetition: the same output (or the same long n-gram) again and again inside one stream, or across consecutive
  requests on the same route;
- runaway generation: output keeps growing with no stop, past a limit set for the route;
- retry storms: the same request resent at a high rate, or many errors in a row;
- context growth without progress: prompts that only ever get longer by the same repeated turn.

Actions, from mild to strong:

1. log and mark the route in `status`;
2. cut the current stream (the client sees a truncated answer, as with any upstream failure);
3. refuse further requests on the route with **429** and a reason, until reset (`openjail llm` command) or until
   the period ends.

Tripping one route leaves the others alone: the point is to stop one runaway agent, not every client. The
detection runs on what passes through the router, so it covers upstreams the gate does not control.

## Dynamic dispatch

A route that names a policy over several targets, chosen per request: least busy, the next one when a target is
paused or failing, the cheapest within budget.

- Mostly for single-shot requests. An agent session belongs to one target: its prompt cache lives there.
- So it is **sticky** by default: a conversation keeps its target. The key can be a client-supplied session id,
  else a hash of the prompt's opening (the system prompt and first turn), which is stable across a session's
  requests.

## Testing

Forwarding is what makes most of this testable without extra hardware or spending:

- **Unit**: route table parsing and errors; forwarding against a fake upstream that can script any answer:
  normal, looping, endless, slow, failing before or after the first byte, with or without usage figures. The
  existing fake llama-server is the starting point.
- **Gate to gate**: a router whose upstream is a second openjail-llm gate (fake backend) on the same host checks
  forwarding, credentials, model rewriting and error mapping end to end; meters on both sides must agree.
- **Handbrake**: a scripted looping or runaway upstream must trip the right check, cut or refuse as configured,
  and leave other routes working.
- **Live**: one real upstream with a small budget, to check that reported usage and the meter agree.

## Order of work

1. Routes and forwarding (one port, the table, merged `/v1/models`, 404, upstreams): useful alone, and it is the
   test bench for the rest.
2. Metering by target.
3. Handbrake: budgets, then the sanity checks.
4. Dynamic dispatch (sticky).

## Open questions

- The router on the existing data port (replacing the implicit default instance's front door), or a port of its
  own? Keeping today's ports unchanged argues for its own port at first.
- Upstream API flavours: OpenAI chat/completions and responses only, or also Anthropic messages (the gate already
  proxies `/v1/messages` to llama-server)? Translation between them is out of scope; forwarding is same-API only.
- Where meters persist across restarts (the gate keeps its history in memory today).
- Whether a sanity check may act on an instance too (pause it) or only refuse at the router.

# Pi config for a jail

Copy this folder to `<jail dir>/pi/` (next to `config/` and `workspace/`), then adapt it. Everything but
`settings.json` is mounted read-only into the container's `~/.pi/agent`; `settings.json` is read by openjail, which
writes Pi's settings at each start (adding the image's packages). See the Pi section of the main README.

- `models.json`: the `openjail llm` gate (default port 11435) as an OpenAI-compatible provider. `id` is a model name
  from your LLM config (`GET /v1/models` lists them); the gate answers with whatever model is loaded.
  `thinkingFormat: "qwen-chat-template"` sends `chat_template_kwargs.enable_thinking` (Qwen3.x chat templates).
  Costs are 0 so Pi's cost display stays quiet.
- `settings.json`: default model; compaction starts when fewer than `reserveTokens` are free (262144 - 92000 = about
  170K used).
- `extensions/pi-permission-system/config.json`: the global policy (without it openjail uses allow-everything). Here:
  everything allowed, `git push` asks.
- `agents/reviewer.md`: read-only reviewer. `tools:` hides `edit`/`write`; `permission:` limits bash to read-only
  commands (a guardrail against "fixing a small mistake", not a security boundary).
- `agents/implementer.md`: full tools, cannot push.
- `agents/lead.md`: delegates to the implementer and the reviewer (`allowed_subagents`: nested subagents, depth 2 by
  default). Their `permission:` rules still apply under it, and an `ask` reaches your session's UI.
- No `subagents.json` here: openjail then uses foreground subagents by default and keeps the workflow tool's script
  reference in its skill; add one to change that (`/agents` → Settings shows the keys).

Not tested against a real model yet: the scripted tests (`tests/pi/run.sh`) cover loading and permissions only.

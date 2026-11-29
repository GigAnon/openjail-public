// How an agent's Agent calls went: what each call asked for, what its result said, and the child sessions on disk.
// Run inside a Pi jail:  openjail exec node - NAME < tests/pi/diag_nested.mjs
// NAME: the calling agent's session name or its start (`orchestrator`, `orchestrator#1a2b`), or a pi session id.
// Prints no message text beyond each result's status lines (`Agent ID:`, failures, notes).
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

const want = process.argv[2];
if (!want) { console.error("usage: node - NAME < diag_nested.mjs"); process.exit(2); }
const root = join(process.env.HOME, ".pi/agent/sessions");

const sessions = [];
for (const dir of readdirSync(root)) {
  for (const name of readdirSync(join(root, dir))) {
    if (!name.endsWith(".jsonl")) continue;
    const path = join(root, dir, name);
    const entries = readFileSync(path, "utf8").split("\n").filter(Boolean).flatMap((line) => {
      try { return [JSON.parse(line)]; } catch { return []; }
    });
    const header = entries[0] ?? {};
    const title = entries.filter((e) => e.type === "session_info").at(-1)?.name;
    sessions.push({ path, entries, id: header.id, parent: header.parentSession, title, mtime: statSync(path).mtime });
  }
}
const callers = sessions.filter((s) => s.id === want || s.title === want || s.title?.startsWith(want));
if (callers.length === 0) { console.log(`no session named or with id ${want}`); process.exit(1); }

const statusLines = (text) => text.split("\n").filter((l) => /^(Agent ID:|Agent failed|Agent:|Nested agent|Agent completed|Agent started|Agent .* is |Failed to|Nested agent not found|Running nested|Nested subagent call blocked)/.test(l)).slice(0, 4);
const childrenOf = (s) => sessions.filter((c) => c.parent === s.path || c.parent === s.id);
const ending = (s) => {
  const last = s.entries.filter((e) => e.type === "message").at(-1)?.message;
  if (!last) return "no messages";
  const stop = last.stopReason ? ` stopReason=${last.stopReason}` : "";
  const err = last.errorMessage ? ` error=${String(last.errorMessage).slice(0, 120)}` : "";
  return `last=${last.role}${stop}${err}`;
};

for (const s of callers) {
  console.log(`== ${s.title ?? "(no name)"}  id=${s.id}  file=${s.path}  modified=${s.mtime.toISOString()}`);
  const results = new Map();
  for (const e of s.entries) if (e.type === "message" && e.message.role === "toolResult") results.set(e.message.toolCallId, e);
  for (const e of s.entries) {
    if (e.type === "custom" && /subagents|active_agent/.test(e.customType ?? "")) console.log(`   ${e.timestamp ?? ""} custom ${e.customType}`);
    if (e.type !== "message" || e.message.role !== "assistant" || !Array.isArray(e.message.content)) continue;
    for (const c of e.message.content) {
      if (c.type !== "toolCall" || !/^(Agent|get_subagent_result|steer_subagent)$/.test(c.name)) continue;
      const a = c.arguments ?? {};
      const ask = [a.subagent_type && `type=${a.subagent_type}`, a.resume && `resume=${JSON.stringify(a.resume)}`, a.agent_id && `agent_id=${JSON.stringify(a.agent_id)}`, a.run_in_background && "background", a.description && `"${a.description}"`].filter(Boolean).join(" ");
      console.log(`-- ${e.timestamp} ${c.name} ${ask}`);
      const r = results.get(c.id);
      if (!r) { console.log("   (no result in this file)"); continue; }
      const text = (r.message.content ?? []).map((x) => x.text ?? "").join("");
      for (const l of statusLines(text)) console.log(`   ${r.message.isError ? "ERR " : ""}${l}`);
      const d = r.message.details ?? {};
      if (d.agentId || d.childSessionId || d.status) console.log(`   details: agentId=${d.agentId ?? "-"} status=${d.status ?? "-"} childSession=${d.childSessionId ?? "-"}`);
    }
  }
  console.log("   child sessions on disk:");
  for (const c of childrenOf(s)) console.log(`   ${c.title ?? "(no name)"}  id=${c.id}  modified=${c.mtime.toISOString()}  ${ending(c)}`);
}

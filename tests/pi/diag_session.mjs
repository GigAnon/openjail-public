// What a session's pi file holds against what the OpenChamber connector serves for it.
// Run inside a Pi jail:  openjail exec node - SESSION_ID < tests/pi/diag_session.mjs
// SESSION_ID is OpenChamber's (the `?session=ses_…` of its URL). Prints no message text, only shapes and counts.
import { createHash } from "node:crypto";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

const want = process.argv[2];
if (!want) { console.error("usage: node - SESSION_ID < diag_session.mjs"); process.exit(2); }
const root = join(process.env.HOME, ".pi/agent/sessions");
const ocIdFor = (id) => (/^ses_[0-9a-zA-Z]+$/.test(id) && !/^ses_[0-9a-f]{32}$/.test(id) ? id : `ses_${createHash("md5").update(id).digest("hex")}`);
let file;
for (const dir of readdirSync(root)) {
  for (const name of readdirSync(join(root, dir))) {
    if (!name.endsWith(".jsonl")) continue;
    const path = join(root, dir, name);
    const id = name.slice(name.indexOf("_") + 1, -".jsonl".length);
    if (ocIdFor(id) === want || id === want) file = path;
  }
}
if (!file) { console.log(`no pi session file maps to ${want}`); process.exit(1); }
const lines = readFileSync(file, "utf8").split("\n").filter(Boolean);
const entries = lines.map((line, i) => { try { return JSON.parse(line); } catch { return { type: `UNPARSABLE(line ${i + 1})` }; } });
const header = entries[0] ?? {};
console.log(`file: ${file}  (${statSync(file).size} bytes, modified ${statSync(file).mtime.toISOString()})`);
console.log(`header: id=${header.id} parentSession=${header.parentSession ? "yes" : "no"} cwd=${header.cwd}`);
const kinds = {};
for (const e of entries.slice(1)) {
  const k = e.type === "message" ? `message/${e.message?.role}` : e.type === "custom" ? `custom/${e.customType}` : e.type;
  kinds[k] = (kinds[k] ?? 0) + 1;
}
console.log("entries:", JSON.stringify(kinds));
const ids = new Set(entries.map((e) => e.id));
const orphans = entries.slice(1).filter((e) => e.parentId && !ids.has(e.parentId)).length;
const roots = entries.slice(1).filter((e) => e.parentId === null).length;
console.log(`tree: ${roots} root entr${roots === 1 ? "y" : "ies"}, ${orphans} with a missing parent`);
const shape = (m) => (typeof m?.content === "string" ? "string" : Array.isArray(m?.content) ? `[${m.content.map((c) => c?.type).join(",")}]` : typeof m?.content);
for (const e of entries.slice(1).filter((x) => x.type === "message").slice(0, 3)) console.log(`  first messages: ${e.message.role} content=${shape(e.message)}`);
const api = async (path) => (await fetch(`http://127.0.0.1:4096${path}`, { headers: { "x-opencode-directory": header.cwd } })).json();
try {
  const list = await api(`/api/session?directory=${encodeURIComponent(header.cwd)}`);
  const info = list.data?.find((s) => s.id === want);
  console.log(`connector: listed=${!!info} parentID=${info?.parentID ? "yes" : "no"} archived=${info?.time?.archived ? "yes" : "no"}`);
  const v1 = await api(`/session/${want}/message`);
  const roles = {};
  for (const m of Array.isArray(v1) ? v1 : []) roles[m.info.role] = (roles[m.info.role] ?? 0) + 1;
  const parts = {};
  for (const m of Array.isArray(v1) ? v1 : []) for (const p of m.parts) parts[p.type === "tool" ? `tool:${p.state.status}` : p.type] = (parts[p.type === "tool" ? `tool:${p.state.status}` : p.type] ?? 0) + 1;
  console.log(`connector messages: ${JSON.stringify(roles)} parts: ${JSON.stringify(parts)}`);
  const status = await api(`/session/status`);
  console.log(`connector status: ${JSON.stringify(status?.[want] ?? status?.data?.[want] ?? "idle")}`);
} catch (error) {
  console.log(`connector: unreachable (${error.message}) - is the chamber running?`);
}

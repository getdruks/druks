import assert from "node:assert/strict";
import { execFile, spawn } from "node:child_process";
import { once } from "node:events";
import fs from "node:fs/promises";
import { createConnection, createServer } from "node:net";
import os from "node:os";
import path from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath, pathToFileURL } from "node:url";
import { promisify } from "node:util";
import { test } from "node:test";

const sdk = pathToFileURL(process.env.CHAT_TEST_SDK).href;
const bridge = fileURLToPath(new URL("../../druks/chat/bridge.mjs", import.meta.url));
const bootstrap = "data:text/javascript," + encodeURIComponent(
  "import { registerHooks } from 'node:module'; registerHooks({ resolve(name, context, next) {" +
  "return next(name === '/opt/druks-chat/node_modules/@agentclientprotocol/sdk/dist/acp.js' ? " +
  JSON.stringify(sdk) + " : name, context); }});"
);

async function request(port, values, abandon = false) {
  const socket = createConnection({ host: "127.0.0.1", port });
  await once(socket, "connect");
  socket.write(JSON.stringify(values) + "\n");
  if (abandon) {
    socket.destroy();
    return;
  }
  let reply = "";
  for await (const chunk of socket) reply += chunk;
  return JSON.parse(reply);
}

const id = number => `00000000-0000-7000-8000-${String(number).padStart(12, "0")}`;
const message = number => id(100 + number);
const text = value => [{ type: "text", text: value }];

async function until(action, matches) {
  for (let attempt = 0; attempt < 200; attempt++) {
    const result = await action();
    if (matches(result)) return result;
    await delay(25);
  }
  throw new Error("The bridge did not reach the expected state.");
}

test("The bridge streams detached turns, isolates archives, cancels, and reloads sessions", async t => {
  const temporary = await fs.mkdtemp(path.join(os.tmpdir(), "druks-chat-test-"));
  const home = path.join(temporary, "sandbox");
  await fs.mkdir(home);
  const adapter = path.join(temporary, "adapter.mjs");
  await fs.writeFile(adapter, [
    "#!/usr/bin/env node",
    "import { AgentSideConnection, ndJsonStream, PROTOCOL_VERSION, RequestError } from " + JSON.stringify(sdk) + ";",
    "import fs from 'node:fs'; import path from 'node:path';",
    "import { homedir } from 'node:os'; import { randomUUID } from 'node:crypto';",
    "import { Readable, Writable } from 'node:stream';",
    "fs.appendFileSync('spawns.log', process.pid + '\\n');",
    "let sessionId, cwd, release, model, memory = '', spent = 0;",
    // As each real adapter, the fake lists the efforts of its model and refuses another one.
    "const levels = () => model === 'no-effort' ? [] : model === 'claude-sonnet-5' ? ['low', 'medium', 'high'] : ['low', 'medium', 'high', 'xhigh', 'max'];",
    "const configOptions = () => [{id: 'model'}, ...(levels().length ? [{id: 'effort', options: levels().map(value => ({value, name: value}))}] : []), {id: 'fast'}];",
    "const transcript = () => path.join(homedir(), '.claude/projects', cwd.replace(/[^a-zA-Z0-9]/g, '-'), sessionId + '.jsonl');",
    "new AgentSideConnection(client => ({",
    "initialize: async () => ({protocolVersion: PROTOCOL_VERSION, agentCapabilities: {loadSession: true}}),",
    "newSession: async p => { cwd=p.cwd; sessionId=randomUUID();",
    " fs.writeFileSync(path.join(cwd, 'env.json'), JSON.stringify([process.env.FAKE_TOKEN ?? null, 'MCP_DRUKS_TOKEN' in process.env]));",
    " if (p._meta.harness !== 'options') throw Error('meta');",
    " if (p.mcpServers[0].headers[0].value !== 'placeholder') throw Error('token');",
    " fs.writeFileSync(path.join(cwd, 'setup.json'), JSON.stringify(p.mcpServers));",
    " return {sessionId, configOptions: configOptions()}; },",
    "loadSession: async p => { cwd=p.cwd; sessionId=p.sessionId; if (process.env.FAKE_FAIL) throw Error('load');",
    " if (process.env.FAKE_EXIT || !fs.existsSync(transcript())) throw RequestError.resourceNotFound(sessionId);",
    " memory=fs.readFileSync(transcript(), 'utf8');",
    " fs.writeFileSync(path.join(cwd, 'setup.json'), JSON.stringify(p.mcpServers));",
    " await client.sessionUpdate({sessionId,update:{sessionUpdate:'agent_message_chunk',content:{type:'text',text:'replay'}}}); return {configOptions: configOptions()}; },",
    "setSessionMode: async p => { if (p.modeId !== 'bypassPermissions') throw Error('mode'); return {}; },",
    "setSessionConfigOption: async p => { fs.appendFileSync(path.join(cwd, 'config.log'), p.configId + '=' + p.value + '\\n');",
    " if (p.configId === 'model') model = p.value;",
    " if (p.configId === 'effort' && !levels().includes(p.value)) throw RequestError.invalidParams();",
    " return {configOptions: configOptions()}; },",
    "cancel: async () => { release?.(); },",
    "prompt: async p => {",
    " const permission = await client.requestPermission({sessionId,toolCall:{toolCallId:'permission',title:'Read'},options:[{optionId:'no',name:'Deny',kind:'reject_once'},{optionId:'yes',name:'Allow',kind:'allow_once'}]});",
    " if (permission.outcome.optionId !== 'yes') throw Error('permission');",
    " const text = p.prompt.map(block => block.text ?? block.type).join(' ');",
    " if(text==='restarted') await client.sessionUpdate({sessionId,update:{sessionUpdate:'usage_update',used:100,size:200000,cost:{amount:0.5,currency:'USD'}}});",
    // With FAKE_COST_FROM_ZERO the fake counts as Claude's adapter does: from zero in each process.
    " if(text.startsWith('cost')) await client.sessionUpdate({sessionId,update:{sessionUpdate:'usage_update',used:100,size:200000,cost:{amount:process.env.FAKE_COST_FROM_ZERO?spent+=Number(text.slice(5)):memory.split('cost').length,currency:'USD'}}});",
    " if(text==='tokens'){",
    "  const rollout=path.join(homedir(),'.codex/sessions','rollout-'+sessionId+'.jsonl');",
    "  fs.mkdirSync(path.dirname(rollout),{recursive:true});",
    "  let counts=fs.existsSync(rollout)?JSON.parse(fs.readFileSync(rollout,'utf8').trim().split('\\n').at(-1)).payload.info.total_token_usage:{input_tokens:0,cached_input_tokens:0,output_tokens:0};",
    "  if(!fs.existsSync(rollout)) fs.writeFileSync(rollout,JSON.stringify({type:'session_meta',payload:{id:sessionId}})+'\\n');",
    "  for(const request of [{input_tokens:30000,cached_input_tokens:0,output_tokens:300},{input_tokens:30500,cached_input_tokens:30000,output_tokens:200}]){",
    "   counts=Object.fromEntries(Object.entries(request).map(([name,value])=>[name,counts[name]+value]));",
    "   fs.appendFileSync(rollout,JSON.stringify({type:'event_msg',payload:{type:'token_count',info:{total_token_usage:counts}}})+'\\n');",
    "  }",
    "  for(const [name,parent] of [['child',sessionId],['unrelated','another-session']]){",
    "   const child=path.join(path.dirname(rollout),'rollout-'+sessionId+'-'+name+'.jsonl');",
    "   if(!fs.existsSync(child)) fs.writeFileSync(child,[",
    "    {type:'session_meta',payload:{id:sessionId+'-'+name,source:{subagent:{thread_spawn:{parent_thread_id:parent}}}}},",
    "    {type:'turn_context',payload:{model:'gpt-5-mini'}},",
    "    {type:'event_msg',payload:{type:'token_count',info:{total_token_usage:{input_tokens:1200000,cached_input_tokens:200000,output_tokens:100000}}}}",
    "   ].map(event=>JSON.stringify(event)).join('\\n')+'\\n'+ '{\"type\":\"token_count\"');",
    "  }",
    "  await client.sessionUpdate({sessionId,update:{sessionUpdate:'usage_update',used:30700,size:200000}});",
    " }",
    " if(text==='boom') throw Error('boom: usage limit reached');",
    " if(text!=='silent') await client.sessionUpdate({sessionId,update:{sessionUpdate:'agent_message_chunk',content:{type:'text',text:memory+text}}});",
    " if(text==='large'){ const output='x'.repeat(100000);",
    "  await client.sessionUpdate({sessionId,update:{sessionUpdate:'tool_call',toolCallId:'read',title:'Read'}});",
    "  await client.sessionUpdate({sessionId,update:{sessionUpdate:'tool_call_update',toolCallId:'read',status:'completed',rawOutput:[{type:'text',text:output}],content:[{type:'content',content:{type:'text',text:output}}],_meta:{claudeCode:{toolResponse:{type:'text',file:{content:output}}}}}}); }",
    " if(text==='wait'||text==='silent') await new Promise(resolve => { release=resolve; fs.writeFileSync(path.join(cwd,'waiting'),text); });",
    " else await new Promise(resolve => setTimeout(resolve, 100));",
    " memory += text; fs.mkdirSync(path.dirname(transcript()),{recursive:true}); fs.writeFileSync(transcript(),memory);",
    " return {stopReason: text==='wait'||text==='silent'?'cancelled':'end_turn',usage:text==='tokens'?{inputTokens:500,cachedReadTokens:30000,outputTokens:200,totalTokens:30700}:{inputTokens:1000,outputTokens:100,totalTokens:1100}};",
    "}",
    "}), ndJsonStream(Writable.toWeb(process.stdout),Readable.toWeb(process.stdin)));",
  ].join("\n"), { mode: 0o755 });

  const listener = createServer();
  listener.listen(0, "127.0.0.1");
  await once(listener, "listening");
  const port = listener.address().port;
  listener.close();
  await once(listener, "close");
  const processes = [];
  t.after(async () => {
    for (const process of processes) {
      try { globalThis.process.kill(-process.pid, "SIGKILL"); }
      catch (error) { if (error.code !== "ESRCH") throw error; }
    }
    await fs.rm(temporary, { recursive: true, force: true });
  });
  async function launch(directory, version) {
    const child = spawn(process.execPath, ["--import", bootstrap, bridge, String(port), version], {
      detached: true, stdio: ["ignore", "ignore", "pipe"],
      env: { ...process.env, HOME: directory, MCP_DRUKS_TOKEN: "placeholder" },
    });
    processes.push(child);
    child.stderr.on("data", chunk => t.diagnostic(chunk.toString()));
    await until(
      () => request(port, { method: "ping" }).catch(() => ({ ok: false })),
      result => result.ok,
    );
    return child;
  }
  const druks = { name: "druks", url: "https://hooks.example.com/mcp", headers: { Authorization: "${MCP_DRUKS_TOKEN}" } };
  const start = conversation => ({
    method: "start", conversationId: conversation, archivePath: "", setup: "one", harness: "claude", command: [adapter],
    sessionFiles: [path.join(home, ".claude/projects/*/{sessionId}.jsonl"), path.join(home, ".claude/projects/*/{sessionId}")],
    mode: "bypassPermissions", model: "claude-opus-4-7", meta: { harness: "options" }, env: {}, files: {},
    options: { model: "model", effort: "effort", fast: "fast", fastOn: "on" },
    efforts: ["high", "medium", "low"], fastMode: true, mcpServers: [druks],
  });
  const startFromZero = conversation => ({ ...start(conversation), env: { FAKE_COST_FROM_ZERO: "1" }, isCostFromZero: true });
  const status = conversation => request(port, { method: "status", conversationId: conversation });
  const read = (conversation, name) => fs.readFile(path.join(home, "work", "chat", conversation, name), "utf8");
  const spawns = async conversation => (await read(conversation, "spawns.log")).trim().split("\n").length;
  const first = await launch(home, "one");
  const stoppedBeforeStart = await request(port, { method: "cancel", conversationId: id(6), messageId: message(30) });
  assert.deepEqual(stoppedBeforeStart.usage, {});
  await request(port, start(id(7)));
  await request(port, { method: "prompt", conversationId: id(7), messageId: message(31), content: text("silent") });
  await until(() => read(id(7), "waiting").catch(() => ""), value => value === "silent");
  await request(port, { method: "cancel", conversationId: id(7), messageId: message(31) });
  const stoppedBeforeOutput = await until(() => status(id(7)), result => result.status === "cancelled");
  assert.deepEqual(stoppedBeforeOutput.usage, {});
  assert.equal(stoppedBeforeOutput.cost, 0);
  assert.deepEqual(stoppedBeforeOutput.promptUsage, { inputTokens: 1000, outputTokens: 100, totalTokens: 1100 });
  const nextStoppedBeforeStart = await request(port, { method: "cancel", conversationId: id(7), messageId: message(34) });
  assert.deepEqual(nextStoppedBeforeStart.promptUsage, {});
  // The count that an older bridge saved for its last turn ends when the next turn begins.
  const olderState = path.join(home, "work", "chat", id(8), "state.json");
  await fs.mkdir(path.dirname(olderState), { recursive: true });
  await fs.writeFile(olderState, JSON.stringify({ status: "replied", messageId: message(35), tokenCount: 1100 }));
  assert.equal((await status(id(8))).tokenCount, 1100);
  const afterOlderTurn = await request(port, { method: "cancel", conversationId: id(8), messageId: message(36) });
  assert.equal(afterOlderTurn.tokenCount, undefined);
  assert.deepEqual((await request(port, { method: "events", conversationId: id(7), after: 0 })).events, []);
  assert.equal((await request(port, { method: "ping" })).version, "one");
  assert.equal((await request(port, start(id(1)))).ok, true);
  const conversationHeader = { name: "X-Druks-Conversation", value: id(2) };
  const login = path.join(home, ".fake/login.json");
  const linear = { name: "linear", url: "https://mcp.linear.app/mcp", headers: { Authorization: "Bearer ${MCP_DRUKS_TOKEN}" } };
  assert.equal((await request(port, { ...start(id(2)), mcpServers: [{ ...druks, headers: { ...druks.headers, [conversationHeader.name]: conversationHeader.value } }, linear], files: { [login]: '{"token": "${MCP_DRUKS_TOKEN}"}' } })).ok, true);
  const servers = JSON.parse(await read(id(2), "setup.json"));
  assert.deepEqual(servers[0].headers[1], conversationHeader);
  // A registry server's header names its placeholder, and the bridge fills it the same way.
  assert.deepEqual(servers[1], { name: "linear", type: "http", url: linear.url, headers: [{ name: "Authorization", value: "Bearer placeholder" }] });
  // A file names a placeholder variable, and the bridge fills it from the sandbox environment.
  assert.equal(await fs.readFile(login, "utf8"), '{"token": "placeholder"}');
  // An env value names a placeholder the same way, and null removes the variable.
  assert.equal((await request(port, { ...start(id(3)), env: { FAKE_TOKEN: "${MCP_DRUKS_TOKEN}", MCP_DRUKS_TOKEN: null } })).ok, true);
  assert.deepEqual(JSON.parse(await read(id(3), "env.json")), ["placeholder", false]);
  // The new model lists no level above high, so the live adapter runs at high.
  const efforts = ["max", "xhigh", "high", "medium", "low"];
  assert.equal((await request(port, { ...start(id(1)), model: "claude-sonnet-5", efforts, fastMode: false })).ok, true);
  // A model with no effort option gets none.
  assert.equal((await request(port, { ...start(id(1)), model: "no-effort", efforts })).ok, true);
  const settings = await read(id(1), "config.log");
  // The session opens on its model at session/new; the model option only switches it.
  assert.deepEqual(settings.trim().split("\n"), [
    "effort=high", "fast=on", "model=claude-sonnet-5", "effort=high", "fast=off", "model=no-effort", "fast=on",
  ]);

  await request(port, { method: "prompt", conversationId: id(1), messageId: message(1), content: [...text("remember-one"), { type: "image", data: "aGk=", mimeType: "image/png" }] }, true);
  await until(() => request(port, { method: "events", conversationId: id(1), after: 0 }), result => result.events.length > 0);
  const saved = await until(() => status(id(1)), result => result.status === "replied");
  assert.deepEqual(saved.usage, {});

  const codex = {
    ...start(id(5)), harness: "codex", model: "gpt-5.5",
    sessionFiles: [...start(id(5)).sessionFiles, path.join(home, ".codex/sessions/rollout-*{sessionId}.jsonl")],
    tokenFiles: [path.join(home, ".codex/sessions/rollout-*.jsonl")],
  };
  assert.equal((await request(port, codex)).ok, true);
  await request(port, { method: "prompt", conversationId: id(5), messageId: message(25), content: text("tokens") });
  const tokens = await until(() => status(id(5)), result => result.status === "replied");
  assert.deepEqual(tokens.usageBefore, {});
  const parentFile = `.codex/sessions/rollout-${tokens.sessionId}.jsonl`;
  const childFile = `.codex/sessions/rollout-${tokens.sessionId}-child.jsonl`;
  assert.deepEqual(tokens.usage, {
    [parentFile]: { model: "gpt-5.5", tokens: { input_tokens: 60500, cached_input_tokens: 30000, output_tokens: 500 } },
    [childFile]: { model: "gpt-5-mini", tokens: { input_tokens: 1200000, cached_input_tokens: 200000, output_tokens: 100000 } },
  });
  const tokenArchive = path.join(temporary, "token-session.tar.gz");
  await fs.copyFile(tokens.archivePath, tokenArchive);
  const childTokens = { ...tokens.usage[childFile].tokens, input_tokens: 1300000 };
  await fs.appendFile(path.join(home, childFile), "\n" + JSON.stringify({
    type: "event_msg", payload: { type: "token_count", info: { total_token_usage: childTokens } },
  }) + "\n");
  await request(port, { method: "prompt", conversationId: id(5), messageId: message(27), content: text("tokens") });
  const nextTurn = await until(() => status(id(5)), result => result.status === "replied");
  assert.deepEqual(nextTurn.usageBefore, tokens.usage);
  assert.equal(nextTurn.usage[childFile].tokens.input_tokens - nextTurn.usageBefore[childFile].tokens.input_tokens, 100000);

  assert.equal((await request(port, start(id(4)))).ok, true);
  for (const turn of [1, 2]) {
    await request(port, { method: "prompt", conversationId: id(4), messageId: message(20 + turn), content: text(`cost-${turn}`) });
    const cost = await until(() => status(id(4)), result => result.status === "replied");
    assert.equal(cost.costBefore, turn - 1);
    assert.equal(cost.cost, turn);
  }
  const costArchive = path.join(temporary, "cost-session.tar.gz");
  await fs.copyFile((await status(id(4))).archivePath, costArchive);
  assert.equal((await request(port, startFromZero(id(13)))).ok, true);
  await request(port, { method: "prompt", conversationId: id(13), messageId: message(40), content: text("cost-0.10") });
  const zeroArchive = path.join(temporary, "zero-session.tar.gz");
  await fs.copyFile((await until(() => status(id(13)), result => result.status === "replied")).archivePath, zeroArchive);
  // An adapter that counts from zero in each new process starts the turn after a changed setup
  // from zero, also when that turn costs more than the chat before it.
  assert.equal((await request(port, startFromZero(id(14)))).ok, true);
  await request(port, { method: "prompt", conversationId: id(14), messageId: message(41), content: text("cost-0.10") });
  await until(() => status(id(14)), result => result.status === "replied");
  assert.equal((await request(port, { ...startFromZero(id(14)), setup: "two" })).ok, true);
  assert.equal(await spawns(id(14)), 2);
  await request(port, { method: "prompt", conversationId: id(14), messageId: message(42), content: text("cost-0.35") });
  const reopenedCost = await until(() => status(id(14)), result => result.messageId === message(42) && result.status === "replied");
  assert.equal(reopenedCost.costBefore, 0);
  assert.equal(reopenedCost.cost, 0.35);

  // A changed setup opens the same session in a new adapter with the current servers.
  assert.equal((await request(port, { ...start(id(1)), setup: "two", mcpServers: [druks, linear] })).ok, true);
  assert.equal(await spawns(id(1)), 2);
  assert.equal(JSON.parse(await read(id(1), "setup.json"))[1].name, "linear");
  // The same setup with another model keeps the adapter.
  assert.equal((await request(port, { ...start(id(1)), setup: "two", mcpServers: [druks, linear], model: "claude-opus-4-7" })).ok, true);
  assert.equal(await spawns(id(1)), 2);
  await request(port, { method: "prompt", conversationId: id(1), messageId: message(9), content: text("after-reload") });
  await until(() => status(id(1)), result => result.status === "replied");
  const reloaded = (await request(port, { method: "events", conversationId: id(1), after: 0 })).events;
  // The reloaded session remembers the first turn, and its replay reaches no event.
  assert.deepEqual(reloaded.map(event => event.notification.update.content.text), ["remember-one imageafter-reload"]);
  await request(port, { method: "prompt", conversationId: id(2), messageId: message(2), content: text("private-two") });
  await until(() => status(id(2)), result => result.status === "replied");
  await request(port, { method: "prompt", conversationId: id(2), messageId: message(10), content: text("large") });
  await until(() => status(id(2)), result => result.status === "replied");
  // A large tool result reaches Druks shortened, with its full length.
  const result = (await request(port, { method: "events", conversationId: id(2), after: 0 })).events
    .map(event => event.notification.update).find(update => update.sessionUpdate === "tool_call_update");
  const shortened = `${"x".repeat(16384)}\n[Shortened: 100000 characters in total]`;
  assert.deepEqual(result.rawOutput, [{ type: "text", text: shortened }]);
  assert.equal(result.content[0].content.text, shortened);
  assert.equal(result._meta.claudeCode.toolResponse.file.content, shortened);
  await request(port, { method: "prompt", conversationId: id(2), messageId: message(7), content: text("wait"), timeout: 0.2 });
  await until(() => status(id(2)), result => result.status === "interrupted");
  // A CLI error interrupts the turn and keeps its text, so the backend can tell a usage limit.
  await request(port, { method: "prompt", conversationId: id(2), messageId: message(8), content: text("boom") });
  assert.match((await until(() => status(id(2)), result => result.status === "interrupted")).error, /usage limit reached/);

  await request(port, { method: "prompt", conversationId: id(1), messageId: message(3), content: text("wait") });
  await until(() => status(id(1)), result => result.status === "running");
  assert.equal((await request(port, { method: "prompt", conversationId: id(1), messageId: message(4), content: text("duplicate") })).ok, false);
  // A running turn refuses a changed setup and keeps its bridge through a retire.
  assert.equal((await request(port, { ...start(id(1)), setup: "three" })).ok, false);
  assert.equal((await request(port, { method: "retire" })).busy, true);
  assert.equal((await status(id(1))).status, "running");
  await until(() => request(port, { method: "events", conversationId: id(1), after: 0 }), result => result.events.some(event => event.messageId === message(3)));
  assert.equal((await request(port, { method: "events", conversationId: id(1), after: 0 })).events.some(event => event.messageId === message(1)), false);
  await request(port, { method: "cancel", conversationId: id(1), messageId: message(3) });
  assert.equal((await until(() => status(id(1)), result => result.status === "cancelled")).stopReason, "cancelled");
  const partial = await request(port, { method: "events", conversationId: id(1), after: 0 });
  assert.match(partial.events.find(event => event.messageId === message(3)).notification.update.content.text, /wait/);
  assert.equal((await request(port, { method: "prompt", conversationId: id(1), messageId: message(3), content: text("again") })).status, "cancelled");

  await request(port, { method: "cancel", conversationId: id(1), messageId: message(4) });
  assert.equal((await request(port, { method: "prompt", conversationId: id(1), messageId: message(4), content: text("never send") })).status, "cancelled");
  assert.equal((await request(port, { method: "events", conversationId: id(1), after: 0 })).events.some(event => event.messageId === message(4)), false);

  const archive = path.join(temporary, "session.tar.gz");
  await fs.copyFile(saved.archivePath, archive);
  // An idle bridge exits after it answers a retire.
  assert.equal((await request(port, { method: "retire" })).busy, false);
  await once(first, "exit");
  // A new sandbox has the same home path, so the archived paths land where the adapter reads them.
  await fs.rm(home, { recursive: true, force: true });
  await fs.mkdir(home);
  const second = await launch(home, "two");
  assert.equal((await request(port, { method: "ping" })).version, "two");
  // An archive from before turn costs has no cost in its session.json.
  const legacy = path.join(temporary, "legacy");
  await fs.mkdir(legacy);
  const execute = promisify(execFile);
  await execute("tar", ["-xzf", tokenArchive, "-C", legacy]);
  const { cost: _, ...legacySession } = JSON.parse(await fs.readFile(path.join(legacy, "session.json"), "utf8"));
  await fs.writeFile(path.join(legacy, "session.json"), JSON.stringify(legacySession));
  await execute("tar", ["-czf", tokenArchive, "-C", legacy, "session.json", "files"]);
  assert.equal((await request(port, { ...codex, archivePath: tokenArchive })).ok, true);
  await request(port, { method: "prompt", conversationId: id(5), messageId: message(26), content: text("tokens") });
  const restoredTokens = await until(() => status(id(5)), result => result.status === "replied");
  assert.equal(restoredTokens.cost, 0);
  assert.equal(restoredTokens.costBefore, 0);
  assert.deepEqual(restoredTokens.usageBefore, tokens.usage);
  assert.deepEqual(restoredTokens.usage, {
    ...tokens.usage,
    [parentFile]: { model: "gpt-5.5", tokens: { input_tokens: 121000, cached_input_tokens: 60000, output_tokens: 1000 } },
  });
  assert.equal((await request(port, { ...start(id(4)), archivePath: costArchive })).ok, true);
  await request(port, { method: "prompt", conversationId: id(4), messageId: message(23), content: text("cost-3") });
  const restoredCost = await until(() => status(id(4)), result => result.status === "replied");
  assert.equal(restoredCost.costBefore, 2);
  assert.equal(restoredCost.cost, 3);
  await request(port, { method: "prompt", conversationId: id(4), messageId: message(24), content: text("restarted") });
  const restartedCost = await until(() => status(id(4)), result => result.messageId === message(24) && result.status === "replied");
  assert.equal(restartedCost.costBefore, 0);
  assert.equal(restartedCost.cost, 0.5);
  // The same adapter in a new box starts the turn after the restore from zero, also when that
  // turn costs more than the chat before it.
  assert.equal((await request(port, { ...startFromZero(id(13)), archivePath: zeroArchive })).ok, true);
  await request(port, { method: "prompt", conversationId: id(13), messageId: message(43), content: text("cost-0.35") });
  const restoredFromZero = await until(() => status(id(13)), result => result.messageId === message(43) && result.status === "replied");
  assert.equal(restoredFromZero.costBefore, 0);
  assert.equal(restoredFromZero.cost, 0.35);
  assert.equal((await request(port, { ...start(id(1)), archivePath: archive })).ok, true);
  assert.equal((await request(port, { method: "events", conversationId: id(1), after: 0 })).events.length, 0);
  await request(port, { method: "prompt", conversationId: id(1), messageId: message(5), content: text("continue") });
  await until(() => status(id(1)), result => result.status === "replied");
  const events = (await request(port, { method: "events", conversationId: id(1), after: 0 })).events;
  assert.match(events[0].notification.update.content.text, /remember-one image/);
  assert.doesNotMatch(events[0].notification.update.content.text, /private-two|replay/);
  assert.equal((await status(id(2))).status, "missing");
  // An archive from another harness stays unread: the conversation opens a fresh session.
  assert.equal((await request(port, { ...start(id(3)), archivePath: archive, harness: "other" })).ok, true);
  await request(port, { method: "prompt", conversationId: id(3), messageId: message(8), content: text("fresh") });
  await until(() => status(id(3)), result => result.status === "replied");
  const fresh = (await request(port, { method: "events", conversationId: id(3), after: 0 })).events;
  assert.equal(fresh[0].notification.update.content.text, "fresh");
  // A load failure fails the start. A session whose files are there keeps its id, even on "not
  // found"; a session whose files are gone loses it, whatever the error.
  const lost = path.join(temporary, "lost");
  await fs.mkdir(path.join(lost, "files"), { recursive: true });
  await fs.writeFile(path.join(lost, "session.json"), JSON.stringify({ sessionId: id(99), harness: "claude", cost: 0 }));
  const lostArchive = path.join(temporary, "lost-session.tar.gz");
  await execute("tar", ["-czf", lostArchive, "-C", lost, "session.json", "files"]);
  for (const [conversation, archivePath, env, sessionId] of [[id(9), archive, { FAKE_EXIT: "1" }, saved.sessionId], [id(10), lostArchive, { FAKE_FAIL: "1" }, ""]]) {
    assert.equal((await request(port, { ...start(conversation), archivePath, env })).ok, false);
    assert.equal((await status(conversation)).sessionId, sessionId);
  }

  // A conversation that moves to another harness on the same setup gets the adapter of that
  // harness and a fresh session, whose cost starts from zero, in the running bridge and in a new one.
  assert.equal((await request(port, start(id(12)))).ok, true);
  await request(port, { method: "prompt", conversationId: id(12), messageId: message(31), content: text("cost-claude") });
  const claudeTurn = await until(() => status(id(12)), result => result.messageId === message(31) && result.status === "replied");
  assert.equal((await request(port, { ...start(id(12)), harness: "opencode" })).ok, true);
  assert.equal(await spawns(id(12)), 2);
  await request(port, { method: "prompt", conversationId: id(12), messageId: message(32), content: text("cost-opencode") });
  const opencodeTurn = await until(() => status(id(12)), result => result.messageId === message(32) && result.status === "replied");
  assert.notEqual(opencodeTurn.sessionId, claudeTurn.sessionId);
  assert.equal(opencodeTurn.costBefore, 0);

  await request(port, { method: "prompt", conversationId: id(1), messageId: message(6), content: text("wait") });
  await request(port, { method: "cancel", conversationId: id(1), messageId: message(5) });
  assert.equal((await status(id(1))).status, "running");
  assert.equal((await status(id(1))).stopReason, "");
  process.kill(-second.pid, "SIGKILL");
  await once(second, "exit");
  await launch(home, "two");
  assert.equal((await status(id(1))).status, "interrupted");
  // The new bridge does not load the OpenCode session in Claude's adapter.
  assert.equal((await request(port, start(id(12)))).ok, true);
  assert.notEqual((await status(id(12))).sessionId, opencodeTurn.sessionId);
  // A session whose files left the sandbox fails the start and loses its id, so the next start
  // restores the archive and the agent keeps its memory.
  const sessionFiles = start(id(1)).sessionFiles.map(pattern => pattern.replaceAll("{sessionId}", saved.sessionId));
  for (const file of await Array.fromAsync(fs.glob(sessionFiles))) await fs.rm(file, { recursive: true });
  assert.equal((await request(port, start(id(1)))).ok, false);
  assert.equal((await status(id(1))).sessionId, "");
  assert.equal((await request(port, { ...start(id(1)), archivePath: archive })).sessionId, saved.sessionId);
  await request(port, { method: "prompt", conversationId: id(1), messageId: message(7), content: text("recall") });
  await until(() => status(id(1)), result => result.messageId === message(7) && result.status === "replied");
  const recalled = (await request(port, { method: "events", conversationId: id(1), after: 0 })).events;
  assert.match(recalled.at(-1).notification.update.content.text, /remember-one image.*recall/);
});

import { spawn, execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import fs from "node:fs";
import { createServer } from "node:net";
import { homedir } from "node:os";
import path from "node:path";
import { createInterface } from "node:readline";
import { Readable, Writable } from "node:stream";
import { promisify } from "node:util";
import { ClientSideConnection, ndJsonStream, PROTOCOL_VERSION } from "/opt/druks-chat/node_modules/@agentclientprotocol/sdk/dist/acp.js";

const execute = promisify(execFile);
const home = homedir();
const root = path.join(home, "work", "chat");
const sessions = new Map();
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

function conversationRoot(id) {
  if (!uuid.test(id)) throw new Error("Invalid conversation ID.");
  return path.join(root, id);
}

function readState(directory) {
  const state = { status: "missing", sequence: 0, messageId: "", sessionId: "", harness: "", sessionFiles: [], tokenFiles: [], epoch: randomUUID(), archivePath: "", error: "", cost: 0, costBefore: 0, promptUsage: {}, usage: {}, usageBefore: {} };
  const filename = path.join(directory, "state.json");
  // The bridge of an older Druks saved a state without the newer fields.
  if (fs.existsSync(filename)) Object.assign(state, JSON.parse(fs.readFileSync(filename, "utf8")));
  return state;
}

function readSession(directory) {
  const session = { sessionId: "", harness: "", cost: 0 };
  // The archive of an older Druks saved a session without the newer fields.
  Object.assign(session, JSON.parse(fs.readFileSync(path.join(directory, "session.json"), "utf8")));
  return session;
}

// An adapter can repeat a whole file in rawOutput, content and _meta of a tool call.
// Postgres and the Chat page need only the start of each string.
const toolResultLimit = 16384;

function shorten(_, value) {
  if (typeof value === "string" && value.length > toolResultLimit) return `${value.slice(0, toolResultLimit)}\n[Shortened: ${value.length} characters in total]`;
  return value;
}

// Druks never sees a secret. The box holds its placeholder in an environment variable, and a
// file refers to it as ${NAME}, the way a shell string would.
function fillPlaceholders(content) {
  return content.replace(/\$\{(\w+)\}/g, (_, name) => {
    if (!(name in process.env)) throw new Error(`The sandbox environment lacks ${name}.`);
    return process.env[name];
  });
}

function readEvents(filename) {
  if (!fs.existsSync(filename)) return [];
  return fs.readFileSync(filename, "utf8").split("\n").filter(Boolean).map(line => JSON.parse(line));
}

class Conversation {
  constructor(id) {
    this.root = conversationRoot(id);
    this.state = readState(this.root);
    this.usageFiles = new Map();
    // Only the current turn's events: Postgres holds every finished turn.
    this.eventsFile = path.join(this.root, "turn.ndjson");
    this.events = readEvents(this.eventsFile);
    this.connection = undefined;
    this.child = undefined;
    this.setup = undefined;
    this.starting = undefined;
    fs.mkdirSync(this.root, { recursive: true });
  }

  save() {
    const filename = path.join(this.root, "state.json");
    fs.writeFileSync(filename + ".tmp", JSON.stringify(this.state), { mode: 0o600 });
    fs.renameSync(filename + ".tmp", filename);
  }

  append(notification) {
    const update = notification.update;
    if (update.sessionUpdate === "usage_update" && update.cost?.currency === "USD") {
      // A smaller total shows a restart that the start request's isCostFromZero did not cover.
      if (update.cost.amount < this.state.costBefore) this.state.costBefore = 0;
      this.state.cost = update.cost.amount;
    }
    if (update.sessionUpdate === "tool_call" || update.sessionUpdate === "tool_call_update") {
      notification.update = JSON.parse(JSON.stringify(update, shorten));
    }
    const event = {
      sequence: ++this.state.sequence,
      messageId: this.state.messageId,
      epoch: this.state.epoch,
      notification,
    };
    fs.appendFileSync(this.eventsFile, JSON.stringify(event) + "\n", { mode: 0o600 });
    this.events.push(event);
    this.save();
  }

  beginTurn(messageId, status, stopReason) {
    const usageBefore = Object.keys(this.state.usage).length ? this.state.usage : this.readUsage();
    Object.assign(this.state, { messageId, status, stopReason, archivePath: "", error: "", costBefore: this.state.cost, promptUsage: {}, usage: {}, usageBefore });
    // A bridge of an older Druks saved the number of the tokens of its last turn. The number belongs to that turn.
    delete this.state.tokenCount;
    this.events = [];
    fs.writeFileSync(this.eventsFile, "", { mode: 0o600 });
    this.save();
  }

  readUsage() {
    const usage = {};
    for (const file of fs.globSync(this.state.tokenFiles)) {
      const { mtimeMs, size } = fs.statSync(file);
      const version = `${mtimeMs}:${size}:${this.state.sessionId}:${this.state.model}`;
      // A session file can be large, so the bridge reads it again only after it changed.
      if (this.usageFiles.get(file)?.version !== version) {
        let belongs = false;
        let model = this.state.model;
        let tokens;
        for (const line of fs.readFileSync(file, "utf8").split("\n")) {
          let event;
          try { event = JSON.parse(line); }
          catch { continue; }
          if (event.type === "session_meta") {
            belongs = event.payload.id === this.state.sessionId
              || event.payload.source?.subagent?.thread_spawn?.parent_thread_id === this.state.sessionId;
            if (!belongs) break;
          } else if (event.type === "turn_context") {
            model = event.payload.model;
          } else if (event.payload?.type === "token_count" && event.payload.info?.total_token_usage) {
            tokens = event.payload.info.total_token_usage;
          }
        }
        this.usageFiles.set(file, { version, tokens: belongs && tokens ? { model, tokens } : undefined });
      }
      const { tokens } = this.usageFiles.get(file);
      if (tokens) usage[path.relative(home, file)] = tokens;
    }
    return usage;
  }

  async configure(connection, request, configOptions) {
    const sessionId = this.state.sessionId;
    await connection.setSessionMode({ sessionId, modeId: request.mode });
    // The session opened on its model through the harness's session setup. The model
    // option takes only the models the CLI lists, so it switches a live session and no more.
    if (request.model !== this.state.model) {
      ({ configOptions } = await connection.setSessionConfigOption({ sessionId, configId: request.options.model, value: request.model }));
      this.state.model = request.model;
    }
    this.configOptions = configOptions;
    // The adapter offers effort and fast mode only for models that support them.
    const offered = new Set(configOptions.map(option => option.id));
    // An adapter refuses an effort that its option does not list, so the session runs at
    // the highest listed level at or below the configured one.
    const listed = new Set(configOptions.find(option => option.id === request.options.effort)?.options.map(option => option.value));
    const effort = request.efforts.find(level => listed.has(level));
    if (effort) {
      await connection.setSessionConfigOption({ sessionId, configId: request.options.effort, value: effort });
    }
    // Each adapter has its own value that turns fast mode on, and all take "off".
    if (offered.has(request.options.fast)) {
      await connection.setSessionConfigOption({ sessionId, configId: request.options.fast, value: request.fastMode ? request.options.fastOn : "off" });
    }
  }

  async start(request) {
    if (this.starting) await this.starting;
    if (this.connection && request.setup === this.setup && request.harness === this.state.harness) {
      await this.configure(this.connection, request, this.configOptions);
      return this.state;
    }
    if (this.connection) {
      if (this.state.status === "running") throw new Error("A turn is already running.");
      // The adapter's own session fingerprint ignores the system prompt, so changed
      // instructions take a new adapter process. That one path serves every harness,
      // and a changed harness takes the adapter of the new one.
      this.child.kill();
      this.connection = undefined;
    }
    this.starting = this.open(request);
    try {
      await this.starting;
      return this.state;
    } finally {
      this.starting = undefined;
    }
  }

  async open(request) {
    // An adapter cannot load the session of another harness, and the new session counts its cost from zero.
    if (this.state.harness !== request.harness) {
      this.state.sessionId = "";
      this.state.cost = 0;
    }
    if (!this.state.sessionId && request.archivePath) {
      const restored = path.join(this.root, "restored");
      fs.mkdirSync(restored, { recursive: true });
      await execute("tar", ["-xzf", request.archivePath, "-C", restored]);
      const saved = readSession(restored);
      // A conversation that moved to another harness starts a fresh session; Postgres keeps its messages.
      if (saved.harness === request.harness) {
        this.state.sessionId = saved.sessionId;
        this.state.cost = saved.cost;
        fs.cpSync(path.join(restored, "files"), home, { recursive: true });
      }
    }
    for (const [filename, content] of Object.entries(request.files)) {
      fs.mkdirSync(path.dirname(filename), { recursive: true });
      fs.writeFileSync(filename, fillPlaceholders(content), { mode: 0o600 });
    }
    const [command, ...args] = request.command;
    // An env value refers to a placeholder the same way, and null removes the variable.
    const env = { ...process.env };
    for (const [name, value] of Object.entries(request.env)) {
      if (value === null) delete env[name];
      else env[name] = fillPlaceholders(value);
    }
    const child = spawn(command, args, { cwd: this.root, env, stdio: ["pipe", "pipe", "pipe"] });
    child.stderr.pipe(fs.createWriteStream(path.join(this.root, "adapter.log"), { flags: "a", mode: 0o600 }));
    const connection = new ClientSideConnection(() => ({
      sessionUpdate: async notification => {
        // session/load replays history that Postgres already holds.
        if (this.state.status === "running") this.append(notification);
      },
      requestPermission: async request => {
        const option = request.options.find(option => option.kind === "allow_once")
          ?? request.options.find(option => option.kind === "allow_always");
        if (!option) throw new Error("The adapter supplied no allow option.");
        return { outcome: { outcome: "selected", optionId: option.optionId } };
      },
    }), ndJsonStream(Writable.toWeb(child.stdin), Readable.toWeb(child.stdout)));
    const stopped = () => {
      if (this.connection === connection) {
        this.connection = undefined;
        if (this.state.status === "running") {
          this.state.status = this.state.stopReason === "cancelled" ? "cancelled" : "interrupted";
          this.state.usage = this.readUsage();
          this.save();
        }
      }
    };
    child.once("error", stopped);
    child.once("close", stopped);
    try {
      await connection.initialize({ protocolVersion: PROTOCOL_VERSION, clientInfo: { name: "druks-chat", version: "1" }, clientCapabilities: {} });
      const setup = {
        cwd: this.root,
        mcpServers: request.mcpServers.map(server => ({
          name: server.name,
          type: "http",
          url: server.url,
          headers: Object.entries(server.headers).map(([name, value]) => ({ name, value: fillPlaceholders(value) })),
        })),
        _meta: request.meta,
      };
      const session = this.state.sessionId
        ? await connection.loadSession({ ...setup, sessionId: this.state.sessionId }).catch(error => {
          // A session with none of its files here cannot load, whatever the adapter answers.
          // One whose files are here keeps its id: Claude's adapter also answers "not found"
          // when its CLI exits early. The next attempt has no id: Druks uploads the archive
          // and the bridge restores it, or opens a new session.
          const files = request.sessionFiles.map(pattern => pattern.replaceAll("{sessionId}", this.state.sessionId));
          if (!fs.globSync(files).length) this.state.sessionId = "";
          throw error;
        })
        : await connection.newSession(setup);
      this.state.sessionId ||= session.sessionId;
      if (request.isCostFromZero) this.state.cost = 0;
      this.state.harness = request.harness;
      this.state.model = request.model;
      await this.configure(connection, request, session.configOptions ?? []);
      this.connection = connection;
      this.child = child;
      this.setup = request.setup;
      this.state.sessionFiles = request.sessionFiles;
      this.state.tokenFiles = request.tokenFiles ?? [];
      this.state.status = "idle";
      this.save();
    } catch (error) {
      child.kill();
      throw error;
    }
  }

  async archive() {
    const directory = path.join(this.root, "archive");
    const files = path.join(directory, "files");
    fs.rmSync(directory, { recursive: true, force: true });
    fs.mkdirSync(files, { recursive: true });
    const patterns = this.state.sessionFiles.map(pattern => pattern.replaceAll("{sessionId}", this.state.sessionId));
    const matched = fs.globSync(patterns);
    if (matched.length === 0) throw new Error("The session files are missing.");
    const tokenFiles = Object.keys(this.readUsage()).map(file => path.join(home, file));
    for (const file of new Set([...matched, ...tokenFiles])) fs.cpSync(file, path.join(files, path.relative(home, file)), { recursive: true });
    fs.writeFileSync(path.join(directory, "session.json"), JSON.stringify({ sessionId: this.state.sessionId, harness: this.state.harness, cost: this.state.cost }));
    const archivePath = path.join(this.root, "session.tar.gz");
    await execute("tar", ["-czf", archivePath + ".tmp", "-C", directory, "session.json", "files"]);
    fs.renameSync(archivePath + ".tmp", archivePath);
    this.state.archivePath = archivePath;
  }

  async prompt(request) {
    if (request.messageId === this.state.messageId && this.state.status === "cancelled") return this.state;
    if (!this.connection) throw new Error("Start the conversation before a prompt.");
    if (this.state.status === "running") throw new Error("A turn is already running.");
    if (request.messageId === this.state.messageId) throw new Error("The bridge already accepted this message.");
    this.beginTurn(request.messageId, "running", "");
    const connection = this.connection;
    // The detached process owns the turn, not the requesting SSH channel.
    void (async () => {
      let timedOut = false;
      // Past its time limit the turn stops, and Druks saves no reply for it.
      const timer = request.timeout && setTimeout(() => {
        timedOut = true;
        connection.cancel({ sessionId: this.state.sessionId }).catch(console.error);
      }, request.timeout * 1000);
      try {
        const result = await connection.prompt({ sessionId: this.state.sessionId, prompt: request.content });
        await this.archive();
        this.state.stopReason = result.stopReason;
        // Codex's adapter counts only the last request, so Codex's tokens come from its
        // session files. The other harnesses have no such files: their tokens are the adapter's.
        // A turn that ends in an error returns no usage, so it keeps its cost with no tokens.
        this.state.promptUsage = result.usage ?? {};
        if (timedOut) this.state.status = "interrupted";
        else this.state.status = this.state.stopReason === "cancelled" ? "cancelled" : "replied";
      } catch (error) {
        console.error(error);
        this.state.status = this.state.stopReason === "cancelled" ? "cancelled" : "interrupted";
        // Keep the CLI's error text with the interrupted status, so the backend can tell a
        // usage or rate limit from other stops and say so in the person's channel. The ACP
        // RequestError carries the adapter's own words in data.details; message is generic.
        this.state.error = String(error?.data?.details ?? error?.message ?? error);
      } finally {
        clearTimeout(timer);
        this.state.usage = this.readUsage();
        this.save();
      }
    })();
    return this.state;
  }

  eventsAfter(sequence) {
    return this.events.filter(event => event.sequence > sequence).slice(0, 128);
  }
}

function hasRunningTurn() {
  return [...sessions.values()].some(conversation => conversation.state.status === "running");
}

function exitWhenIdle() {
  if (hasRunningTurn()) return;
  // Idle adapters end with their bridge; the next bridge loads their sessions again.
  for (const conversation of sessions.values()) conversation.child?.kill();
  process.exit();
}

async function handle(request, socket) {
  // Druks launches the bridge with its program's hash and retires a bridge that echoes another.
  if (request.method === "ping") return { version: process.argv[3] };
  if (request.method === "retire") {
    const busy = hasRunningTurn();
    // The answer goes out first. A turn that began meanwhile keeps this bridge until the next retire.
    if (!busy) socket.once("close", exitWhenIdle);
    return { busy };
  }
  const directory = conversationRoot(request.conversationId);
  let conversation = sessions.get(request.conversationId);
  if (!conversation) {
    if (request.method === "status") return readState(directory);
    conversation = new Conversation(request.conversationId);
    sessions.set(request.conversationId, conversation);
  }
  switch (request.method) {
    case "start": return conversation.start(request);
    case "status": return conversation.state;
    case "prompt": return conversation.prompt(request);
    case "events": return { events: conversation.eventsAfter(request.after) };
    case "cancel":
      if (request.messageId !== conversation.state.messageId) {
        // Druks marked the message delivered, but its prompt never reached the bridge.
        if (conversation.state.status === "running") throw new Error("Another turn is running.");
        conversation.beginTurn(request.messageId, "cancelled", "cancelled");
      } else if (conversation.state.status === "running") {
        conversation.state.stopReason = "cancelled";
        conversation.save();
        await conversation.connection.cancel({ sessionId: conversation.state.sessionId });
      }
      return conversation.state;
    default: throw new Error("Unknown bridge method.");
  }
}

const server = createServer(socket => {
  socket.on("error", () => socket.destroy());
  const lines = createInterface({ input: socket });
  lines.once("line", line => {
    lines.close();
    Promise.resolve().then(() => handle(JSON.parse(line), socket))
      .then(result => socket.end(JSON.stringify({ ok: true, ...result }) + "\n"))
      .catch(error => {
        console.error(error);
        socket.end(JSON.stringify({ ok: false, error: "The bridge request failed. Read chat-bridge.log in the sandbox." }) + "\n");
      });
  });
});

// Bind first so a second launcher cannot change the active process's state.
server.listen(Number(process.argv[2]), "127.0.0.1", () => {
  fs.mkdirSync(root, { recursive: true });
  for (const entry of fs.readdirSync(root, { withFileTypes: true })) {
    if (entry.isDirectory() && uuid.test(entry.name)) {
      const conversation = new Conversation(entry.name);
      if (conversation.state.status === "running") {
        conversation.state.status = conversation.state.stopReason === "cancelled" ? "cancelled" : "interrupted";
        conversation.state.usage = conversation.readUsage();
        conversation.save();
      }
      sessions.set(entry.name, conversation);
    }
  }
});

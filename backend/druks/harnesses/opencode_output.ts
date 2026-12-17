// Druks' result tool for OpenCode: a message of OpenCode 2 takes no output schema, so the
// call's contract rides as the input of this tool. OpenCode loads this file from the run
// directory, outside every node_modules, so it imports nothing from OpenCode.
//
// A session goes idle before its subagent ends, and the subagent's end wakes it again. So
// the wrapper waits for DRUKS_DONE_PATH, which the idle hook writes when the call's own
// session ends with no subagent left: with a result, or after the reminders.
import { existsSync, readFileSync, writeFileSync } from "node:fs";

const schemaPath = process.env.DRUKS_SCHEMA_PATH;
const resultPath = process.env.DRUKS_RESULT_PATH;
const donePath = process.env.DRUKS_DONE_PATH;
const maxReminders = 2;
const reminders = new Map();

export default {
  id: "druks-output",
  async setup(ctx) {
    const isSubagent = async (sessionID) => Boolean((await ctx.session.get({ sessionID })).parentID);
    await ctx.tool.transform((editor) => {
      editor.add({
        name: "submit_result",
        description: "Return the final result object for this task. Call it once, when the task is done.",
        input: JSON.parse(readFileSync(schemaPath, "utf8")),
        options: { codemode: false },
        execute: async (input) => {
          writeFileSync(resultPath, JSON.stringify(input));
          return { content: "result recorded" };
        },
      });
    });
    // The result of a subagent would stand for the call's.
    await ctx.session.hook("context", async (event) => {
      if (await isSubagent(event.sessionID)) delete event.tools.submit_result;
    });
    await ctx.session.hook("experimental.idle", async (event) => {
      // Only the session's own subagent wakes it again when it ends.
      const waits = event.background.some(
        (work) => work.kind === "subagent" && work.sessionID === event.sessionID,
      );
      if (waits || (await isSubagent(event.sessionID))) return;
      const sent = reminders.get(event.sessionID) ?? 0;
      if (existsSync(resultPath) || sent >= maxReminders) {
        // The after-agent message starts a new turn of the same session.
        reminders.delete(event.sessionID);
        writeFileSync(donePath, "");
        return;
      }
      reminders.set(event.sessionID, sent + 1);
      await ctx.session.synthetic({
        sessionID: event.sessionID,
        text: "You ended without calling submit_result. Call submit_result now with your final result.",
      });
    });
  },
};

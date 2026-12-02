// Print the wiki's comparison page, made from site/comparison.js:
//   node scripts/make_comparison.js > docs/wiki/Comparison.md
"use strict";
require("../site/comparison.js");
const { checked, questions, autobot, tools } = globalThis.AUTOBOT_COMPARISON;
const sources = (urls) => urls
  .map((url, index) => `[source${urls.length > 1 ? ` ${index + 1}` : ""}](${url})`).join(", ");
const lines = [
  "# Comparison", "",
  `We read the official pages linked below on ${checked}. We didn't test the other tools ourselves. ` +
  "**\"Not found\" means we didn't find it on the pages we read, not that it doesn't exist.** " +
  "Products change, so check their current docs before choosing. If something is wrong or out of " +
  "date, please [open an issue](https://github.com/rupakc/autobot-flow/issues).", "",
  "## What's different", "",
  "On the pages we read, we didn't find another tool that combines all four of these: an editable " +
  "plan made from your goal, a full rehearsal without calling models or tools, rules that ask you " +
  "by default, and no automatic repeats when a change's result is unknown. That doesn't prove " +
  "there isn't one. Some of these tools already have one or more of these features.", "",
  "| Question | autobot-flow 0.9.0 |", "|---|---|",
  ...Object.entries(questions).map(([key, question]) => `| ${question} | ${autobot[key]} |`), "",
  "## When another tool may be a better choice", "",
  "autobot-flow is new, and only the Claude Code command connection has been tested against a real provider. It has MCP " +
  "tools, tested only with a fake connection and a local test server, not with any third-party " +
  "server. It has document search, tested only with made-up documents and stand-in embedders. It has a sandbox for command and code tools, which is a resource and accident guard, not a security boundary. It can run as a service and in a container (the Kubernetes example is not tested on a live cluster), but it has no cloud-specific templates yet. If you need that today, or " +
  "workflows that run across several servers, another tool may suit you better.", "",
];
for (const tool of tools) {
  lines.push(`## ${tool.name}`, "", `Version or source: ${tool.version}`, "",
    "| Question | What we found |", "|---|---|");
  for (const [key, question] of Object.entries(questions)) {
    const [text, urls] = tool[key];
    lines.push(`| ${question} | ${text} (${sources(urls)}) |`);
  }
  lines.push("", `**What it offers that autobot-flow doesn't yet:** ${tool.stronger} ` +
    `(${sources(tool.strongerLinks)})`, "");
}
process.stdout.write(lines.join("\n"));

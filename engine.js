// Small browser copies of autobot-flow's rules, plan checks and step order.
// tests/unit/site checks them against the Python code, using the cases in cases.json.
(function (root) {
  "use strict";

  const LABELS = {
    "supervised": { low: "ask", high: "ask" },
    "semi-autonomous": { low: "run", high: "ask" },
    "fully-autonomous": { low: "run", high: "run" },
  };

  // The demo supports * in names. The Python version also supports ? and [abc].
  function nameMatches(pattern, name) {
    const escaped = pattern.replace(/[.+?^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*");
    return new RegExp("^" + escaped + "$").test(name);
  }

  // "when" values in the demo are text, numbers or true/false.
  function ruleMatches(rule, action, args) {
    return nameMatches(rule.action, action) &&
      Object.entries(rule.when || {}).every(
        ([key, value]) => Object.hasOwn(args, key) && args[key] === value);
  }

  // Deny, then ask, then allow. With no matching rule, ask.
  function decide({ label, rules, action, effect, risk, args = {} }) {
    const matching = rules.filter((rule) => ruleMatches(rule, action, args));
    const effects = new Set(matching.map((rule) => rule.effect || "allow"));
    if (effects.has("deny")) return { outcome: "block", reason: "a rule denies it" };
    if (effects.has("ask")) return { outcome: "ask", reason: "a rule requires approval" };
    if (!matching.length) return { outcome: "ask", reason: "no rule covers it" };
    if (effect === "read") return { outcome: "allow", reason: "a rule allows this read" };
    const approvals = new Set(matching.map((rule) => rule.approval || "label"));
    if (approvals.has("always")) {
      return { outcome: "ask", reason: "a rule always requires approval" };
    }
    if (approvals.size === 1 && approvals.has("never")) {
      return { outcome: "allow", reason: "a rule allows it without approval" };
    }
    const risks = new Set(matching.map((rule) => rule.risk).filter(Boolean));
    const level = risks.has("high") ? "high" : risks.has("low") ? "low" : risk;
    if (LABELS[label][level] === "run") {
      return { outcome: "allow", reason: `${label} runs allowed ${level}-risk changes` };
    }
    return { outcome: "ask", reason: `${label} asks before ${level}-risk changes` };
  }

  // The problems the Python plan checker would report, as short codes.
  function checkPlan(plan, tools) {
    const problems = [];
    const agents = plan.agents.map((agent) => agent.name);
    const ids = plan.steps.map((step) => step.id);
    if (new Set(agents).size !== agents.length) problems.push("agent names must be unique");
    if (new Set(ids).size !== ids.length) problems.push("step ids must be unique");
    for (const agent of plan.agents) {
      for (const tool of agent.tools) if (!tools.includes(tool)) problems.push("unknown tool");
    }
    for (const step of plan.steps) {
      if (!agents.includes(step.agent)) problems.push("no agent has this name");
      if (step.after.some((name) => !ids.includes(name))) {
        problems.push("refers to a step that doesn't exist");
      }
    }
    if (!ids.includes(plan.result_step)) problems.push("must be the id of a step");
    if (waves(plan.steps).stuck.length) problems.push("steps wait for each other in a loop");
    return problems;
  }

  // Group steps by when they can start. "stuck" steps are in a loop, or wait for one that is.
  function waves(steps) {
    const ids = new Set(steps.map((step) => step.id));
    const left = new Map(
      steps.map((step) => [step.id, step.after.filter((name) => ids.has(name))]));
    const done = new Set();
    const groups = [];
    for (;;) {
      const ready = [...left].filter(([, after]) => after.every((name) => done.has(name)))
        .map(([id]) => id);
      if (!ready.length) return { groups, stuck: [...left.keys()] };
      for (const id of ready) { done.add(id); left.delete(id); }
      groups.push(ready);
    }
  }

  // Start each step as soon as every step it waits for has finished.
  function timetable(steps) {
    const times = {};
    for (const id of waves(steps).groups.flat()) {
      const step = steps.find((item) => item.id === id);
      const start = Math.max(0, ...step.after.map((name) => times[name].end));
      times[id] = { start, end: start + step.minutes };
    }
    return times;
  }

  // Compare two ways to recover when the power fails at a given moment during a change.
  function recover(moment) {
    const changed = moment === "changed" || moment === "saved";
    const known = moment === "before" || moment === "saved";
    const again = moment === "saved" ? 0 : 1;
    return {
      automatic: { times: (changed ? 1 : 0) + again, asks: false },
      // Assumes you check, then answer correctly: done if it happened, retry if it didn't.
      autobot: { times: 1, asks: !known, answer: known ? "" : changed ? "done" : "retry" },
    };
  }

  const engine = { LABELS, decide, checkPlan, waves, timetable, recover };
  if (typeof module !== "undefined") module.exports = engine;
  else root.AutobotEngine = engine;
})(globalThis);

// The smaller demos, the comparison picker and the copy buttons.
(function () {
  "use strict";
  const { decide, checkPlan, waves, timetable, recover } = globalThis.AutobotEngine;
  const $ = (id) => document.getElementById(id);

  function make(tag, text = "", className = "") {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  // Rules
  const RULES = [
    { action: "read_*", effect: "allow" }, { action: "add_note", effect: "allow" },
    { action: "issue_refund", effect: "allow" }, { action: "delete_*", effect: "deny" },
    { action: "*", effect: "allow" }, { action: "issue_refund", effect: "ask" },
  ];
  function showVerdict() {
    const option = $("r-action").selectedOptions[0];
    const request = { label: $("r-label").value, action: option.value, effect: option.dataset.effect, risk: option.dataset.risk };
    const boxes = [...document.querySelectorAll("#rules-demo input")];
    const result = decide({ ...request, rules: boxes.filter((box) => box.checked).map((box) => RULES[box.value]) });
    for (const box of boxes) {
      const alone = decide({ ...request, rules: [RULES[box.value]] });
      box.closest("label").classList.toggle("match", box.checked && alone.reason !== "no rule covers it");
    }
    const title = { allow: "It runs", ask: "It asks you", block: "It's blocked" }[result.outcome];
    $("r-verdict").dataset.light = result.outcome;
    $("r-verdict").replaceChildren(make("strong", title), make("span", `Reason: ${result.reason}.`));
  }
  $("rules-demo").addEventListener("change", showVerdict);
  showVerdict();

  // Interrupted changes
  const MOMENTS = ["before", "recorded", "changed", "saved"];
  function showOutcome() {
    const index = Number($("c-moment").value);
    const { automatic, autobot } = recover(MOMENTS[index]);
    const items = [...$("c-moments").children];
    items.forEach((item, i) => item.classList.toggle("now", i === index));
    $("c-moment").setAttribute("aria-valuetext", items[index].textContent);
    const card = (title, times, detail) => {
      const box = make("div", "", times > 1 ? "outcome bad" : "outcome");
      const coins = make("div", "", "coins");
      for (let i = 0; i < times; i += 1) coins.append(make("span", "$40"));
      box.append(make("h4", title), coins, make("p", detail));
      return box;
    };
    $("c-outcomes").replaceChildren(
      card("Automatic retry", automatic.times,
        automatic.times > 1 ? "The customer is refunded twice." : "The customer is refunded once."),
      card("autobot-flow", autobot.times, autobot.asks
        ? `It asks you first. You check, then answer '${autobot.answer}'. The customer is refunded once.`
        : "The customer is refunded once, and it doesn't need to ask what happened."));
  }
  $("c-moment").addEventListener("input", showOutcome);
  showOutcome();

  // Plan checks
  const agents = (tool) => [
    { name: "analyst", tools: ["read_notes"] }, { name: "writer", tools: [tool] }];
  const steps = (after) => [
    { id: "decisions", agent: "analyst", after }, { id: "actions", agent: "analyst", after: [] },
    { id: "brief", agent: "writer", after: ["decisions", "actions"] }];
  const DRAFTS = [
    { agents: agents("email_everyone"), steps: steps([]), result_step: "brief" },
    { agents: agents("save_brief"), steps: steps(["brief"]), result_step: "brief" },
    { agents: agents("save_brief"), steps: steps([]), result_step: "brief" },
  ];
  const ADVICE = {
    "unknown tool": "The writer wants to use email_everyone, but that tool doesn't exist.",
    "steps wait for each other in a loop": "The decisions and brief steps are waiting for each other, so neither can start.",
  };
  let draft = 0;
  let checked = false;
  function showPlan() {
    const plan = DRAFTS[draft];
    const problems = checkPlan(plan, ["read_notes", "save_brief"]);
    const stuck = waves(plan.steps).stuck;
    $("p-title").textContent = draft === 0 ? "The model's first plan" : `Plan after fix ${draft}`;
    $("p-steps").replaceChildren(...plan.steps.map((step) => {
      const tools = plan.agents.find((agent) => agent.name === step.agent).tools;
      const badTool = problems.includes("unknown tool") && tools.includes("email_everyone");
      const row = make("div", "", checked && (badTool || stuck.includes(step.id)) ? "step bad" : "step");
      const waits = step.after.length ? `Waits for ${step.after.join(" and ")}` : "Can start right away";
      row.append(make("strong", step.id), make("span", `${step.agent}, using ${tools.join(", ")}`), make("span", waits));
      return row;
    }));
    const passed = checked && !problems.length;
    $("p-result").className = checked ? (passed ? "result good" : "result bad") : "result";
    $("p-result").textContent = !checked ? "This plan hasn't been checked yet."
      : passed ? "It passed. Now you can review the plan, edit it and rehearse it."
        : problems.map((problem) => ADVICE[problem] || problem).join(" ");
    $("p-next").textContent = !checked ? "Check this plan" : passed ? "Start again" : "Send the problem to the model";
  }
  $("p-next").addEventListener("click", () => {
    if (!checked) {
      checked = true;
    } else {
      checked = false;
      draft = (draft + 1) % DRAFTS.length;
    }
    showPlan();
  });
  showPlan();

  // Timetable
  const JOBS = [["research", "Research", 4], ["reviews", "Reviews", 3], ["prices", "Prices", 5], ["report", "Report", 2]];
  function showTimes() {
    const links = [...document.querySelectorAll("#time-demo input:checked")].map((box) => box.value.split(">"));
    const jobs = JOBS.map(([id, , minutes]) => (
      { id, minutes, after: links.filter(([, to]) => to === id).map(([from]) => from) }));
    const times = timetable(jobs);
    const total = JOBS.reduce((sum, [, , minutes]) => sum + minutes, 0);
    for (const [id, name, minutes] of JOBS) {
      let row = $(`t-${id}`);
      if (!row) {
        row = make("div", "", "job");
        row.id = `t-${id}`;
        const lane = make("div", "", "lane");
        lane.append(make("div", `${minutes} min`, "bar"));
        row.append(make("span", name), lane);
        $("t-table").append(row);
      }
      const bar = row.querySelector(".bar");
      bar.style.left = `${times[id].start / total * 100}%`;
      bar.style.width = `${minutes / total * 100}%`;
    }
    const finish = Math.max(...Object.values(times).map((time) => time.end));
    $("t-total").textContent = `Everything finishes in ${finish} minutes. Running one step at a time would take ${total}.`;
  }
  $("time-demo").addEventListener("change", showTimes);
  showTimes();

  // Rehearsal
  const PARTS = [
    ["Step order", "Real"], ["Your rules", "Real"], ["Saving code", "Real"],
    ["AI models", "Fake"], ["Tool functions", "Fake"], ["Database", "Temporary"],
    ["Approvals", "Listed, then approved only in the rehearsal"],
    ["Usage limits", "Not applied"],
  ];
  function showParts(mode) {
    for (const button of document.querySelectorAll("#sim-demo button")) {
      button.setAttribute("aria-pressed", String(button.dataset.mode === mode));
    }
    $("s-parts").replaceChildren(...PARTS.map(([name, kind]) => {
      const normal = { "Approvals": "You decide", "Usage limits": "Applied" }[name] || "Real";
      const shown = mode === "run" ? normal : kind;
      const item = make("li", "", shown === normal ? "" : "swapped");
      item.append(make("span", name), make("strong", shown));
      return item;
    }));
  }
  $("sim-demo").addEventListener("click", (event) => {
    if (event.target.dataset.mode) showParts(event.target.dataset.mode);
  });
  showParts("simulate");

  // Models
  const MODELS = [
    ["Claude Code", "claude-code:sonnet", "live"], ["Claude API", "anthropic:MODEL"],
    ["OpenAI", "openai:MODEL"], ["Gemini", "gemini:MODEL"], ["DeepSeek", "deepseek:MODEL"],
    ["Qwen", "qwen:MODEL"], ["Perplexity", "perplexity:PROVIDER/MODEL"],
    ["Codex", "codex:default"], ["Gemini CLI", "gemini-cli:default"],
    ["Qwen Code", "qwen-code:default"], ["OpenCode", "opencode:default"],
  ];
  const roles = [...document.querySelectorAll("#model-demo select")];
  roles.forEach((select, index) => {
    MODELS.forEach(([name], i) => select.append(new Option(name, String(i), false, i === [1, 0, 3][index])));
  });
  function showModels() {
    const chosen = roles.map((select) => MODELS[Number(select.value)]);
    $("m-config").textContent = "models:\n" + chosen
      .map(([, spec], i) => `  ${roles[i].dataset.role}: ${spec}`).join("\n");
    const untested = [...new Set(chosen.filter((model) => !model[2]).map(([name]) => name))];
    const names = chosen.some(([, spec]) => spec.includes("MODEL")) ? " Replace the capital letters with your model's name." : "";
    $("m-note").textContent = (untested.length
      ? `Not tested with the real service yet: ${untested.join(", ")}.`
      : "Claude Code has been tested with the real service.") + names;
  }
  $("model-demo").addEventListener("change", showModels);
  showModels();

  // Comparison
  const data = globalThis.AUTOBOT_COMPARISON;
  $("k-date").textContent = data.checked;
  function links(urls) {
    const list = make("span", "", "sources");
    urls.forEach((url, index) => {
      const link = make("a", urls.length > 1 ? `Source ${index + 1}` : "Source");
      link.href = url;
      list.append(link, " ");
    });
    return list;
  }
  function showTool(tool) {
    for (const button of $("k-picker").children) {
      button.setAttribute("aria-pressed", String(button.textContent === tool.name));
    }
    const table = make("table");
    const caption = make("caption", `autobot-flow 0.5.0 and ${tool.name} (${tool.version})`);
    const head = make("tr");
    for (const text of ["Question", "autobot-flow", tool.name]) {
      const cell = make("th", text);
      cell.scope = "col";
      head.append(cell);
    }
    const top = make("thead");
    top.append(head);
    const body = make("tbody");
    for (const [key, question] of Object.entries(data.questions)) {
      const row = make("tr");
      const title = make("th", question);
      title.scope = "row";
      const ours = make("td", data.autobot[key]);
      ours.dataset.name = "autobot-flow";
      const theirs = make("td", tool[key][0] + " ");
      theirs.dataset.name = tool.name;
      theirs.append(links(tool[key][1]));
      row.append(title, ours, theirs);
      body.append(row);
    }
    table.append(caption, top, body);
    const stronger = make("div", "", "stronger");
    const text = make("p", tool.stronger + " ");
    text.append(links(tool.strongerLinks));
    stronger.append(make("h3", `What ${tool.name} offers that autobot-flow doesn't yet`), text);
    $("k-result").replaceChildren(table, stronger);
  }
  for (const tool of data.tools) {
    const button = make("button", tool.name);
    button.type = "button";
    button.addEventListener("click", () => showTool(tool));
    $("k-picker").append(button);
  }
  showTool(data.tools[0]);

  // Copy buttons
  for (const button of document.querySelectorAll("[data-copy]")) {
    const label = button.textContent;
    button.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($(button.dataset.copy).textContent);
        button.textContent = "Copied";
      } catch {
        button.textContent = "Select the text to copy it";
      }
      setTimeout(() => { button.textContent = label; }, 2000);
    });
  }
})();

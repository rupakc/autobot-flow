// The signal box demo. It follows the same order as a real run: check the rules, record the call,
// make it, then save the result.
(function () {
  "use strict";
  const { decide } = globalThis.AutobotEngine;
  const $ = (id) => document.getElementById(id);
  const NS = "http://www.w3.org/2000/svg";
  const calm = matchMedia("(prefers-reduced-motion: reduce)");
  const narrow = matchMedia("(max-width: 700px)");

  const WIDE = {
    box: "0 0 1200 380",
    segments: {
      decisions1: "M90 190 H190 L270 100 H430", decisions2: "M430 100 H560 L640 190 H730",
      actions1: "M90 190 H190 L270 280 H430", actions2: "M430 280 H560 L640 190 H730",
      brief1: "M730 190 H825", brief2: "M825 190 H1045", brief3: "M1045 190 H1120",
    },
    stations: [[90, 190, "Goal", 0, 52], [430, 100, "Find decisions", 0, -34], [430, 280, "Find actions", 0, 52],
      [730, 190, "Write the brief", 0, 52], [1120, 190, "Result", 0, 52]],
    signals: { decisions: [330, 100], actions: [330, 280], brief: [825, 190] },
    tunnel: [880, 150, 150, 80], tunnelLabel: [955, 130],
  };
  const TALL = {
    box: "0 0 360 590",
    segments: {
      decisions1: "M180 40 V70 L120 140 V200", decisions2: "M120 200 V260 L180 320 V345",
      actions1: "M180 40 V70 L240 140 V200", actions2: "M240 200 V260 L180 320 V345",
      brief1: "M180 345 V400", brief2: "M180 400 V515", brief3: "M180 515 V555",
    },
    stations: [[180, 40, "Goal", 52, 6], [120, 200, "Decisions", -64, 6], [240, 200, "Actions", 58, 6],
      [180, 345, "Write the brief", 88, 6], [180, 555, "Result", 58, 6]],
    signals: { decisions: [120, 145], actions: [240, 145], brief: [180, 400] },
    tunnel: [140, 425, 80, 80], tunnelLabel: [272, 470],
  };

  let layout, paths, trains, signals, state;
  let epoch = 0; // Goes up on every restart or power cut, which stops older animations.
  const STOPPED = Symbol("stopped");

  function el(name, attrs, parent, text) {
    const node = document.createElementNS(NS, name);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    if (text) node.textContent = text;
    parent.append(node);
    return node;
  }

  function draw() {
    layout = narrow.matches ? TALL : WIDE;
    $("diagram").replaceChildren();
    const svg = el("svg", { viewBox: layout.box, "aria-hidden": "true" }, $("diagram"));
    paths = {};
    for (const [name, d] of Object.entries(layout.segments)) {
      el("path", { d, class: "track" }, svg);
      paths[name] = el("path", { d, class: "lamp" }, svg);
    }
    for (const [x, y, label, dx, dy] of layout.stations) {
      el("circle", { cx: x, cy: y, r: 13, class: "station" }, svg);
      el("text", { x: x + dx, y: y + dy, class: "name" }, svg, label);
    }
    trains = {};
    for (const name of ["decisions", "actions", "brief"]) {
      const train = el("g", { class: `train ${name}`, visibility: "hidden" }, svg);
      el("rect", { x: -27, y: -13, width: 54, height: 26, rx: 9 }, train);
      el("rect", { x: 6, y: -7, width: 13, height: 9, rx: 2, class: "window" }, train);
      el("rect", { x: -12, y: -7, width: 13, height: 9, rx: 2, class: "window" }, train);
      trains[name] = train;
    }
    const [x, y, width, height] = layout.tunnel;
    el("rect", { x, y, width, height, rx: 22, class: "tunnel" }, svg);
    el("text", { x: layout.tunnelLabel[0], y: layout.tunnelLabel[1], class: "name" }, svg, "save_brief");
    signals = {};
    for (const [name, [sx, sy]] of Object.entries(layout.signals)) {
      const side = !narrow.matches ? 0 : name === "actions" ? 44 : -44;
      const up = narrow.matches ? -16 : -66;
      const post = el("g", { class: "signal", transform: `translate(${sx + side} ${sy + up})` }, svg);
      el("rect", { x: -11, y: -22, width: 22, height: 58, rx: 11, class: "head" }, post);
      for (const [color, cy] of [["block", -11], ["ask", 7], ["allow", 25]]) {
        el("circle", { cx: 0, cy, r: 7, class: color }, post);
      }
      signals[name] = post;
    }
  }

  const alive = (id) => { if (id !== epoch) throw STOPPED; };
  const wait = async (ms, id) => { await new Promise((done) => setTimeout(done, ms)); alive(id); };

  function place(name, segment, share) {
    const path = paths[segment];
    const length = path.getTotalLength();
    const at = path.getPointAtLength(length * share);
    const near = path.getPointAtLength(Math.max(0, length * share - 2));
    const next = path.getPointAtLength(Math.min(length, length * share + 2));
    const angle = Math.atan2(next.y - near.y, next.x - near.x) * 180 / Math.PI;
    trains[name].setAttribute("visibility", "visible");
    trains[name].setAttribute("transform", `translate(${at.x} ${at.y}) rotate(${angle})`);
  }

  // With reduced motion, the train jumps to the end, but the timing stays the same.
  function move(name, segment, ms, id, onShare = () => {}) {
    paths[segment].classList.add("lit");
    return new Promise((done, stop) => {
      const start = performance.now();
      const frame = (now) => {
        if (id !== epoch) return stop(STOPPED);
        const share = Math.max(0, Math.min(1, (now - start) / ms));
        place(name, segment, calm.matches ? 1 : share);
        onShare(share);
        if (share < 1) requestAnimationFrame(frame); else done();
      };
      requestAnimationFrame(frame);
    });
  }

  function log(text, kind = "") {
    const item = document.createElement("li");
    item.textContent = text;
    if (kind) item.className = kind;
    $("log").append(item);
    $("log").scrollTop = $("log").scrollHeight;
  }

  function count() {
    const times = state.times === 1 ? "once" : `${state.times} times`;
    $("count").textContent = `save_brief has run ${times}`;
    $("count").classList.toggle("twice", state.times > 1);
  }

  function choose(message, choices, id) {
    const area = $("decision");
    area.replaceChildren();
    const text = document.createElement("p");
    text.textContent = message;
    area.append(text);
    area.hidden = false;
    return new Promise((done) => {
      for (const [value, label, action] of choices) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "button";
        button.textContent = label;
        button.addEventListener("click", () => {
          if (id !== epoch) return;
          if (action) { text.textContent = action(); button.remove(); return; }
          area.hidden = true;
          done(value);
        });
        area.append(button);
      }
      $("log").scrollTop = $("log").scrollHeight; // The question makes the logbook shorter.
    });
  }

  const value = (name) => new FormData($("levers")).get(name);

  function reset() {
    epoch += 1;
    state = { steps: {}, call: "", approved: false, changed: false, times: 0, powered: true, finished: false };
    draw();
    $("log").replaceChildren();
    $("decision").hidden = true;
    $("box").classList.remove("dark");
    $("power").disabled = true;
    $("power").textContent = "Cut the power";
    $("run").disabled = false;
    $("run").textContent = "Run the workflow";
    count();
  }

  function finish(text, kind) {
    state.finished = true;
    $("power").disabled = true;
    $("run").textContent = "Run it again";
    log(text, kind);
  }

  async function read(name, id) {
    const saved = state.steps[name];
    if (saved === "done") {
      place(name, `${name}2`, 1);
      log(`${name}: already finished. Using its saved output.`);
      return;
    }
    signals[name].setAttribute("data-light", "allow");
    if (saved === "saved") {
      log(`${name}: using the saved read_notes result.`);
    } else {
      await move(name, `${name}1`, name === "decisions" ? 1500 : 2000, id);
      if (saved) log(`${name}: reading again. That's safe because reads don't change anything.`);
      else log(`${name}: recorded read_notes, then started it.`);
      state.steps[name] = "recorded";
      await wait(700, id);
      state.steps[name] = "saved";
      log(`${name}: saved the read_notes result.`);
    }
    await move(name, `${name}2`, name === "decisions" ? 1600 : 2000, id);
    state.steps[name] = "done";
    log(`${name}: finished.`, "good");
  }

  async function write(id) {
    for (const name of ["decisions", "actions"]) trains[name].setAttribute("visibility", "hidden");
    if (state.call === "saved") {
      log("brief: using the saved save_brief result.");
    } else {
      place("brief", "brief1", state.call || state.approved ? 1 : 0);
      if (state.call === "recorded") {
        log("save_brief started, but its result is unknown. Did the change happen?", "warn");
        const answer = await choose("Did save_brief save the file before the power failed?", [
          ["", "Check for brief.md", () => state.changed
            ? "brief.md is there, so the change happened. The right answer is 'done'."
            : "brief.md isn't there, so the change didn't happen. The right answer is 'retry'."],
          ["done", "Done: it happened"], ["retry", "Retry: it didn't happen"],
        ], id);
        alive(id);
        log(`You answered: ${answer}.`);
        state.call = answer === "done" ? "saved" : "";
        state.approved = true;
      }
      if (!state.call && !(await callTool(id))) return;
    }
    place("brief", "brief2", 1);
    await move("brief", "brief3", 600, id);
    if (!state.changed) {
      finish("The run finished, but brief.md wasn't saved. autobot-flow trusted your answer, so always check first.", "warn");
    } else if (state.times > 1) {
      finish("The run finished, but save_brief ran twice because you chose 'retry'. Always check first.", "warn");
    } else {
      finish("The run finished. brief.md was saved once.", "good");
    }
  }

  async function callTool(id) {
    const rule = value("rule");
    const choice = decide({
      label: value("label"), action: "save_brief", effect: "change", risk: value("risk"),
      rules: rule === "none" ? [] : [{ action: "save_brief", effect: rule }],
    });
    if (!state.approved) await move("brief", "brief1", 900, id);
    signals.brief.setAttribute("data-light", state.approved ? "allow" : choice.outcome);
    if (choice.outcome === "block") {
      log(`save_brief is blocked: ${choice.reason}.`, "bad");
      await wait(500, id);
      finish("The agent was told not to try that again. In this demo, it finishes without saving a file. A real model decides what to do next.");
      return false;
    }
    if (choice.outcome === "ask" && !state.approved) {
      log(`Allow save_brief? (${choice.reason})`, "warn");
      const answer = await choose("save_brief needs your approval. The run is saved, so you can decide later.",
        [["approve", "Approve"], ["deny", "Deny"]], id);
      alive(id);
      if (answer === "deny") {
        signals.brief.setAttribute("data-light", "block");
        finish("You didn't approve save_brief. In this demo, the agent finishes without saving a file. A real model decides what to do next.");
        return false;
      }
      state.approved = true;
      signals.brief.setAttribute("data-light", "allow");
      log("You approved save_brief.");
    } else if (!state.approved) {
      log(`save_brief can run: ${choice.reason}.`, "good");
    }
    state.call = "recorded";
    log("brief: recorded save_brief before starting it.");
    let wrote = false;
    await move("brief", "brief2", 3800, id, (share) => {
      if (share >= 0.55 && !wrote) {
        wrote = true;
        state.changed = true;
        state.times += 1;
        count();
      }
    });
    state.call = "saved";
    log("brief: saved the save_brief result.");
    return true;
  }

  async function drive() {
    const id = ++epoch;
    $("run").textContent = "Start over";
    $("power").disabled = false;
    try {
      await Promise.all([read("decisions", id), read("actions", id)]);
      await write(id);
    } catch (error) {
      if (error !== STOPPED) throw error;
    }
  }

  $("run").addEventListener("click", () => {
    reset();
    drive();
  });

  $("power").addEventListener("click", () => {
    if (state.powered) {
      state.powered = false;
      epoch += 1;
      $("decision").hidden = true;
      $("box").classList.add("dark");
      $("power").textContent = "Restore the power";
      log("The power failed. Everything in this logbook was already saved.", "bad");
    } else {
      state.powered = true;
      $("box").classList.remove("dark");
      $("power").textContent = "Cut the power";
      draw();
      log("The power is back. The run continues from what was saved.");
      drive();
    }
  });

  // A run keeps the settings it started with, so changing a setting starts over.
  $("levers").addEventListener("change", reset);
  $("levers").addEventListener("submit", (event) => event.preventDefault());
  narrow.addEventListener("change", reset);

  reset();
  if (!calm.matches) drive(); // Play once when the page opens.
})();

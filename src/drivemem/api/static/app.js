// Drive Memory web page. All text from the server is inserted with textContent, never as HTML.
"use strict";

// [button label, message sent]: for a driver with memories, and for a new one
const EXAMPLES = [
  ["What do you know about me?", "What do you know about me?"],
  ["Plan a trip to Munich", "Plan my drive to Munich on Saturday with a charging stop and a lunch break, then start the navigation."],
  ["Set up the car", "Set up the car the way I like it."],
  ["I prefer scenic routes now", "From now on I prefer the scenic route for navigation."],
  ["My brother plays techno", "My brother always plays techno."],
  ["Forget my favourite cuisine", "Please forget my favourite cuisine."],
];
const NEW_EXAMPLES = [
  ["I like it at 22 °C", "I like the cabin at 22 degrees."],
  ["I'm vegetarian", "I'm vegetarian."],
  ["I prefer scenic routes", "I prefer scenic routes when I drive."],
  ["What do you know about me?", "What do you know about me?"],
  ["Set up the car", "Set up the car the way I like it."],
  ["Plan a trip to Munich", "Plan my drive to Munich on Saturday with a lunch break, then start the navigation."],
];

let token = null; // kept in memory only: reloading the page means signing in again

const $ = (id) => document.getElementById(id);

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function day(iso) {
  return iso ? new Date(iso + (iso.endsWith("Z") ? "" : "Z")).toLocaleDateString() : "";
}

async function api(path, body, method = "POST") {
  const response = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (response.status === 401 && token) {
    signOut("Your session ended. Start again or sign in.");
    throw new Error("signed out");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : `error ${response.status}`);
  return data;
}

async function graphql(query, variables = {}) {
  const data = await api("/graphql", { query, variables });
  if (data.errors) throw new Error(data.errors[0].message);
  return data.data;
}

// ---- sign in / out ----

// view: "start" (the two ways in), "signin" or "app"
function show(view) {
  $("start-view").hidden = view !== "start";
  $("signin-view").hidden = view !== "signin";
  $("app-view").hidden = view !== "app";
  $("who").hidden = view !== "app";
  $("show-signin").hidden = view !== "start";
  if (view !== "app") $("badge").hidden = true;
}

function signOut(message = "") {
  token = null;
  $("chat-log").replaceChildren();
  $("start-error").textContent = message;
  show("start");
}

function badge(text) {
  $("badge").textContent = text;
  $("badge").hidden = !text;
}

function showExamples(list) {
  $("examples").replaceChildren(...list.map(([label, text]) =>
    el("button", { type: "button", title: text, onclick: () => send(text) }, label)));
}

async function startSession(accessToken) {
  token = accessToken;
  show("app");
  const me = (await graphql("{ me { username driverId guestUntil currentMemories storedEvents } }")).me;
  const known = me.currentMemories;
  if (me.guestUntil) {
    const ends = new Date(me.guestUntil + (me.guestUntil.endsWith("Z") ? "" : "Z"));
    const hours = Math.max(1, Math.round((ends - Date.now()) / 3600000));
    $("who-name").textContent = `Guest driver · erased in ${hours} h`;
    $("who-name").title = `Driver ${me.driverId}, erased ${ends.toLocaleString()}`;
  } else {
    $("who-name").textContent = me.username;
    $("who-name").title = `Driver ${me.driverId}`;
  }
  badge(me.storedEvents && me.guestUntil ? "simulated driver data" : (known ? "" : "new driver"));
  showExamples(known ? EXAMPLES : NEW_EXAMPLES);
  let hello;
  if (!known) {
    hello = "Hi! I don't know anything about you yet. Tell me what you like (cabin temperature, music, food, routes) and I'll remember it. Then ask me what I know, or let me set up the car.";
  } else if (me.guestUntil) {
    hello = "Hello! I already know this driver from 8 weeks of simulated drives. Ask me what I know, tell me something new, or ask me to do something in the car.";
  } else {
    hello = `Welcome back! I remember ${known} things about this driver. Ask me what I know, tell me something new, or ask me to do something in the car.`;
  }
  addAssistant({ reply: hello });
  refresh();
}

$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("login-error").textContent = "";
  try {
    const data = await api("/api/login", { username: $("username").value, password: $("password").value });
    $("password").value = "";
    await startSession(data.access_token);
  } catch (error) {
    $("login-error").textContent = error.message;
  }
});

async function startGuest(start) {
  $("start-error").textContent = "";
  for (const id of ["start-example", "start-new"]) $(id).disabled = true;
  try {
    await startSession((await api("/api/guest", { start })).access_token);
  } catch (error) {
    $("start-error").textContent = error.message;
  } finally {
    for (const id of ["start-example", "start-new"]) $(id).disabled = false;
  }
}

$("start-example").addEventListener("click", () => startGuest("example"));
$("start-new").addEventListener("click", () => startGuest("new"));
$("show-signin").addEventListener("click", () => {
  $("login-error").textContent = "";
  show("signin");
  $("username").focus();
});
$("back").addEventListener("click", () => show("start"));
$("logout").addEventListener("click", () => signOut());

// ---- chat ----

function addDriver(text) {
  $("chat-log").append(el("div", { class: "msg driver" }, text));
}

function explanation(data) {
  const parts = [];
  const changes = data.memory_changes || [];
  if (changes.length) {
    parts.push(el("div", { class: "chips" }, changes.map((c) => el("span",
      { class: `chip ${c.change.replace(" ", "-")}` },
      `${c.change}: ${c.topic}${c.value ? " = " + c.value : ""}${c.reason ? " (" + c.reason + ")" : ""}`))));
  }
  if (data.sources && data.sources.length) {
    parts.push(el("div", {}, "Based on:", el("ul", {}, data.sources.map((s) => el("li", {},
      `${s.topic}: ${s.value}${s.current ? "" : " (old version)"}`,
      s.events.length ? el("ul", {}, s.events.map((e) => el("li", {}, `${day(e.time)}: ${e.text}`))) : null)))));
  }
  if (data.car_actions && data.car_actions.length) {
    parts.push(el("div", {}, "Car: ", data.car_actions.map((a) => {
      const { tool, ...args } = a;
      return `${tool}(${Object.values(args).map((v) => JSON.stringify(v)).join(", ")})`;
    }).join(", ")));
  }
  if (data.trip) {
    parts.push(el("div", {}, `Sent to the trip planner: ${data.trip.sent_to_planner.length ? data.trip.sent_to_planner.join(" ") : "nothing"}`,
      data.trip.kept_in_car ? ` (${data.trip.kept_in_car} car habit(s) kept in the car)` : ""));
  }
  if (data.route) {
    parts.push(el("div", { class: "meta" },
      `route: ${data.route} · ${data.llm_calls} model calls · $${data.cost_usd.toFixed(4)} · ${data.seconds} s`));
  }
  return parts.length ? el("div", { class: "explain" }, parts) : null;
}

function addAssistant(data, failed = false) {
  const node = el("div", { class: `msg assistant${failed ? " failed" : ""}` }, data.reply, explanation(data));
  $("chat-log").append(node);
  node.scrollIntoView({ block: "end" });
  return node;
}

async function send(text) {
  if (!text.trim()) return;
  addDriver(text);
  $("message").value = "";
  $("send").disabled = true;
  const pending = el("div", { class: "msg assistant pending" }, "Thinking…");
  $("chat-log").append(pending);
  pending.scrollIntoView({ block: "end" });
  try {
    const data = await api("/api/chat", { message: text });
    pending.remove();
    addAssistant(data);
    refresh();
  } catch (error) {
    pending.remove();
    if (token) addAssistant({ reply: error.message }, true);
  } finally {
    $("send").disabled = false;
    $("message").focus();
  }
}

$("chat-form").addEventListener("submit", (event) => {
  event.preventDefault();
  send($("message").value);
});

function status(text, bad = false) {
  $("status").textContent = text;
  $("status").classList.toggle("bad", bad);
}

// ---- memories, car, deletions ----

const MEMORY_QUERY = `query($history: Boolean!) {
  memories(includeHistory: $history) {
    id topic value source validFrom validTo current editable sources { time text }
  }
}`;

function memoryItem(m) {
  const sources = el("ul", { class: "sources", hidden: "" },
    m.sources.length ? m.sources.map((s) => el("li", {}, `${day(s.time)}: ${s.text}`)) : el("li", {}, "no stored source"));
  const actions = el("div", { class: "actions" },
    el("button", { type: "button", class: "small", onclick: () => { sources.hidden = !sources.hidden; } }, "Sources"));
  const item = el("li", { class: `memory${m.current ? "" : " old"}` },
    el("div", { class: "head" }, el("span", { class: "topic" }, m.topic),
      el("span", { class: `chip source-${m.source}` }, m.source)),
    el("div", { class: "value" }, m.value),
    el("div", { class: "when" }, m.current ? `since ${day(m.validFrom)}` : `${day(m.validFrom)} – ${day(m.validTo)} (old version)`),
    actions, sources);
  if (m.current) {
    if (m.editable) {
      actions.append(el("button", { type: "button", class: "small", onclick: () => editMemory(item, m) }, "Correct"));
    }
    const del = el("button", { type: "button", class: "small danger", onclick: () => askDelete(actions, del, m) }, "Delete");
    actions.append(del);
  }
  return item;
}

function editMemory(item, m) {
  const input = el("input", { value: m.value, maxlength: "200", "aria-label": `New value for ${m.topic}` });
  const form = el("form", {}, input, el("button", { type: "submit", class: "small primary" }, "Save"),
    el("button", { type: "button", class: "small", onclick: () => refresh() }, "Cancel"));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await graphql("mutation($id: Int!, $value: String!) { correctMemory(id: $id, value: $value) { id } }",
        { id: m.id, value: input.value });
      status(`Corrected: ${m.topic} is now ${input.value.trim()}. The old value is kept as history.`);
      refresh();
    } catch (error) { status(error.message, true); }
  });
  item.append(form);
  input.focus();
}

function askDelete(actions, button, m) {
  // Ask in the page instead of a browser pop-up.
  button.hidden = true;
  const confirmBox = el("span", { class: "actions" }, "Delete with all versions and its messages?",
    el("button", { type: "button", class: "small danger", onclick: () => deleteMemory(m) }, "Yes, delete"),
    el("button", { type: "button", class: "small", onclick: () => { confirmBox.remove(); button.hidden = false; } }, "Cancel"));
  actions.append(confirmBox);
}

async function deleteMemory(m) {
  try {
    const result = await graphql("mutation($id: Int!) { deleteMemory(id: $id) { memoryVersionsRemoved eventsRemoved } }", { id: m.id });
    const d = result.deleteMemory;
    status(`Deleted ${m.topic}: ${d.memoryVersionsRemoved} version(s) and ${d.eventsRemoved} source event(s).`);
    refresh();
  } catch (error) { status(error.message, true); }
}

$("erase-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const result = await graphql("mutation($c: String!) { eraseEverything(confirm: $c) { memoryVersionsRemoved eventsRemoved } }",
      { c: $("erase-confirm").value });
    const d = result.eraseEverything;
    $("erase-confirm").value = "";
    status(`Erased ${d.memoryVersionsRemoved} memory version(s) and ${d.eventsRemoved} event(s).`);
    refresh();
  } catch (error) { status(error.message, true); }
});

$("history").addEventListener("change", () => refresh());

async function refresh() {
  if (!token) return;
  try {
    const [memories, deletions, car] = await Promise.all([
      graphql(MEMORY_QUERY, { history: $("history").checked }),
      graphql("{ deletions { deletedAt requestedBy memoryVersionsRemoved eventsRemoved } }"),
      api("/api/car", undefined, "GET"),
    ]);
    const list = memories.memories.slice().sort((a, b) => (b.current - a.current) || a.topic.localeCompare(b.topic));
    $("memories").replaceChildren(...(list.length ? list.map(memoryItem) : [el("li", { class: "muted" }, "No memories yet.")]));
    $("deletions").replaceChildren(...(deletions.deletions.length
      ? deletions.deletions.map((d) => el("li", {},
        `${day(d.deletedAt)}: ${d.memoryVersionsRemoved} memory version(s) and ${d.eventsRemoved} event(s) deleted, requested by ${d.requestedBy}`))
      : [el("li", { class: "muted" }, "Nothing deleted yet.")]));
    const nav = car.navigation;
    $("car").replaceChildren(
      el("dt", {}, "Cabin"), el("dd", {}, `${car.cabin_temperature} °C`),
      el("dt", {}, "Drive mode"), el("dd", {}, car.drive_mode),
      el("dt", {}, "Music"), el("dd", {}, car.music || "off"),
      el("dt", {}, "Battery"), el("dd", {}, `${car.battery_percent} %`),
      el("dt", {}, "Navigation"), el("dd", {}, nav ? `${nav.destination}, ${nav.route.replace("_", " ")}, stops: ${nav.stops.join(", ") || "none"}` : "off"));
  } catch (error) {
    if (token) console.error(error);
  }
}

for (const tab of document.querySelectorAll(".tab")) {
  tab.addEventListener("click", () => {
    for (const other of document.querySelectorAll(".tab")) other.classList.toggle("active", other === tab);
    for (const name of ["memories", "car", "deletions"]) $(`panel-${name}`).hidden = name !== tab.dataset.tab;
  });
}

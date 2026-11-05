"use strict";

const DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const PRIORITIES = [[3, "High"], [2, "Normal"], [1, "Low"]];
const TABS = [["plan", "Plan"], ["tasks", "Tasks"], ["team", "Team"], ["reports", "Reports"]];

const state = {
  user: null,
  my: null,
  tab: "plan",
  status: null,
  people: [],
  tasks: [],
  plan: null,
  drafts: [],
  draftSource: "manual",
  startDate: "",
  outdated: false,
  busy: "",
};

/* Builds elements with textContent only, so task text from documents and the
   LLM can never be interpreted as HTML. */
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "class") node.className = value;
    else if (key in node && key !== "list") node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

async function api(path, options = {}) {
  const init = { ...options };
  if (options.json !== undefined) {
    init.method = options.method || "POST";
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(options.json);
  }
  const response = await fetch(path, init);
  if (response.status === 401 && path !== "/api/login") {
    state.user = null;
    render();
    throw new Error("Please sign in again.");
  }
  if (response.status === 204) return null;
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = data && data.detail;
    throw new Error(Array.isArray(detail)
      ? detail.map((d) => `${d.loc.slice(1).join(" ")}: ${d.msg}`).join("; ")
      : detail || `Request failed (${response.status})`);
  }
  return data;
}

let toastTimer;
function toast(message) {
  const box = document.getElementById("toast");
  box.textContent = message;
  box.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.hidden = true; }, 7000);
}

/* Runs an action, shows any failure, and tracks what is in progress. */
async function attempt(action, busyLabel = "") {
  try {
    if (busyLabel) { state.busy = busyLabel; render(); }
    return await action();
  } catch (error) {
    toast(error.message);
  } finally {
    if (busyLabel) { state.busy = ""; render(); }
  }
}

async function loadAll() {
  [state.people, state.tasks, state.plan] = await Promise.all([
    api("/api/people"), api("/api/tasks"), api("/api/plan"),
  ]);
}

function formatDay(iso) {
  return new Date(iso + "T00:00:00").toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
}

const hours = (value) => `${+value.toFixed(2)}h`;
const onTeam = (role) => state.people.some((p) => p.role.trim().toLowerCase() === role.trim().toLowerCase());

function render() {
  const user = state.user;
  const isAdmin = user && user.is_admin;
  document.getElementById("tabs").replaceChildren(...(isAdmin ? TABS : []).map(([id, label]) => el("button", {
    "aria-current": state.tab === id ? "page" : "false",
    onclick: () => { state.tab = id; render(); },
  }, label)));

  document.getElementById("status").textContent = isAdmin && state.status
    ? `${state.status.database} · AI: ${state.status.ai_providers.join(", ") || "no keys set"}` : "";
  document.getElementById("account").replaceChildren(...(user ? [
    el("span", {}, user.name),
    el("button", { onclick: signOut }, "Sign out"),
  ] : []));

  if (!user) return document.getElementById("view").replaceChildren(loginView());
  if (!isAdmin) return document.getElementById("view").replaceChildren(myTasksView());

  const roles = [...new Set(state.people.map((p) => p.role))];
  document.getElementById("roles").replaceChildren(...roles.map((role) => el("option", { value: role })));

  const views = { plan: planView, tasks: tasksView, team: teamView, reports: reportsView };
  document.getElementById("view").replaceChildren(views[state.tab]());
}

/* Signing in */

function loginView() {
  const username = el("input", { required: true, autocomplete: "username", autofocus: true });
  const password = el("input", { type: "password", required: true, autocomplete: "current-password" });
  const submit = (event) => {
    event.preventDefault();
    attempt(async () => {
      await api("/api/login", { json: { username: username.value, password: password.value } });
      await loadSession();
    });
  };
  return el("form", { class: "card login", onsubmit: submit },
    el("h1", {}, "Sign in"),
    el("p", { class: "hint" }, "Use the username and password your admin gave you."),
    el("label", { class: "field" }, "Username", username),
    el("label", { class: "field" }, "Password", password),
    el("button", { class: "primary", type: "submit" }, "Sign in"));
}

async function loadSession() {
  const response = await fetch("/api/me");
  state.user = response.ok ? await response.json() : null;
  if (state.user && state.user.is_admin) {
    state.status = await api("/api/status");
    state.startDate = state.status.today;
    await loadAll();
  } else if (state.user) {
    state.my = await api("/api/my/schedule");
  }
  render();
}

function signOut() {
  attempt(async () => {
    await api("/api/logout", { method: "POST" });
    Object.assign(state, { user: null, my: null, people: [], tasks: [], plan: null, status: null, drafts: [], tab: "plan" });
    render();
  });
}

/* A team member's own tasks */

function myTasksView() {
  const my = state.my;
  const upcoming = my.days.filter((day) => day.date >= my.today);
  const overdue = my.days.filter((day) => day.date < my.today && day.tasks.some((t) => !t.done));
  const past = my.days.filter((day) => day.date < my.today && day.tasks.every((t) => t.done));
  const todayPlan = my.days.find((day) => day.date === my.today);
  const openHours = my.days.reduce((sum, day) =>
    sum + day.tasks.filter((t) => !t.done).reduce((total, t) => total + t.hours, 0), 0);
  const openToday = todayPlan ? todayPlan.tasks.filter((t) => !t.done).reduce((total, t) => total + t.hours, 0) : 0;

  return el("div", { class: "my" },
    el("h1", {}, "My tasks"),
    el("p", { class: "hint" }, `${my.role} · ${hours(my.hours_per_day)} a day`),
    el("div", { class: "tiles three" },
      tile(hours(openToday), "Left today"),
      tile(hours(openHours), "Left in total"),
      tile(String(overdue.length), "Days overdue", overdue.length ? "bad" : "")),
    !my.days.length && el("div", { class: "card empty section" }, "No tasks are planned for you yet."),
    overdue.map((day) => daySection(day, "overdue")),
    upcoming.map((day) => daySection(day, day.date === my.today ? "today" : "")),
    past.map((day) => daySection(day, "past")),
    passwordSection());
}

function daySection(day, kind) {
  const prefix = { today: "Today · ", overdue: "Overdue · " }[kind] || "";
  return el("section", { class: `section day-plan ${kind}` },
    el("div", { class: "row spread" },
      el("h2", {}, prefix + formatDay(day.date)),
      el("span", { class: "hint" }, hours(day.hours))),
    el("div", { class: "card" }, day.tasks.map(myTaskRow)));
}

function myTaskRow(task) {
  const toggle = (event) => attempt(async () => {
    state.my = await api(`/api/my/assignments/${task.id}`, { method: "PATCH", json: { done: event.target.checked } });
  }).finally(render);

  return el("label", { class: `my-task ${task.done ? "finished" : ""}` },
    el("input", { type: "checkbox", checked: task.done, "aria-label": `Done: ${task.title}`, onchange: toggle }),
    el("div", { class: "my-task-body" },
      el("div", { class: "row spread" },
        el("strong", {}, task.title),
        el("span", {}, hours(task.hours))),
      task.description && el("p", { class: "hint" }, task.description),
      el("div", { class: "row tags" },
        el("span", { class: "pill" }, `Due ${formatDay(task.deadline)}`),
        task.priority === 3 && el("span", { class: "pill warn" }, "High priority"),
        task.outside_role && el("span", { class: "pill warn" }, `Outside your role: needs ${task.outside_role}`),
        task.late && !task.done && el("span", { class: "pill bad" }, "Running past deadline"))));
}

function passwordSection() {
  const current = el("input", { type: "password", required: true, autocomplete: "current-password" });
  const next = el("input", { type: "password", required: true, minLength: 8, autocomplete: "new-password" });
  const submit = (event) => {
    event.preventDefault();
    attempt(async () => {
      await api("/api/my/password", { json: { current_password: current.value, new_password: next.value } });
      current.value = next.value = "";
      toast("Your password has been changed.");
    });
  };
  return el("details", { class: "section" },
    el("summary", {}, "Change my password"),
    el("form", { class: "card password-form", onsubmit: submit },
      el("label", { class: "field" }, "Current password", current),
      el("label", { class: "field" }, "New password (8 or more characters)", next),
      el("button", { type: "submit" }, "Change password")));
}

/* Plan */

function planView() {
  const plan = state.plan;
  const generate = () => attempt(async () => {
    state.plan = await api("/api/plan", { json: { start_date: state.startDate || null } });
    state.outdated = false;
  }, "plan");

  return el("div", {},
    el("div", { class: "row spread" },
      el("div", {},
        el("h1", {}, "Daily plan"),
        el("p", { class: "hint" }, "Tasks go to the right role, deadlines come first, and work is shared evenly by hours available.")),
      el("div", { class: "row" },
        el("label", { class: "field" }, "Start from",
          el("input", { type: "date", value: state.startDate, onchange: (e) => { state.startDate = e.target.value; } })),
        el("button", { class: "primary", disabled: !!state.busy, onclick: generate },
          state.busy === "plan" ? "Planning…" : "Generate plan"))),
    state.outdated && plan.assignments.length > 0 &&
      el("div", { class: "banner" }, "Tasks or the team changed since this plan was made. Generate it again to include those changes."),
    el("div", { class: "tiles" },
      tile(plan.summary.pending, "Open tasks"),
      tile(plan.summary.on_time, "On track"),
      tile(plan.summary.late, "Will miss deadline", plan.summary.late ? "bad" : ""),
      tile(plan.summary.unscheduled, "Not scheduled", plan.summary.unscheduled ? "warn" : "")),
    issuesSection(plan),
    scheduleSection(plan),
    workloadSection(plan));
}

function tile(value, label, tone = "") {
  return el("div", { class: `tile ${tone}` }, el("b", {}, String(value)), el("span", {}, label));
}

function issuesSection(plan) {
  const issues = plan.tasks.filter((t) => t.status !== "on_time" || t.note);
  if (!issues.length) return null;
  const label = { late: "Late", unscheduled: "Not scheduled", on_time: "Closest role" };
  return el("section", { class: "section" },
    el("h2", {}, "Needs attention"),
    el("div", { class: "card" }, el("ul", { class: "issues" }, issues.map((task) => el("li", {},
      el("span", { class: `pill ${task.status === "late" ? "bad" : "warn"}` }, label[task.status]),
      el("strong", {}, task.title),
      el("span", { class: "why" }, [task.reason, task.note].filter(Boolean).join(" ")))))));
}

function scheduleSection(plan) {
  const blocks = plan.assignments;
  if (!blocks.length) {
    const next = !state.people.length ? "Add your team on the Team tab to begin."
      : !state.tasks.length ? "Add tasks on the Tasks tab to begin."
      : "Press Generate plan to build the schedule.";
    return el("section", { class: "section" }, el("h2", {}, "Schedule"), el("div", { class: "card empty" }, next));
  }

  const dates = [...new Set(blocks.map((b) => b.date))].sort();
  const people = plan.people.filter((p) => blocks.some((b) => b.person_id === p.id));
  const today = state.status && state.status.today;
  const grid = el("div", { class: "grid" });
  grid.style.gridTemplateColumns = `150px repeat(${dates.length}, minmax(190px, 1fr))`;

  grid.append(el("div", { class: "day who" }, "Person"));
  dates.forEach((date) => grid.append(el("div", { class: `day ${date === today ? "today" : ""}` }, formatDay(date))));

  for (const person of people) {
    grid.append(el("div", { class: "who" }, person.name, el("small", {}, person.role)));
    for (const date of dates) {
      const mine = blocks.filter((b) => b.person_id === person.id && b.date === date);
      const worksThatDay = workDay(person.id, date);
      grid.append(el("div", { class: worksThatDay ? "" : "off" }, mine.map(chip)));
    }
  }
  return el("section", { class: "section" }, el("h2", {}, "Schedule"), el("div", { class: "scroll" }, grid));
}

function workDay(personId, iso) {
  const person = state.people.find((p) => p.id === personId);
  const day = (new Date(iso + "T00:00:00").getDay() + 6) % 7;
  return !person || person.work_days.includes(day);
}

function chip(block) {
  const label = `${block.title}, ${hours(block.hours)}, due ${formatDay(block.deadline)}`;
  return el("label", { class: `chip ${block.status === "late" ? "late" : ""}`, title: label },
    el("input", {
      type: "checkbox",
      "aria-label": `Mark done: ${label}`,
      onchange: () => attempt(async () => {
        state.plan = await api(`/api/assignments/${block.id}`, { method: "PATCH", json: { done: true } });
        state.tasks = await api("/api/tasks");
        render();
      }),
    }),
    el("span", {}, block.title, " ", el("em", {}, hours(block.hours))));
}

function workloadSection(plan) {
  const roles = plan.workload.filter((role) => role.total_hours > 0);
  if (!roles.length) return null;
  return el("section", { class: "section" },
    el("h2", {}, "Workload by role"),
    el("p", { class: "hint", style: "margin-bottom:12px" }, "The bar shows assigned hours and the dark mark shows each person's fair share. One person owns each task, so shares can differ by up to the size of a task. Split a large task to even this out."),
    el("div", { class: "card" }, roles.map((role) => {
      const top = Math.max(...role.people.flatMap((p) => [p.assigned_hours, p.fair_share_hours]), 1);
      return el("div", { class: "role" },
        el("h3", {}, `${role.role} · ${hours(role.total_hours)}`),
        role.people.map((person) => {
          const fill = el("i");
          fill.style.width = `${(person.assigned_hours / top) * 100}%`;
          const mark = el("u");
          mark.style.left = `${(person.fair_share_hours / top) * 100}%`;
          return el("div", { class: "bar-row" },
            el("span", {}, person.name),
            el("div", { class: "bar" }, fill, mark),
            el("small", {}, `${hours(person.assigned_hours)} of ${hours(person.fair_share_hours)} share`));
        }));
    })));
}

/* Tasks */

function tasksView() {
  return el("div", {},
    el("h1", {}, "Tasks"),
    el("p", { class: "hint" }, "Paste a task list or upload a document. The AI reads it, and you check the result before anything is saved."),
    el("div", { class: "two section" }, textInputCard(), uploadCard()),
    draftsSection(),
    savedTasksSection());
}

function showDrafts(drafts, source) {
  state.drafts = [...state.drafts, ...drafts];
  state.draftSource = source;
  if (!drafts.length) toast("No tasks were found in that input.");
}

function textInputCard() {
  const area = el("textarea", {
    placeholder: "Example: Build the payment API by 20 Nov, about 3 days of backend work. Design the checkout page by next Friday.",
    "aria-label": "Tasks as text",
  });
  const read = () => {
    if (!area.value.trim()) return toast("Type or paste some tasks first.");
    const text = area.value;
    return attempt(async () => {
      showDrafts(await api("/api/extract/text", { json: { text } }), "text");
    }, "text");
  };
  return el("div", { class: "card" },
    el("h2", {}, "Type or paste tasks"),
    area,
    el("div", { class: "row", style: "margin-top:10px" },
      el("button", { class: "primary", disabled: !!state.busy, onclick: read },
        state.busy === "text" ? "Reading…" : "Read tasks with AI"),
      el("button", { onclick: () => { state.drafts.push(blankDraft()); render(); } }, "Add one by hand")));
}

function blankDraft() {
  return { title: "", description: "", required_role: "", estimated_hours: null,
    hours_were_estimated: false, deadline: null, priority: 2 };
}

function uploadCard() {
  const input = el("input", { type: "file", accept: ".pdf,.docx,.xlsx,.csv,.txt,.md", hidden: true });
  const upload = (file) => attempt(async () => {
    const form = new FormData();
    form.append("file", file);
    showDrafts(await api("/api/extract/file", { method: "POST", body: form }), file.name);
  }, "file");
  input.addEventListener("change", () => input.files[0] && upload(input.files[0]));

  const stop = (e) => { e.preventDefault(); drop.classList.add("over"); };
  const drop = el("div", {
    class: "drop",
    ondragover: stop,
    ondragleave: () => drop.classList.remove("over"),
    ondrop: (e) => { e.preventDefault(); drop.classList.remove("over"); if (e.dataTransfer.files[0]) upload(e.dataTransfer.files[0]); },
  },
    state.busy === "file" ? "Reading the document…" : "Drop a task document here",
    el("button", { disabled: !!state.busy, onclick: () => input.click() }, "Choose file"),
    el("span", { style: "font-size:12.5px" }, "PDF, Word, Excel, CSV or text, up to 10 MB"),
    input);
  return el("div", { class: "card" }, el("h2", {}, "Upload a document"), drop);
}

function priorityField(value, onchange) {
  return el("select", { "aria-label": "Priority", onchange: (e) => onchange(+e.target.value) },
    PRIORITIES.map(([level, label]) => el("option", { value: level, selected: level === value }, label)));
}

function draftsSection() {
  if (!state.drafts.length) return null;

  const invalid = (d) => !d.title.trim() || !d.required_role.trim() || !d.estimated_hours || !d.deadline;
  const mark = (input, bad) => input.classList.toggle("missing", bad);

  const rows = state.drafts.map((draft, index) => {
    const field = (key, attrs, parse = (v) => v) => {
      const input = el("input", {
        value: draft[key] ?? "",
        ...attrs,
        oninput: (e) => {
          draft[key] = parse(e.target.value);
          mark(input, !draft[key]);
        },
      });
      mark(input, !draft[key]);
      return input;
    };
    const roleInput = field("required_role", { list: "roles", "aria-label": "Role" });
    const roleNote = draft.required_role && !onTeam(draft.required_role)
      ? el("span", { class: "subnote warn" }, "Nobody has this role, so it goes to the closest one") : null;
    const hourNote = draft.hours_were_estimated && draft.estimated_hours
      ? el("span", { class: "subnote" }, "AI estimate") : null;
    return el("tr", {},
      el("td", {}, field("title", { "aria-label": "Title" })),
      el("td", { class: "role-cell" }, roleInput, roleNote),
      el("td", { class: "num" }, field("estimated_hours", { type: "number", min: "0.25", step: "0.25", "aria-label": "Hours" },
        (v) => (v === "" ? null : +v)), hourNote),
      el("td", { class: "date" }, field("deadline", { type: "date", "aria-label": "Deadline" }, (v) => v || null)),
      el("td", { class: "prio" }, priorityField(draft.priority, (v) => { draft.priority = v; })),
      el("td", {}, el("button", { class: "icon", "aria-label": "Remove", onclick: () => { state.drafts.splice(index, 1); render(); } }, "✕")));
  });

  const save = () => {
    if (state.drafts.some(invalid)) return toast("Fill in the fields marked in red. Every task needs a title, role, hours and deadline.");
    return attempt(async () => {
      await api("/api/tasks", { json: state.drafts.map((d) => ({
        title: d.title, description: d.description || "", required_role: d.required_role,
        estimated_hours: d.estimated_hours, deadline: d.deadline, priority: d.priority,
        source: state.draftSource,
      })) });
      state.drafts = [];
      // Planning straight away means people see their days as soon as tasks are in.
      await api("/api/plan", { json: { start_date: state.startDate || null } });
      state.outdated = false;
      await loadAll();
      state.tab = "plan";
    }, "saving");
  };

  return el("section", { class: "section" },
    el("h2", {}, `Check before saving (${state.drafts.length})`),
    el("div", { class: "card" },
      el("div", { class: "scroll" }, el("table", {},
        el("thead", {}, el("tr", {}, ["Task", "Role", "Hours", "Deadline", "Priority", ""].map((h) => el("th", {}, h)))),
        el("tbody", {}, rows))),
      el("div", { class: "row", style: "margin-top:12px" },
        el("button", { class: "primary", disabled: !!state.busy, onclick: save },
          state.busy === "saving" ? "Saving and planning…"
            : `Save ${state.drafts.length} task${state.drafts.length === 1 ? "" : "s"} and plan`),
        el("button", { onclick: () => { state.drafts.push(blankDraft()); render(); } }, "Add row"),
        el("button", { onclick: () => { state.drafts = []; render(); } }, "Discard"))));
}

function savedTasksSection() {
  if (!state.tasks.length) return null;
  const statusOf = Object.fromEntries(state.plan.tasks.map((t) => [t.id, t]));

  const saveTask = (task, changes) => attempt(async () => {
    const updated = await api(`/api/tasks/${task.id}`, { method: "PUT", json: { ...task, ...changes } });
    Object.assign(task, updated);
    state.outdated = true;
    state.plan = await api("/api/plan");
    return true;
  }).then((saved) => {
    // Redrawing loses keyboard focus, so plain field edits leave the table alone.
    if (!saved || "done" in changes) render();
  });

  const rows = state.tasks.map((task) => {
    const plan = statusOf[task.id];
    const pill = task.done ? el("span", { class: "pill" }, "Done")
      : !plan || plan.status === "unscheduled" ? el("span", { class: "pill warn" }, "Not scheduled")
      : plan.status === "late" ? el("span", { class: "pill bad", title: plan.reason }, `${plan.days_late}d late`)
      : el("span", { class: `pill ${plan.note ? "warn" : "good"}`, title: plan.note }, plan.owner || "On track");
    const edit = (key, attrs, parse = (v) => v) => el("input", {
      value: task[key], ...attrs,
      onchange: (e) => saveTask(task, { [key]: parse(e.target.value) }),
    });
    return el("tr", { class: task.done ? "finished" : "" },
      el("td", {}, el("input", { type: "checkbox", checked: task.done, "aria-label": `Done: ${task.title}`,
        onchange: (e) => saveTask(task, { done: e.target.checked }) })),
      el("td", {}, edit("title", { "aria-label": "Title", title: task.description })),
      el("td", { class: "role-cell" }, edit("required_role", { list: "roles", "aria-label": "Role" })),
      el("td", { class: "num" }, edit("estimated_hours", { type: "number", min: "0.25", step: "0.25", "aria-label": "Hours" }, Number)),
      el("td", { class: "date" }, edit("deadline", { type: "date", "aria-label": "Deadline" })),
      el("td", { class: "prio" }, priorityField(task.priority, (v) => saveTask(task, { priority: v }))),
      el("td", {}, pill),
      el("td", {}, el("button", {
        class: "icon", "aria-label": `Delete ${task.title}`,
        onclick: () => {
          if (!confirm(`Delete "${task.title}"?`)) return;
          attempt(async () => {
            await api(`/api/tasks/${task.id}`, { method: "DELETE" });
            state.outdated = true;
            await loadAll();
            render();
          });
        },
      }, "✕")));
  });

  return el("section", { class: "section" },
    el("h2", {}, `All tasks (${state.tasks.length})`),
    el("div", { class: "card scroll" }, el("table", {},
      el("thead", {}, el("tr", {}, ["", "Task", "Role", "Hours", "Deadline", "Priority", "Status", ""].map((h) => el("th", {}, h)))),
      el("tbody", {}, rows))));
}

/* Reports */

function reportCard(title, description, path) {
  return el("div", { class: "card report" },
    el("h2", {}, title),
    el("p", { class: "hint" }, description),
    el("div", { class: "row" },
      el("a", { class: "button primary", href: path, target: "_blank", rel: "noopener" }, "Open PDF to print"),
      el("a", { class: "button", href: path, download: "" }, "Download PDF")));
}

function reportsView() {
  return el("div", {},
    el("h1", {}, "Reports"),
    el("p", { class: "hint" }, "Completion comes from what people have ticked off, up to the moment you open the report."),
    el("div", { class: "two section" },
      reportCard("Today's task completion",
        "Each person's tasks for today, marked done or not done, plus any earlier work still unfinished.",
        "/api/reports/today.pdf"),
      reportCard("All tasks completion",
        "Every task for every person, with hours done, hours left and status.",
        "/api/reports/all.pdf")));
}

/* Team */

function dayPicker(selected, onchange) {
  return el("div", { class: "days", role: "group", "aria-label": "Working days" },
    DAY_NAMES.map((name, day) => el("label", {},
      el("input", {
        type: "checkbox",
        checked: selected.includes(day),
        "aria-label": name,
        onchange: (e) => {
          const next = e.target.checked ? [...selected, day] : selected.filter((d) => d !== day);
          onchange(next, e.target);
        },
      }),
      el("span", {}, name))));
}

function teamView() {
  let days = [0, 1, 2, 3, 4];
  const name = el("input", { required: true, placeholder: "e.g. Asha" });
  const role = el("input", { required: true, list: "roles", placeholder: "e.g. Backend Developer" });
  const username = el("input", { required: true, minLength: 3, autocomplete: "off", placeholder: "e.g. asha" });
  const password = el("input", { type: "password", required: true, minLength: 8, autocomplete: "new-password", placeholder: "8 or more characters" });
  const perDay = el("input", { type: "number", min: "0.25", max: "24", step: "0.25", value: "8" });

  const picker = () => dayPicker(days, (next) => { days = next; holder.replaceChildren(picker()); });
  const holder = el("div", {}, picker());

  const add = (event) => {
    event.preventDefault();
    attempt(async () => {
      await api("/api/people", { json: {
        name: name.value, role: role.value, username: username.value, password: password.value,
        hours_per_day: +perDay.value, work_days: days,
      } });
      state.outdated = true;
      await loadAll();
      render();
    });
  };

  return el("div", {},
    el("h1", {}, "Team"),
    el("p", { class: "hint" }, "Tasks are matched on role, and each person's share of the work follows their weekly hours. Each person signs in with the username and password you set here to see their own tasks."),
    el("form", { class: "card section add-person", onsubmit: add },
      el("label", { class: "field" }, "Name", name),
      el("label", { class: "field" }, "Role", role),
      el("label", { class: "field" }, "Username", username),
      el("label", { class: "field" }, "Password", password),
      el("label", { class: "field" }, "Hours a day", perDay),
      el("div", { class: "field wide" }, el("label", { class: "field", style: "margin-bottom:3px" }, "Working days"), holder),
      el("button", { class: "primary", type: "submit" }, "Add person")),
    peopleSection());
}

function peopleSection() {
  if (!state.people.length) return el("div", { class: "card empty section" }, "Nobody added yet.");

  const save = (person, changes) => attempt(async () => {
    const updated = await api(`/api/people/${person.id}`, { method: "PUT", json: { ...person, ...changes } });
    Object.assign(person, updated);
    state.outdated = true;
    state.plan = await api("/api/plan");
    return true;
  }).then((saved) => {
    if (!saved || "work_days" in changes) render();
  });

  const rows = state.people.map((person) => {
    const edit = (key, attrs, parse = (v) => v) => el("input", {
      value: person[key] ?? "", ...attrs,
      onchange: (e) => save(person, { [key]: parse(e.target.value) }),
    });
    const newPassword = el("input", {
      type: "password", autocomplete: "new-password", "aria-label": `New password for ${person.name}`,
      placeholder: person.username ? "Unchanged" : "Not set",
      onchange: (e) => {
        const password = e.target.value;
        e.target.value = "";
        if (password) save(person, { password }).then(() => toast(`Password updated for ${person.name}.`));
      },
    });
    return el("tr", {},
      el("td", {}, edit("name", { "aria-label": "Name" })),
      el("td", {}, edit("role", { list: "roles", "aria-label": "Role" })),
      el("td", {}, edit("username", { "aria-label": "Username", autocomplete: "off", placeholder: "No login yet" }, (v) => v || null)),
      el("td", {}, newPassword),
      el("td", { class: "num" }, edit("hours_per_day", { type: "number", min: "0.25", max: "24", step: "0.25", "aria-label": "Hours a day" }, Number)),
      el("td", {}, dayPicker(person.work_days, (next, box) => {
        if (!next.length) { box.checked = true; return toast("A person needs at least one working day."); }
        save(person, { work_days: next });
      })),
      el("td", {}, el("button", {
        class: "icon", "aria-label": `Remove ${person.name}`,
        onclick: () => {
          if (!confirm(`Remove ${person.name}? Their unfinished work goes back to be re-planned.`)) return;
          attempt(async () => {
            await api(`/api/people/${person.id}`, { method: "DELETE" });
            state.outdated = true;
            await loadAll();
            render();
          });
        },
      }, "✕")));
  });

  return el("section", { class: "section" },
    el("h2", {}, `People (${state.people.length})`),
    el("div", { class: "card scroll" }, el("table", {},
      el("thead", {}, el("tr", {}, ["Name", "Role", "Username", "New password", "Hours a day", "Working days", ""].map((h) => el("th", {}, h)))),
      el("tbody", {}, rows))));
}

(async () => {
  try {
    await loadSession();
  } catch (error) {
    document.getElementById("view").textContent = `Could not reach the server: ${error.message}`;
  }
})();

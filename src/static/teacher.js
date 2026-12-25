"use strict";

const $ = (id) => document.getElementById(id);
const REFRESH_SECONDS = 5;
const RUBRIC_POINTS = 10;
const STATUS = { needs_review: "Needs review", approved: "Approved", unfinished: "Unfinished" };

let exams = [];
let sessions = [];
let current = null;
let unsaved = false;
let editing = ""; // id of the problem being changed, or empty for a new one
let savedProblem = "";

async function api(path, method = "GET", body) {
  const options = { method };
  if (body !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch("/api/teacher" + path, options);
  } catch {
    throw new Error("Can't reach the exam server.");
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = data && typeof data.detail === "string" ? data.detail : null;
    const error = new Error(detail || "Something went wrong. Please try again.");
    error.status = response.status;
    throw error;
  }
  return data;
}

// All text goes in as text, never as HTML: it comes from students and a model.
function make(tag, className = "", text = "") {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

function open(id) {
  const views = ["sign-in-view", "list-view", "sessions-view", "problems-view", "problem-view", "exam-view"];
  for (const view of views) $(view).hidden = view !== id;
}

function signIn(message = "") {
  exams = [];
  sessions = [];
  current = null;
  unsaved = false;
  $("rows").replaceChildren();
  $("session-rows").replaceChildren();
  $("problem-rows").replaceChildren();
  $("problem-form").reset();
  $("rubric-rows").replaceChildren();
  $("messages").replaceChildren();
  $("sign-in-error").textContent = message;
  open("sign-in-view");
  $("password").focus();
}

// Shows an error in place, or the sign-in page if the session has ended.
function fail(error, box) {
  if (error.status === 401) signIn("Please sign in again.");
  else box.textContent = error.message;
}

const when = (iso) =>
  new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

// Class sessions use IDs; command-line and practice exams have a name or nothing.
const who = (e) => [e.student_id, e.student].filter(Boolean).join(" ") || "(no name)";

// ---- list ----

function drawList() {
  const search = $("search").value.trim().toLowerCase();
  const filter = $("filter").value;
  const session = $("session-filter").value;
  const shown = exams.filter((e) =>
    (!filter || e.status === filter) &&
    (!session || e.session === session) &&
    `${e.student} ${e.student_id} ${e.title}`.toLowerCase().includes(search));
  const focused = $("rows").contains(document.activeElement) ? document.activeElement.hash : "";
  $("rows").replaceChildren(...shown.map((e) => {
    const row = make("tr");
    const name = make("td");
    const link = make("a", "", who(e));
    link.href = "#" + e.id;
    name.append(link);
    row.append(
      name,
      make("td", "number", e.seat ?? "–"),
      make("td", "", e.session_name || e.session || "–"),
      make("td", "", e.counts ? e.title : e.title + " (not counted)"),
      make("td", "nowrap", when(e.started_at)),
      make("td", "nowrap status-" + e.status, STATUS[e.status]),
      make("td", "number", e.answers),
      make("td", "number", e.ai_score === null ? "–" : `${e.ai_score}/${e.max_score}`),
      make("td", "number", e.final_score === null ? "–" : `${e.final_score}/${e.max_score}`),
    );
    return row;
  }));
  if (focused) $("rows").querySelector(`a[href="${focused}"]`)?.focus({ preventScroll: true });
  const waiting = exams.filter((e) => e.status === "needs_review").length;
  $("count").textContent = exams.length
    ? `Showing ${shown.length} of ${exams.length}. ${waiting} to review. This list updates by itself.`
    : "No exams yet. They will appear here by themselves.";
}

// Two sessions can share a name, so the code is shown too.
function drawSessionFilter() {
  const chosen = $("session-filter").value;
  $("session-filter").replaceChildren(
    new Option("All", ""),
    ...sessions.map((s) => new Option(`${s.name} (${s.code})`, s.code)));
  $("session-filter").value = sessions.some((s) => s.code === chosen) ? chosen : "";
  drawExportLink();
}

function drawExportLink() {
  const session = $("session-filter").value;
  $("export").href = "/api/teacher/export.csv" + (session ? "?session=" + session : "");
  $("export").textContent = session ? "Export this session" : "Export CSV";
}

const getList = () => Promise.all([api("/exams"), api("/sessions")]);

async function showList() {
  current = null;
  $("list-error").textContent = "";
  try {
    const [foundExams, found] = await getList();
    exams = foundExams;
    sessions = found.sessions;
    drawSessionFilter();
    drawList();
    $("list-stale").textContent = "";
  } catch (error) {
    if (error.status === 401) return signIn();
    $("list-stale").textContent = error.message;
  }
  open("list-view");
}

// Redraws only what changed, so an open menu or selected text is left alone.
async function refreshList() {
  if ($("list-view").hidden || document.hidden) return;
  const failedBefore = $("list-stale").textContent !== "";
  let problem = "";
  try {
    const [foundExams, found] = await getList();
    if ($("list-view").hidden) return; // the teacher opened something else meanwhile
    const changed = (a, b) => failedBefore || JSON.stringify(a) !== JSON.stringify(b);
    if (changed(sessions, found.sessions)) {
      sessions = found.sessions;
      drawSessionFilter();
    }
    if (changed(exams, foundExams)) {
      exams = foundExams;
      drawList();
    }
  } catch (error) {
    if ($("list-view").hidden) return;
    if (error.status === 401) return signIn("Please sign in again.");
    problem = error.message + " This list may be out of date.";
  }
  if ($("list-stale").textContent !== problem) $("list-stale").textContent = problem;
}

async function keepListFresh() {
  await refreshList();
  setTimeout(keepListFresh, REFRESH_SECONDS * 1000);
}

// ---- class sessions ----

function drawSession(session) {
  const row = make("tr");
  const code = make("td");
  code.append(make("span", "class-code", session.code));
  const action = make("td");
  const button = make("button", "secondary", session.is_open ? "Close" : "Reopen");
  button.type = "button";
  button.setAttribute("aria-label", `${button.textContent} ${session.name}`);
  button.addEventListener("click", async () => {
    button.disabled = true;
    $("sessions-error").textContent = "";
    try {
      const changed = await api("/sessions/" + session.code, "PUT", { is_open: !session.is_open });
      row.replaceWith(drawSession(changed));
    } catch (error) {
      button.disabled = false;
      fail(error, $("sessions-error"));
    }
  });
  action.append(button);
  row.append(
    make("td", "", session.name),
    code,
    make("td", "", session.problems.join(", ")),
    make("td", "nowrap", session.minutes ? `${session.minutes} min` : "None"),
    make("td", "nowrap", when(session.created_at)),
    make("td", "nowrap", session.is_open ? "Open" : "Closed"),
    action,
  );
  return row;
}

function drawProblemChoice(problem) {
  const label = make("label", "check");
  const box = make("input");
  box.type = "checkbox";
  box.value = problem.id;
  label.append(box, problem.title);
  return label;
}

async function showSessions() {
  current = null;
  $("sessions-error").textContent = "";
  $("session-form-error").textContent = "";
  try {
    const found = await api("/sessions");
    $("sessions-table").hidden = !found.sessions.length;
    $("session-rows").replaceChildren(...found.sessions.map(drawSession));
    $("session-problems").replaceChildren(...found.problems.map(drawProblemChoice));
  } catch (error) {
    if (error.status === 401) return signIn();
    $("sessions-error").textContent = error.message;
  }
  open("sessions-view");
  window.scrollTo(0, 0);
}

// ---- problems ----

// General enough for any problem. A teacher gets better questions by making them specific.
const NEW_PROBLEM = {
  title: "",
  question: "",
  model_answer: "",
  rubric: [
    { id: "correctness", description: "The code gives the right result for every input.", points: 6 },
    { id: "explanation", description: "Correctly explains how their code works.", points: 4 },
  ],
  tiers: {
    hard: "Ask for any part of the question not answered yet. Give no hints.",
    medium: "Take one part at a time. Ask how the student would do that part by hand, and what the code needs to remember or check.",
    easy: "Use one very small example. Go through it one step at a time and ask what happens at each step, then ask for just that piece of code.",
  },
};

function drawProblem(problem) {
  const row = make("tr");
  const actions = make("div", "row-actions");
  const link = (text, action) => {
    const node = make("a", "", text);
    node.href = `#problems/${action}/${problem.id}`;
    node.setAttribute("aria-label", `${text} ${problem.title}`);
    actions.append(node);
  };
  if (problem.can_edit) link("Edit", "edit");
  link("Copy", "copy");
  const cell = make("td");
  cell.append(actions);
  row.append(
    make("td", "", problem.title),
    make("td", "", problem.rubric.map((c) => `${c.id} ${c.points}`).join(", ")),
    make("td", "nowrap", !problem.added ? "Built in" : problem.can_edit ? "Added" : "Added, in use"),
    cell,
  );
  return row;
}

async function showProblems(message = "") {
  current = null;
  $("problems-error").textContent = message;
  $("problems-saved").textContent = savedProblem;
  savedProblem = "";
  try {
    $("problem-rows").replaceChildren(...(await api("/problems")).map(drawProblem));
  } catch (error) {
    if (error.status === 401) return signIn();
    $("problems-error").textContent = error.message;
  }
  open("problems-view");
  window.scrollTo(0, 0);
}

function field(text, tag, values) {
  const label = make("label", "", text);
  label.append(Object.assign(make(tag), values));
  return label;
}

function addCriterion(item = { id: "", description: "", points: "" }) {
  const row = make("div", "rubric-row");
  const remove = make("button", "secondary", "Remove");
  remove.type = "button";
  remove.addEventListener("click", () => {
    row.remove();
    unsaved = true;
    drawRubricTotal();
    $("add-criterion").focus();
  });
  row.append(
    field("Name", "input", { name: "name", value: item.id, required: true, maxLength: 40 }),
    field("What the student must show", "textarea",
      { name: "description", value: item.description, required: true, maxLength: 500, rows: 2, className: "prose" }),
    field("Points", "input",
      { name: "points", type: "number", min: 1, max: RUBRIC_POINTS, step: 1, value: item.points, required: true }),
    remove,
  );
  $("rubric-rows").append(row);
  return row;
}

const readRubric = () => [...$("rubric-rows").children].map((row) => ({
  name: row.querySelector("[name=name]").value,
  description: row.querySelector("[name=description]").value,
  points: Number(row.querySelector("[name=points]").value),
}));

function drawRubricTotal() {
  const total = readRubric().reduce((sum, item) => sum + item.points, 0);
  $("rubric-total").textContent = `${total} of ${RUBRIC_POINTS}`;
  $("rubric-total").classList.toggle("error", total !== RUBRIC_POINTS);
}

// action: "new", "edit" or "copy"
async function showProblem(action, id) {
  current = null;
  let problem = NEW_PROBLEM;
  if (action !== "new") {
    try {
      problem = (await api("/problems")).find((p) => p.id === id);
    } catch (error) {
      if (error.status === 401) return signIn();
      return showProblems(error.message);
    }
    if (!problem) return showProblems("That problem does not exist.");
    if (action === "edit" && !problem.can_edit) {
      return showProblems("That problem can't be changed. Copy it to make a new version.");
    }
  }
  editing = action === "edit" ? id : "";
  $("problem-heading").textContent = editing ? "Edit problem" : "New problem";
  $("save-problem").textContent = editing ? "Save changes" : "Add problem";
  $("problem-error").textContent = "";
  $("problem-title").value = action === "copy" ? `${problem.title.slice(0, 73)} (copy)` : problem.title;
  $("problem-question").value = problem.question;
  $("problem-answer").value = problem.model_answer;
  $("rubric-rows").replaceChildren();
  problem.rubric.forEach(addCriterion);
  for (const tier of ["hard", "medium", "easy"]) $("tier-" + tier).value = problem.tiers[tier];
  drawRubricTotal();
  open("problem-view");
  window.scrollTo(0, 0);
}

// ---- one exam ----

function drawMessage(message) {
  const item = make("li", message.role);
  const facts = [message.role === "student" ? "Student" : "Examiner", message.tier];
  if (message.at) facts.push(new Date(message.at).toLocaleTimeString());
  if (message.pasted_chars) facts.push(`pasted ${message.pasted_chars} characters`);
  item.append(make("b", "", facts.join(" · ")), make("div", "text", message.content));
  if (message.ai_note) item.append(make("div", "ai-note", "AI evaluator: " + message.ai_note));
  return item;
}

function drawCriterion(criterion) {
  const box = make("div", "criterion");
  const row = make("div", "row");
  const label = make("label", "", criterion.id);
  const points = make("span", "points");
  const input = make("input");
  input.id = "points-" + criterion.id;
  input.type = "number";
  input.min = 0;
  input.max = criterion.max_points;
  input.step = 0.5;
  input.required = true;
  input.value = criterion.points ?? criterion.ai_points;
  input.dataset.criterion = criterion.id;
  label.htmlFor = input.id;
  points.append(input, `/ ${criterion.max_points}`);
  row.append(label, points);
  box.append(
    row,
    make("p", "", criterion.description),
    make("p", "note", `AI gave ${criterion.ai_points}: ${criterion.ai_reason}`),
  );
  return box;
}

const inputs = () => [...$("criteria").querySelectorAll("input")];

function drawTotal() {
  const total = inputs().reduce((sum, input) => sum + (Number(input.value) || 0), 0);
  $("total").textContent = `${total} / ${current.max_score} (AI draft: ${current.ai_score})`;
}

function drawAttempt() {
  $("attempt").hidden = current.another_attempt === null;
  $("attempt-text").textContent = current.another_attempt
    ? "This exam doesn't count as the student's attempt, so they can start this problem again."
    : "This exam is the student's one attempt at this problem.";
  $("attempt-button").textContent = current.another_attempt
    ? "Count this attempt" : "Allow another attempt";
}

function drawExam() {
  $("exam-title").textContent = `${who(current)}: ${current.title}`;
  $("exam-info").textContent = [
    current.seat ? "Seat " + current.seat : "",
    current.session_name || current.session,
    STATUS[current.status],
    "Started " + when(current.started_at),
    `${current.answers} ${current.answers === 1 ? "answer" : "answers"}`,
    current.time_up ? "Time ran out" : "",
    current.pasted_chars ? `${current.pasted_chars} characters pasted` : "",
    current.code ? "Exam code " + current.code : "",
    current.error ? "Stopped: " + current.error : "",
  ].filter(Boolean).join(" · ");
  $("messages").replaceChildren(...current.messages.map(drawMessage));

  drawAttempt();
  $("score-form").hidden = !current.can_score;
  $("no-score").textContent = current.can_score ? ""
    : current.status === "unfinished" ? "This exam isn't finished, so there is nothing to score."
    : "The problem's rubric has changed since this exam, so it can't be scored here.";
  $("criteria").replaceChildren(...current.criteria.map(drawCriterion));
  $("note").value = current.note;
  $("save").textContent = current.status === "approved" ? "Update score" : "Approve score";
  if (current.can_score) drawTotal();
  $("feedback-box").hidden = !current.feedback;
  $("feedback").textContent = current.feedback || "";
  $("model-box").hidden = !current.model_answer;
  $("model-answer").textContent = current.model_answer || "";
  unsaved = false;
}

async function showExam(id) {
  $("exam-error").textContent = "";
  $("saved").textContent = "";
  try {
    current = await api("/exams/" + encodeURIComponent(id));
    drawExam();
    open("exam-view");
    window.scrollTo(0, 0);
  } catch (error) {
    if (error.status === 401) signIn();
    else {
      await showList();
      $("list-error").textContent = error.message;
    }
  }
}

// The address decides what is shown, so the browser's Back button works.
let address = location.hash;
function route() {
  if (unsaved && !confirm("Leave without saving?")) {
    history.replaceState(null, "", address);
    return;
  }
  unsaved = false;
  address = location.hash || location.pathname;
  const id = decodeURIComponent(location.hash.slice(1));
  if (id === "sessions") return showSessions();
  const [page, action, key] = id.split("/");
  if (page === "problems") return action ? showProblem(action, key) : showProblems();
  return id ? showExam(id) : showList();
}

// ---- events ----

window.addEventListener("hashchange", route);
window.addEventListener("beforeunload", (event) => {
  if (unsaved) event.preventDefault();
});
$("search").addEventListener("input", drawList);
$("filter").addEventListener("change", drawList);
$("session-filter").addEventListener("change", () => {
  drawExportLink();
  drawList();
});
$("reload").addEventListener("click", showList);
document.addEventListener("visibilitychange", refreshList); // back from another tab

$("session-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const boxes = [...$("session-problems").querySelectorAll("input:checked")];
  if (!boxes.length) {
    $("session-form-error").textContent = "Choose at least one problem.";
    return;
  }
  event.submitter.disabled = true;
  try {
    await api("/sessions", "POST", {
      name: $("session-name").value,
      problem_ids: boxes.map((box) => box.value),
      minutes: Number($("session-minutes").value) || null,
    });
    $("session-name").value = $("session-minutes").value = "";
    await showSessions();
  } catch (error) {
    fail(error, $("session-form-error"));
  } finally {
    event.submitter.disabled = false;
  }
});

$("add-criterion").addEventListener("click", () => {
  unsaved = true;
  addCriterion().querySelector("input").focus();
});

$("problem-form").addEventListener("input", () => {
  unsaved = true;
  drawRubricTotal();
});

$("problem-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("problem-error").textContent = "";
  $("save-problem").disabled = true;
  const title = $("problem-title").value.trim();
  const body = {
    title,
    question: $("problem-question").value,
    model_answer: $("problem-answer").value,
    rubric: readRubric(),
    tiers: Object.fromEntries(["hard", "medium", "easy"].map((t) => [t, $("tier-" + t).value])),
  };
  try {
    if (editing) await api("/problems/" + editing, "PUT", body);
    else await api("/problems", "POST", body);
    unsaved = false;
    savedProblem = editing ? `Saved "${title}".`
      : `Added "${title}". You can now choose it when you create a class session.`;
    location.hash = "#problems";
  } catch (error) {
    // Going to the sign-in page here would throw away everything the teacher wrote.
    $("problem-error").textContent = error.status === 401
      ? "You are signed out. Open the teacher page in a new tab, sign in there, then save again here."
      : error.message;
  } finally {
    $("save-problem").disabled = false;
  }
});

// Leaves the scoring form alone, so unsaved points are not lost.
$("attempt-button").addEventListener("click", async () => {
  $("exam-error").textContent = "";
  $("attempt-button").disabled = true;
  try {
    const changed = await api(`/exams/${encodeURIComponent(current.id)}/attempt`, "PUT",
      { another: !current.another_attempt });
    current.another_attempt = changed.another_attempt;
    drawAttempt();
  } catch (error) {
    fail(error, $("exam-error"));
  } finally {
    $("attempt-button").disabled = false;
  }
});

$("sign-in-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("sign-in-error").textContent = "";
  try {
    await api("/sign-in", "POST", { password: $("password").value });
    $("password").value = "";
    await route();
  } catch (error) {
    $("sign-in-error").textContent = error.message;
  }
});

$("sign-out").addEventListener("click", async () => {
  try {
    await api("/sign-out", "POST");
    signIn();
  } catch (error) {
    fail(error, $("list-error"));
  }
});

$("score-form").addEventListener("input", () => {
  unsaved = true;
  $("saved").textContent = "";
  drawTotal();
});

$("score-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("exam-error").textContent = "";
  $("save").disabled = true;
  const points = Object.fromEntries(
    inputs().map((input) => [input.dataset.criterion, Number(input.value)]));
  try {
    current = await api(`/exams/${encodeURIComponent(current.id)}/review`, "PUT",
      { points, note: $("note").value });
    drawExam();
    $("saved").textContent = "Saved.";
  } catch (error) {
    fail(error, $("exam-error"));
  } finally {
    $("save").disabled = false;
  }
});

route();
keepListFresh();

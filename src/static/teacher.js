"use strict";

const $ = (id) => document.getElementById(id);
const REFRESH_SECONDS = 5;
const STATUS = { needs_review: "Needs review", approved: "Approved", unfinished: "Unfinished" };

let exams = [];
let sessions = [];
let current = null;
let unsaved = false;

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
  for (const view of ["sign-in-view", "list-view", "sessions-view", "exam-view"]) $(view).hidden = view !== id;
}

function signIn(message = "") {
  exams = [];
  sessions = [];
  current = null;
  unsaved = false;
  $("rows").replaceChildren();
  $("session-rows").replaceChildren();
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
  if (unsaved && !confirm("Leave without saving this score?")) {
    history.replaceState(null, "", address);
    return;
  }
  unsaved = false;
  address = location.hash || location.pathname;
  const id = decodeURIComponent(location.hash.slice(1));
  if (id === "sessions") return showSessions();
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

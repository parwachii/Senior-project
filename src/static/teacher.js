"use strict";

const $ = (id) => document.getElementById(id);
const STATUS = { needs_review: "Needs review", approved: "Approved", unfinished: "Unfinished" };

let exams = [];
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
  for (const view of ["sign-in-view", "list-view", "exam-view"]) $(view).hidden = view !== id;
}

function signIn(message = "") {
  exams = [];
  current = null;
  unsaved = false;
  $("rows").replaceChildren();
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

// ---- list ----

function drawList() {
  const search = $("search").value.trim().toLowerCase();
  const filter = $("filter").value;
  const shown = exams.filter((e) =>
    (!filter || e.status === filter) &&
    `${e.student} ${e.title}`.toLowerCase().includes(search));
  $("rows").replaceChildren(...shown.map((e) => {
    const row = make("tr");
    const name = make("td");
    const link = make("a", "", e.student || "(no name)");
    link.href = "#" + e.id;
    name.append(link);
    row.append(
      name,
      make("td", "", e.title),
      make("td", "", when(e.started_at)),
      make("td", "status-" + e.status, STATUS[e.status]),
      make("td", "number", e.answers),
      make("td", "number", e.ai_score === null ? "–" : `${e.ai_score}/${e.max_score}`),
      make("td", "number", e.final_score === null ? "–" : `${e.final_score}/${e.max_score}`),
    );
    return row;
  }));
  const waiting = exams.filter((e) => e.status === "needs_review").length;
  $("count").textContent = exams.length
    ? `Showing ${shown.length} of ${exams.length}. ${waiting} to review.`
    : "No exams yet.";
}

async function showList() {
  current = null;
  $("list-error").textContent = "";
  try {
    exams = await api("/exams");
    drawList();
    open("list-view");
  } catch (error) {
    if (error.status === 401) signIn();
    else {
      open("list-view");
      $("list-error").textContent = error.message;
    }
  }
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

function drawExam() {
  $("exam-title").textContent = `${current.student || "(no name)"}: ${current.title}`;
  $("exam-info").textContent = [
    STATUS[current.status],
    "Started " + when(current.started_at),
    `${current.answers} answers`,
    current.pasted_chars ? `${current.pasted_chars} characters pasted` : "",
    current.error ? "Stopped: " + current.error : "",
  ].filter(Boolean).join(" · ");
  $("messages").replaceChildren(...current.messages.map(drawMessage));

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
  return id ? showExam(id) : showList();
}

// ---- events ----

window.addEventListener("hashchange", route);
window.addEventListener("beforeunload", (event) => {
  if (unsaved) event.preventDefault();
});
$("search").addEventListener("input", drawList);
$("filter").addEventListener("change", drawList);
$("reload").addEventListener("click", showList);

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

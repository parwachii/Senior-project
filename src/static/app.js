"use strict";

const $ = (id) => document.getElementById(id);
const POLL_MS = 1500;
const WAITING = ["thinking", "grading"];

let code = null;
let exam = null;
let pasted = 0;
let timer = null;

// ---- server ----

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
  let response;
  try {
    response = await fetch("/api" + path, options);
  } catch {
    throw new Error("Can't reach the exam server. Check your connection.");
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

// ---- saved on this computer, so a reload or a closed tab loses nothing ----

const draftKey = () => "draft-" + code;

function remember(newCode) {
  code = newCode;
  localStorage.setItem("exam-code", code);
}

function forget() {
  clearTimeout(timer);
  if (code) localStorage.removeItem(draftKey());
  localStorage.removeItem("exam-code");
  code = exam = null;
}

// ---- drawing ----

function showStart(message = "") {
  $("exam-view").hidden = true;
  $("start-view").hidden = false;
  $("start-error").textContent = message;
  $("messages").replaceChildren();
}

function addMessage({ role, content }) {
  const item = document.createElement("li");
  const name = document.createElement("b");
  const text = document.createElement("div");
  item.className = role;
  name.textContent = role === "student" ? "You" : "Examiner";
  text.className = "text";
  text.textContent = content; // never as HTML: this is text from people and a model
  item.append(name, text);
  $("messages").append(item);
}

function statusText() {
  if (exam.status === "failed") {
    return "The examiner couldn't reply. Your answer is saved. Try again, or tell your teacher.";
  }
  if (!WAITING.includes(exam.status)) return "";
  const doing = exam.status === "grading"
    ? "That was the last question. Writing your feedback…"
    : "The examiner is thinking…";
  if (!exam.ahead) return doing;
  return `${doing} ${exam.ahead} ${exam.ahead === 1 ? "student is" : "students are"} ahead of you.`;
}

function show(next) {
  const first = exam === null;
  const justFinished = !first && exam.status !== "finished" && next.status === "finished";
  exam = next;
  $("start-view").hidden = true;
  $("exam-view").hidden = false;
  $("title").textContent = exam.title;
  $("who").textContent = exam.student;
  $("exam-code").textContent = exam.code;

  const drawn = $("messages").children.length;
  exam.messages.slice(drawn).forEach(addMessage);

  const myTurn = exam.status === "your_turn";
  const number = Math.min(exam.answers + (myTurn ? 1 : 0), exam.max_answers);
  $("progress").textContent = exam.status === "finished"
    ? "Finished"
    : `Answer ${Math.max(number, 1)} of up to ${exam.max_answers}`;
  $("status").textContent = statusText();
  $("retry").hidden = exam.status !== "failed";
  $("result").hidden = exam.status !== "finished";
  $("feedback").textContent = exam.feedback || "";

  const appearing = myTurn && $("answer-form").hidden;
  $("answer-form").hidden = !myTurn;
  if (appearing) {
    $("answer").value = localStorage.getItem(draftKey()) || "";
    $("answer").focus({ preventScroll: true });
  }
  if (!first && exam.messages.length > drawn) {
    $("messages").lastElementChild.scrollIntoView({ block: "start" });
    window.scrollBy(0, -$("exam-view").querySelector("header").offsetHeight - 16);
  }

  if (justFinished) $("result").scrollIntoView({ block: "end" });

  clearTimeout(timer);
  if (WAITING.includes(exam.status)) timer = setTimeout(refresh, POLL_MS);
}

async function refresh() {
  const wanted = code;
  try {
    const next = await api("/exams/" + encodeURIComponent(wanted));
    if (wanted !== code) return;
    $("exam-error").textContent = "";
    show(next);
  } catch (error) {
    if (wanted !== code) return;
    if (error.status === 404) {
      forget();
      showStart(error.message);
    } else if (exam) {
      $("exam-error").textContent = error.message;
      timer = setTimeout(refresh, POLL_MS * 2);
    } else {
      showStart(error.message);
    }
  }
}

// Runs an action with its button disabled, and shows any error.
async function busy(button, errorBox, action) {
  button.disabled = true;
  errorBox.textContent = "";
  try {
    await action();
  } catch (error) {
    errorBox.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

// ---- events ----

$("start-form").addEventListener("submit", (event) => {
  event.preventDefault();
  busy(event.submitter, $("start-error"), async () => {
    const body = { student: $("student").value.trim(), problem_id: $("problem").value };
    if (!body.student) throw new Error("Please enter your name.");
    remember((await api("/exams", body)).code);
    await refresh();
  });
});

$("resume-form").addEventListener("submit", (event) => {
  event.preventDefault();
  remember($("code").value.replace(/[\s-]/g, "").toUpperCase());
  busy(event.submitter, $("start-error"), refresh).then(() => {
    if (exam) $("code").value = "";
  });
});

$("answer-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const button = $("answer-form").querySelector("button");
  if (button.disabled) return;
  busy(button, $("exam-error"), async () => {
    const text = $("answer").value.trim();
    if (!text) throw new Error("Type an answer first. If you're stuck, say so.");
    const body = { text, number: exam.answers + 1, pasted_chars: pasted };
    let next;
    try {
      next = await api(`/exams/${code}/answers`, body);
    } catch (error) {
      if (error.status !== 409) throw error;
      next = await api("/exams/" + code); // it had already arrived
    }
    localStorage.removeItem(draftKey());
    $("answer").value = "";
    pasted = 0;
    show(next);
  });
});

$("retry").addEventListener("click", () =>
  busy($("retry"), $("exam-error"), async () => show(await api(`/exams/${code}/retry`, {}))));

$("leave").addEventListener("click", () => {
  forget();
  $("student").value = "";
  showStart();
});

const answer = $("answer");
let tabLeaves = false;

answer.addEventListener("input", () => localStorage.setItem(draftKey(), answer.value));
answer.addEventListener("paste", (event) => {
  pasted += event.clipboardData.getData("text").length;
});
answer.addEventListener("keydown", (event) => {
  if (event.isComposing) return;
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
    event.preventDefault();
    $("answer-form").requestSubmit();
  } else if (event.key === "Tab" && !event.shiftKey && !tabLeaves) {
    event.preventDefault();
    answer.setRangeText("    ", answer.selectionStart, answer.selectionEnd, "end");
    answer.dispatchEvent(new Event("input"));
  } else if (event.key === "Enter" && !event.shiftKey) {
    // Keep the indentation of the current line, and add a level after a colon.
    event.preventDefault();
    const line = answer.value.slice(0, answer.selectionStart).split("\n").pop();
    const indent = line.match(/^ */)[0] + (line.trimEnd().endsWith(":") && /^\s*(def|for|while|if|elif|else|with|try|except|class)\b/.test(line) ? "    " : "");
    answer.setRangeText("\n" + indent, answer.selectionStart, answer.selectionEnd, "end");
    answer.dispatchEvent(new Event("input"));
  }
  tabLeaves = event.key === "Escape";
});

// ---- start ----

(async () => {
  try {
    for (const problem of await api("/problems")) {
      $("problem").append(new Option(problem.title, problem.id));
    }
  } catch (error) {
    showStart(error.message);
    return;
  }
  code = localStorage.getItem("exam-code");
  if (code) await refresh();
  else showStart();
})();

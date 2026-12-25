"use strict";

const $ = (id) => document.getElementById(id);
const POLL_MS = 1500;
const WAITING = ["thinking", "grading"];

let needsSession = false;
let session = null; // the class this student joined
let code = null;
let exam = null;
let pasted = 0;
let timer = null;
let endsAt = null; // by this computer's clock, from the seconds the server says are left
let closing = false; // the time ran out and the last answer is being sent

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
  code = exam = endsAt = null;
}

// ---- drawing ----

function showStart(message = "") {
  $("exam-view").hidden = true;
  $("start-view").hidden = false;
  $("start-error").textContent = message;
  $("messages").replaceChildren();
  $("join-form").hidden = !needsSession || session !== null;
  $("joined").hidden = session === null;
  $("time-limit").hidden = !session?.minutes;
  $("start-form").hidden = needsSession && session === null;
  $("name-field").hidden = needsSession;
  $("id-field").hidden = !needsSession;
  $("student").required = !needsSession;
  $("student-id").required = $("seat").required = needsSession;
}

function listProblems(problems) {
  $("problem").replaceChildren(...problems.map((p) => new Option(p.title, p.id)));
}

const tidyCode = (text) => text.replace(/[\s-]/g, "").toUpperCase();

async function join(classCode) {
  session = await api("/sessions/" + encodeURIComponent(classCode));
  $("class-name").textContent = session.name;
  $("time-limit").textContent = `Time limit: ${session.minutes} `
    + (session.minutes === 1 ? "minute" : "minutes")
    + (session.problems.length > 1 ? " for each problem" : "")
    + ", from when you press Start exam. Waiting for the examiner counts too.";
  listProblems(session.problems);
  showStart();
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
  if (exam.status === "your_turn" && outOfTime()) return "Time is up.";
  if (!WAITING.includes(exam.status)) return "";
  const doing = exam.status !== "grading" ? "The examiner is thinking…"
    : (exam.time_up ? "Time is up." : "That was the last question.") + " Writing your feedback…";
  if (!exam.ahead) return doing;
  return `${doing} ${exam.ahead} ${exam.ahead === 1 ? "student is" : "students are"} ahead of you.`;
}

const outOfTime = () => endsAt !== null && Date.now() >= endsAt;

function drawClock() {
  $("time-left").hidden = endsAt === null;
  if (endsAt === null) {
    $("time-note").textContent = "";
    return;
  }
  const left = Math.max(0, Math.ceil((endsAt - Date.now()) / 1000));
  $("time-left").textContent = left
    ? `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")} left` : "Time is up";
  $("time-left").classList.toggle("low", left <= 60);
  const note = left <= 60
    ? "Less than a minute left. When the time runs out, what you have typed is sent." : "";
  // Only when it changes, so screen readers say it once.
  if ($("time-note").textContent !== note) $("time-note").textContent = note;
  if (!left && exam.status === "your_turn" && !closing) finishOnTime();
}

function show(next) {
  const first = exam === null;
  const justFinished = !first && exam.status !== "finished" && next.status === "finished";
  exam = next;
  const limited = typeof exam.seconds_left === "number";
  endsAt = limited ? Date.now() + exam.seconds_left * 1000 : null;
  closing = false;
  $("start-view").hidden = true;
  $("exam-view").hidden = false;
  $("title").textContent = exam.title;
  $("who").textContent = [
    exam.student,
    exam.student_id && "ID " + exam.student_id,
    exam.seat && "Seat " + exam.seat,
  ].filter(Boolean).join(" · ");
  $("exam-code").textContent = exam.code;

  const drawn = $("messages").children.length;
  exam.messages.slice(drawn).forEach(addMessage);

  const myTurn = exam.status === "your_turn";
  const canAnswer = myTurn && !outOfTime();
  const number = Math.min(exam.answers + (myTurn ? 1 : 0), exam.max_answers);
  $("progress").textContent = exam.status === "finished"
    ? "Finished"
    : `Answer ${Math.max(number, 1)} of up to ${exam.max_answers}`;
  $("status").textContent = statusText();
  $("retry").hidden = exam.status !== "failed";
  $("result").hidden = exam.status !== "finished";
  $("result-title").textContent = exam.time_up ? "Time is up" : "Exam finished";
  $("feedback").textContent = exam.feedback || "";

  const appearing = canAnswer && $("answer-form").hidden;
  $("answer-form").hidden = !canAnswer;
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
  drawClock();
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

// ---- answering ----

const sendButton = $("answer-form").querySelector("button");

// The saved draft is used when the page was reopened after the time ran out.
const typed = () => ($("answer").value || localStorage.getItem(draftKey()) || "").trim();

const sendAnswer = () => busy(sendButton, $("exam-error"), async () => {
  const text = typed();
  if (!text) throw new Error("Type an answer first. If you're stuck, say so.");
  const body = { text, number: exam.answers + 1, pasted_chars: pasted };
  let next;
  try {
    next = await api(`/exams/${code}/answers`, body);
  } catch (error) {
    if (error.status !== 409) throw error;
    next = await api("/exams/" + code); // it had already arrived, or came too late
  }
  localStorage.removeItem(draftKey());
  $("answer").value = "";
  pasted = 0;
  show(next);
});

// The server accepts an answer for a few seconds more, so what is typed still counts.
async function finishOnTime() {
  if (sendButton.disabled) return; // an answer is already on its way
  closing = true;
  $("answer-form").hidden = true;
  $("status").textContent = statusText();
  if (typed()) await sendAnswer();
  if (!closing) return; // sent, and the reply is shown
  clearTimeout(timer);
  timer = setTimeout(refresh, POLL_MS); // until the server ends the exam
}

// ---- events ----

$("join-form").addEventListener("submit", (event) => {
  event.preventDefault();
  busy(event.submitter, $("start-error"), async () => {
    await join(tidyCode($("class-code").value));
    $("class-code").value = "";
    $("student-id").focus();
  });
});

$("change-class").addEventListener("click", () => {
  session = null;
  showStart();
  $("class-code").focus();
});

$("start-form").addEventListener("submit", (event) => {
  event.preventDefault();
  busy(event.submitter, $("start-error"), async () => {
    const body = { problem_id: $("problem").value };
    if (session) {
      body.session = session.code;
      body.student_id = $("student-id").value;
      body.seat = $("seat").value;
    } else {
      body.student = $("student").value;
    }
    remember((await api("/exams", body)).code);
    await refresh();
  });
});

$("resume-form").addEventListener("submit", (event) => {
  event.preventDefault();
  remember(tidyCode($("code").value));
  busy(event.submitter, $("start-error"), refresh).then(() => {
    if (exam) $("code").value = "";
  });
});

$("answer-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!sendButton.disabled) sendAnswer();
});

$("retry").addEventListener("click", () =>
  busy($("retry"), $("exam-error"), async () => show(await api(`/exams/${code}/retry`, {}))));

$("leave").addEventListener("click", async () => {
  const classCode = exam.session;
  forget();
  if (!classCode) $("student").value = "";
  showStart();
  // Go back to the class, where there may be another problem to do.
  if (classCode && !session) await join(classCode).catch(() => {}); // it may be closed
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

setInterval(drawClock, 500);

(async () => {
  try {
    const found = await api("/problems");
    needsSession = found.needs_session;
    listProblems(found.problems);
  } catch (error) {
    showStart(error.message);
    return;
  }
  code = localStorage.getItem("exam-code");
  if (code) await refresh();
  else showStart();
})();

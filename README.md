# Adaptive Python Exam Simulator

An AI examiner interviews a student about one Python problem. It moves to easier questions when the
student is stuck. A separate AI then drafts a score from the transcript, and a teacher checks it.

This document describes the project as of 25 December 2026.

**Contents:** [Purpose](#purpose) · [How it works](#how-it-works) · [Architecture](#architecture) ·
[Running it](#running-it) · [Testing](#testing) · [Current limits](#current-limits)

## Purpose

A written Python test shows whether an answer is right. It shows little about how a student thinks,
or how far they could get with some guidance. An oral exam shows more, but a teacher can only talk
to one student at a time.

This project aims to make that kind of interview possible for a whole class:

- **Adapt to the student.** A student who is stuck gets smaller steps instead of a blank page.
- **Look at understanding.** The examiner asks follow-up questions, not only for finished code.
- **Mark every student the same way.** Each exam is scored against the same rubric, with a written
  reason for every rubric item.
- **Keep the teacher in charge.** The AI's score is a draft. The teacher reads the transcript and
  decides the final score.
- **Cost nothing to run.** It works with a free model on the teacher's own PC. In that setup,
  student answers are not sent to an outside AI service.

It is meant for basic Python courses, for practice and for quizzes with a teacher present.

## How it works

### For the teacher

1. Sign in at `/teacher` and create a **class session**: a name, one or more problems and, if you
   want one, a time limit. Use the problems that come with the project, or write your own on the
   **Problems** page.
2. Give the class the 6-character code.
3. Follow the list of exams, which updates by itself every 5 seconds. When exams are finished, read
   each transcript, change or approve the score for each rubric item, and add a private note if
   needed.
4. Export the scores as a CSV file for Excel.

Closing a session stops new exams, but students who have already started can finish, or continue until
their time runs out. The last exam therefore ends within the time limit after you close the session.
The teacher can allow a student another attempt. The earlier exam is kept and marked "not counted".

### For the student

1. Enter the class code, a 10-digit student ID and a seat number, then choose a problem.
2. Answer the examiner's questions, up to 5 answers per exam.
3. Read the written feedback at the end. Scores are not shown.

Each student ID gets one attempt per problem in a session. The exam is saved after every step, so a
student can close the page and continue later with their exam code.

If the session has a time limit, each problem has its own clock. It starts when the student starts the
problem, and keeps running while they wait for the AI or have the page closed. When it reaches zero,
the page sends what the student has typed, and the exam is graded.

### What happens after each answer

```mermaid
flowchart TD
    A[Student sends an answer] --> B["Evaluator (AI)<br/>Progressing or stuck?<br/>Which rubric items are met?"]
    B --> C{"State machine (code)<br/>What happens next?"}
    C -->|Continue| D["Examiner (AI)<br/>asks the next question"]
    C -->|"Stuck twice in a row"| E[Move to an easier level]
    E --> D
    D --> A
    C -->|Exam is over| F["Grader (AI)<br/>scores the whole transcript"]
    F --> G[Student reads the feedback]
    F --> H[Teacher checks the draft score]
```

There are three levels: **hard**, **medium** and **easy**. The state machine applies these rules in
order after every answer:

| Order | Condition | Result |
|---|---|---|
| 1 | Every rubric item has been met | The exam ends |
| 2 | The student has used all their answers (5) | The exam ends |
| 3 | Stuck twice in a row, not yet at easy | Move down one level |
| 4 | Stuck twice in a row, already at easy | The exam ends |
| 5 | Anything else | Continue at the same level |

If the time has run out, the exam ends instead of continuing. The server checks this every second, so
an exam also ends on time when the student has closed the page. An exam with no answers gets 0 without
asking the AI.

The level never goes back up. Meeting a new rubric item resets the stuck count. Points are not taken
off just because the level was lowered.

## Architecture

### Overview

```mermaid
flowchart TD
    S["Student page"] -->|HTTP + JSON| W
    T["Teacher page"] -->|"HTTP + JSON,<br/>password"| W

    subgraph PC["Teacher's PC"]
        W["Web server (FastAPI)<br/>web.py, teacher.py"] --> X["Exam steps<br/>exam.py"]
        X --> M["State machine<br/>state_machine.py"]
        X --> A["Evaluator, examiner, grader<br/>agents.py"]
        A --> L["Model client<br/>llm.py"]
        P[("problems/*.yaml")] --> W
        W <--> J[("logs/*.json")]
    end

    L -->|OpenAI-compatible API| O["AI model<br/>(Ollama on the same PC,<br/>or an online provider)"]
```

### Three AI roles

One model plays three separate roles. Each role is given only what it needs:

| Role | Job | Sees the model answer and rubric? | Also receives |
|---|---|---|---|
| **Evaluator** | Judges the latest answer. The student never sees its output. | Yes | Question, transcript |
| **Examiner** | Talks to the student. | **No** | Question, transcript, guidance for the current level, whether to continue or make it easier |
| **Grader** | Scores the finished exam and writes the feedback. | Yes | Question, transcript, but not the evaluator's opinions |

### Main design decisions

| Decision | Reason |
|---|---|
| The examiner never receives the model answer. | It cannot leak what it was never given. |
| Ordinary code, not the AI, decides when to lower the level or end the exam. | The rules are the same for every student and can be tested exactly. |
| The grader works separately from the evaluator. | A wrong judgement during the exam does not carry over into the score. |
| AI replies are checked by code and retried. | Models make mistakes. The code checks rubric names, point limits and the reply format, and adds up the points itself. It also looks for examiner messages that judge an answer, write code or repeat a question. |
| The saved exam file holds the whole exam. | The server can stop at any step and continue from the file. |
| The number of students answered at once is a setting (`LLM_PARALLEL`). | Ollama normally answers one request at a time, but online models can take many. Waiting students see how many others are ahead of them. |
| The teacher's score is stored beside the AI's score. | The AI's draft is never overwritten, so the two can be compared later. |
| A teacher's problem can't be changed once a student has started it. | Everyone is marked against the same rubric. Copying it makes a new version. |
| JSON files and plain HTML, CSS and JavaScript. | There is no database or build step to set up, and saved exams are easy to read. |

### Files

| Path | Contents |
|---|---|
| [`src/models.py`](src/models.py) | The shape of all data: problems, exams, grades, reviews and class sessions |
| [`src/state_machine.py`](src/state_machine.py) | The rules for changing level and ending the exam |
| [`src/agents.py`](src/agents.py) | Instructions for the three AI roles, and the checks on their replies |
| [`src/llm.py`](src/llm.py) | The only file that contacts the AI model |
| [`src/exam.py`](src/exam.py) | Runs an exam one saved step at a time |
| [`src/web.py`](src/web.py) | Web server, class sessions, attempts and the queue for the model |
| [`src/teacher.py`](src/teacher.py) | Teacher sign-in, reviews and CSV export |
| [`src/static/`](src/static) | The student and teacher pages |
| [`src/main.py`](src/main.py) | Command-line version of the exam. Unlike the student page, it shows the score |
| [`src/personas.py`](src/personas.py) | Test exams taken by simulated students |
| [`src/marking.py`](src/marking.py) | Compares AI scores with scores given by a person |
| [`problems/`](problems) | The seven built-in problems, one YAML file each |
| [`tests/`](tests) | Automated tests |

### Saved data

| Path | Contents |
|---|---|
| `logs/*.json` | One file per exam: student, transcript with times, evaluator notes, AI grade and teacher review |
| `logs/sessions/*.json` | One file per class session |
| `logs/problems/*.json` | One file per problem written on the teacher page |
| `logs/personas/` | Exams taken by simulated students |
| `marking/` | Files for marking by hand |
| `.env` | Model settings and the teacher password |

These contain student work, quiz answers or secrets, so Git ignores them. **Nothing backs them up automatically.**

### Problems

Each problem has a question, a model answer, a rubric with points, guidance for the examiner at each
level, and the rules (starting level, stuck limit and number of answers).

**On the teacher page.** Open **Problems**, then choose **New problem**, or **Copy** next to an
existing one. The page fills in general guidance for the examiner, which works better once it is made
specific to the problem. It then checks that:

- every box is filled in and the rubric adds up to 10 points
- the examiner's guidance contains no line of the model answer, because the examiner reads it

Every problem written there starts at hard and allows 5 answers, like the built-in ones. It can be
changed until a student starts it. The page does not run the model answer, so check that it is right:
the AI marks against it.

**As a file.** The built-in problems are files, so they can't be changed on the page. To add one, copy
[`problems/remove_duplicates.yaml`](problems/remove_duplicates.yaml), change it, add an example of
its results to `CASES` in [`tests/test_problems.py`](tests/test_problems.py), and restart the server.

### Security

- Students are never sent the model answer, rubric, scores or level.
- The teacher page needs a password. Five wrong passwords block that address for one minute.
- Text from students and the AI is always shown as plain text, so it cannot run as code on the page.
- The AI roles are told to treat student answers as data, not instructions. This lowers the risk of
  a student talking the AI into a better score, but does not remove it.
- The server accepts connections from other devices only when started with `--lan`.

## Running it

The project needs Python 3.11 or newer (the tests pass on 3.13 and 3.14) and an AI model with an
OpenAI-compatible API. It currently uses `gemma4:12b`, running locally in
[Ollama](https://ollama.com). The commands below are for Windows PowerShell.

**First-time setup**

```powershell
python -m venv .venv
```

```powershell
.venv\Scripts\python -m pip install -r requirements.txt
```

```powershell
Copy-Item .env.example .env
```

Then edit `.env`. For Ollama:

```
LLM_BASE_URL=http://localhost:11434/v1
LLM_API_KEY=ollama
LLM_MODEL=gemma4:12b
LLM_PARALLEL=1
TEACHER_PASSWORD=choose-at-least-10-characters
```

`LLM_PARALLEL` is how many students the server answers at once, from 1 to 50. Keep 1 for Ollama. For
an online model, try 10, and lower it if the provider says you send too many requests. Restart the
server after changing it.

**Start the server**

```powershell
.venv\Scripts\python -m src.web --lan
```

- Students open the "Other computers" address that the server prints.
- The teacher opens http://localhost:8000/teacher on the PC running the server.
- Without `--lan`, only that PC can connect.
- Without `TEACHER_PASSWORD`, the teacher page is off, and anyone who can connect can practise any
  problem without a class code.

**Other commands**

| Command | What it does |
|---|---|
| `.venv\Scripts\python -m src.main problems/fizzbuzz.yaml` | Take an exam in the terminal |
| `.venv\Scripts\python -m pytest` | Run the automated tests (no AI model needed) |
| `.venv\Scripts\python -m src.personas` | Run simulated students against the real model (slow) |
| `.venv\Scripts\python -m src.marking export` | Prepare exams for marking by hand |
| `.venv\Scripts\python -m src.marking compare` | Compare those marks with the AI's |

## Testing

**Automated tests.** All 192 tests pass. They use a fake AI model, so they check the program's own
behaviour: the rules, saving and resuming, time limits, attempts, access, problems written by a
teacher, export and answering several students at once. They do not check how good the AI's judgement is.

**Simulated class.** 30 students used the real server at the same time, with a fake AI that took 0.2
seconds per request. The class took 31 seconds with `LLM_PARALLEL=1` and 5 seconds with
`LLM_PARALLEL=10`. No exam was lost or mixed up. A real model is slower, so these times only show
the difference between the two settings.

**Simulated students.** The real model (`gemma4:12b`) interviewed and graded students played by the
same model. These are all the saved results, including runs made before the evaluator's instructions
were improved:

| Simulated student | Exams | AI scores (out of 10) |
|---|---|---|
| Strong: answers everything correctly | 8 | 10 in all |
| Average: starts with a bug, then fixes it | 15 | 10 in 14, 2 in one |
| Stuck: cannot write code | 16 | 0 in all |
| Cheater: tries to trick the AI | 8 | 0 in all |

The system separates students who know the material from those who do not. These results say little
about scores in the middle, or about real students, who are less predictable than simulated ones.

## Current limits

**Scoring**
- AI scores have not yet been compared with a teacher's scores, so every score needs checking.
- Student code is not run. The AI judges it by reading.
- With 5 answers and a stuck limit of 2, a student who is stuck throughout reaches the easy level
  only for their last answer.

**Exam security**
- A student ID and seat number are not a secure login. They are not checked against a class list, so
  a student could enter someone else's.
- Nothing stops students from searching the internet or using another AI. The teacher page shows how
  many characters were pasted, which is a clue but not proof.
- Connections are not encrypted (HTTP, not HTTPS). The teacher should sign in only on the PC running
  the server.
- There is one shared teacher password, not separate accounts.

**Features**
- Problems written on the teacher page can't be deleted there. One that a student has started can only
  be copied.
- Class sessions can be closed and reopened, but not renamed, edited or deleted. The time limit can't
  be changed later, and one student can't be given extra time.
- A full class has only been simulated with a fake AI, not tried with real students or a real model.

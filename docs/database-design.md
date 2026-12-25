# Database design

**Status:** a design, tested in PostgreSQL 18.7 on 25 December 2026. The project still saves JSON files.

## Which database

**PostgreSQL 18**, so the project can grow from one PC to an online service without changing database.

| | PostgreSQL | MySQL | SQLite |
|---|---|---|---|
| Fits one PC | Yes | Yes | Yes, and simplest |
| Fits an online service | Yes | Yes | Only a small one, on one server |
| "One attempt that counts" as a database rule | Built in | Needs a small extra rule | Built in |
| Setup | Install a server | Install a server | None |

PostgreSQL is chosen over MySQL because of the third row: the rule must cover only the attempts that
count, and a MySQL index can do that only indirectly, through a calculated value. The difference is small,
and MySQL would also work: [cafe-grader-web](https://github.com/nattee/cafe-grader-web), a grading system
with AI oral exams used at Chulalongkorn University, runs on it. SQLite needs less work today, but would
have to be replaced for a larger online service.

Version 18 is chosen over 19 because 19.0 came out only in November 2026. Moving to 19 later is a normal
upgrade.

**What it costs:** PostgreSQL runs in the background on the teacher's PC, has its own password, and is
needed for running the tests. Anyone else who installs the project must install it too.

## Tables

```mermaid
erDiagram
    problems ||--o{ rubric_items : "is marked by"
    problems ||--o{ session_problems : "is used in"
    class_sessions ||--o{ session_problems : offers
    class_sessions |o--o{ exams : contains
    problems ||--o{ exams : "is taken as"
    exams ||--o{ messages : contains
    messages ||--o| evaluations : "is judged by"
    exams ||--o{ scores : receives
    rubric_items ||--o{ scores : "is scored in"
```

| Table | One row is | Replaces |
|---|---|---|
| `problems` | One version of a problem: question, model answer, guidance and rules | `logs/problems/*.json` |
| `rubric_items` | One rubric item and its points | The rubric inside each problem |
| `class_sessions` | One class session, its code and time limit | `logs/sessions/*.json` |
| `session_problems` | One problem offered in one session | The list inside each session |
| `exams` | One student's exam: who, when, level, how it ended | `logs/*.json` |
| `messages` | One question or answer | The transcript inside each exam |
| `evaluations` | The hidden evaluator's opinion of one answer | The evaluations inside each exam |
| `scores` | One rubric item in one exam: AI points, AI reason, teacher points | The grade and review inside each exam |

The full SQL is at the end.

## Main decisions

**The AI's points and the teacher's points are separate columns** in `scores`. The teacher's score never
overwrites the AI's, and comparing the two takes one query. Totals are always added up from this
table, never saved a second time, so they can't disagree.

**A used problem is never changed.** An exam points to the exact version of the problem that the student
saw. If a built-in file is edited after students have used it, the server adds a new version and older
exams keep the old one, also when they are saved again. Today, if the rubric items change, the teacher can no longer score those exams.

**Built-in problems stay as YAML files.** They are easy to read, tested and kept in Git. The server copies
them into the database when it starts. Problems written on the teacher page are only in the database.

**One attempt is enforced twice.** The server checks first, to show a clear message. The database also
refuses a second counted attempt, in case the server ever has a mistake. Today, if a teacher allows
another attempt and later counts the first one again, both count. The page will explain why that isn't
possible instead.

**Exams can still stop and continue anywhere.** Each step is saved in one transaction: all of it is saved,
or none of it.

**Student IDs are text,** so a leading 0 is kept.

## What changes in the project

| Part | Change |
|---|---|
| `src/storage.py` (new) | The only file with SQL. Saves and loads problems, sessions and exams |
| `src/web.py`, `src/teacher.py` | Use `storage.py` instead of files |
| `src/main.py`, `src/marking.py`, `src/personas.py` | Use `storage.py`. Simulated exams go in their own database, so they never mix with real ones |
| `src/import_json.py` (new) | Copies the existing JSON files into the database, once |
| `requirements.txt` | Adds `psycopg[binary,pool]`, which connects Python to PostgreSQL |
| `.env` | One new setting, `DATABASE_URL`. Without it, the server stops with a clear message |
| Tests | Use a separate database, `exam_test`, and never the real one |
| Exam rules, AI prompts, student page | No change |
| Teacher page | No change at first. A results page can follow |

Two details to handle in `storage.py`:

- PostgreSQL can't store the invisible NUL character in text, so remove it from students' answers.
- Set each connection's time zone to UTC, so times come back exactly as they were saved.

## Setup and safety

- PostgreSQL accepts connections only from the same PC. Students connect to the web server, never to the
  database. This is the installer's own setting, and it was checked on the teacher's PC.
- The project gets its own database user, `exam_app`, which can open only the project's databases. It never
  uses the main `postgres` user. By default, any user can open any database, so the setup must also run
  this (and the same for `exam_test` and the simulated exams):

  ```
  REVOKE ALL ON DATABASE exam FROM PUBLIC;
  REVOKE CONNECT ON DATABASE postgres, template1 FROM PUBLIC;
  ```

- The password is only in `.env`, which is never uploaded.

## Backups

The data is no longer in the project folder, so copying `logs/` no longer saves it. Each time the server
starts, it will save a backup in `logs/backups/` with PostgreSQL's own tool, `pg_dump`, and keep the last
10. These are on the same PC, so also copy one to a USB drive or another computer after each class.

## Going online later

The database can move by restoring a backup on the new server and changing `DATABASE_URL`. A database is
only one part of going online. The project would also need:

- HTTPS, and a real login for students
- an online AI model, because students could no longer use the one on the teacher's PC
- a change to the web server before it can run on **more than one server**: the waiting queue, the exam
  clock and teacher sign-ins are kept in its memory. One server is enough for a few classes.

## Moving the existing exams

1. Read every JSON file and save it in a new database.
2. Load each exam back and compare it with its file. If anything differs, stop and change nothing.
3. Leave the JSON files where they are. They are not deleted.

## What was tested

The SQL at the end of this document was run in a temporary PostgreSQL 18.7, with copies of the saved
exams. The project's code and saved files were not changed.

| Test | Result |
|---|---|
| 52 exams (5 real, 47 simulated) and the 7 built-in problems saved and loaded back | All identical |
| An answer with Thai text, emoji and SQL commands | Stored as plain text, identical |
| A second counted attempt, deleting a used problem, a message without an exam, an unknown level, negative points | All refused by the database |
| An old exam after its problem got a new version | Unchanged |
| 70 students starting at the same moment, each sending the request twice | 70 exams started, 70 second attempts refused |
| 70 students saving 10 times each at the same moment | No errors, no mixed-up exams, slowest save 0.14 seconds |
| Reading the exam list with 600 exams | 2.5 ms, compared with 94 ms from files |
| Reading the exam list with 3,000 exams | 12 ms, compared with 355 ms from files |
| PostgreSQL stopped without warning while saving | No confirmed save lost, every exam complete |
| Backup with `pg_dump`, restored into a new database | All exams identical, rules still work |

These tests used the database directly. A simulated class of 70 through the web server, and a server that
reconnects after PostgreSQL restarts, can be tested only when `storage.py` exists. A power cut was not
tested.

## What this makes possible

- **Results page:** average score per problem, and which rubric items students miss most.
- **Student progress:** every exam by one student, across sessions.
- **AI against teacher:** where the AI's points differ from the teacher's.
- Later: lecture material for scoring, starting a class together, extra time, a class list, and separate
  teacher accounts. These tables don't cover them yet. Each needs an addition, not a redesign.

A database does not make the AI faster or its scores better, and it does not replace a student login.

## Order of work

1. Install PostgreSQL and test this design in it. (Done.)
2. Create the databases and the `exam_app` user.
3. Build `storage.py` and its tests.
4. Switch the server and the command-line tools to it.
5. Import the existing exams and add the backups.
6. Update the README and test everything again, in the browser and with a simulated class of 70.
7. Add the results page.

## Full SQL

```sql
-- Problems and rubrics

CREATE TABLE problems (
    id              integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    slug            text NOT NULL,               -- 'fizzbuzz', 'custom_reverse_a_word'
    version         integer NOT NULL DEFAULT 1,  -- a used problem is never changed, only replaced
    source          text NOT NULL CHECK (source IN ('built_in', 'teacher')),
    is_current      boolean NOT NULL DEFAULT true,
    title           text NOT NULL,
    question        text NOT NULL,
    model_answer    text NOT NULL,
    guidance_hard   text NOT NULL,
    guidance_medium text NOT NULL,
    guidance_easy   text NOT NULL,
    start_level     text NOT NULL CHECK (start_level IN ('hard', 'medium', 'easy')),
    stuck_limit     integer NOT NULL CHECK (stuck_limit >= 1),
    max_answers     integer NOT NULL CHECK (max_answers >= 1),
    created_at      timestamptz NOT NULL,
    UNIQUE (slug, version)
);
CREATE UNIQUE INDEX one_current_version ON problems (slug) WHERE is_current;

CREATE TABLE rubric_items (
    id          integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    problem_id  integer NOT NULL REFERENCES problems (id) ON DELETE CASCADE,
    position    integer NOT NULL,
    name        text NOT NULL,                   -- 'correctness'
    description text NOT NULL,
    points      integer NOT NULL CHECK (points > 0),
    UNIQUE (problem_id, name)
);

-- Class sessions

CREATE TABLE class_sessions (
    code       text PRIMARY KEY,                 -- the 6 characters students type
    name       text NOT NULL,
    minutes    integer CHECK (minutes BETWEEN 1 AND 300),  -- empty: no time limit
    is_open    boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL
);

CREATE TABLE session_problems (
    session_code text NOT NULL REFERENCES class_sessions (code) ON DELETE CASCADE,
    problem_id   integer NOT NULL REFERENCES problems (id),
    position     integer NOT NULL,
    PRIMARY KEY (session_code, problem_id)
);

-- Exams

CREATE TABLE exams (
    id           integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code         text UNIQUE,                    -- the student's code; empty for terminal exams
    problem_id   integer NOT NULL REFERENCES problems (id),
    session_code text REFERENCES class_sessions (code),
    student_id   text NOT NULL DEFAULT '',       -- text, so a leading 0 is kept
    student_name text NOT NULL DEFAULT '',
    seat         integer,
    counts       boolean NOT NULL DEFAULT true,  -- false: another attempt allowed
    model        text NOT NULL,                  -- which AI was used
    started_at   timestamptz NOT NULL,
    ends_at      timestamptz,
    finished_at  timestamptz,
    level        text NOT NULL CHECK (level IN ('hard', 'medium', 'easy')),
    turn         integer NOT NULL DEFAULT 0,
    stuck_streak integer NOT NULL DEFAULT 0,
    end_reason   text CHECK (end_reason IN ('completed', 'stuck_at_easiest', 'max_turns', 'time_up')),
    error        text,
    feedback     text,                           -- from the AI, shown to the student
    teacher_note text NOT NULL DEFAULT '',       -- private
    reviewed_at  timestamptz                     -- empty until the teacher approves
);

-- One attempt that counts, per student and problem in a class session.
CREATE UNIQUE INDEX one_attempt ON exams (session_code, problem_id, student_id)
    WHERE session_code IS NOT NULL AND counts;
CREATE INDEX exams_by_problem ON exams (problem_id);
CREATE INDEX exams_by_student ON exams (student_id);

CREATE TABLE messages (
    exam_id      integer NOT NULL REFERENCES exams (id) ON DELETE CASCADE,
    position     integer NOT NULL,               -- 0 is the question itself
    role         text NOT NULL CHECK (role IN ('examiner', 'student')),
    level        text NOT NULL CHECK (level IN ('hard', 'medium', 'easy')),
    content      text NOT NULL,
    sent_at      timestamptz,
    pasted_chars integer NOT NULL DEFAULT 0,
    PRIMARY KEY (exam_id, position)
);

-- The hidden evaluator's opinion of each student answer. Never sent to students.
CREATE TABLE evaluations (
    exam_id   integer NOT NULL,
    position  integer NOT NULL,
    status    text NOT NULL CHECK (status IN ('progressing', 'stuck')),
    items_met text[] NOT NULL,                   -- {correctness, zero}
    rationale text NOT NULL,
    PRIMARY KEY (exam_id, position),
    FOREIGN KEY (exam_id, position) REFERENCES messages (exam_id, position) ON DELETE CASCADE
);

-- One row per exam and rubric item. The AI's points and the teacher's are separate columns.
CREATE TABLE scores (
    exam_id        integer NOT NULL REFERENCES exams (id) ON DELETE CASCADE,
    rubric_item_id integer NOT NULL REFERENCES rubric_items (id),
    met_at_level   text CHECK (met_at_level IN ('hard', 'medium', 'easy')),
    ai_points      integer CHECK (ai_points >= 0),
    ai_reason      text,
    teacher_points double precision CHECK (teacher_points >= 0),
    PRIMARY KEY (exam_id, rubric_item_id)
);
CREATE INDEX scores_by_item ON scores (rubric_item_id);
```

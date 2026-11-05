# Task Assigner

An admin adds people (role, hours a day, working days, login) and tasks (typed, pasted
or uploaded as a document). The app then produces a day-by-day plan for each person that
matches tasks to roles, meets deadlines where possible, and shares work evenly. Each
person signs in to see and tick off their own tasks.

## Run it

| To use it | Double-click | Then open |
|---|---|---|
| Only on this computer | `run.bat` | http://127.0.0.1:8000 |
| With your team, on the same Wi-Fi or office network | `run_network.bat` | The address it prints, such as http://192.168.1.20:8000 |

Windows may ask to allow access through the firewall the first time you use
`run_network.bat`. Allow it on private networks only. The app must stay running, and
this computer must stay on, for people to reach it. Team members in other places need
it hosted online.

## Accounts

- **Admin:** set by `ADMIN_USERNAME` and `ADMIN_PASSWORD` in `.env`. Restart after changing them.
- **Team members:** the admin sets a username and password when adding someone on the
  Team tab, and can reset the password there at any time. People can also change their
  own password from their page.

Team members see only their own tasks. Passwords are stored as scrypt hashes, so nobody
can read them back, including the admin.

To set it up on a new machine:

```
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env
```

Then add your keys to `.env`.

## Connect Neon

Paste your connection string after `DATABASE_URL=` in `.env` and restart. Tables are
created automatically. The status text at the top right changes to "Neon Postgres".

While `DATABASE_URL` is empty, data goes to a local `task_assigner.db` file. That data
is not copied to Neon when you switch.

## How it works

| Step | Done by | File |
|---|---|---|
| Read tasks from text or documents (PDF, DOCX, XLSX, CSV, TXT, MD) | LLM: Groq, then Mistral, then Google if one fails | `app/llm.py`, `app/documents.py` |
| Admin checks and corrects what was read | You | Tasks tab |
| Choose the closest role when nobody has the one a task asks for | LLM, checked against the team's roles | `app/llm.py`, `app/planning.py` |
| Choose who does each task, and when | OR-Tools optimiser, not an LLM | `app/scheduler.py` |

The planner works through these rules in order:

1. **Role:** a task goes to someone with the matching role (case is ignored). If nobody
   has that role, the AI picks the closest role on the team, and the task appears under
   Needs attention. If the AI can't answer, it goes to the role with the most spare
   time. Every task gets an owner unless the team is empty.
2. **Deadlines:** it puts as many tasks on time as possible. High priority counts 3x
   Normal, and Normal counts 3x Low, so low-priority work gives way when there
   isn't enough time.
3. **Fairness:** within each role, work follows weekly hours, so someone on 4h a day
   gets half the work of someone on 8h a day.

Each person then works earliest deadline first, finishing one task before the next.

Saving new tasks generates the plan straight away. Ticking a block records that work.
Generating the plan again only schedules what is left, and a started task stays with
the person who started it.

## Reports

The admin's Reports tab opens two printable PDFs:

- **Today's task completion:** each person's tasks for today, done or not done, plus
  earlier work still unfinished.
- **All tasks completion:** every task for every person, with hours done, hours left and status.

Ticks aren't timestamped, so reports show what is finished, not when it was finished.

## Limits

- **No task dependencies.** The planner doesn't know that one task must wait for
  another. To force an order, give the earlier task an earlier deadline.
- **One owner per task.** Shares can differ by up to the size of a task. The AI splits
  work over 16 hours, and you can split tasks yourself.
- **Fairness is per role.** Different roles can't take each other's tasks, so a lone
  designer can be busier than three developers.
- **Plans use remaining work only.** Past hours don't count towards fairness.
- **Scanned PDFs have no text** and need OCR first.
- **No HTTPS by itself.** On `run_network.bat`, logins travel unencrypted, so use it on
  trusted networks only. Host it behind HTTPS before putting it on the internet.

## Tests

```
.venv\Scripts\python.exe -m pytest tests -q
```

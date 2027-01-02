<p>
<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="assets/header.webp">
  <img src="assets/header-motion.webp" alt="Request Triage: a radio telescope drawn with the project's own code" width="100%">
</picture>
</p>

Reads a CSV of free-form messages, as people write them in Slack, Telegram and email, and gives each one a category, a department, a priority and a list of actions. It is for an internal team that gets requests from everyone else and has to decide what to do first. A Gemini model reads the messages, the code checks its answers.

**[Open the live demo](https://latkoartem.github.io/request-triage-llm/)**: the saved run of the model as the queue of a support desk, in English and Ukrainian. Open "Ask first" or "Mistakes" to see the hard cases. In "Your message" you can write your own: keyword rules answer it right in the browser, not the model. For your own messages and the model, see [Run it](#run-it).

<img src="assets/screens/demo.webp" alt="The queue in English: on the left requests with priority, department, category and channel, on the right the open one. It shows the message as it was written, then what Gemini understood: the subject, what to do, and every field next to the correct answer" width="100%">

This is a test assignment for an AI Engineer position. The messages, the prompt and the comments in the code are in Ukrainian. The harder set of messages, its labels, the page and the English translation were added later and are not part of the assignment.

| Same as my label | Gemini, first set | Keyword rules, first set | Keyword rules, harder set | Always the most common answer, harder set |
|---|---|---|---|---|
| Category | 17/18 | 17/18 | 2/20 | 8/20 |
| Department | 18/18 | 18/18 | 9/20 | 4/20 |
| Priority | 18/18 | 18/18 | 9/20 | 8/20 |
| Ask first (`needs_clarification`) | 18/18 | 17/18 | 17/20 | 17/20 |

The keyword rules in `demo.py` were written for the first set, and there they score almost the same as Gemini. So the first set does not show what the model is worth. On the harder set the rules fall apart. Gemini has not been run on the harder set yet, this needs a key. All numbers come from `evaluate.py`, and [the section about quality](#how-good-are-the-answers) explains their limits.

<img src="assets/divider.webp" alt="" width="100%">

## One request, start to finish

```mermaid
flowchart LR
  A["Messages<br/>CSV"]:::warm --> B["Gemini<br/>or keyword rules"]:::soft --> C["Checks<br/>Pydantic, retries"]:::soft --> D["Duplicates<br/>second pass"]:::soft --> E["Tickets<br/>and a report"]:::cool
  E ~~~ F[" "]:::gap ~~~ G[" "]:::gap
  classDef warm fill:#0C0F18,stroke:#FF4A1C,color:#F4F6FF
  classDef soft fill:#0C0F18,stroke:#FFB35C,color:#F4F6FF
  classDef cool fill:#0C0F18,stroke:#2F6BFF,color:#F4F6FF
  classDef gap fill:none,stroke:none
```

The program reads the messages from the CSV and sends each one to the model in its own call. It checks the shape of every answer and asks again if the answer is broken. One more call reads all the summaries and finds people who ask for the same thing. Then the tickets and a report are written to `output`.

Message `REQ-005` from Telegram. In English: "URGENT. By tonight we need a list of all counterparties with spending over 50k in May, accounting asks for it urgently. Can you do it fast?"

```text
ГОРИТЬ. Сьогодні до вечора треба вивантажити список усіх контрагентів з витратами
понад 50к за травень, бухгалтерія просить терміново. можете швидко?
```

Part of the saved answer in `output/output.json`: a report for the finance department, high priority, deadline "by this evening".

```json
{
  "category": "звіт/аналітика",
  "target_department": "фінанси/бухгалтерія",
  "requested_actions": ["вивантажити список усіх контрагентів з витратами понад 50к за травень"],
  "mentioned_deadline": "Сьогодні до вечора",
  "priority": "high",
  "needs_clarification": false,
  "confidence": 1.0
}
```

The search for duplicates is a separate step for a reason. `REQ-013` asks for "the same Google Ads report" as a colleague, and only a look at all the messages shows that this is `REQ-001`.

The calls to Gemini are in `llm_client.py`, the fields in `schema.py`, the report and its checks in `report.py`, the page in `html_report.py` and `report_page.html`, the keyword rules in `demo.py`, Google Sheets and Telegram in `integrations.py`. `main.py` puts them together.

## What comes out

| File | What is in it |
|---|---|
| `output/output.json` | every field of every message |
| `output/report.csv` | the main fields as a table for Excel, without the text of the message |
| `output/report.html` | the same page as the live demo: the queue, and every message next to its ticket. It is one file and opens from the disk |
| `output/report.md` | totals, urgent messages, questions to ask, possible duplicates, suspicious answers |

The same table can go to a Google Sheet, one row per message:

<img src="assets/screens/sheet.webp" alt="Google Sheet filled by the saved run: eight messages, each with its channel, time, category, department, priority, deadline and a one-sentence summary in Ukrainian" width="100%">

A short digest can go to Telegram. This is the end of the digest sent after the saved run, with three urgent messages and three that need a question first:

<img src="assets/screens/telegram.webp" alt="Telegram message in Ukrainian: three urgent requests, REQ-005, REQ-007 and REQ-017, and three that need clarification, REQ-002, REQ-011 and REQ-014" width="100%">

Some fields need a word of explanation:

- `target_department` comes from a fixed list. With free text the same department could come back as "Sales" and "sales team", and the totals would fall apart.
- `clarifying_questions` go with every vague message. For "guys, need a bot" the model writes what to ask, so the ticket can go back at once.
- `mentioned_deadline` is a quote, not a date. "By the end of the month" stays as it was written.
- `priority_reason` explains the priority in one sentence, so a person can disagree with it.

## When the model is wrong

- **The answer has a wrong shape.** Gemini gets the schema with the request, and Pydantic checks the answer again. After a cut-off or empty answer, a used-up quota or a server error the request is repeated, up to three attempts in total, with growing pauses.
- **Google refuses the key or the model.** Every other message would fail the same way, so the run stops at the first refusal, shows the reason and keeps the files of the previous run.
- **One message still fails.** It stays in the output with the status `fallback`, the error and a note that a person has to read it. The search for duplicates leaves it out. The next run tries it again.
- **The search for duplicates fails.** It gets the same three attempts. After that the tickets are saved without links between them, and the report says that the search did not finish. The next run repeats only this step.
- **Every message fails**, for example because the quota is used up. The program stops with the reason and keeps the files of the previous run.
- **The model is not sure.** Answers with a confidence under 0.6 get their own section in the report. In the saved run these were "guys, need a bot" and "we would like some table".
- **The answer contradicts itself.** Rules look for a vague message without questions, a clear one without actions, an out-of-scope one with high priority, a deadline with low priority, and duplicates in different categories. In the saved run they found that "not urgent" was stored as a deadline, the demo shows this in `REQ-014`. The prompt was corrected after that. They also flagged `REQ-001` and `REQ-013`, two duplicates in different categories. My labels have the same split, so the first table counts both as correct.

## How good are the answers

I labelled the 18 messages by hand in `eval_gold.csv`. `evaluate.py` compares four fields that can be right or wrong and prints every disagreement:

<img src="assets/screens/evaluate.webp" alt="Output of python evaluate.py: category 17 of 18, department, priority and needs_clarification 18 of 18, and one disagreement about the category of REQ-006" width="100%">

`REQ-006` asks for a service that summarises a weekly data export. My label is automation, the model says report. Both can be defended.

The numbers are not accuracy on new messages, for three reasons:

- Keyword rules written for these same messages score almost as well as the model. The set is too small and too familiar.
- I wrote the labels after I had seen the answers of the model.
- The prompt uses some of these messages as examples, `REQ-011` word for word.

The set is useful for one thing: it shows when a change of the prompt breaks what worked before.

**The harder set.** `hard_requests.csv` has 20 more messages, which I invented. They either avoid the words that the rules look for or use them in another sense: irony ("Wonderful, the spending figures on the screen are all zeros again"), three requests in one message, a calm "everything is on fire" about an office party, and an outage told without any urgent word. The labels in `hard_gold.csv` were [committed](https://github.com/LatkoArtem/request-triage-llm/pull/2/commits/042f3bbd307f2eca502a2a6b470cbcc1b9b538c5) before the first run and have not been changed since. They are the opinion of one person, and some of them can be argued with.

The rules get the category right in 2 of 20, which is worse than always giving the most common answer (8 of 20). They read "thanks for the bot, only it has been silent since last night" as a thank-you note. They also miss the only pair of messages about the same thing, `REQ-117` and `REQ-120`.

The demo runs the same rules on a message of yours and marks the words they reacted to:

<img src="assets/screens/own.webp" alt="Your message: the text about the silent bot on the left, the ticket on the right. The word thanks is marked, the category is Out of scope, the priority is Normal" width="100%">

**Which model.** The Gemini numbers come from `gemini-3.5-flash` and version 2 of the prompt, run on 1 August 2026. The answers themselves do not name the model, so [`output/README.md`](output/README.md) keeps these facts next to them. The code now uses `gemini-3.6-flash` and version 3, which changes only the rule for deadlines. This pair has not been run on the whole file. The old run cannot be repeated, because Google now [sends requests for 3.5 Flash to 3.6 Flash](https://aistudio.google.com/docs/deprecations). I did not compare other models.

**The messages.** The 18 messages in `input_requests.csv` are the sample for this assignment. They contain one first name, no surnames or contacts, and one link, to `example.com`. One message named a real company. That name is replaced with "our company" in the input and in the saved answers, the model saw the original.

## Run it

You need Python 3.12. The demo needs no key and sends nothing anywhere:

```bash
git clone https://github.com/LatkoArtem/request-triage-llm
cd request-triage-llm
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python main.py --demo
python evaluate.py output/demo/output.json
```

The result is in `output/demo`, open `report.html` there. It says at the top that rules made it. For the harder set:

```bash
python main.py --demo --input hard_requests.csv
python evaluate.py output/demo/output.json hard_gold.csv
```

Your own messages go into a CSV file in UTF-8 with the columns `id` and `raw_text`. Without a key the same rules read them, and they are often wrong:

```bash
python main.py --demo --input my.csv
```

`python html_report.py site` builds the page of the live demo. It takes the rules for "Your message" from `demo.py`. Its font is Fira Sans, the files and their license are in `fonts`.

### With the model

Copy `.env.example` to `.env` and set `GEMINI_API_KEY`. A key is free in [Google AI Studio](https://aistudio.google.com/apikey). Google [uses what you send with a free key](https://aistudio.google.com/docs/pricing) to improve its products, so do not send real internal messages with it.

```bash
python main.py --input my.csv  # your messages
python main.py                 # the 18 messages of the assignment
python evaluate.py
```

This writes over the saved run in `output`. `git checkout output` brings it back. A full run is 19 calls, or more if some have to be repeated. Finished answers are kept in two cache files in `output`, so a second run does not pay for them again. If you change the text, the channel or the time of a message, the model is asked about it again.

| Option | What it does |
|---|---|
| `--input my.csv` | reads your own file: UTF-8, commas, columns `id` and `raw_text`, optional `channel` and `timestamp` |
| `--limit 3` | only the first three messages |
| `--only REQ-002,REQ-017` | only these messages |
| `--no-cache` | asks the model again about the chosen messages, the cache keeps its answers about the others |

The files in `output` and the Google Sheet hold only the messages of the last run with the model. After `--limit` or `--only`, run `python main.py` without options to get all of them again. It asks the model only about messages that are not in the cache.

`.env.example` explains the other variables: `GEMINI_MODEL`, `CONCURRENCY`, `RPM`, and the settings of Google Sheets and Telegram. Both stay off until you fill them in. Every run with the model clears the first sheet of the spreadsheet before it writes.

### With Docker

```bash
docker build -t request-triage .
docker run --rm request-triage --demo
```

For a run with the model, pass the key and keep the results outside the container:

```bash
export MSYS_NO_PATHCONV=1  # only Git Bash on Windows needs this line
docker run --rm --env-file .env -v "$PWD/output:/app/output" request-triage
```

The image does not contain `credentials.json`. For Google Sheets add `-v "$PWD/credentials.json:/app/credentials.json:ro"`.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests replay the saved answers through the real Gemini SDK and compare the files with those in `output`. They also cover a used-up quota, a refused key or model, a cut-off answer, a corrected message, a failed search for duplicates, the options above, broken input files, the demo, the page, every number of the table at the top, the rules in the browser, which have to answer all 38 messages exactly like `demo.py` (this needs Node.js), and the requests to Google Sheets and Telegram. GitHub Actions runs them on every pull request, together with the demo and the Docker image.

What was checked and how:

- The demo: on a clean copy, in Docker and in the tests.
- The evaluation: on a clean copy and in the tests.
- Requests to Gemini, Google Sheets and Telegram: for this version only against stubs in the tests.
- With the real services: only the version of August 2026. The saved run and the pictures of the sheet and the digest come from it.

## What it does not do yet

- It does not read Slack, Telegram or email. The input is a CSV file, the channel is a column in it.
- The model was not run on the harder set, so there is no number that compares it with the rules on messages neither has seen.
- Repeated runs were not compared, so it is not known how often the model changes its mind.
- The cost of a run is not known. The saved run took 25,394 input and 3,571 output tokens ([`output/README.md`](output/README.md)), without the thinking tokens, which are paid as output. The code counts them now.
- A message with two tasks, like `REQ-010`, stays one ticket with a longer list of actions.
- Duplicates are searched in groups of 150 messages. A pair that falls into two groups is not found.
- Nobody tested what happens when a message tries to give orders to the model. The schema limits the fields, not the text in them.

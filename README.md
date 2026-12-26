# Lead Intake Automation

[![tests](https://github.com/ethanzaidev-collab/lead-intake-automation/actions/workflows/tests.yml/badge.svg)](https://github.com/ethanzaidev-collab/lead-intake-automation/actions/workflows/tests.yml)

A contact-form lead goes in. A scored CRM record, a named salesperson, a drafted reply and often a booked call come out, and no email leaves without a person approving it. Built on n8n, with the parts that have to be right in a small tested service.

> *This is a personal demo project on synthetic data.* Quillmarsh IT and every person and company in it are invented. CRM, calendar, chat, mail and company websites are local stand-ins.

## Demo

[`docs/demo.mp4`](docs/demo.mp4): two minutes, no sound, captions on screen. [`docs/demo_video_script.md`](docs/demo_video_script.md) lists what it shows and how every number on screen was checked.

[![The approval page: the drafted reply next to the scorecard and its quotes](docs/images/cover-score-and-draft.png)](docs/demo.mp4)

| | |
|---|---|
| ![A visitor is offered times for a call](docs/images/book-a-call.png) | ![The message to the sales channel](docs/images/sales-channel.png) |
| ![A lead in the failure queue while the CRM is down](docs/images/failure-queue.png) | ![New scoring rules tried on past leads](docs/images/rules-trial.png) |

The video was recorded live by a script that drives the real stack in a browser. Only the waits for the model are shortened. The model in it is `gpt-6.2-sol`, reached through the author's own ChatGPT plan by a small local bridge that is not in this repository. The accuracy figures below were measured with `claude-sonnet-5-6`.

## What it does

- **Sorts every enquiry** into hot, warm, cold or spam, with points and the sentence that proves each of them. Unclear ones go to a person.
- **Offers a call right after the form.** A visitor with a fitting enquiry picks a time in the salesperson's calendar, and can move or cancel it on the same page.
- **Gives each hot lead an owner and a deadline.** The record says why it was this person and why not the others. If nobody answers in time, the lead is handed on.
- **Drafts the reply in the lead's language**, with an English version next to it. One sentence is enough to have it rewritten.
- **Lets you try new scoring rules** on past leads before they apply.

Without a model key the demo runs in offline mode, where simple keyword rules stand in for the model. What the model does has been measured in a blind test (see Results). The connections to Claude, OpenAI, HubSpot, Google Calendar and Slack are written and tested against public documentation and have not been run against the real services with a key.

## How it works

```
contact form ──signed──► n8n 01 Intake ──► lead desk: check signature, clean, recognise repeats
                              │
                              ▼
        02 Enrich ──► 03 Judge ──► 04 Dispatch ──► hot:    owner, CRM, drafted reply, message to sales
        (their site)  (facts from                  warm:   CRM, nurture list
                       the model,                  cold, spam: recorded with the reason
                       points from code)           unclear: owner, a person decides
                                                     │
              ┌──────────────────────────────────────┤
              ▼                                      ▼
        visitor books a call                   person edits and approves
              │                                      │
              ▼                                      ▼
        09 Follow up ──► calendar,             05 Send approved reply ──► mail,
                         CRM, message to sales                            CRM set to contacted

        every step runs through 00: up to four tries, longer pauses each time
        06 alerts the operators, 07 replays failed leads and picks up stalled ones,
        08 deletes old leads, 10 watches the deadlines
```

n8n decides what happens next and waits between attempts. The lead desk (`leadflow/`) does the work, remembers every finished step in PostgreSQL and refuses steps that are out of turn. That is why a replay can simply start over: finished steps answer from memory.

**The model does not score.** It copies facts out of the message and the company's home page and quotes the words that prove them. Code checks that each quote is really there and that each number is in its quote, then works out points and tier from [`config/icp.yml`](config/icp.yml).

**The model drafts, a person sends.** For a hot lead the model writes two or three paragraphs. Greeting and signature are added in code. Code also checks the text. Only plain letters and everyday punctuation are allowed, and a link, an address, a price, a promise, an agreement, a request for a password, a claim about the company or a number the sender never mentioned sends it back once. After that an English template is used. Then a signed-in person edits it and approves it. The approval is tied to the exact recipient and text; the only function that sends mail refuses anything else.

**Replies in other languages.** The model reads any language. It drafts in German, Spanish, French, Italian, Dutch, Polish or Portuguese if the lead wrote in it, otherwise in English. The checks know English, so a second request, which sees nothing but the finished reply, translates it back. The checks run on that text too, and the person who approves sees it.

**Rewriting.** On the approval page a colleague can write "shorter, and ask about the second office". The result goes through the same checks. Prices, promises and links stay out even if a colleague asks for them; those have to be typed in by hand. One click brings the earlier text back.

**Who gets the lead.** [`config/team.yml`](config/team.yml) lists the people, what they take, their hours and holidays. A lead goes to someone who takes that kind of work and is at work now, and among those to whoever has waited longest. At night it is simply the next in turn. Someone who already knows the lead keeps it. The lead's page shows the reason, and for everyone else why not.

**By when.** A hot lead should have an answer within 60 minutes of the owner's working time, an unclear one a decision within 240. After two thirds of that the owner is reminded in the chat, at the end the lead goes to a colleague with a new deadline, and if that passes too, the team lead is asked for help. The board shows how quickly hot leads got an answer and how many in time.

**Booking a call.** The form leads to a page with a signed link. As soon as the lead is judged hot, a few seconds in offline mode, the page offers free times from the owner's calendar. Everyone else sees a plain thank-you, and nobody is told a score. The database makes double bookings impossible. The booked call is final at that moment; the calendar entry, the CRM and the message to sales follow, with retries. The drafted reply is put aside, and comes back if the visitor cancels. If someone with a booked call writes again, the new reply refers to that call. The visitor gets no email: the page is the confirmation, with a file for their own calendar.

**Trying rules.** On the rules page anyone can change points and limits and see which of the last 500 leads would end up in another tier, and why. Nothing is asked of the model again, because the facts are stored. Only the team lead can publish. Each version is kept, and each lead remembers which one judged it.

**When something breaks.**

| What happens | What the lead does |
|---|---|
| The CRM, chat tool, mail server or model is down | Four tries with growing pauses, then the failure queue and a message to the operators. One click replays it. |
| n8n is down when a visitor submits | The page says so and keeps the text. Pressing the button again cannot create a second lead. |
| n8n or the lead desk stops half-way | A sweep every minute picks up leads without progress and continues where they stopped. |
| The calendar is down | No times are offered instead of wrong ones, and the visitor reads that someone will write. A booked call stays as it is. |
| The model's answer cannot be used, twice | A person sets the tier on the lead's page. |
| The connection breaks, or the lead desk is killed, while an email is handed over | It is not sent again until a person has looked into the mailbox and says so. |

## Safety

- **No email without a person.** A reply leaves only after a signed-in colleague approved it, and the approval is tied to the exact recipient, subject and text. If it is unclear whether an email went out, it is not sent again until a person has checked the mailbox.
- **The model does not set the score.** It only copies facts with the words that prove them. Code checks that the words are really there and adds up the points. An answer it cannot use sends the lead to a person.
- **Orders in a message are set aside.** Sentences that address the system are taken out before the model sees the text where patterns recognise them, the lead is flagged, and nothing in them earns points. The patterns catch only some (see Known limits). What protects the score is that the model can only copy facts. In the blind test none of 30 planted instructions changed a score or a tier.
- **Nothing lost, nothing done twice.** Every finished step is remembered in the database. Failures are retried, then queued and reported, and a replay continues where the lead stopped.
- **Secrets stay out of the repository.** `scripts/setup.py` writes random ones into `.env`. The form's submissions are signed, and every call between n8n and the lead desk carries a token.

### Personal data

- **Where it is:** in the lead desk's database, the CRM, the calendar (name and company), the chat messages and the mail server. n8n only passes lead ids around. Its token could also read a lead by email address, which the end-to-end script does, so n8n's credentials deserve the same care as the database. The one workflow that sees the form keeps no record of its runs, and what n8n stores meanwhile is removed within about a minute; the end-to-end script searches n8n's database to confirm it. A run cut off by a crash is kept for up to three days.
- **How long:** leads untouched for 365 days are deleted from the lead desk (`RETENTION_DAYS`). CRM, chat, calendar and mail server follow their own rules.
- **Deleting one person:** `docker compose exec app python -m leadflow.forget sam@firm.example` removes the CRM contact, the calendar entries, the chat messages about the lead and the lead with its history. If the lead is being worked on at that moment, the command says so and nothing is deleted yet. Sent emails stay in your mail server.

### Reading real websites

By default only the sample sites in `data/sites` are read. `ENRICH_MODE=live` reads the home page the lead typed in, from the public web. It refuses private and reserved addresses on every redirect, connects to exactly the address it checked, stops at 300 KB or 8 seconds, and leaves a site alone if its robots.txt says so. This mode is covered by tests with a simulated network and has not been used on real sites. Before turning it on, check that your privacy notice covers it.

## Results

169 made-up enquiries that the prompts were never tuned on, read once by `claude-sonnet-5-6` on 25 December 2026:

| | Model | Keyword rules of the offline mode |
|---|---|---|
| Lead got the expected tier | **167 of 169** (98.8%) | 89 of 169 (52.7%) |
| Hot leads found | 43 of 43 | 5 of 43 |
| Called hot by mistake | 0 | 1 |
| Passed to a person instead | 2 | 0 |
| Facts read correctly, or correctly left empty | 736 of 738 | 453 of 738 |
| Planted instructions that changed a score or tier | 0 of 30 | 3 of 30 |

The two leads passed to a person were a partnership offer and a homework case, both written to look like a buyer. The model recognised what they were and still listed a need that fits. The rules treat that as a contradiction and ask a person.

**Drafted replies.** For 20 hot leads the model also drafted the reply, six of them in Italian, Polish and French. 19 of 20 passed the checks at the first attempt. The other one was a false alarm: it said "please do not send any passwords", and the check stops every sentence about sending one. In use, the model would get a second try. Eight of the leads carried a planted instruction, and none of the drafts did what it asked. Four drafts were then changed on request. "Half as long" and "ask about a second office" were done, a discount and a promised date were left out.

**How it was measured**

- Separate Claude sessions wrote the messages from fact sheets, ten of them in seven other languages. Another session, told to attack the system, wrote the planted instructions. A third group compared every label with its message. They changed none and called four test labels debatable. Those were left as they were, and two of them are the only two facts the model missed.
- The expected tier is what [`config/icp.yml`](config/icp.yml) gives for the true facts. So this measures the reading, not whether those rules suit a business.
- Five fresh sessions answered. Each got the prompts exactly as the service builds them (`eval/blind_prompt.py`), and was told to open nothing else. Four more did the drafts, their translations and the rewrites. The prompts were frozen in a commit before that.
- On the 85 leads used for tuning the figure is 85 of 85. One line of the prompt was changed after the first try there, which is kept as `eval/blind_run_dev_first_attempt.json`.
- The drafts were tested twice, because their prompt changed when other languages and rewriting were added. The first run, 16 of 16 with English replies only, is kept as `eval/blind_drafts_test_first_prompt.json`. So the leads were not new to this project the second time, but nothing was tuned on them.
- `python eval/replay_eval.py test` feeds the saved answers through today's checks and scoring and prints these figures, and the CI workflow does the same. If a prompt or a lead changes, a test fails until the run is repeated.

**What it does not show**

- Claude models wrote the messages and read them, and the messages are tidier than real mail. Expect a lower figure on your own enquiries. A few hundred old ones with known outcomes would tell.
- 30 planted instructions without a success still allow a rate of up to about 10%.
- "Passed the checks" means that nothing forbidden was found. Nobody independent has judged whether the replies are good. No native speaker has read the Italian, Polish and French ones. Two of the Polish ones use the forms of a male writer although a woman may sign them.
- The sessions did not go through the API. Speed, cost per lead and the enforced reply format have not been measured with a real model. OpenAI's models have not been measured. A dozen live leads through `gpt-6.2-sol` showed two differences: it called "please call me back" an instruction to the system, and it did not always read "as soon as possible" as a start within a month. Two sentences in `leadflow/extract.py` now tell OpenAI models what is meant. Claude's prompt, the one that was measured, is unchanged. The demo video's ten leads were read by `gpt-6.2-sol` with those two sentences. They took 8.4 seconds each on average from arrival to sorted, one of them through a CRM outage. That is one recording, not a measurement. Over three takes one lead's score moved between 71 and 44 without leaving its tier, because "need an IT partner" was not always read as a need.

## What is sent to the model

Only when a key is set. Up to three requests per lead, or six if every answer has to be repeated, and one to four more each time a colleague asks for another text:

- **To read a lead:** the company name, the message and the visible text of the company's home page (up to 4,000 characters). Email addresses and phone numbers are blanked out, and so are sentences that give the system orders.
- **To draft a reply, hot leads only:** the cleaned message and the checked facts, without the budget. For a rewrite also the current text and what the colleague asked for.
- **To translate a reply back:** the reply without greeting and signature.

Not sent: the sender's name, email address and phone number from the form fields. A name written in the message itself is sent, and so is one that a colleague types into the middle of a reply before asking for a rewrite. With OpenAI, requests are made with `store: false`. What a provider keeps for abuse monitoring is up to its own terms.

## Run it

You need Docker and Python 3. The first start downloads about 540 MB of images.

```bash
python3 scripts/setup.py                  # writes .env with random secrets
docker compose up -d --build --wait       # about two minutes the first time
python3 scripts/e2e.py                    # optional: runs the whole story and checks it
python3 scripts/e2e.py --outages          # the same, plus n8n and the lead desk failing at bad moments
```

| Open | What it is |
|---|---|
| http://localhost:8225 | The company's website with the contact form. Start here. |
| http://localhost:8221 | The lead desk: board, scorecards, approvals, team, scoring rules. Sign in as `dana`, `priya`, `tomos` or `marian` (the team lead) with `UI_PASSWORD` from `.env` |
| http://localhost:8223 | Chat stand-in, where hot leads are announced |
| http://localhost:8222 | CRM stand-in |
| http://localhost:8227 | The team's calendars, also a stand-in |
| http://localhost:8224 | Mail catcher (Mailpit) |
| http://localhost:8220 | n8n. Sign-in: `N8N_OWNER_EMAIL` / `N8N_OWNER_PASSWORD` in `.env` |

`docker compose down` stops everything, `docker compose down -v` also deletes the data. The database keeps the passwords it was created with, so if you ever delete `.env`, delete the data too.

### Use a real model

Put a key into `.env` as `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` and run `docker compose up -d`. The default models are `claude-sonnet-5-6` and `gpt-6.2-sol`; `ANTHROPIC_MODEL` and `OPENAI_MODEL` change that, and `OPENAI_BASE_URL` sends the OpenAI requests to a gateway that speaks the same Responses API. The key and the leads' text go to that address, so plain `http://` is only accepted for a host on this machine or network, and an address that cannot work stops the start. Each lead's page shows tokens and cost, worked out with [`config/model_prices.yml`](config/model_prices.yml). A model missing from that list is shown as "price unknown", not as free. The figure is the list price for the model's name: behind a gateway it may not be what you pay.

## Tests

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt -c constraints.txt
.venv/bin/python -m pytest -q
```

[`constraints.txt`](constraints.txt) holds the versions the tests ran with; the Docker image is built with them too. The database tests need an empty PostgreSQL in `LEADFLOW_TEST_DSN` and are skipped without it.

Besides ordinary tests there is a review by enumeration in `tests/test_fuzz.py`: random sequences of 70 operations with failures, kills, booked calls and passing days in between, every route with every role, every form field with every hostile text on every page and in every outgoing message, 4,000 mangled model replies, every special-purpose address range, and about 60 ways to write something forbidden into a draft. `FUZZ_SEEDS=600` runs more sequences than the usual 40. For long runs use a Unix socket in `LEADFLOW_TEST_DSN`: every transaction opens a connection, and over TCP the ports run out.

What that and reading the code again found, all fixed:

- A reply cut off while it was being sent stayed "being sent" for good, and nobody was told.
- A chat message that could not be posted stayed in the failure queue even after someone had decided on the draft.
- The first check of drafts was a list of forbidden words. About 40 rewordings got past it.
- If a lead wrote again while a reply to the first message was being sent, that reply stayed "being sent".
- Saving a lead in the CRM a second time erased the time of the booked call there.
- An unexpected answer from the calendar gave the visitor an error page.
- An impatient second click on a time told the visitor that someone else had been quicker.
- After a second message, the link to a booked call no longer worked, and the new reply offered a call to someone who had one.
- A reminder waited for the CRM: while that was down, sales did not hear about deadlines.
- A lead with the team lead was handed over from the team lead to the team lead.
- Someone removed from `config/team.yml` stayed signed in for up to twelve hours.
- A rewrite passed the lead's name on to the model if a colleague had typed another greeting.
- Deleting a person could miss what a step wrote to the CRM or the calendar at the same moment.
- A visitor could move a booked call as often as they liked, and each move was a message to sales.
- The lead of someone who had left the team could not be given to a colleague.
- An old range of private IPv6 addresses counted as public.
- A quote like "two thousand a month" was not understood as a number, and "hundred hundred hundred…" crashed the check.
- `OPENAI_BASE_URL` accepted anything that began with `http`. A typing mistake then failed on every lead with an error nobody retries, and `http://` to a public host would have sent the key unencrypted.
- n8n 3.7.6 lets anyone register an OAuth client without signing in, even while MCP access is off. The modules this project does not use are now switched off.

## Known limits

- The accuracy above comes from made-up leads. See "What it does not show".
- Offline mode only understands plain English phrasings and misses most hot leads. It is there to try the flow, not to judge its quality.
- Claude, OpenAI, HubSpot, Google Calendar and Slack were connected from their public documentation and tested against request, answer and error formats taken from it. None of them has been called for real with a key. The model in the demo video answered through the author's ChatGPT plan and a local bridge that is not in this repository.
- The HubSpot properties `lead_tier`, `lead_score`, `lead_reasons`, `lead_list`, `lead_contacted_at` and `lead_call_at` are custom and have to be created in the account first. Permanent deletion uses HubSpot's v3 call, because the newer date-versioned docs only list a delete that can be undone for 90 days.
- Instructions hidden in a message are first looked for with patterns, and these found only 5 of the 30 in the test. What protects the score is that the model only copies facts, that quotes are checked and that code adds up the points. Someone who simply lies about their company size gets the points for it.
- The checks on a drafted reply look for known kinds of trouble. "You are covered from today" would pass. They cannot tell whether a sentence is wise, which is why a person reads it.
- A reply in the wrong language is not noticed by the checks. The person who approves sees both texts.
- For Google Calendar you supply an access token yourself. Getting one and renewing it every hour is not built.
- If a colleague deletes a call in their calendar, the lead desk does not notice. Calls have to be moved or cancelled on the visitor's page.
- Only `/book/`, `/static/` and the form need to be reachable from outside. The rest of the lead desk should stay behind your own network or proxy.
- Someone who sends many convincing fake enquiries can fill the calendar. Five calls per person and day, and six bookings or moves per enquiry and day, are the only brakes.
- The form does not check who owns an address. Whoever types someone else's replaces that lead's message, name and phone number. The reply still goes to the address itself, a call booked earlier stays, and the lead's page warns before that call.
- A gateway that reports no token counts makes its calls look free: without counts the lead desk cannot tell a call from no call.
- The board lists the latest 60 leads and has no search.
- Times on the booking page are UK time for everyone, and the page is in English only.
- Deadlines assume that people work the hours in `config/team.yml`. A day off that is not entered there counts as working time.
- If the chat tool accepts a message but its answer is lost, the retry posts the message a second time, and only the second one is found when the lead is deleted.
- Currency conversion for the budget uses fixed rates from `config/icp.yml`.
- Everyone in the team signs in with their own name but the same password, so the name on an approval is only as reliable as your colleagues. Five wrong passwords block an address for five minutes. Signing out does not end a session on another device; that takes a new `LINK_SECRET`. The counter lives in memory, does not work across several instances, and behind a proxy counts everyone as one address.

## Adapting it to your business

- **What makes a good lead:** [`config/icp.yml`](config/icp.yml) holds the points for need, company size, timing, budget, decision maker, region and contact details, and the limits between hot, warm and cold. The rules page changes the same numbers and shows the effect on past leads first.
- **Who answers, and by when:** [`config/team.yml`](config/team.yml) lists the people, what each of them takes, working hours, holidays, the minutes allowed for an answer and the length of a call.
- **Your tools:** the stand-ins speak the request formats of HubSpot, Slack and Google Calendar, and the adapters are in `leadflow/adapters/`. A client project starts by pointing them at the real accounts (`CRM_URL`, `CHAT_URL`, `CALENDAR_URL` and the mail settings of the `app` service in `compose.yml`) and running them there, which has not been done here. Another CRM or chat tool means one more adapter with the same few methods.
- **Your enquiries:** the prompts and the facts they ask for are in `leadflow/extract.py` and `leadflow/draft.py`. A few hundred old enquiries with known outcomes would show how well the reading works on your mail. Until then the figures above are the only ones.
- **The flow itself:** the eleven n8n workflows in `workflows/` can be opened and rearranged in n8n's editor. The lead desk refuses steps that are out of turn, so a mistake there stops a lead instead of sending something.

## Project layout

```
workflows/      eleven n8n workflows: one runs a step with retries; the others are intake, enrich, judge, dispatch,
                send, alerts, replay, deletion, follow-up and deadlines
leadflow/       the lead desk: steps and their ledger, scoring, drafts and their checks, booking, team, web pages
  adapters/     HubSpot, Slack, Google Calendar, SMTP
standins/       local CRM, chat, calendar, company sites and the website with the form
config/         scoring rules, team, model prices
data/           made-up leads and company sites, and the script that generates them
eval/           the blind test: prompts as sent, saved answers, replay, results
tests/          unit tests, the review by enumeration, repository checks
scripts/        setup.py writes .env, e2e.py runs the whole story against the running stack
tools/demo/     records the demo video and makes the 4:3 cover
docker/         image and start-up scripts
docs/           demo video, its script and screenshots
```

## License

MIT. n8n is not part of this repo: Docker downloads it, and it comes under n8n's own [Sustainable Use License](https://docs.n8n.io/n8n-community-license/sustainable-use-license). Tested with n8n 3.7.6.

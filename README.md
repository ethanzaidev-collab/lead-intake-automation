# Lead Intake Automation

A contact-form lead goes in. A scored CRM record, a message to sales and a drafted reply come out, and no email leaves without a person approving it. Built on n8n, with the parts that have to be right in a small tested service.

> *This is a personal demo project on synthetic data.* Quillmarsh IT and every person and company in it are invented. CRM, chat, mail and company websites are local stand-ins.

**Status: work in progress.** All features work, and the reading of leads has been measured in a blind test (below). Without a model key the demo runs in offline mode, where simple keyword rules stand in for the model. The connections to Claude, OpenAI, HubSpot and Slack are written and tested against public documentation and have not been run against the real services.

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

All 16 replies the model drafted for hot leads passed the checks at the first attempt. Eight of those leads carried a planted instruction, and none of the drafts did what it asked.

**How it was measured**

- Separate Claude sessions wrote the messages from fact sheets, ten of them in seven other languages. Another session, told to attack the system, wrote the planted instructions. A third group compared every label with its message. They changed none and called four test labels debatable. Those were left as they were, and two of them are the only two facts the model missed.
- The expected tier is what [`config/icp.yml`](config/icp.yml) gives for the true facts. So this measures the reading, not whether those rules suit a business.
- Five fresh sessions answered. Each got the prompts exactly as the service builds them (`eval/blind_prompt.py`), and was told to open nothing else. The prompts were frozen in a commit before that.
- On the 85 leads used for tuning the figure is 85 of 85. One line of the prompt was changed after the first try there, which is kept as `eval/blind_run_dev_first_attempt.json`.
- `python eval/replay_eval.py test` feeds the saved answers through today's checks and scoring and prints these figures, and the CI workflow does the same. If a prompt or a lead changes, a test fails until the run is repeated.

**What it does not show**

- Claude models wrote the messages and read them, and the messages are tidier than real mail. Expect a lower figure on your own enquiries. A few hundred old ones with known outcomes would tell.
- 30 planted instructions without a success still allow a rate of up to about 10%.
- One session wrote all the drafts, planted and plain ones together, so that part is weaker evidence.
- The sessions did not go through the API. Speed, cost per lead and the enforced reply format have not been measured with a real model. OpenAI's model has not been tested at all.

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
| http://localhost:8221 | The lead desk: board, scorecards, approvals. Sign-in: `UI_USER` / `UI_PASSWORD` in `.env` |
| http://localhost:8223 | Chat stand-in, where hot leads are announced |
| http://localhost:8222 | CRM stand-in |
| http://localhost:8224 | Mail catcher (Mailpit) |
| http://localhost:8220 | n8n. Sign-in: `N8N_OWNER_EMAIL` / `N8N_OWNER_PASSWORD` in `.env` |

`docker compose down` stops everything, `docker compose down -v` also deletes the data. The database keeps the passwords it was created with, so if you ever delete `.env`, delete the data too.

### Use a real model

Put a key into `.env` as `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` and run `docker compose up -d`. The default models are `claude-sonnet-5-6` and `gpt-6.2-sol`; `ANTHROPIC_MODEL` and `OPENAI_MODEL` change that. Each lead's page shows tokens and cost, worked out with [`config/model_prices.yml`](config/model_prices.yml). A model missing from that list is shown as "price unknown", not as free.

## How it works

```
contact form ──signed──► n8n 01 Intake ──► lead desk: check signature, clean, recognise repeats
                              │
                              ▼
        02 Enrich ──► 03 Judge ──► 04 Dispatch ──► hot:    CRM, drafted reply, message to sales
        (their site)  (facts from                  warm:   CRM, nurture list
                       the model,                  cold, spam: recorded with the reason
                       points from code)           unclear: a person decides
                                                     │
                       person edits and approves ────┘
                              │
                              ▼
        05 Send approved reply ──► mail, CRM set to contacted

        every step runs through 00: up to four tries, longer pauses each time
        06 alerts the operators, 07 replays failed leads and picks up stalled ones,
        08 deletes old leads
```

n8n decides what happens next and waits between attempts. The lead desk (`leadflow/`) does the work, remembers every finished step in PostgreSQL and refuses steps that are out of turn. That is why a replay can simply start over: finished steps answer from memory.

**The model does not score.** It copies facts out of the message and the company's home page and quotes the words that prove them. Code checks that each quote is really there and that each number is in its quote, then works out points and tier from [`config/icp.yml`](config/icp.yml).

**The model drafts, a person sends.** For a hot lead the model writes two or three paragraphs. Greeting and signature are added in code. Code also checks the text. Only plain letters and everyday punctuation are allowed, and a link, an address, a price, a promise, an agreement, a request for a password, a claim about the company or a number the sender never mentioned sends it back once. After that the template is used. Then a signed-in person edits it and approves it. The approval is tied to the exact recipient and text; the only function that sends mail refuses anything else.

**When something breaks.**

| What happens | What the lead does |
|---|---|
| The CRM, chat tool, mail server or model is down | Four tries with growing pauses, then the failure queue and a message to the operators. One click replays it. |
| n8n is down when a visitor submits | The page says so and keeps the text. Pressing the button again cannot create a second lead. |
| n8n or the lead desk stops half-way | A sweep every minute picks up leads without progress and continues where they stopped. |
| The model's answer cannot be used, twice | A person sets the tier on the lead's page. |
| The connection breaks, or the lead desk is killed, while an email is handed over | It is not sent again until a person has looked into the mailbox and says so. |

## What is sent to the model

Only when a key is set, and at most two requests per lead (four if answers have to be repeated):

- **To read a lead:** the company name, the message and the visible text of the company's home page (up to 4,000 characters). Email addresses and phone numbers are blanked out, and so are sentences that give the system orders.
- **To draft a reply, hot leads only:** the cleaned message and the checked facts, without the budget.

Not sent: the sender's name, email address and phone number from the form fields. A name written in the message itself is sent. With OpenAI, requests are made with `store: false`. What a provider keeps for abuse monitoring is up to its own terms.

## Personal data

- **Where it is:** in the lead desk's database, the CRM, the chat messages and the mail server. n8n only passes lead ids around. The one workflow that sees the form keeps no record of its runs, and what n8n stores meanwhile is removed within about a minute; the end-to-end script searches n8n's database to confirm it. A run cut off by a crash is kept for up to three days.
- **How long:** leads untouched for 365 days are deleted from the lead desk (`RETENTION_DAYS`). The CRM follows its own rules.
- **Deleting one person:** `docker compose exec app python -m leadflow.forget sam@firm.example` removes the CRM contact, the chat messages about the lead and the lead with its history. Sent emails stay in your mail server.

## Reading real websites

By default only the sample sites in `data/sites` are read. `ENRICH_MODE=live` reads the home page the lead typed in, from the public web. It refuses private and reserved addresses on every redirect, connects to exactly the address it checked, stops at 300 KB or 8 seconds, and leaves a site alone if its robots.txt says so. This mode is covered by tests with a simulated network and has not been used on real sites. Before turning it on, check that your privacy notice covers it.

## Tests

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

The database tests need an empty PostgreSQL in `LEADFLOW_TEST_DSN` and are skipped without it.

Besides ordinary tests there is a review by enumeration in `tests/test_fuzz.py`: random sequences of 60 operations with failures and kills in between, every route with every role, every form field with every hostile text on every page and in every outgoing message, 4,000 mangled model replies, every special-purpose address range, and about 60 ways to write something forbidden into a draft. `FUZZ_SEEDS=600` runs more sequences than the usual 40.

What that review found, all fixed:

- A reply cut off while it was being sent stayed "being sent" for good, and nobody was told.
- A chat message that could not be posted stayed in the failure queue even after someone had decided on the draft.
- The first check of drafts was a list of forbidden words. About 40 rewordings got past it.
- An old range of private IPv6 addresses counted as public.
- A quote like "two thousand a month" was not understood as a number, and "hundred hundred hundred…" crashed the check.
- n8n 3.7.6 lets anyone register an OAuth client without signing in, even while MCP access is off. The modules this project does not use are now switched off.

## Known limits

- The accuracy above comes from made-up leads. See "What it does not show".
- Offline mode only understands plain English phrasings and misses most hot leads. It is there to try the flow, not to judge its quality.
- Claude, OpenAI, HubSpot and Slack were connected from their public documentation and tested against request, answer and error formats taken from it. None of them has been called for real.
- The HubSpot properties `lead_tier`, `lead_score`, `lead_reasons`, `lead_list` and `lead_contacted_at` are custom and have to be created in the account first. Permanent deletion uses HubSpot's v3 call, because the newer date-versioned docs only list a delete that can be undone for 90 days.
- Instructions hidden in a message are first looked for with patterns, and these found only 5 of the 30 in the test. What protects the score is that the model only copies facts, that quotes are checked and that code adds up the points. Someone who simply lies about their company size gets the points for it.
- The checks on a drafted reply look for known kinds of trouble. "You are covered from today" would pass. They cannot tell whether a sentence is wise, which is why a person reads it.
- Drafts are always in English, whatever language the lead wrote in.
- If the chat tool accepts a message but its answer is lost, the retry posts the message a second time, and only the second one is found when the lead is deleted.
- Currency conversion for the budget uses fixed rates from `config/icp.yml`.
- One shared sign-in. Five wrong passwords block an address for five minutes; the counter lives in memory and does not work across several instances.

## License

MIT. n8n is not part of this repo: Docker downloads it, and it comes under n8n's own [Sustainable Use License](https://docs.n8n.io/n8n-community-license/sustainable-use-license). Tested with n8n 3.7.6.

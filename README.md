# Lead Intake Automation

A contact-form lead goes in. A scored CRM record, a message to sales and a drafted reply come out, and no email leaves without a person approving it. Built on n8n, with the parts that have to be right in a small tested service.

> *This is a personal demo project on synthetic data.* Quillmarsh IT and every person and company in it are invented. CRM, chat, mail and company websites are local stand-ins.

**Status: work in progress.** All features work in offline mode, where keyword rules stand in for the language model. Accuracy with a real model has not been measured yet, and neither Claude nor OpenAI has been called for real: both connections are written and tested against their public documentation.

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

**The model drafts, a person sends.** For a hot lead the model writes two or three paragraphs. Greeting and signature are added in code. Code also checks the text: a link, an address, a price, a promise, a claim about the company or a number the sender never mentioned sends it back once, and after that the template is used. Then a signed-in person edits it and approves it. The approval is tied to the exact recipient and text; the only function that sends mail refuses anything else.

**When something breaks.**

| What happens | What the lead does |
|---|---|
| The CRM, chat tool, mail server or model is down | Four tries with growing pauses, then the failure queue and a message to the operators. One click replays it. |
| n8n is down when a visitor submits | The page says so and keeps the text. Pressing the button again cannot create a second lead. |
| n8n or the lead desk stops half-way | A sweep every minute picks up leads without progress and continues where they stopped. |
| The model's answer cannot be used, twice | A person sets the tier on the lead's page. |
| The connection breaks while an email is handed over | It is not sent again until a person has looked into the mailbox and says so. |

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

## Known limits

- Offline mode only understands plain English phrasings and misses many leads a person would recognise. It is there to try the flow, not to judge its quality.
- Claude, OpenAI, HubSpot and Slack were connected from their public documentation and tested against request, answer and error formats taken from it. None of them has been called for real.
- The HubSpot properties `lead_tier`, `lead_score`, `lead_reasons`, `lead_list` and `lead_contacted_at` are custom and have to be created in the account first. Permanent deletion uses HubSpot's v3 call, because the newer date-versioned docs only list a delete that can be undone for 90 days.
- Instructions hidden in a message are found with patterns, and patterns miss things. What protects the score is that only facts with checked quotes count. Someone who simply lies about their company size gets the points for it.
- The checks on a drafted reply look for known kinds of trouble. They cannot tell whether a sentence is wise, which is why a person reads it.
- Drafts are always in English, whatever language the lead wrote in.
- If the chat tool accepts a message but its answer is lost, the retry posts the message a second time, and only the second one is found when the lead is deleted.
- Currency conversion for the budget uses fixed rates from `config/icp.yml`.
- One shared sign-in. Five wrong passwords block an address for five minutes; the counter lives in memory and does not work across several instances.

## License

MIT. n8n is not part of this repo: Docker downloads it, and it comes under n8n's own [Sustainable Use License](https://docs.n8n.io/n8n-community-license/sustainable-use-license). Tested with n8n 3.7.6.

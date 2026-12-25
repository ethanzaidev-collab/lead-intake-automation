# Lead Intake Automation

A contact-form lead goes in. A scored CRM record, a message to sales and a drafted reply come out, and no email leaves without a person approving it. Built on n8n, with the parts that have to be right in a small tested service.

> *This is a personal demo project on synthetic data.* Quillmarsh IT and every person and company in it are invented. CRM, chat, mail and company websites are local stand-ins.

**Status: first milestone.** The whole path works in offline mode, where keyword rules stand in for the language model. Accuracy with a real model has not been measured yet.

## Run it

You need Docker and Python 3. The first start downloads about 540 MB of images.

```bash
python3 scripts/setup.py                  # writes .env with random secrets
docker compose up -d --build --wait       # about two minutes the first time
python3 scripts/e2e.py                    # optional: runs the whole story and checks it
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
        06 alerts the operators, 07 replays failed leads and picks up stalled ones
```

n8n decides what happens next and waits between attempts. The lead desk (`leadflow/`) does the work, remembers every finished step in PostgreSQL and refuses steps that are out of turn. That is why a replay can simply start over: finished steps answer from memory.

**The model does not score.** It copies facts out of the message and the company's home page and quotes the words that prove them. Code checks that each quote is really there and that each number is in its quote, then works out points and tier from [`config/icp.yml`](config/icp.yml).

## Tests

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

The database tests need an empty PostgreSQL in `LEADFLOW_TEST_DSN` and are skipped without it.

## Known limits

- Offline mode only understands plain English phrasings and misses many leads a person would recognise. It is there to try the flow, not to judge its quality.
- The HubSpot and Slack adapters were written from the public documentation and tested against request and error formats taken from it. They have not been run against the real services. The upsert response is not shown in HubSpot's guide, so its shape is an assumption.
- Instructions hidden in a message are found with patterns, and patterns miss things. What protects the score is that only facts with checked quotes count. Someone who simply lies about their company size gets the points for it.
- If the connection breaks while an email is being handed over, nobody can know whether it went out. The reply is then marked as unclear and is not sent again. There is no button yet to resend it after checking.
- If the chat tool accepts a message but its answer is lost, the retry posts the message a second time.
- One shared sign-in, without a limit on attempts. Meant for a demo on one machine.

## License

MIT. n8n is not part of this repo: Docker downloads it, and it comes under n8n's own [Sustainable Use License](https://docs.n8n.io/n8n-community-license/sustainable-use-license). Tested with n8n 3.7.6.

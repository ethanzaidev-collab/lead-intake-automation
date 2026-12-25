# Demo video

The recorded video is `docs/demo.mp4` (1 min 58 s, 1920x1080, no sound, captions on screen). It was made by driving the real stack in Chrome with a script (`tools/demo/record.py`) and saving what the browser painted. The model was `gpt-6.2-sol`, reached through the author's own ChatGPT plan by a small local bridge that is not part of this repository. Every company and person is invented, and CRM, chat, mail and calendar are the local stand-ins.

Nothing is staged. The script fills in the real form, clicks the real buttons and stops and starts the CRM stand-in. The only cut is the time spent waiting for the model: four waits of 7.1, 5.1, 1.9 and 5.7 seconds are shortened to 0.8 seconds each, which takes the recording from 134.8 to 118.2 seconds. The four tries against the stopped CRM run in real time, with `BACKOFF_BASE=1` (pauses of 1, 2 and 4 seconds instead of the default 2, 4 and 8).

Before the film starts, eight further enquiries go through the same form, one after the other, so that the board is not empty: a hot lead (Fergus), one that gives the system orders (Tamsin), spam, a German one (Gareth), a warm one whose website carries a planted instruction (Rowan), a security review (Orla) and two cold ones.

The take was recorded on 25 December 2026, which `config/team.yml` lists as a holiday. That is why the pages say "Nobody is at work right now" and why answers are due "in 4 days": the 60 minutes for a hot lead are working time, and that starts again on Tuesday the 29th.

## What it shows

Times are approximate.

| Time | On screen | Caption |
|---|---|---|
| 0:00 | The contact form of the invented company | Lead Intake Automation: from a contact form to a scored lead, a drafted reply and a booked call |
| 0:02 | Imogen's enquiry is typed and sent | A visitor writes through the contact form of an invented IT company. |
| 0:07 | The thank-you page offers times | Seconds later it is scored. A good fit is offered a call, from the salesperson's own calendar. |
| 0:12 | A time is chosen: "Your call is booked" | Booked in the salesperson's calendar. No email was sent: this page is the confirmation. |
| 0:16 | Chat stand-in: Fergus's lead with score, reasons, owner, deadline and draft | Another hot lead reaches the sales channel with its score, the reasons and a drafted reply. |
| 0:21 | Approval page: the draft next to the scorecard with its quotes | The model only copies facts and quotes the words that prove them. Code checks the quotes and adds up the points. |
| 0:28 | The greeting is changed, "Approve and send" | Nothing is sent without a person. Dana edits the greeting and approves exactly this text. |
| 0:34 | Lead page ("Sent, decided by dana"), the mail catcher, the CRM stand-in | Sent once. The mail catcher has the email, and the CRM record says contacted. |
| 0:44 | The form again with the address in capitals, then the lead's history | The same person writes again, in capitals: merged, not duplicated. |
| 0:50 | Board, latest leads | Spam is recorded with its reason and disturbs nobody. |
| 0:55 | Tamsin's lead page | A message that gives orders to the system: set aside, flagged, and the score is unchanged. |
| 0:59 | The CRM stand-in is stopped, Hattie's enquiry is sent | Now the CRM goes down, and another enquiry arrives. |
| 1:03 | The visitor's page offers times as usual | The visitor notices nothing and can still book a call. Behind the page, saving to the CRM is tried four times, with growing pauses. |
| 1:10 | Board: "Stuck, nothing lost" | After the last try the lead waits in a queue. Nothing is lost. |
| 1:14 | The CRM is started again, "Replay this lead" | The CRM is back. One click replays the lead, and finished steps are not done twice. |
| 1:20 | Gareth's German reply with its English version | A German enquiry gets a German reply. A separate request translates it back for the checks and the reader. |
| 1:27 | "Shorter, and ask whether they have a second office", then the new text | One sentence asks for a rewrite: shorter, with a question about a second office. |
| 1:37 | Team page: whose turn it is and why | Every hot lead has an owner and a deadline, and the record says why it is this person. |
| 1:40 | Rules page: "Hot from" raised to 85 and tried | Scoring rules can be tried on past leads before they apply. |
| 1:49 | Board: "How far to trust the tiers" | Measured, not claimed: in a blind test, 167 of 169 unseen enquiries got the expected tier. |
| 1:54 | End card | The four promises, the repository link, and how it was recorded |

## How the numbers on screen were checked

After the take, with the stack still running, the figures were read straight from PostgreSQL, the mail catcher and the bridge's log, not from the pages:

- **Scores and tiers** (`select name, tier, score, status, owner from leads`): Imogen 86, Fergus 83, Hattie 86, Gareth 81, Tamsin 80 and Orla 76 are hot, Rowan is warm with 44, two leads are cold and one is spam. That is the board's 10 leads with 6, 1, 2 and 1.
- **"2 of 6 hot leads have an answer or a call booked, half of them within 30 seconds. Dealt with in time: 2 of 2"**: `answered_at - received_at` is 47.7 seconds for Fergus and 12.2 for Imogen, and `in_time` is true for both.
- **"Sorted by the system in 7.0 seconds on average"**, later 8.4: the average of `routed_at - received_at`, over nine leads while Hattie was stuck and over all ten after the replay. Hattie's 21.3 seconds include the outage.
- **"15 steps used a model"**, later 16: ten leads read and five replies drafted, then Hattie's draft. The bridge counted 19 requests in the whole take, because the German draft and the rewrite are two requests each and the rewrite came after the last look at the board.
- **"4 attempts", "3 retries, 1 replay"**: one row in `dead_letters` with 4 attempts and 1 replay, now resolved, and three `crm_retry` rows in `audit`.
- **One email**: the mail catcher's API lists one message, to `fergus.lockhart@dunmoretiles.example`. Fergus has one lead with two submissions.
- **The call**: one row in `bookings`, Tuesday 29 December 11:30 with Dana.
- **"4 of 10 leads would get another tier"**: with "hot from 85" only the two leads with 86 stay hot; the four with 76 to 83 become warm.
- **167 of 169** is the blind test in the README, measured with `claude-sonnet-5-6`, not with the model of this recording. `python eval/replay_eval.py test` prints it again.

The same lead does not always get the same score. Over the three takes that were recorded, Fergus scored 83, 80 and 83: once the model did not pick up the town from his company's website. Rowan, who only appears in the lists, scored 71, 47 and 44: "need an IT partner" was read as a need in the first take and not in the other two. He was warm each time. The film is the third take.

## If you record it again

- Use a real model (`ANTHROPIC_API_KEY` or `OPENAI_API_KEY` in `.env`), start from an empty database (`docker compose down -v`) and bring the stack up with `BACKOFF_BASE=1`. Name the model on the end card with `DEMO_MODEL="..."`.
- `python tools/demo/record.py .work/takes/try --without-model` rehearses everything except the German scene with the offline stand-in, which reads only English. `--layout` records a few empty screens to check the caption bar.
- The tools need Playwright, imageio-ffmpeg and an installed Chrome, none of which the project itself uses. `tools/demo/sheet.py` puts the stills of a take on one sheet; look at every one of them before `tools/demo/build.py` makes the film.
- Check every number on screen against the database before the stack is stopped, as above.
- The script expects Tamsin's message to be flagged and Gareth's to be hot. If a model reads them differently, the take stops there, and that is worth knowing.
- Nothing personal may be on screen: the browser runs headless with UK time, without bookmarks or a profile.

# Upwork portfolio entry

The figures below come from the blind test recorded in the README, measured with `claude-sonnet-5-6`. Update them if the test is run again with another model.

## Title

Lead Intake Automation on n8n: Scored Leads, Drafted Replies, Human Approval

## Your role

AI Automation Developer (personal demo project, built end to end)

## Description

**Problem.** A sales team answers its best enquiries too late, because every message from the contact form looks the same until someone has read it. Automations that let a model score leads and send emails on its own are quick to build and hard to trust: one odd message, and a wrong reply goes out under the company's name.

**Solution.** I built a lead intake flow on n8n in which the model only reads. It copies facts out of the enquiry and the company's website and quotes the words that prove each of them. Code checks the quotes and works out the score from rules the business owns, so every lead comes with the reasons for its tier. A hot lead is saved in the CRM, gets a named owner with a deadline and reaches the sales channel with a drafted reply, written in the lead's language for seven European languages besides English. A visitor with a fitting enquiry is offered a call in that salesperson's calendar right after sending the form. No email leaves without a person approving exactly that text. Repeat enquiries are merged, spam is recorded and disturbs nobody, and text that gives the system orders is set aside and flagged. When the CRM is down, the step is retried, then queued, and one click replays it without doing anything twice. New scoring rules can be tried on past leads before they apply.

**Result.** In a blind test on 169 made-up enquiries that the prompts were never tuned on, 167 of 169 got the expected tier, all 43 hot leads were found and none was called hot by mistake. The other two went to a person instead. 30 of the enquiries carried planted instructions, and none of them changed a score or a tier. Of 20 drafted replies, 19 passed the checks at the first attempt. The repository holds the test set, the prompts as sent, the saved answers and a script that reproduces the figures, and it says what they do not show: the enquiries are synthetic, and real mail will score lower.

**Stack.** n8n, Python, FastAPI, PostgreSQL, Docker Compose, Anthropic and OpenAI APIs. Adapters for HubSpot, Slack and Google Calendar are written from the public documentation and tested against its request and error formats. They have not been run against the real services, and the demo uses local stand-ins.

This is a personal demo project on synthetic data. No client data is used, and every company and person in it is invented.

## Skills to tag

n8n, Automation, AI Agent Development, Python, API Integration, Large Language Model, PostgreSQL, Lead Generation

## Attachments

1. Cover image: `docs/images/cover-score-and-draft.png` (the approval page: the drafted reply next to the scorecard and its quotes).
2. Demo video: `docs/demo.mp4` (1 min 58 s, captions on screen, no sound). Upload the file, or put it on YouTube and paste the link.
3. More images if the form allows: `book-a-call.png`, `sales-channel.png`, `failure-queue.png`, `rules-trial.png` in `docs/images/`.
4. Link to the GitHub repository.

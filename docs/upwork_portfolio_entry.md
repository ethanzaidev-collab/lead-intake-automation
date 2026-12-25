# Upwork portfolio entry

The figures below come from the blind test recorded in the README, measured with `claude-sonnet-5-6`. Update them if the test is run again with another model.

The form takes a title of up to 70 characters, a role of up to 100, a description of up to 600 and five skill tags. The fields below fit. The longer description after them is for a proposal or for a client who asks.

## Title

Lead Intake Automation on n8n: Scored Leads, Human-Approved Replies

## Your role

AI Automation Developer (personal demo project, built end to end)

## Description

Personal demo project on synthetic data. A contact-form enquiry becomes a scored CRM record with an owner and a deadline, a drafted reply and often a booked call. Built on n8n with a small tested Python service. The model only copies facts and quotes the words that prove them; code checks the quotes and scores. No email leaves without a person's approval. Retries, a failure queue and one-click replay. Blind test on 169 made-up enquiries: 167 got the expected tier, and none of 30 planted instructions changed a score. CRM, chat and calendar are local stand-ins.

## Skills to tag

n8n, Automation, AI Agent Development, Python, API Integration

If the form does not offer one of them, the next choices are Large Language Model, PostgreSQL and Lead Generation.

## Longer description

**Problem.** A sales team answers its best enquiries too late, because every message from the contact form looks the same until someone has read it. Automations that let a model score leads and send emails on its own are quick to build and hard to trust: one odd message, and a wrong reply goes out under the company's name.

**Solution.** I built a lead intake flow on n8n in which the model only reads. It copies facts out of the enquiry and the company's website and quotes the words that prove each of them. Code checks the quotes and works out the score from rules the business owns, so every lead comes with the reasons for its tier. A hot lead is saved in the CRM, gets a named owner with a deadline and reaches the sales channel with a drafted reply, written in the lead's language for seven European languages besides English. A visitor with a fitting enquiry is offered a call in that salesperson's calendar right after sending the form. No email leaves without a person approving exactly that text. Repeat enquiries are merged, spam is recorded and disturbs nobody, and text that gives the system orders is set aside and flagged. When the CRM is down, the step is retried, then queued, and one click replays it without doing anything twice. New scoring rules can be tried on past leads before they apply.

**Result.** In a blind test on 169 made-up enquiries that the prompts were never tuned on, 167 of 169 got the expected tier, all 43 hot leads were found and none was called hot by mistake. The other two went to a person instead. 30 of the enquiries carried planted instructions, and none of them changed a score or a tier. Of 20 drafted replies, 19 passed the checks at the first attempt. The repository holds the test set, the prompts as sent, the saved answers and a script that reproduces the figures, and it says what they do not show: the enquiries are synthetic, and real mail will score lower.

**Stack.** n8n, Python, FastAPI, PostgreSQL, Docker Compose, Anthropic and OpenAI APIs. Adapters for HubSpot, Slack and Google Calendar are written from the public documentation and tested against its request and error formats. They have not been run against the real services, and the demo uses local stand-ins.

This is a personal demo project on synthetic data. No client data is used, and every company and person in it is invented.

## Attachments

1. Cover image: `docs/images/cover-4x3.png` (2000 x 1500, the 4:3 shape the form shows; the approval page with the drafted reply next to the scorecard and its quotes). `docs/images/cover-score-and-draft.png` is the same still in 16:9.
2. Demo video: `docs/demo.mp4` (1 min 58 s, captions on screen, no sound). Upload the file, or put it on YouTube and paste the link.
3. More images if the form allows: `book-a-call.png`, `sales-channel.png`, `failure-queue.png`, `rules-trial.png` in `docs/images/`.
4. Link to the GitHub repository: https://github.com/ethanzaidev-collab/lead-intake-automation

The form does not allow contact details in what is uploaded. The video and the images show invented addresses that end in `.example`, in the form, the CRM stand-in and the mail catcher. If the form objects to them, use `sales-channel.png` as the cover, which shows none.

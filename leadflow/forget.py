"""Delete everything about one person.

    docker compose exec app python -m leadflow.forget sam@firm.example

It deletes the CRM contact, the messages about the lead in the chat tool, its calls in the calendar, and the lead with its history here. Not
covered: emails that were sent (they are in your mail server) and what the model provider keeps for its own checks.
"""

from __future__ import annotations

import sys

from .api import build_pipeline
from .config import Settings
from .errors import StepError


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0].startswith("-"):
        print(__doc__)
        return 2
    pipeline = build_pipeline(Settings.from_env())
    try:
        done = pipeline.forget(argv[0])
    except StepError as exc:
        print(f"Not deleted: {exc}. Nothing was removed here. Run the same command again later.")
        return 1
    if not done["found"]:
        print("There is no lead with this address.")
        return 1
    print(f"Deleted: the lead with its history, {'the CRM contact' if done['crm_record'] else 'no CRM contact (there was none)'}, {done['chat_messages']} chat message(s), {done['calendar_entries']} calendar entries.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Join what the sessions of a blind run answered into one file, together with fingerprints of the prompts they saw.

    python eval/save_run.py dev --model claude-sonnet-5-6 replies_1.json replies_2.json replies_3.json
    python eval/save_run.py dev --kind drafts --model claude-sonnet-5-6 drafts_1.json drafts_2.json

tests/test_eval.py compares the fingerprints with the prompts of today. If the prompt, the cleaning or a lead changes,
the saved replies no longer count and the test says so.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

from blind_prompt import session
from common import FILES, ROOT, requests

HOW = (
    "Separate Claude sessions, one per batch. Each was given the output of eval/blind_prompt.py and told to open nothing else: "
    "no repository, no answer key, no other batch. Not run through the API: the reply format was asked for in words, not enforced."
)


def fingerprints(split: str, kind: str = "leads") -> list[str]:
    return [hashlib.sha256(session(split, n + 1, kind).encode()).hexdigest() for n in range(len(requests(split, kind)))]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("split", choices=("dev", "test"))
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--model", required=True)
    parser.add_argument("--kind", choices=tuple(FILES), default="leads")
    args = parser.parse_args()
    replies = [item for file in args.files for item in json.loads(file.read_text(encoding="utf-8"))]
    prompts = fingerprints(args.split, args.kind)
    if len(prompts) != len(args.files) or len({x["id"] for x in replies}) != len(replies):
        raise SystemExit(f"{len(prompts)} sessions were expected, and every id once")
    about = {"model": args.model, "date": datetime.now(UTC).date().isoformat(), "sessions": len(prompts), "how": HOW, "prompt_sha256": prompts}
    path = ROOT / "eval" / f"{FILES[args.kind]}_{args.split}.json"
    path.write_text(json.dumps({"about": about, "replies": replies}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(replies)} replies in {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()

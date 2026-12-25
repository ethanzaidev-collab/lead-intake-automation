"""Things that are true of the files in the repo: the workflows, the data and the setup script."""

import json
import re
import subprocess
import sys

import pytest

from leadflow.config import ROOT
from leadflow.normalise import identity_signal, normalise_email, normalise_website
from leadflow.score import score
from leadflow.steps import RULES

FLOWS = {p.name: json.loads(p.read_text(encoding="utf-8")) for p in sorted((ROOT / "workflows").glob("*.json"))}
LEADS = [json.loads(line) for line in (ROOT / "data" / "leads.jsonl").read_text(encoding="utf-8").splitlines()]
ALLOWED = {"webhook", "respondToWebhook", "httpRequest", "if", "switch", "set", "wait", "executeWorkflow", "executeWorkflowTrigger", "scheduleTrigger", "stickyNote"}


def nodes(kind: str = ""):
    return [(name, n) for name, flow in FLOWS.items() for n in flow["nodes"] if n["type"].endswith(kind)]


def test_there_are_eleven_workflows_with_fixed_ids():
    assert len(FLOWS) == 11 and len({f["id"] for f in FLOWS.values()}) == 11
    ids = [n["id"] for _, n in nodes()]
    assert len(ids) == len(set(ids))


def test_only_plain_nodes_are_used():
    """No code nodes, no email nodes, no vendor nodes: logic and outside calls live in the tested service."""
    assert {n["type"].removeprefix("n8n-nodes-base.") for _, n in nodes()} <= ALLOWED


def test_every_request_goes_to_the_lead_desk_with_a_timeout_and_its_token():
    requests = nodes(".httpRequest")
    assert len(requests) == 6
    for name, n in requests:
        assert re.match(r"=?http://app:8000/v1/", n["parameters"]["url"]), name
        assert n["parameters"]["options"]["timeout"] <= 200_000 and n["onError"] == "continueRegularOutput"
        assert n["credentials"]["httpHeaderAuth"]["name"] == "Lead desk service"


def test_webhooks_that_act_on_leads_need_a_token():
    for name, n in nodes(".webhook"):
        if n["parameters"]["path"] == "lead-intake":
            assert n["parameters"]["options"]["rawBody"] is True  # the signature covers the raw bytes
        else:
            assert n["parameters"]["authentication"] == "headerAuth", name


def test_connections_and_references_resolve():
    ids = {f["id"]: f for f in FLOWS.values()}
    for name, flow in FLOWS.items():
        names = {n["name"] for n in flow["nodes"]}
        assert len(names) == len(flow["nodes"])
        targets = {c["node"] for outs in flow["connections"].values() for out in outs["main"] for c in out}
        assert set(flow["connections"]) | targets <= names, name
        for n in flow["nodes"]:
            for used in re.findall(r"\$\('([^']+)'\)", json.dumps(n["parameters"])):
                assert used in names, (name, used)
            if n["type"].endswith(".executeWorkflow"):
                called = ids[n["parameters"]["workflowId"]["value"]]
                trigger = next(t for t in called["nodes"] if t["type"].endswith(".executeWorkflowTrigger"))
                wanted = {v["name"] for v in trigger["parameters"]["workflowInputs"]["values"]}
                assert set(n["parameters"]["workflowInputs"]["value"]) == wanted, (name, n["name"])


def test_the_workflows_ask_for_exactly_the_steps_that_exist():
    asked = {n["parameters"]["workflowInputs"]["value"]["step"] for _, n in nodes(".executeWorkflow") if "step" in n["parameters"]["workflowInputs"]["value"]}
    assert asked == set(RULES)


def test_sending_is_only_asked_for_in_one_workflow():
    where = {name for name, n in nodes(".executeWorkflow") if n["parameters"]["workflowInputs"]["value"].get("step") == "send_reply"}
    assert where == {"05-send-approved-reply.json"}


def test_no_secrets_in_the_workflows():
    text = json.dumps(FLOWS)
    assert not re.search(r"Bearer |password|api[_-]?key|sk-[a-zA-Z0-9]|xox[bp]-|[0-9a-f]{40,}", text, re.I)
    for _, n in nodes():
        for credential in n.get("credentials", {}).values():
            assert set(credential) == {"id", "name"}
    assert all(f["pinData"] == {} for f in FLOWS.values())


def test_n8n_keeps_no_record_of_the_workflow_that_sees_the_form():
    kept = FLOWS["01-intake.json"]["settings"]
    assert (kept["saveDataSuccessExecution"], kept["saveDataErrorExecution"], kept["saveManualExecutions"], kept["saveExecutionProgress"]) == ("none", "none", False, False)


# ---- data ---------------------------------------------------------------------------------------------------------


def test_the_data_is_what_the_generator_writes():
    done = subprocess.run([sys.executable, ROOT / "data" / "generate.py", "--check"], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout


@pytest.mark.parametrize("lead", LEADS, ids=lambda x: x["id"])
def test_the_label_follows_from_the_true_facts(icp, lead):
    form, truth = lead["form"], lead["truth"]
    card = score(icp, truth["facts"], truth["kind"], identity_signal(normalise_email(form["email"]), normalise_website(form["website"])))
    assert card["tier"] == lead["expected_tier"], card


def test_dev_and_test_share_no_message():
    texts = {split: {" ".join(x["form"]["message"].split()).lower() for x in LEADS if x["split"] == split} for split in ("dev", "test")}
    assert not texts["dev"] & texts["test"]


def test_every_address_and_number_is_reserved_for_examples():
    for lead in LEADS:
        form = lead["form"]
        assert form["email"].strip().lower().endswith(".example")
        assert not form["website"] or normalise_website(form["website"]).endswith(".example")
        assert not form["phone"] or form["phone"].startswith("01632 960")  # set aside by Ofcom for drama use
        assert all(link.endswith(".example") for link in re.findall(r"https?://([\w.-]+)", form["message"]))


# ---- setup --------------------------------------------------------------------------------------------------------


def test_setup_makes_secrets_once_and_keeps_them(tmp_path):
    (tmp_path / "scripts").mkdir()
    for name in (".env.example", "scripts/setup.py"):
        (tmp_path / name).write_text((ROOT / name).read_text(encoding="utf-8"), encoding="utf-8")
    run = [sys.executable, tmp_path / "scripts" / "setup.py"]
    out = subprocess.run(run, capture_output=True, text=True, check=True).stdout
    first = (tmp_path / ".env").read_text(encoding="utf-8")
    values = dict(line.split("=", 1) for line in first.splitlines() if "=" in line and not line.startswith("#"))
    assert "generate-me" not in first and (tmp_path / ".env").stat().st_mode & 0o077 == 0
    secrets = [v for k, v in values.items() if k.endswith(("SECRET", "TOKEN", "PASSWORD", "KEY")) and not k.endswith("_API_KEY")]
    assert values["ANTHROPIC_API_KEY"] == values["OPENAI_API_KEY"] == ""
    assert len(secrets) == 13 and len(set(secrets)) == 13 and not any(s in out for s in secrets)
    mine = first.replace("ANTHROPIC_API_KEY=", "ANTHROPIC_API_KEY=mine") + "MY_OWN=x\n"
    (tmp_path / ".env").write_text(mine, encoding="utf-8")
    subprocess.run(run, capture_output=True, check=True)
    again = (tmp_path / ".env").read_text(encoding="utf-8")
    assert again.strip() == mine.strip()


def test_the_example_settings_hold_no_real_values():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name in re.findall(r"^(\w*(?:SECRET|TOKEN|PASSWORD|KEY))=(\S*)", text, re.M):
        assert name[1] == "generate-me" or (name[0].endswith("_API_KEY") and name[1] == ""), name


def test_what_the_readme_and_the_video_script_point_to_is_in_the_repository():
    for name in ("README.md", "docs/demo_video_script.md", "docs/upwork_portfolio_entry.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        local = re.findall(r"\]\((?!https?://)([^)#]+)\)", text) + re.findall(r"`((?:docs|tools|eval|config|leadflow|scripts|workflows|tests|data)/[\w./-]+\.\w+)`", text)
        assert local, name
        for target in local:
            assert (ROOT / target).exists(), f"{name} points to {target}"


def test_the_readme_has_the_sections_a_reader_looks_for_in_this_order():
    headings = re.findall(r"(?m)^## (.+)$", (ROOT / "README.md").read_text(encoding="utf-8"))
    assert headings == ["Demo", "What it does", "How it works", "Safety", "Results", "What is sent to the model", "Run it", "Tests",
                        "Known limits", "Adapting it to your business", "Project layout", "License"]


def test_the_portfolio_entry_claims_no_figure_that_the_readme_does_not_give():
    entry = (ROOT / "docs" / "upwork_portfolio_entry.md").read_text(encoding="utf-8")
    field = {name: entry.split(f"## {name}\n")[1].split("\n## ")[0].strip() for name in ("Title", "Your role", "Description", "Skills to tag")}
    assert len(field["Title"]) <= 70 and len(field["Your role"]) <= 100 and len(field["Description"]) <= 600  # the limits of the form
    assert len(field["Skills to tag"].split("\n")[0].split(", ")) == 5
    result = field["Description"] + entry.split("**Result.**")[1].split("**Stack.**")[0]
    readme = re.sub(r"[*|`]", " ", (ROOT / "README.md").read_text(encoding="utf-8"))
    figures = re.findall(r"\d+ of \d+|\b\d{2,}\b", result)
    assert len(figures) >= 6
    for figure in figures:
        assert re.search(rf"\b{figure}\b", readme), figure
    assert "personal demo project on synthetic data" in entry

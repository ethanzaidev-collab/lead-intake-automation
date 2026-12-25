#!/bin/sh
# Load the credentials and workflows into n8n's database, then exit. n8n starts afterwards.
# The credentials are built here from .env, so the workflow files in the repo never contain a secret.
set -eu
umask 077
trap 'rm -f /tmp/credentials.json' EXIT

# The import takes most of a minute. Skip it when neither the workflows nor the secrets have changed.
marker=/home/node/.n8n/lead-desk-import
state="$( (cat /workflows/*.json "$0"; echo "$SERVICE_TOKEN $HOOK_TOKEN $N8N_ENCRYPTION_KEY") | sha256sum)"
if [ "$(cat "$marker" 2>/dev/null)" = "$state" ]; then echo "Workflows are up to date"; exit 0; fi

node -e '
const header = (id, name, token) => ({ id, name, type: "httpHeaderAuth", data: { name: "Authorization", value: `Bearer ${token}` } });
require("fs").writeFileSync("/tmp/credentials.json", JSON.stringify([
  header("LeadDeskService", "Lead desk service", process.env.SERVICE_TOKEN),
  header("LeadDeskHooks", "Calls from the lead desk", process.env.HOOK_TOKEN),
]));'

# n8n 3 encrypts credentials with a key that it only creates when the server starts for the first time.
# On a new database the import therefore fails, and n8n has to run once before it can work.
if ! n8n import:credentials --input=/tmp/credentials.json; then
  echo "New database: starting n8n once so that it can create its encryption key"
  n8n start >/tmp/first-start.log 2>&1 &
  first=$!
  tries=0
  until wget -q -O /dev/null http://127.0.0.1:5678/healthz/readiness; do
    tries=$((tries + 1))
    if [ "$tries" -gt 90 ] || ! kill -0 "$first" 2>/dev/null; then cat /tmp/first-start.log; exit 1; fi
    sleep 1
  done
  kill "$first" && wait "$first" || true
  n8n import:credentials --input=/tmp/credentials.json
fi
n8n import:workflow --separate --input=/workflows
# A workflow can only be published after the ones it calls, so they are put in that order first.
node -e '
const fs = require("fs");
const flows = fs.readdirSync("/workflows").filter((f) => f.endsWith(".json")).map((f) => JSON.parse(fs.readFileSync("/workflows/" + f)));
const calls = Object.fromEntries(flows.map((f) => [f.id, f.nodes.filter((n) => n.type.endsWith(".executeWorkflow")).map((n) => n.parameters.workflowId.value)]));
const done = [];
const visit = (id, path) => {
  if (path.includes(id)) throw new Error("Workflows call each other in a circle: " + [...path, id].join(" > "));
  if (done.includes(id)) return;
  calls[id].forEach((next) => visit(next, [...path, id]));
  done.push(id);
};
Object.keys(calls).forEach((id) => visit(id, []));
console.log(done.join("\n"));' > /tmp/order
while read -r id; do n8n publish:workflow --id="$id"; done < /tmp/order
echo "$state" > "$marker"

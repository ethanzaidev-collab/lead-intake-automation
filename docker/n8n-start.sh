#!/bin/sh
# n8n wants the owner's password as a bcrypt hash. It is made here, so .env can hold the readable password.
set -eu
N8N_INSTANCE_OWNER_PASSWORD_HASH="$(node -e '
const { createRequire } = require("module");
const bcrypt = createRequire("/usr/local/lib/node_modules/n8n/package.json")("bcryptjs");
process.stdout.write(bcrypt.hashSync(process.env.N8N_OWNER_PASSWORD, 10));')"
export N8N_INSTANCE_OWNER_PASSWORD_HASH
unset N8N_OWNER_PASSWORD
exec n8n start

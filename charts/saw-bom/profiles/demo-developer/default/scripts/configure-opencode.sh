#!/bin/sh
# Point opencode at the workspace's inference endpoint (SAW_INFERENCE_*).
# Runs as the sandbox user before the sandbox is ready; the key itself is
# never written: opencode reads it from the placeholder variable.
#
# Merges into an existing opencode.json: only the `saw` provider is SAW's (its
# endpoint and key reference are reset each start). The default model is set
# when none is chosen or it is a `saw/` model; anything else the user or
# opencode added is kept. An unreadable file is kept as opencode.json.invalid.
set -eu
: "${SAW_INFERENCE_BASE_URL:?no inference endpoint}"
: "${SAW_INFERENCE_MODEL:?no inference model}"
: "${SAW_INFERENCE_KEY_ENV:?no inference key variable}"
mkdir -p "$HOME/.config/opencode"
node - "$HOME/.config/opencode/opencode.json" <<'JS'
const fs = require("fs");
const path = process.argv[2];
const e = process.env;
const model = e.SAW_INFERENCE_MODEL;
let config = {};
if (fs.existsSync(path)) {
  try {
    config = JSON.parse(fs.readFileSync(path, "utf8"));
    if (!config || typeof config !== "object" || Array.isArray(config)) throw new Error("not an object");
  } catch (err) {
    fs.renameSync(path, path + ".invalid");
    console.error(`opencode: kept the unreadable ${path} as ${path}.invalid (${err.message})`);
    config = {};
  }
}
for (const [key, value] of Object.entries({
  $schema: "https://opencode.ai/config.json", autoupdate: false, share: "disabled"})) {
  if (!(key in config)) config[key] = value;
}
if (typeof config.model !== "string" || config.model.startsWith("saw/")) config.model = `saw/${model}`;
const providers = config.provider && typeof config.provider === "object" ? config.provider : {};
const saw = providers.saw && typeof providers.saw === "object" ? providers.saw : {};
providers.saw = {
  ...saw,
  npm: "@ai-sdk/openai-compatible",
  name: "SAW inference",
  options: {...(saw.options || {}), baseURL: e.SAW_INFERENCE_BASE_URL, apiKey: `{env:${e.SAW_INFERENCE_KEY_ENV}}`},
  models: {...(saw.models || {}), [model]: {name: model, ...((saw.models || {})[model] || {})}},
};
config.provider = providers;
fs.writeFileSync(path + ".tmp", JSON.stringify(config, null, 2) + "\n");
fs.renameSync(path + ".tmp", path);
JS
echo "opencode: saw/$SAW_INFERENCE_MODEL at $SAW_INFERENCE_BASE_URL"

# git for the demo repository: an identity, and HTTP Basic auth carrying the
# GH_TOKEN placeholder (GitHub's git endpoint refuses a Bearer token). The
# supervisor decodes the header and swaps in the real token only on requests
# to that repository (provider github-demo).
token=${GH_TOKEN:-${GITHUB_TOKEN:-}}
if [ -n "$token" ] && command -v git >/dev/null; then
  git config --global user.name "SAW coding agent"
  git config --global user.email "saw-coding-agent@users.noreply.github.com"
  git config --global init.defaultBranch main
  basic=$(printf 'x-access-token:%s' "$token" | base64 | tr -d '\n')
  git config --global "http.https://github.com/.extraheader" "Authorization: Basic $basic"
  echo "git: GitHub auth via the github-demo placeholder"
fi

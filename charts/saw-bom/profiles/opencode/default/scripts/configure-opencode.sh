#!/bin/sh
# Point opencode at the workspace's inference endpoint (SAW_INFERENCE_*).
# Runs as the sandbox user before the sandbox is ready; the key itself is
# never written: opencode reads it from the placeholder variable.
set -eu
: "${SAW_INFERENCE_BASE_URL:?no inference endpoint}"
: "${SAW_INFERENCE_MODEL:?no inference model}"
: "${SAW_INFERENCE_KEY_ENV:?no inference key variable}"
mkdir -p "$HOME/.config/opencode"
node - "$HOME/.config/opencode/opencode.json" <<'JS'
const fs = require("fs");
const e = process.env;
const model = e.SAW_INFERENCE_MODEL;
const config = {
  $schema: "https://opencode.ai/config.json",
  autoupdate: false,
  share: "disabled",
  model: `saw/${model}`,
  provider: {
    saw: {
      npm: "@ai-sdk/openai-compatible",
      name: "SAW inference",
      options: {baseURL: e.SAW_INFERENCE_BASE_URL, apiKey: `{env:${e.SAW_INFERENCE_KEY_ENV}}`},
      models: {[model]: {name: model}},
    },
  },
};
fs.writeFileSync(process.argv[2], JSON.stringify(config, null, 2) + "\n");
JS
echo "opencode: saw/$SAW_INFERENCE_MODEL at $SAW_INFERENCE_BASE_URL"

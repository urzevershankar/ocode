# How to run ocode locally

ocode is a terminal coding assistant that also does video, podcast, story and download work.

Tested on macOS with zsh only. Linux and Windows are untested.

## 1. Prerequisites

| Need | Why | Check |
|---|---|---|
| Python 3.11+ | the client and servers | `python3 --version` |
| An OpenRouter API key | all models, search, video, audio | https://openrouter.ai/keys |
| `ffmpeg` | merge clips, convert formats, join audio | `ffmpeg -version` (`brew install ffmpeg`) |
| `yt-dlp` (optional) | `download_video` | `yt-dlp --version` (`brew install yt-dlp`; keep it updated, old versions get 403 from YouTube) |

Add credit to the OpenRouter key before paid features (video, audio, search). Chat on free models costs nothing.

## 2. Install the client

```bash
cd /path/to/this/repo
python3.11 -m venv .venv
.venv/bin/pip install -e .
```

This installs the `ocode` command at `.venv/bin/ocode`.

## 3. Give it your key

Easiest: set it in the environment (the client and both servers read it).

```bash
export OPENROUTER_API_KEY="sk-or-..."      # add to ~/.zshrc to keep it
```

Or keep it in a file outside the repo, one line `OPENROUTER_API_KEY=sk-or-...`. The default location is
`~/.ocode/secrets`; to use another file, set `"secrets_file"` in `~/.ocode/config.json` (or a folder's
`.ocode/config.json`). Never commit the key; `.ocode/` and files named `secrets` are git-ignored.

## 4. The two servers

Both servers live in `servers/` and run from the same virtual environment you created in step 2 (their
dependencies, listed in `servers/requirements.txt`, are already client dependencies). Nothing more to install.

## 5. Register the servers

Create `~/.ocode/mcp.json` (available in every folder; `examples/mcp.example.json` is a template). A folder's own
`.ocode/mcp.json` can add or override servers; ocode asks you to approve it first.

```json
{
  "mcpServers": {
    "openrouter-video": {
      "command": "/ABSOLUTE/PATH/TO/ocode-repo/.venv/bin/python",
      "args": ["/ABSOLUTE/PATH/TO/ocode-repo/servers/media_server.py"]
    },
    "code": {
      "command": "/ABSOLUTE/PATH/TO/ocode-repo/.venv/bin/python",
      "args": ["/ABSOLUTE/PATH/TO/ocode-repo/servers/code_server.py"]
    }
  }
}
```

Use absolute paths. ocode passes `OCODE_PROJECT_DIR` (the folder you launched from) to every server, which is how
videos and notes land in the right place.

### Remote servers

An entry with a `url` connects over Streamable HTTP. Keep tokens in environment variables:

```json
{ "mcpServers": { "name": { "url": "https://example.com/mcp", "headers": { "Authorization": "Bearer ${MY_TOKEN}" } } } }
```

`${VAR}` works only in `~/.ocode/mcp.json`. Servers that require an OAuth sign-in do not work. What you ask a remote
server to do, including the arguments the model passes, leaves your machine.

## 6. Make `ocode` available everywhere

Add to `~/.zshrc`, then open a new terminal:

```bash
alias ocode="/ABSOLUTE/PATH/TO/ocode-repo/.venv/bin/ocode"
```

(Not `.bashrc`, unless your shell is bash.)

## 7. First run

```bash
mkdir -p ~/ocode-test && cd ~/ocode-test && ocode
```

You should see the model, `MCP tools: 29` or so (19 media tools, 8 code tools, plus the built-in resource reader and memory tool),
and a status bar with your key balance. If `MCP tools: 0` or a server shows `failed`, see Troubleshooting.

### Free checks (no money spent)
```
/mcp          lists tools and their permission tier
/resources    project resources from the video server
/prompts      story_outline, story_chapter, podcast_script, episode_plan
/output       answer the questions to set save folder and format
/jobs         "No pending jobs."
/context      prompt size vs the token limit
/task         pick a model; Enter keeps the current one
```

### Cheap checks (fractions of a cent)
- Coding: in a folder with some code, ask "which function decides X?" (read-only tools). Then "fix it and run the
  tests": you get a diff and a y/N before any file changes, then one y/N to allow test runners for the session. Tests need to be
  runnable from the `PATH` ocode was started with (activate the project's virtualenv first).
- Ask it to search the web for something current: about $0.007, shown as `search cost`.
- Run a story or podcast prompt, for example `/prompt podcast_script topic=why the sky is blue minutes=2`, then
  ask it to save the approved script and turn it into audio (an estimate is shown first; Kokoro is about $0.0008 per minute).

### Paid check (about $0.20)
Ask for one 10 second video. ocode shows `PAID: ... est $0.20 ... Run? [y/N]`. Approve once and confirm the mp4
appears in the folder you launched from.

### Crash-recovery check
Start a paid video, press Ctrl-C while it renders, quit, start `ocode` again: it should warn about the unfinished
job, and `/jobs recover` should download it.

## Run the tests (no key, no cost)

```bash
.venv/bin/pip install -e '.[test]'
.venv/bin/python -m pytest -q
```

## Config reference (`~/.ocode/config.json` or `<project>/.ocode/config.json`, all optional; the project file wins)

| Key | Default | Meaning |
|---|---|---|
| `default_model` | `qwen/qwen3.7-flash` | model used until you change it |
| `budget_usd` | `5.0` | session spending cap (change live with `/budget N`) |
| `max_steps` | `25` | model calls allowed for one message |
| `context_tokens` | `24000` | prompt size above which old turns are condensed |
| `favorite_models` | a short cheap/free list | shown in the `/model` picker |
| `secrets_file` | `~/.ocode/secrets` | file holding `OPENROUTER_API_KEY=` |
| `tool_tiers` | `{}` | override a tool's tier, e.g. `{"web_search": "write"}` (ignored by `--run`) |
| `llm_summaries` | `true` | condense old turns with the chat model (a fraction of a cent) instead of the free mechanical digest; falls back to the digest if the call fails |

## Scheduled (unattended) runs

`ocode --run "prompt" [--budget 0.25] [--project DIR]` runs one prompt and exits. Nobody can answer a question, so every
approval is refused: paid tools, edits, `save_note` and other write tools, and commands that are not read-only do
not run; reading, searching, web search, captions and read-only commands do. Test runners are refused, and a folder's own `.ocode` settings are used
only if you approved them earlier in an interactive session. The session is saved like any other (see `/sessions`). Example crontab line (weekdays 08:00):

```
0 8 * * 1-5  cd ~/my-project && ~/ocode/.venv/bin/ocode --run "Search the web for today's news on X and summarise it" --budget 0.10 >> .ocode/cron.log 2>&1
```

The answer lands in `.ocode/cron.log`. Cron has a minimal PATH, so use full paths and make sure the key file is readable (`secrets_file` in the config).

Per-project output settings (folder and format) are stored in `<project>/.ocode/output.json`; use `/output`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Secrets file not found` | set `OPENROUTER_API_KEY` or create the secrets file (step 3) |
| `MCP tools: 0` | `~/.ocode/mcp.json` missing or wrong paths; read `<folder>/.ocode/mcp.log` |
| A server shows `failed` | run its command by hand to see the error; usually a missing `pip install` in that venv. Then `/mcp reconnect` |
| `HTTP Error 403` on a YouTube download | `brew upgrade yt-dlp` |
| `ffmpeg not found` | `brew install ffmpeg` |
| Status bar blank in a scripted terminal | the terminal must answer the cursor-position query (a real terminal does) |
| "All free models failed" | free models rate-limit; wait or pick a paid one with `/model` (never chosen for you) |
| "provider blocked this reply with its content filter" (raw text: `Output data may contain inappropriate content`) | The model provider's own output filter stopped the answer. Switch to a model from another provider (`/model <id>`, ocode suggests some), or ask for a summary without explicit detail |
| Search answers look stale with no sources | the tool warns when no sources come back; do not trust that answer |

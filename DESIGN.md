# ocode design

ocode is a terminal coding assistant that also does video, podcast, story, image, download, search and document work.

Status: Phases A (content and web), B (coding: read, edit, run) and C (documents, captions, thumbnails, images,
summaries, unattended runs) are built. See [PHASES.md](PHASES.md) for details and [README.md](README.md) for the overview.

## Goal
A terminal agent for coding and media work where one OpenRouter key buys any model, paid actions and file changes are
visible and approved before they happen (cent-level calls run automatically and are counted), and the folder you launch from is the project.

## Architecture

```
cd ~/any-folder && ocode
        │
 Terminal UI (prompt_toolkit + rich): streaming text, slash commands, status bar, arrow-key pickers
        │
 Agent loop (cli.py): user message ─► model ─► tool calls ─► results ─► model ... (max 25 steps per message)
        │                       │
 Context trimming (ctx.py)   Permission gate + budget (gate.py)
        │                       │
 OpenRouter (openrouter.py)   MCP manager (mcp_manager.py): stdio and HTTP servers on one background event loop
   chat, catalog, key info        │
                                  ├─► openrouter-video  video, image, captions, search, download, podcast, notes   (servers/media_server.py)
                                  └─► code              read, search, edit, run_command, images, PDF/docx         (servers/code_server.py)
```

Every server is started with `OCODE_PROJECT_DIR=<launch folder>`, so servers write into the right place without
knowing about the client.

## Modules (`ocode/`)

| File | Responsibility |
|---|---|
| `cli.py` | UI, slash commands, agent loop, tool dispatch, wizards (`/task`, `/output`), Ctrl-C handling |
| `mcp_manager.py` | start servers, list tools/resources/prompts (all pages), call tools; sync facade over async MCP sessions, one task per server, reconnect. A prompt name used by two servers becomes `server__name`; result types ocode cannot show are named, not dropped |
| `gate.py` | permission tiers, command lists, video cost estimate, session budget |
| `openrouter.py` | model catalog and category lists, key balance, streaming chat with cost |
| `tasks.py` | task types, candidate models with price and estimate, "looks like coding" check |
| `ctx.py` | trim the prompt sent to the model to a token budget |
| `sessions.py` | save and resume chats as JSONL |
| `fallback.py` | free-to-free model fallback on rate limits |
| `config.py` | defaults, config file, key loading |
| `serverui.py` | what a server may ask of you: sampling, elicitation, progress |
| `trust.py` | approval of a folder's own `.ocode` settings |
| `memory.py` | project memory and the file ledger |
| `keys.py` | Esc handling, pickers, y/N prompts |
| `spinner.py` | live status line while a model or tool is working |

## Permission gate (the core safety idea)

Cost and risk decide whether a tool runs silently. Unknown tools are never auto-run.

The table below applies only to ocode's own two servers (recognised by the script path in `mcp.json`). Every tool from
another server is in the `write` tier, because a name such as `grep` says nothing about what it does.

| Tier | Tools | Behaviour |
|---|---|---|
| `auto` | list_video_models, get_video_job, list_video_jobs, estimate_podcast_audio, estimate_image, read_note, read_shots, get_output_settings, read_file, list_files, grep, view_image, read_document | runs without asking |
| `small` | web_search, make_captions | runs if the session still has at least $0.02; actual cost parsed from the result and added to the budget |
| `paid` | generate_video, podcast_audio, generate_image | shows an estimate (audio and images use a free `estimate_` tool), refuses if it exceeds the remaining budget, asks y/N |
| `edit` | edit_file, write_file | shows the diff, asks y/N every time |
| `run` | run_command | read-only commands run at once; test runners and linters ask once per session; anything else asks every time |
| `write` | everything else (save_note, merge_videos, make_thumbnail, download_video, set_output_settings, ...) | asks y/N, or auto-approve with `/allow writes` |

`tool_tiers` in config overrides a tool's tier: by `server__tool`, or by the bare name for ocode's own tools. The session budget defaults to $5. The status bar shows the
tightest of the key limit and any workspace budgets from OpenRouter, because video charges post late and the
client adds this session's spend on top of what OpenRouter has posted.

## Model handling

- Default model is cheap (Qwen flash). Free models are available but rate-limit often.
- If the selected model is free and fails with a retryable error, ocode tries other free favorites that support tools.
  It never falls back to a paid model.
- `/task` asks what you are doing, then lists models from OpenRouter's category lists (`/models?category=programming`
  and similar) in OpenRouter's own order, filtered to tool-capable models, with price per million tokens and an
  estimated cost for a typical task. The rank is the order OpenRouter returns; it is not documented as usage rank.
- The picker opens by itself on the first message of a new chat, and when a later message looks like coding
  (a keyword check, no LLM call). Enter keeps the current model. A false positive costs one keypress.
- Tools are independent of the model. Any model with tool calling can use any tool.

## Agent loop and coding flow

The same loop serves every task; coding differs only in which tools the model picks. The system prompt tells it to
explore (`list_files`, `grep`, `read_file`) before answering, make the smallest edit, and check it with `run_command`.
A refused or denied call is returned to the model as text, so it can correct itself or ask you. One user message gets at
most `max_steps` model steps (default 25), with the budget checked before each; "continue" resumes.

## MCP features (`mcp_manager.py`, `serverui.py`)

- **Transports.** An entry with `command` is stdio; an entry with `url` (and optional `headers`) is Streamable HTTP.
  `${VAR}` is expanded in `url`, `headers` and `env` of `~/.ocode/mcp.json` only, so a folder's file cannot send your
  environment variables anywhere.
- **Threads.** The MCP library is async and the UI is not. Progress, sampling and elicitation are queued to the main
  thread, which is waiting inside the call. A request that arrives when no call is running is refused.
- **Cancel.** Esc or Ctrl-C sends `notifications/cancelled`, except for paid tools. A server only stops if its tool is
  async; `run_command` is, and kills the command's whole process group.
- **Reconnect.** If a call fails and the server no longer answers a ping, it is restarted. The call is not repeated,
  because it may already have had an effect.
- **List changes** are picked up before the next model call.
- **Sampling and elicitation** are shown with control characters removed, refused in unattended runs, and never
  automatic. Sampling uses your current model, is capped at 2,000 tokens and counts against the budget.

## Context trimming

The saved chat is never changed. Before each model call, if history plus the fixed system prompt and tool list
exceeds `context_tokens` (default 24000, estimated as characters / 4):
1. shorten old tool results to 300 characters;
2. if still over, replace the oldest whole turns with one message, keeping the last two turns intact. By default the
   current chat model writes it as a short summary (cached, cost counted). With `llm_summaries: false`, or if that call
   fails, a free mechanical digest is used (user requests, tool names and the first line of each result).
Cuts happen only at user-message boundaries so a tool call is never separated from its result.

## Video and media server (`servers/media_server.py`)

Key behaviours:
- **Job journal.** `generate_video` appends a `submit` line to `<project>/.ocode/video_jobs.jsonl` the moment OpenRouter
  accepts the job, and a `done` line when it finishes. `list_video_jobs` shows submits without a done. This is what
  makes `/jobs recover` possible after a crash, because the client never learns the job id otherwise.
- **Ctrl-C during a paid call.** The server tool keeps running (the job is already submitted and paid). The client
  charges the estimate to the budget and points to `/jobs recover`.
- **Output settings.** Default save folder is the launch folder, format mp4. `set_output_settings` writes
  `<project>/.ocode/output.json`. Other formats: mov and mkv by re-wrapping, webm by re-encoding with ffmpeg.
- **Search.** Uses OpenRouter's web plugin with the Exa engine set explicitly. Without `engine: exa` the plugin can
  silently skip the search for some models; the tool warns when no sources come back.
- **Download.** `yt-dlp` with `--no-playlist`, converts to the chosen format, prefers H.264 and AAC for mp4/mov,
  optional subtitles (fetch, embed, or subtitles-only). Only http(s) URLs; arguments are passed as a list with `--`
  before the URL.
- **Podcast audio.** Parses `NAME: text` lines, drops headings, stage notes and the Sources list, assigns a voice per
  speaker, calls OpenRouter's `/audio/speech` in parallel (4 at a time), joins the pieces with ffmpeg, and reads the
  real billed cost from `/generation`. Any part not yet visible in billing is estimated and flagged.
- **Captions and thumbnails.** `make_captions` sends audio to Whisper in 10 minute chunks and writes an .srt;
  `make_thumbnail` grabs one frame with ffmpeg.
- **Images.** `generate_image` takes up to 3 reference images and an aspect ratio; `estimate_image` prices it first.
- **Resources and prompts.** `project://context` (the folder's PROJECT.md; see `examples/PROJECT.example.md`) is loaded into the system prompt; other resources are
  readable through a built-in `read_resource` tool. Prompts: `episode_plan`, `story_outline`, `story_chapter`,
  `podcast_script`.

## Code server (`servers/code_server.py`)

**Read tools** (auto-approved): `read_file` (numbered lines), `list_files` (glob), `grep` (regex), `read_document`
(.pdf and .docx, no OCR) and `view_image`. Every path is resolved first and must stay inside the launch folder, so `../`,
absolute paths and symlinks that escape are refused. Secrets (`.env`, names containing "secret", `.pem`, `.key`) and
`.git` are refused. `read_file` and `grep` skip binary files and files over 1 MB.

`view_image` returns an MCP image block (downscaled to 1024 px JPEG with Pillow). Tool results in the chat API can only be
text, so the client attaches the image as a user message right after the tool results, only if OpenRouter lists `image` in
the model's input modalities. Otherwise the tool result tells the model to ask you to switch, and ocode prints
vision-capable favorites with prices. After the turn the image is replaced by a text note, so saved history stays small.

**Edit tools:** `edit_file` (exact unique text replacement) and `write_file` (create or replace). Both take `dry_run`: the
client first asks for the diff, shows it, and asks y/N (Esc = no); only then does it call the tool again to write.
They always ask, even with `/allow writes`, and additionally refuse `.ocode`, folders, binaries and content over 1 MB.
Writes are atomic (temp file, then rename).

**Command runner:** `run_command` runs one command with no shell, so pipes, `&&`, redirects, wildcards and `$VARS` are
refused, as are `sudo`, `su` and `doas`. It starts in the project folder, has a 120 s default timeout (max 600), caps
output at 20,000 characters, and removes environment variables whose names look like keys, tokens or passwords. The
client decides whether to ask (`command_verdict` in `gate.py`), with three answers:
- read-only (`git status/diff/log/show/blame`, `ls`, `pwd`, `wc`): runs at once;
- runs project code (test runners, linters): asks once, then runs without asking for the rest of the session;
- anything else: asks every time.
A listed command falls into the last group if it uses a flag that writes files or reads arbitrary ones (shortened
spellings included), or if an argument resolves outside the project (symlinks and `..` followed) or names a secret or
`.git`.

What this does not protect against: the check reads arguments, it is not a sandbox. Allowed test runners can read
anything you can, including a key file on disk. `git log -p` and `git show` print whatever was committed, including a
committed `.env`. A folder copied with its `.git/config` can make git commands run programs.

## Folder trust (`trust.py`)

`<project>/.ocode/mcp.json` starts programs and `config.json` can change permissions, so ocode shows both and asks before
using them. Approvals are stored in `~/.ocode/trusted.json` with a hash of the contents, so an edit asks again. Declined
or unattended: the files are ignored and only your `~/.ocode` settings apply.

## Context across chats

A new chat starts empty unless you use `--resume`, so two small stores carry what matters between chats. Both live in
`<launch folder>/.ocode/`, are git-ignored, and are rebuilt into the system prompt before every model call.
- **File ledger** (`artifacts.jsonl`, automatic, no LLM). After a write or paid tool runs, any existing file named in its
  result (videos, audio, thumbnails, images, notes) is recorded; code edits and `.srt` captions are not. The 15 newest that still exist are listed in the prompt, so the
  model can answer "what have we made?" and reuse paths instead of regenerating. `/files` shows it.
- **Project memory** (`memory.md`, approved by you). One-line facts and decisions. The model proposes a save with the
  built-in `ocode__remember` tool, and ocode shows the exact line and asks y/N every time, even with `/allow writes`.
  `/remember <text>` saves without a prompt; `/memory` and `/forget <n>` manage it. Limits: 300 characters per fact,
  2,000 in total, no duplicates, and anything that looks like a key or password is refused because memory is sent to the
  model on every turn. Saved text is only ever what you approved, which also limits prompt injection from web pages.
  ocode records a hash of what it wrote in `~/.ocode/trusted.json`; a file that does not match (downloaded with the folder,
  edited by hand, changed by a command) is ignored until you review it (`/memory review`).

## Files the client writes (all under `<launch folder>/.ocode/`, git-ignored)

`config.json` (optional), `memory.md`, `artifacts.jsonl`, `output.json`, `mcp.json` (optional per-folder servers), `mcp.log` (server stderr),
`history` (prompt history), `sessions/*.jsonl`, `video_jobs.jsonl`.
User-level: `~/.ocode/mcp.json`, `~/.ocode/trusted.json`.

## Key handling

The OpenRouter key comes from `OPENROUTER_API_KEY` or a secrets file outside the repo (`~/.ocode/secrets`, or the file named by `secrets_file`). Each server reads it itself; servers also inherit the client's environment, including the key if it is set there. It is never printed, never
written to config, and is scrubbed from saved sessions. Only the normal key is used, never an admin key.

## Decisions and why

- **Own client rather than adapting an existing one:** to control cost gating, the model picker and the job journal.
- **Python, prompt_toolkit, rich:** installed already, and lighter than a full-screen TUI framework.
- **Rule-based model routing:** an LLM choosing the model would add cost and latency to save cost.
- **LLM summaries for trimming, with a free fallback:** the summary costs a fraction of a cent and keeps more of what
  matters than the mechanical digest.
- **A small custom code server instead of the stock filesystem server:** the stock one needs Node and has no hook for
  diff-then-approve. Exact-match edits keep weaker models from corrupting files.
- **Servers are plain stdio MCP servers in the repo:** other MCP clients can use them too, and the client has no special knowledge of them.

## Known limits

- No sandbox: allowed test runners and approved commands run with your user's rights.
- OpenRouter video charges can post late, so "key $X left" may read high; spend from earlier or crashed sessions is
  not in the session total.
- No OAuth, no SSE transport, no resource subscriptions, no web-page (URL) elicitation. Sampling is text only.
- Automated tests cover permissions, folder trust, the step limit and the MCP client, not the paid media tools.
- Podcast audio quality depends on the TTS model; the default (Kokoro) is cheapest, not necessarily best.
- Cheap default models are weak at multi-file coding; choose a stronger one in `/task` for that.

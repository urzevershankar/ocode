# ocode

[![tests](https://github.com/urzevershankar/ocode/actions/workflows/test.yml/badge.svg)](https://github.com/urzevershankar/ocode/actions/workflows/test.yml)

A terminal coding assistant that also creates media, built around [OpenRouter](https://openrouter.ai): one API key,
any model, and paid actions are gated by cost.

| Feature | What it does |
|---|---|
| **Coding** | reads and searches your code, edits with a diff you approve, runs tests |
| **Video** | generates clips from prompts, merges them, makes captions and thumbnails |
| **Podcast** | writes a two-host script and turns it into an mp3 |
| **Story** | outlines a story and writes it chapter by chapter |
| **Images** | generates pictures, and shows your own to models that can see them |
| **Download** | saves a video and its subtitles from a URL you have the right to use |
| **Web search** | answers with sources |
| **Documents** | reads PDF and Word files |

Run `ocode` in any folder. That folder is the project: videos, notes, history and settings all live there.

```
mkdir ~/my-project && cd ~/my-project && ocode
```

## Coding

```
cd ~/my-code && ocode
> the tests in test_cart.py fail, find the cause and fix it
```

The model explores with `list_files`, `grep` and `read_file`, proposes an edit that you approve as a diff, then runs the
tests to check it. When a message looks like coding, ocode offers a model picker with prices (Enter keeps the current
model).

| Step | Tools | Asks you? |
|---|---|---|
| Explore | `read_file`, `list_files`, `grep` | no |
| Change | `edit_file`, `write_file` | always, with the diff (even with `/allow writes`) |
| Check | `run_command` | `git status/diff/log/show/blame`, `ls`, `pwd`, `wc`: no. Test runners and linters (`pytest`, `ruff check`, `flake8`, `mypy`, `npm test`, `go test`, `cargo test`): once per session. Anything else: every time |

Know before using it on code:

- A listed command still asks if it names a path outside the project, a secret file or `.git`, or uses a flag that
  writes files or reads arbitrary ones.
- **These rules are not a sandbox.** Once allowed, test runners and linters execute the project's own code, and git
  history can contain secrets that were committed. Do not run ocode on code you do not trust.
- One message allows up to 25 model steps (`max_steps` in the config), and stops early if the session budget runs out.
  Type "continue" to carry on.
- The cheap default model is weak at multi-file changes; pick a stronger one with `/task`.

## What you can do

| Task | How |
|---|---|
| Chat with a cheap or free model | just type; `/model` or `/task` to change model |
| Pick a model for the job, with prices | `/task` (also opens by itself on the first message, and on coding requests) |
| Generate videos from prompts | ask in plain words; each paid call shows an estimate and asks y/N |
| Merge clips, save shot lists | `merge_videos`, `save_shots`, `read_shots` |
| Recover a video job after a crash or Ctrl-C | `/jobs`, `/jobs recover` |
| Search the web with sources | ask; about $0.007 per search, auto-approved under 2 cents |
| Download a video (and subtitles) from a URL | ask with the URL; shows the URL and asks y/N |
| Write a story or a podcast script | `/prompt story_outline ...`, `/prompt podcast_script ...` |
| Turn a podcast script into an mp3 | ask; estimate first, one voice per speaker |
| Show the model a picture (character reference, first frame) | `view_image` on a file in the folder: png, jpg, webp or gif, shrunk to 1024 px first. Needs a model that accepts images (the default qwen3.7-flash and Gemini Flash Lite do; ocode says so and suggests one if not). Chats never store the image itself |
| Read a PDF or Word file | `read_document` on a .pdf or .docx in the folder (read-only, auto-approved). Scanned PDFs without a text layer return nothing (no OCR). Ask for a summary and have it saved as a note |
| Make subtitles for a video | `make_captions`: writes an .srt next to the video using Whisper on OpenRouter, about $0.03 per hour of audio, up to 40 minutes per call, cost reported. Cannot burn them into the picture (no subtitles filter in ffmpeg) |
| Grab a thumbnail | `make_thumbnail`: one frame as jpg/png, middle of the video unless you say a time. Free; asks y/N because it writes a file |
| Generate an image (for example a first frame) | `generate_image`: about 4 cents with the default Gemini image model, estimate and y/N first, optional reference images (up to 3) and aspect ratio such as 9:16 |
| Fix, write and test code | see [Coding](#coding) |
| Run a prompt on a schedule | `ocode --run "prompt" --budget 0.25` runs once and exits with every approval refused; put it in cron or launchd (see HOW_TO_RUN_LOCALLY.md) |
| Choose where videos are saved and the format | `/output` (default: this folder, mp4) |
| Keep context between chats | `/memory`, `/remember`, `/forget` (decisions you approve) and `/files` (what tools created); both are shown to the model in every new chat |

Keys: **Esc** goes back one step in pickers and wizards, clears the line you are typing, answers "no" at y/N prompts, and cancels a
running turn (Ctrl-C does the same).

Slash commands: `/help` lists them all (`/model /models /task /budget /cost /allow writes /mcp /output /jobs
/memory /remember /forget /files /resources /prompts /prompt /context /sessions /resume /clear /exit`).

## Quick start

See [HOW_TO_RUN_LOCALLY.md](HOW_TO_RUN_LOCALLY.md). Short version: Python 3.11, `pip install -e .`, put your
OpenRouter key in `OPENROUTER_API_KEY`, register the two servers in `~/.ocode/mcp.json` (see `examples/`), run `ocode`.

## MCP support

| Feature | In ocode |
|---|---|
| Transports | stdio and Streamable HTTP |
| Tools, resources, prompts | yes, including paged lists and live list changes |
| Progress and cancel | progress shows on the status line; Esc tells the server to stop (not for paid jobs, which finish and are saved) |
| Reconnect | automatic when a server is lost (the failed call is not repeated), or `/mcp reconnect [name]` |
| Roots | local servers are told the project folder; remote servers are not |
| Elicitation (a server asks you a question) | form questions, sent only after you confirm |
| Sampling (a server asks for a model reply) | shown to you first, y/N each time, billed to your budget, 2,000 tokens at most |

**Tools from servers other than ocode's two always ask** before running, whatever they are called. To change one, name it
in `tool_tiers` as `server__tool`, for example `{"weather__forecast": "auto"}`.

## How ocode differs from other MCP tools

First, the terms. An MCP **server** exposes tools (the reference filesystem or fetch servers are examples). An MCP
**client** connects to servers and lets a model use them. ocode is a client. It also ships two small servers of its
own (`servers/media_server.py` and `servers/code_server.py`), but you can plug in any stdio or Streamable HTTP MCP server.

Compared with general-purpose MCP clients, ocode is deliberately narrower and more money-aware:

- **One provider, any model.** All models go through OpenRouter with one key. The tools never know which model is
  calling them; any model with tool calling works.
- **Cost is a first-class permission.** Tools have tiers: `auto` (read-only), `small` (a few cents, auto-run under a
  cap, always counted), `paid` (shows an estimate and asks y/N), `write` (asks y/N). A session budget (default $5)
  refuses spending past the cap, and the status bar shows the real key balance from OpenRouter.
- **Task-based model picker.** On a new task, ocode asks what you are doing and lists models in OpenRouter's own
  ranking for that category, with price per million tokens and an estimated cost per task. It never switches you
  to a paid model on its own; free models only fall back to other free models.
- **The launch folder is the project.** Output files, history, sessions, settings and the job journal live there
  with no setup. The default save location and format can be changed through a question-and-answer wizard.
- **Built for long, paid, asynchronous jobs.** Video jobs are journaled when submitted, so a crash or Ctrl-C does
  not lose a job you already paid for.
- **Cheap by default.** Old turns are condensed to a token limit (the saved history is untouched), and the default
  model costs a fraction of a cent per turn.

What ocode does **not** have (so you can choose the right tool):

- No sandbox. Edit tools are confined to the project folder, but commands (both auto-run and approved) run with your
  user's rights. See [Coding](#coding).
- No OCR for scanned PDFs, no burned-in captions, no built-in scheduler (use cron/launchd with `--run`).
- No subagents, plan mode, hooks or skills.
- No OAuth sign-in: remote servers work with no login or with a token header. The older SSE transport is not supported.
- Quality depends on the model you pick. The cheap default is weak at multi-file coding.
- It is a young project. The automated tests cover the permission rules, folder approval, the step limit and the MCP client; the rest
  was checked by hand and with scripted terminal sessions. It has only been run on macOS.

## Cost and safety at a glance

- Never prints or stores your key; it is read from the environment or a secrets file outside the repo.
- Paid tools always show an estimate first. Real video generation, podcast audio and web search report the actual
  cost afterwards and add it to the session total.
- Downloading is only for content you have the right to download; each URL is shown for approval.
- File tools (read, search, edit) are confined to the launch folder and refuse secrets, key files and `.git`.
  `run_command` is not confined this way.
- A folder's own `.ocode/mcp.json` and `.ocode/config.json` are shown to you and used only after you approve them.
  Approval is remembered until either file changes.
- A memory file that ocode did not write on this machine, or that changed since, is shown to you before it is used.

## Layout

```
ocode/              the client (cli, MCP manager, permission gate, model picker, context trimming, sessions)
servers/
  media_server.py   video, image, captions, thumbnails, search, download, podcast audio, notes, prompts (MCP server)
  code_server.py    code tools: read, search, edit, run commands, read PDF/docx (MCP server)
  requirements.txt
examples/           mcp.example.json, PROJECT.example.md
tests/              offline tests (`pytest`)
DESIGN.md           how it works and why
PHASES.md           what is built and what is next
HOW_TO_RUN_LOCALLY.md
```

## Responsible use

- Downloading with `download_video` is only for content you own, that is openly licensed or in the public domain,
  or that you otherwise have the right to download. You are responsible for following each site's terms and the law.
  ocode does not search for or target pirate sites, and it cannot get around DRM.
- Generated media is subject to OpenRouter's and each model provider's terms.
- ocode is an independent project. It is not affiliated with, endorsed by or sponsored by OpenRouter.
- Costs are estimates until OpenRouter bills them. The budget cap is a safeguard, not a guarantee; check your
  OpenRouter dashboard.

## License

MIT. See [LICENSE](LICENSE). Copyright (c) 2026 Shankar Muthu.

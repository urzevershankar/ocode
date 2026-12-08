# ocode phases

ocode is a terminal coding and media assistant: a general MCP client tied to OpenRouter (one key, one balance). Each phase must compile, run and
meet its pass/fail line before the next starts.

## Done
- Core: video creation, job recovery, context trimming, MCP resources/prompts, per-folder projects, output settings,
  task-based model picker (`/task`, OpenRouter category ranking + prices), project memory and file ledger.
- Phases A, B and C below.

## Phase A: content and web (built 2026-12-05; podcast audio quality needs a listening test)
| Step | What | Pass/fail |
|---|---|---|
| A1 Web search | `web_search(query)` tool in the video server, using OpenRouter's web plugin (Exa, ~$0.007/request + tokens, same key, no new account). Small-cost tier: auto-approve under a cap, always counted in the session budget. | "latest news on X" returns an answer with source URLs and the cost; budget total includes it. |
| A2 Video download | `download_video(url)` via yt-dlp (already installed), saved in the launch folder using the output settings (folder, format). Write tier: shows the URL and asks y/N. Single videos only; playlists refused unless asked. | Given a URL, the file appears in the folder with its title as name, in the chosen format. Only for content you have the right to download; site terms apply. |
| A3 Story | MCP prompts `story_outline` and `story_chapter`; saved with `save_note` (exists). | A 3-chapter outline and chapter 1 saved as .md files in the folder. |
| A4 Podcast | Script: MCP prompt `podcast_script` (two hosts, segments, timings) saved as .md. Audio (only if chosen): OpenRouter audio-output models, cost shown before each run. | Script saved. If audio: a ~2 min mp3 in the folder, cost shown first. |
| A5 Test + commit (done) | Free paths tested by driving the terminal; paid paths run once with approval. | All of the above, then one commit. |

## Phase B: coding tools (built 2026-12-06)
Built as a small server of our own (`servers/code_server.py`), not the stock filesystem server.

| Step | What |
|---|---|
| B1 Read | `read_file`, `list_files`, `grep`, confined to the launch folder |
| B2 Edit | `edit_file` / `write_file`: `dry_run` returns a diff, client shows it and always asks (even with `/allow writes`); refuses outside the folder, `.git`, secrets, `.ocode`, binaries, >1 MB; atomic writes |
| B3 Run | `run_command`: one command, no shell; read-only commands run at once, others ask; refuses pipes, `&&`, redirects, wildcards, sudo; timeout, capped output, API keys removed from its environment |

Later fixes: commands that name a path outside the project, a secret or `.git` ask first, and test runners ask once per
session (see Hardening).

Pass line (met, tested by driving the terminal): the model fixed a 2-file bug, each change was shown first, pytest ran
unprompted and passed; `touch` asked, one approved and one denied.

## Hardening (built, covered by `pytest`)
- A folder's own `.ocode` settings need approval before use.
- Test runners and linters ask once per session.
- Up to 25 steps per message (configurable), budget checked before each, with a notice at the limit.
- A memory file ocode did not write is reviewed before use.
- GitHub Actions runs the tests on every push (macOS).
- Offline tests in `tests/`.

## MCP completeness (built, covered by `pytest`)
Paged lists, non-text results, same-named prompts, Streamable HTTP, progress, cancel, reconnect, list changes, roots,
elicitation and sampling. Other servers' tools always ask. Not built: OAuth.

## Phase C: other tasks (built 2026-12-07, each tested through the real terminal)
- Image reading: built (`view_image`). Image generation: built (`generate_image`, default google/gemini-2.5-flash-image, ~$0.039 measured vs $0.040 estimated, reference images, aspect ratio, estimate + y/N first).
- Read PDFs and documents: built (`read_document`, .pdf via pypdf and .docx; no OCR, so scanned PDFs return a clear message). Summaries are written by asking the model, then `save_note`.
- Captions: built (`make_captions`, openai/whisper-large-v3 through OpenRouter /audio/transcriptions, .srt, chunks of 10 min with correct offsets, drops segments Whisper itself doubts because it invents text on silence; ~$0.03/hour). Thumbnails: built (`make_thumbnail`, ffmpeg). Not built: burning captions into the picture, because this ffmpeg has no `subtitles` filter.
- Summaries for context trimming: built (the chat model condenses dropped turns, cached, cost counted, falls back to the free digest; reasoning is switched off for that call because a reasoning model otherwise spends the whole token limit and returns nothing).
- Scheduled tasks: built as `ocode --run` (unattended, every approval refused, default cap $0.25) plus a cron example; there is no scheduler inside ocode.

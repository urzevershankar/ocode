# ocode phases

ocode is a general MCP client tied to OpenRouter (one key, one balance). Each phase must compile, run and
meet its pass/fail line before the next starts.

## Done
- Phase A built: `web_search` (Exa via OpenRouter, ~$0.007, auto-approved under 2 cents, needs `engine: exa` or the plugin silently skips), `download_video` (yt-dlp, converts to the chosen format), prompts `story_outline` / `story_chapter` / `podcast_script`, `estimate_podcast_audio` + `podcast_audio` (OpenRouter TTS, default hexgrad/kokoro-82m, ~$0.0008/min, 4 parallel calls, real cost from /generation).
- Video creation, job recovery, context trimming, MCP resources/prompts, per-folder projects, output settings,
  task-based model picker (`/task`, OpenRouter category ranking + prices).

## Phase A: content and web (built 2026-12-05; podcast audio quality needs a listening test)
| Step | What | Pass/fail |
|---|---|---|
| A1 Web search | `web_search(query)` tool in the video server, using OpenRouter's web plugin (Exa, ~$0.007/request + tokens, same key, no new account). Small-cost tier: auto-approve under a cap, always counted in the session budget. | "latest news on X" returns an answer with source URLs and the cost; budget total includes it. |
| A2 Video download | `download_video(url)` via yt-dlp (already installed), saved in the launch folder using the output settings (folder, format). Write tier: shows the URL and asks y/N. Single videos only; playlists refused unless asked. | Given a URL, the file appears in the folder with its title as name, in the chosen format. Only for content you have the right to download; site terms apply. |
| A3 Story | MCP prompts `story_outline` and `story_chapter`; saved with `save_note` (exists). | A 3-chapter outline and chapter 1 saved as .md files in the folder. |
| A4 Podcast | Script: MCP prompt `podcast_script` (two hosts, segments, timings) saved as .md. Audio (only if chosen): OpenRouter audio-output models, cost shown before each run. | Script saved. If audio: a ~2 min mp3 in the folder, cost shown first. |
| A5 Test + commit (done) | Free paths tested by driving the terminal; paid paths run once with approval. | All of the above, then one commit. |

## Phase B: coding tools
Steps: B1 read-only tools (built) -> B2 `edit_file`/`write_file` with diff + y/N (built 2026-12-06: server `dry_run` returns a diff, client shows it and asks; always asks even with `/allow writes`; refuses outside the folder, symlinks out, `.git`, secrets, `.ocode`, binaries, >1 MB; atomic writes) -> B3 `run_command` (built 2026-12-06: one plain command, no shell; allowlisted read-only commands such as git status/diff/log, pytest, ruff check run at once, everything else shows the command and asks y/N each time; refuses pipes, `&&`, redirects, wildcards, sudo; runs in the project folder with a timeout, capped output, and API keys removed from its environment). Tested by driving the terminal: model fixed a 2-file bug, pytest ran unprompted and passed; `touch` asked, approved one, denied one.
Use existing MCP servers plus a thin permission layer; do not hand-build editors.
- Filesystem server limited to the launch folder: read, search, edit.
- Every write shows a diff and asks y/N. Never outside the folder, never `.git` or secrets files.
- Shell (no shell syntax) via an allowlist (git status/diff/log, test runner, linters); anything else asks each time.
- `/task` coding already picks the model (ranking + cost shown).
- Pass: fix a small bug across two files; each change is shown before it is applied; tests run and pass.

## Phase C: other tasks (built 2026-12-07, each tested through the real terminal)
- Image reading: built (`view_image`). Image generation: built (`generate_image`, default google/gemini-2.5-flash-image, ~$0.039 measured vs $0.040 estimated, reference images, aspect ratio, estimate + y/N first).
- Read PDFs and documents: built (`read_document`, .pdf via pypdf and .docx; no OCR, so scanned PDFs return a clear message). Summaries are written by asking the model, then `save_note`.
- Captions: built (`make_captions`, openai/whisper-large-v3 through OpenRouter /audio/transcriptions, .srt, chunks of 10 min with correct offsets, drops segments Whisper itself doubts because it invents text on silence; ~$0.03/hour). Thumbnails: built (`make_thumbnail`, ffmpeg). Not built: burning captions into the picture, because this ffmpeg has no `subtitles` filter.
- Summaries for context trimming: built (the chat model condenses dropped turns, cached, cost counted, falls back to the free digest; reasoning is switched off for that call because a reasoning model otherwise spends the whole token limit and returns nothing).
- Scheduled tasks: built as `ocode --run` (unattended, every approval refused, default cap $0.25) plus a cron example; there is no scheduler inside ocode.

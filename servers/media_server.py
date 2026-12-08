"""OpenRouter video MCP server: generate videos from a prompt and save them to disk."""
import base64
import json
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

import anyio
import httpx
from mcp.server.fastmcp import Context, FastMCP

BASE = "https://openrouter.ai/api/v1"
# The client passes the folder it was launched in; videos, notes and the job journal go there.
PROJECT_DIR = Path(os.environ.get("OCODE_PROJECT_DIR") or os.getcwd()).expanduser().resolve()
FORMATS = ("mp4", "mov", "mkv", "webm")
SETTINGS_FILE = PROJECT_DIR / ".ocode" / "output.json"
DEFAULT_MODEL = "heygen/heygen-video-1"

mcp = FastMCP("openrouter-video")


def _api_key() -> str:
    """OPENROUTER_API_KEY from the environment, else from the secrets file named by `secrets_file` in
    ~/.ocode/config.json, else ~/.ocode/secrets. Never printed or returned to the model."""
    key = os.environ.get("OPENROUTER_API_KEY")
    if key:
        return key
    candidates = [Path.home() / ".ocode" / "secrets"]
    try:
        cfg = json.loads((Path.home() / ".ocode" / "config.json").read_text())
        if cfg.get("secrets_file"):
            candidates.insert(0, Path(cfg["secrets_file"]).expanduser())
    except (OSError, json.JSONDecodeError):
        pass
    for secrets in candidates:
        if secrets.is_file():
            for line in secrets.read_text().splitlines():
                if line.strip().startswith("OPENROUTER_API_KEY="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("OPENROUTER_API_KEY not set; set the env var or create ~/.ocode/secrets (see HOW_TO_RUN_LOCALLY.md)")


def _headers() -> dict:
    return {"Authorization": f"Bearer {_api_key()}"}


def _err(r: httpx.Response) -> str:
    try:
        e = r.json().get("error", r.json())
        return f"HTTP {r.status_code}: {e.get('message', e) if isinstance(e, dict) else e}"
    except Exception:
        return f"HTTP {r.status_code}: {r.text[:300]}"


def _settings() -> dict:
    """Output settings for this project; default = the launch folder itself, mp4."""
    cfg = {"output_dir": ".", "format": "mp4"}
    try:
        cfg.update(json.loads(SETTINGS_FILE.read_text()))
    except (OSError, json.JSONDecodeError):
        pass
    if cfg["format"] not in FORMATS:
        cfg["format"] = "mp4"
    return cfg


def _out_dir() -> Path:
    p = Path(_settings()["output_dir"]).expanduser()
    return (p if p.is_absolute() else PROJECT_DIR / p).resolve()


def _convert(src: Path, dest: Path) -> str:
    """Re-wrap/encode an mp4 into dest's container. Returns '' or a note."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return " (ffmpeg not found; kept as mp4)"
    codec = ["-c:v", "libvpx-vp9", "-c:a", "libopus"] if dest.suffix == ".webm" else ["-c", "copy"]
    r = subprocess.run([ffmpeg, "-y", "-i", str(src), *codec, str(dest)], capture_output=True, text=True)
    if r.returncode != 0:
        dest.unlink(missing_ok=True)
        return f" (conversion to {dest.suffix} failed; kept mp4)"
    return ""


def _out_path(output_path: str | None, prompt: str, job_id: str) -> Path:
    if output_path:
        p = Path(output_path).expanduser()
        if not p.is_absolute():
            # "ep10/shots/shot01.mp4" -> project folder; bare "name.mp4" -> the configured output folder
            p = (PROJECT_DIR if len(p.parts) > 1 else _out_dir()) / p
    else:
        slug = re.sub(r"[^a-z0-9]+", "-", prompt.lower())[:40].strip("-") or "video"
        p = _out_dir() / f"{datetime.now():%Y%m%d-%H%M%S}-{slug}-{job_id[:8]}.{_settings()['format']}"
    ext = p.suffix.lstrip(".").lower()
    p = p.with_suffix("." + (ext if ext in FORMATS else _settings()["format"]))
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _download(job: dict, dest: Path) -> None:
    urls = job.get("unsigned_urls") or []
    if not urls:
        raise RuntimeError("Job completed but has no unsigned_urls")
    with httpx.stream("GET", urls[0], headers=_headers(), timeout=300, follow_redirects=True) as r:
        if r.status_code != 200:
            r.read()
            raise RuntimeError("Download failed, " + _err(r))
        with open(dest, "wb") as f:
            for chunk in r.iter_bytes():
                f.write(chunk)


def _finish(job: dict, prompt: str, output_path: str | None) -> str:
    dest = _out_path(output_path, prompt, job["id"])
    note = ""
    if dest.suffix == ".mp4":
        _download(job, dest)
    else:
        tmp = dest.with_name(dest.stem + ".part.mp4")
        _download(job, tmp)
        note = _convert(tmp, dest)
        if dest.exists():
            tmp.unlink(missing_ok=True)
        else:
            tmp.rename(dest.with_suffix(".mp4"))
            dest = dest.with_suffix(".mp4")
    cost = (job.get("usage") or {}).get("cost")
    _ledger({"event": "done", "id": job["id"], "status": "completed", "cost": cost, "file": str(dest)})
    return f"Saved {dest} ({dest.stat().st_size / 1e6:.1f} MB), cost ${cost}, job {job['id']}{note}"


def _get_job(polling_url: str) -> dict:
    r = httpx.get(polling_url, headers=_headers(), timeout=60)
    if r.status_code != 200:
        raise RuntimeError("Poll failed, " + _err(r))
    return r.json()


LEDGER = PROJECT_DIR / ".ocode" / "video_jobs.jsonl"


def _ledger(event: dict) -> None:
    """Append-only journal so a job survives a client crash. submit -> done."""
    try:
        LEDGER.parent.mkdir(parents=True, exist_ok=True)
        with open(LEDGER, "a") as f:
            f.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"), **event}) + "\n")
    except OSError:
        pass  # never fail a paid call because the journal is unwritable


def _ledger_rows() -> list[dict]:
    if not LEDGER.exists():
        return []
    rows = []
    for line in LEDGER.read_text().splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


@mcp.tool()
def list_video_models(name_filter: str = "") -> str:
    """List OpenRouter video models with supported durations, resolutions, aspect ratios,
    frame-image support, audio and pricing. Optional substring filter on the model id."""
    r = httpx.get(f"{BASE}/videos/models", headers=_headers(), timeout=60)
    if r.status_code != 200:
        return _err(r)
    lines = []
    for m in r.json().get("data", []):
        if name_filter.lower() not in m["id"].lower():
            continue
        lines.append(
            f"{m['id']}: durations={m.get('supported_durations')} res={m.get('supported_resolutions')} "
            f"aspect={m.get('supported_aspect_ratios')} frames={m.get('supported_frame_images')} "
            f"audio={m.get('generate_audio')} price={m.get('pricing_skus')}"
        )
    return "\n".join(lines) or "No models matched."


@mcp.tool()
async def generate_video(
    prompt: str,
    model: str = DEFAULT_MODEL,
    duration: int = 10,
    resolution: str = "480p",
    aspect_ratio: str | None = None,
    first_frame_path: str | None = None,
    generate_audio: bool | None = None,
    output_path: str | None = None,
    max_wait_seconds: int = 540,
    ctx: Context | None = None,
) -> str:
    """Generate a video from a text prompt (optionally animating a first-frame image) and
    download the mp4 to disk. Costs real money (HeyGen 480p 10s is about $0.20).
    output_path: absolute path, a path with folders like ep10/shots/shot01.mp4 (relative to the project
    folder), or a bare file name (saved in the configured output folder; see get_output_settings). If rendering exceeds max_wait_seconds, returns the job id; finish with get_video_job."""
    body: dict = {"model": model, "prompt": prompt, "duration": duration, "resolution": resolution}
    if aspect_ratio:
        body["aspect_ratio"] = aspect_ratio
    if generate_audio is not None:
        body["generate_audio"] = generate_audio
    if first_frame_path:
        p = Path(first_frame_path).expanduser()
        mime = mimetypes.guess_type(p.name)[0] or "image/png"
        data = base64.b64encode(p.read_bytes()).decode()
        body["frame_images"] = [{
            "type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{data}"},
            "frame_type": "first_frame",
        }]
    r = httpx.post(f"{BASE}/videos", headers=_headers(), json=body, timeout=120)
    if r.status_code not in (200, 202):
        return "Submit failed, " + _err(r)
    sub = r.json()
    _ledger({"event": "submit", "id": sub["id"], "model": model, "duration": duration, "resolution": resolution,
             "prompt": prompt[:200], "output_path": output_path})
    deadline = time.time() + max_wait_seconds
    while time.time() < deadline:
        await anyio.sleep(10)
        job = await anyio.to_thread.run_sync(_get_job, sub["polling_url"])
        st = job.get("status")
        if ctx is not None:
            waited = max_wait_seconds - (deadline - time.time())
            await ctx.report_progress(int(waited), None, f"seconds, job {st}")
        if st == "completed":
            return await anyio.to_thread.run_sync(_finish, job, prompt, output_path)
        if st in ("failed", "cancelled", "expired"):
            _ledger({"event": "done", "id": sub["id"], "status": st, "cost": (job.get("usage") or {}).get("cost")})
            return f"Job {sub['id']} {st}: {job.get('error')}"
    return f"Still rendering after {max_wait_seconds}s. Call get_video_job with job_id={sub['id']}"


@mcp.tool()
def get_video_job(job_id: str, output_path: str | None = None) -> str:
    """Check a video job by id; if completed, download it to disk."""
    job = _get_job(f"{BASE}/videos/{job_id}")
    st = job.get("status")
    if st == "completed":
        sub = next((r for r in _ledger_rows() if r.get("event") == "submit" and r.get("id") == job_id), {})
        return _finish(job, sub.get("prompt") or "video", output_path or sub.get("output_path"))
    if st in ("failed", "cancelled", "expired"):
        _ledger({"event": "done", "id": job_id, "status": st, "cost": (job.get("usage") or {}).get("cost")})
        return f"Job {job_id} {st}: {job.get('error')}"
    return f"Job {job_id} is {st} (progress {job.get('progress')})"


@mcp.tool()
def web_search(query: str, max_results: int = 5, model: str = "qwen/qwen3.7-flash") -> str:
    """Search the web and answer with sources. Costs about $0.007 per search (OpenRouter's web
    plugin) plus a few cents of tokens at most; the cost is printed in the result. Use for current
    facts, news, research. max_results: 1-10."""
    body = {"model": model, "messages": [{"role": "user", "content":
            f"Search the web and answer concisely, with the key facts. Query: {query}"}],
            "plugins": [{"id": "web", "engine": "exa", "max_results": max(1, min(int(max_results), 10))}],
            "usage": {"include": True}}
    r = httpx.post(f"{BASE}/chat/completions", headers=_headers(), json=body, timeout=120)
    if r.status_code != 200:
        return "Search failed, " + _err(r)
    d = r.json()
    msg = d["choices"][0]["message"]
    seen, srcs = set(), []
    for a in msg.get("annotations") or []:
        c = a.get("url_citation") or {}
        if c.get("url") and c["url"] not in seen:
            seen.add(c["url"])
            srcs.append(f"[{len(srcs) + 1}] {c.get('title') or ''} {c['url']}".strip())
    cost = (d.get("usage") or {}).get("cost")
    if not srcs:
        return ("[search returned no sources, so the answer below may be stale model memory; do not present it as current]\n"
                + (msg.get("content") or "(no answer)") + f"\n\ncost ${cost if cost is not None else 'unknown'}")
    return (msg.get("content") or "(no answer)") + "\n\nSources:\n" + ("\n".join(srcs) or "(none returned)") + \
        f"\n\ncost ${cost if cost is not None else 'unknown'}"


@mcp.tool()
def download_video(url: str, output_path: str | None = None, max_height: int = 720, subtitles: str | None = None,
                   embed_subtitles: bool = False, auto_subtitles: bool = False, subtitles_only: bool = False) -> str:
    """Download ONE video (not a playlist) from a URL with yt-dlp into the configured output folder
    (see get_output_settings), in the configured format. Free. Only for content the user has the
    right to download; site terms apply. output_path: optional file name or path (same rules as
    generate_video). max_height: highest resolution wanted, e.g. 480, 720, 1080.
    subtitles: language codes to fetch, e.g. "en" or "en,ta" (saved as .srt next to the video);
    embed_subtitles: also embed them in the video file; auto_subtitles: allow machine-generated
    captions when no human-made ones exist; subtitles_only: fetch only the subtitles, no video."""
    if not re.match(r"^https?://", url):
        return "Only http(s) URLs are supported"
    ytdlp = shutil.which("yt-dlp")
    if not ytdlp:
        return "yt-dlp not found on PATH (install with: brew install yt-dlp)"
    fmt = _settings()["format"]
    if output_path:
        target = _out_path(output_path, "download", "")
        fmt, tmpl = target.suffix.lstrip("."), str(target.with_suffix("")) + ".%(ext)s"
    else:
        tmpl = str(_out_dir() / "%(title).80s [%(id)s].%(ext)s")
    h = max(144, min(int(max_height), 4320))
    langs = re.sub(r"[^A-Za-z0-9,_.*-]", "", subtitles or "")
    if subtitles and not langs:
        return "Invalid subtitles value; use language codes like en or en,ta"
    cmd = [ytdlp, "--no-playlist", "--no-warnings", "--restrict-filenames",
           "-f", (f"bv*[vcodec^=avc1][height<={h}]+ba[ext=m4a]/" if fmt in ("mp4", "mov") else "")  # H.264+AAC plays everywhere
           + f"bv*[height<={h}]+ba/b[height<={h}]/b", "--merge-output-format", fmt,
           "--recode-video" if fmt == "webm" else "--remux-video", fmt,  # also converts single-stream files
           "-o", tmpl, "--print", "after_move:filepath"]
    if langs:
        cmd += ["--write-subs", "--sub-langs", langs, "--sub-format", "srt/vtt/best", "--convert-subs", "srt"]
        if auto_subtitles:
            cmd += ["--write-auto-subs"]
        if embed_subtitles and not subtitles_only:
            cmd += ["--embed-subs"]
    if subtitles_only:
        if not langs:
            return "subtitles_only needs subtitles=<language codes>"
        cmd += ["--skip-download"]
    cmd += ["--", url]
    started = time.time() - 1
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        return "Download timed out after 15 minutes"
    path = (r.stdout.strip().splitlines() or [""])[-1]
    folder = Path(tmpl).parent
    subs = sorted(f for f in folder.glob("*") if f.suffix in (".srt", ".vtt") and f.stat().st_mtime >= started) if langs else []
    if subtitles_only:
        if subs:
            return "Subtitles saved: " + ", ".join(str(f) for f in subs)
        return "No subtitles found for those languages" + ("" if r.returncode == 0 else ": " + (r.stderr.strip().splitlines() or [""])[-1][:200]) \
            + ("" if auto_subtitles else " (try auto_subtitles=true for machine captions)")
    if r.returncode != 0 or not path or not Path(path).exists():
        return "Download failed: " + (r.stderr.strip().splitlines() or ["unknown error"])[-1][:300]
    msg = f"Downloaded {path} ({Path(path).stat().st_size / 1e6:.1f} MB)"
    if langs:
        msg += ("; subtitles: " + ", ".join(f.name for f in subs) + ("; embedded in the video" if embed_subtitles else "")) if subs \
            else "; no subtitles found for those languages" + ("" if auto_subtitles else " (try auto_subtitles=true)")
    return msg


_SPEAKER_RE = re.compile(r"^([A-Za-z][\w .'-]{0,30}?):\s*(.+)$")
_NOT_SPEAKERS = ("segment", "intro", "outro", "title", "sources", "source", "note", "notes", "topic", "part", "chapter")
TTS_DEFAULT = "hexgrad/kokoro-82m"
TTS_VOICES = {"hexgrad/kokoro-82m": ["af_heart", "am_michael", "af_nova", "am_adam"]}


def _parse_script(text: str) -> list[tuple[str, str]]:
    """'NAME: spoken text' lines -> [(speaker, text)]. Headings, stage notes and the Sources list are dropped."""
    turns: list[tuple[str, str]] = []
    for raw in text.splitlines():
        line = re.sub(r"[*_`]+", "", raw).strip()
        if re.match(r"^#*\s*(sources|references)\s*:?$", line, re.I):
            break
        if not line or line.startswith(("#", "---", ">")):
            continue
        line = re.sub(r"\[[^\]]*\]|\([^)]*\)", "", line).strip()  # [pause], (laughs)
        m = _SPEAKER_RE.match(line)
        if m and m.group(1).strip().lower().split(" ")[0] not in _NOT_SPEAKERS and m.group(2).strip():
            turns.append((m.group(1).strip(), m.group(2).strip()))
        elif turns and line and not _SPEAKER_RE.match(line):
            turns[-1] = (turns[-1][0], turns[-1][1] + " " + line)  # continuation of the previous turn
    return turns


def _tts_estimate(model: str, chars: int) -> float | None:
    try:
        d = httpx.get(f"{BASE}/models", params={"output_modalities": "speech"}, timeout=30).json()["data"]
        pr = next(m["pricing"] for m in d if m["id"] == model)
        pin, pout = float(pr.get("prompt") or 0), float(pr.get("completion") or 0)
    except Exception:
        return None
    if pout == 0:
        return chars * pin                     # priced per character
    return chars / 4 * pin + (chars / 15) * 25 * pout  # per token: ~15 chars/s of speech, ~25 audio tokens/s


def _load_turns(script_path: str) -> tuple[list[tuple[str, str]], str]:
    p, err = _note_path(script_path)
    if p is None:
        return [], err
    if not p.is_file():
        return [], f"Not found: {p}"
    turns = _parse_script(p.read_text(errors="replace"))
    return turns, "" if turns else "No 'NAME: text' lines found in the script"


@mcp.tool()
def estimate_podcast_audio(script_path: str, model: str = TTS_DEFAULT) -> str:
    """Free: parse a saved podcast script (.md with 'NAME: text' lines) and estimate the cost of
    turning it into audio with podcast_audio. Shows detected speakers and length."""
    turns, err = _load_turns(script_path)
    if err:
        return err
    chars = sum(len(t) for _, t in turns)
    est = _tts_estimate(model, chars)
    who = ", ".join(dict.fromkeys(n for n, _ in turns))
    return (f"{len(turns)} spoken turns, {chars} characters (~{chars / 15 / 60:.1f} min), speakers: {who}. "
            f"Model {model}. " + (f"cost ${est:.4f} (estimate)" if est is not None else "cost unknown"))


@mcp.tool()
def podcast_audio(script_path: str, model: str = TTS_DEFAULT, voices: dict[str, str] | None = None,
                  output_path: str | None = None) -> str:
    """Turn a saved podcast script (.md with 'NAME: text' lines, e.g. podcast/ep1.md) into one mp3,
    a different voice per speaker. COSTS MONEY (Kokoro default is about half a cent for 5 minutes;
    ElevenLabs/Gemini cost more; run estimate_podcast_audio first). voices maps speaker name to a
    voice id of the model, e.g. {"Asha": "af_heart", "Ravi": "am_michael"}. Output goes to the
    configured output folder unless output_path is given."""
    from concurrent.futures import ThreadPoolExecutor
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return "ffmpeg not found on PATH"
    turns, err = _load_turns(script_path)
    if err:
        return err
    speakers = list(dict.fromkeys(n for n, _ in turns))
    pool = TTS_VOICES.get(model)
    if pool is None:
        try:
            m = httpx.get(f"{BASE}/audio/speech/models/{model}", timeout=30).json()
            pool = m["output_modalities"][0]["supported_parameters"].get("voice", {}).get("values") or []
        except Exception:
            pool = []
    vmap = dict(voices or {})
    for i, n in enumerate(speakers):
        if n not in vmap:
            if not pool:
                return f"No voices known for {model}; pass voices={{speaker: voice_id}}"
            vmap[n] = pool[i % len(pool)]
    if output_path:
        dest = Path(output_path).expanduser()
        dest = dest if dest.is_absolute() else (PROJECT_DIR if len(dest.parts) > 1 else _out_dir()) / dest
    else:
        dest = _out_dir() / (Path(script_path).stem + ".mp3")
    dest = dest.with_suffix(".mp3")
    if dest.exists():
        return f"Refusing to overwrite existing {dest}; choose another output_path"
    dest.parent.mkdir(parents=True, exist_ok=True)
    fmt = "mp3"
    gen_ids: list[str] = []

    def speak(item: tuple[int, str, str]) -> tuple[int, bytes]:
        i, name, text = item
        for attempt in range(3):
            r = httpx.post(f"{BASE}/audio/speech", headers=_headers(), timeout=180,
                           json={"model": model, "input": text[:4000], "voice": vmap[name], "response_format": fmt})
            if r.status_code == 200:
                if r.headers.get("x-generation-id"):
                    gen_ids.append(r.headers["x-generation-id"])
                return i, r.content
            if r.status_code < 500 and r.status_code != 429:
                raise RuntimeError(f"TTS failed for {name}: " + _err(r))
            time.sleep(2 * (attempt + 1))
        raise RuntimeError(f"TTS failed for {name} after retries: " + _err(r))

    try:
        with ThreadPoolExecutor(4) as ex:
            parts = dict(ex.map(speak, [(i, n, t) for i, (n, t) in enumerate(turns)]))
    except RuntimeError as e:
        return str(e) + (f" (already billed for {len(gen_ids)} turn(s); nothing saved)" if gen_ids else "")
    with tempfile.TemporaryDirectory() as td:
        cmd, filt = [ffmpeg, "-y"], ""
        for i in range(len(turns)):
            f = Path(td) / f"{i:04d}.mp3"
            f.write_bytes(parts[i])
            cmd += ["-i", str(f)]
            filt += f"[{i}:a]aresample=24000,aformat=sample_fmts=fltp:channel_layouts=mono,apad=pad_dur=0.25[a{i}];"
        filt += "".join(f"[a{i}]" for i in range(len(turns))) + f"concat=n={len(turns)}:v=0:a=1[out]"
        r = subprocess.run(cmd + ["-filter_complex", filt, "-map", "[out]", "-c:a", "libmp3lame", "-q:a", "4", str(dest)],
                           capture_output=True, text=True)
        if r.returncode != 0:
            dest.unlink(missing_ok=True)
            return f"Audio generated (billed) but joining failed: {r.stderr.strip().splitlines()[-1][:200] if r.stderr else 'ffmpeg error'}"
    total, missing = 0.0, 0
    for gid in gen_ids:
        for _ in range(4):
            g = httpx.get(f"{BASE}/generation", params={"id": gid}, headers=_headers(), timeout=30)
            if g.status_code == 200:
                total += float((g.json().get("data") or {}).get("total_cost") or 0)
                break
            time.sleep(1.5)
        else:
            missing += 1
    chars = sum(len(t) for _, t in turns)
    if missing:  # billing record not visible yet: estimate only that share
        total += (_tts_estimate(model, chars) or 0.0) * missing / max(len(gen_ids), 1)
    cost, ok = total, missing == 0
    dur = subprocess.run([shutil.which("ffprobe") or "ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", str(dest)], capture_output=True, text=True).stdout.strip()
    return (f"Saved {dest} ({dest.stat().st_size / 1e6:.1f} MB, {float(dur or 0) / 60:.1f} min, {len(turns)} turns, "
            f"voices {vmap}), cost ${cost:.4f}" + ("" if ok else f" ({missing} of {len(gen_ids)} calls estimated; billing not visible yet)"))


@mcp.tool()
def get_output_settings() -> str:
    """Show where videos are saved and in which format for this project. Free, read-only."""
    c = _settings()
    return (f"Videos are saved in {_out_dir()} as .{c['format']} (default: the folder ocode was started in, mp4). "
            f"Allowed formats: {', '.join(FORMATS)}.")


@mcp.tool()
def set_output_settings(output_dir: str | None = None, format: str | None = None) -> str:
    """Change where videos are saved and/or their format for this project. ONLY call this after the
    user has told you the folder and format they want (ask them first: where to store, which format
    from mp4/mov/mkv/webm). output_dir: '.' = the project folder (default), a relative folder like
    'videos', or an absolute path. Takes effect immediately."""
    c = _settings()
    if format is not None:
        f = format.lower().lstrip(".")
        if f not in FORMATS:
            return f"Unsupported format '{format}'. Choose one of: {', '.join(FORMATS)}"
        c["format"] = f
    if output_dir is not None:
        c["output_dir"] = output_dir
        d = Path(output_dir).expanduser()
        try:
            (d if d.is_absolute() else PROJECT_DIR / d).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return f"Cannot use that folder: {e}"
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(c, indent=2))
    return "Saved. " + get_output_settings()


@mcp.tool()
def list_video_jobs(pending_only: bool = True) -> str:
    """List video jobs from the local journal. pending_only=true shows jobs submitted but never
    finished (e.g. the client crashed or was interrupted); recover each with get_video_job(job_id).
    Free, read-only."""
    rows = _ledger_rows()
    done = {r["id"]: r for r in rows if r.get("event") == "done"}
    out = []
    for r in rows:
        if r.get("event") != "submit":
            continue
        d = done.get(r["id"])
        if pending_only and d:
            continue
        state = f"{d['status']} cost ${d.get('cost')}" if d else "PENDING"
        out.append(f"{r['id']}  {r['ts']}  {r['model']} {r['duration']}s {r['resolution']}  {state}  {r.get('output_path') or ''}  \"{r['prompt'][:60]}\"")
    return "\n".join(out[-30:]) or ("No pending jobs." if pending_only else "No jobs recorded.")


def _stream_signature(path: Path) -> str | None:
    r = subprocess.run(
        [shutil.which("ffprobe") or "ffprobe", "-v", "error", "-show_entries",
         "stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels",
         "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return "|".join(sorted(r.stdout.split())) if r.returncode == 0 else None


_EP_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _prompts_file(episode: str) -> Path | None:
    return PROJECT_DIR / episode / "prompts.json" if _EP_RE.match(episode) else None


@mcp.tool()
def save_shots(episode: str, shots: list[dict], overwrite: bool = False) -> str:
    """Save an episode's shot list to <project>/<episode>/prompts.json.
    shots: ordered list of {"prompt": str, "duration": int}; numbered 1..n by position.
    episode: folder name like "ep10". Refuses to replace an existing file unless overwrite=true
    (the old file is then kept as a timestamped .bak.json)."""
    path = _prompts_file(episode)
    if path is None:
        return "Invalid episode name (letters, digits, - and _ only)"
    if not shots:
        return "No shots given"
    data = {}
    for i, s in enumerate(shots, 1):
        if not isinstance(s, dict) or not str(s.get("prompt", "")).strip():
            return f"Shot {i} needs a non-empty 'prompt'"
        dur = int(s.get("duration", 10))
        if not 1 <= dur <= 30:
            return f"Shot {i} duration must be 1-30 seconds"
        data[str(i)] = {"prompt": s["prompt"].strip(), "duration": dur}
    if path.exists():
        if not overwrite:
            return f"{path} already exists; pass overwrite=true to replace it (a backup is kept)"
        path.rename(path.with_name(f"prompts.{datetime.now():%Y%m%d-%H%M%S}.bak.json"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    return f"Saved {len(data)} shots to {path}"


@mcp.tool()
def read_shots(episode: str) -> str:
    """Read an episode's saved shot list (<project>/<episode>/prompts.json) and say which shots
    already have a video in <episode>/shots/."""
    path = _prompts_file(episode)
    if path is None:
        return "Invalid episode name"
    if not path.exists():
        return f"No prompts.json for {episode}"
    data = json.loads(path.read_text())
    out = []
    for k in sorted(data, key=lambda x: int(x)):
        v = data[k]
        if isinstance(v, str):
            v = {"prompt": v, "duration": 10}
        done = (PROJECT_DIR / episode / "shots" / f"shot{int(k):02d}.mp4").exists()
        out.append(f"Shot {k} ({v.get('duration', 10)}s) [{'video exists' if done else 'no video'}]: {v.get('prompt')}")
    return "\n".join(out)


_NOTE_EXTS = {".md", ".txt"}
_NOTE_MAX = 200_000


def _note_path(path: str) -> tuple[Path | None, str]:
    """Resolve a note path inside the project folder only. Returns (path, error)."""
    p = Path(path).expanduser()
    p = (p if p.is_absolute() else PROJECT_DIR / p).resolve()
    root = PROJECT_DIR.resolve()
    try:
        rel = p.relative_to(root)
    except ValueError:
        return None, "Path must be inside the project folder"
    if p.suffix.lower() not in _NOTE_EXTS:
        return None, "Only .md and .txt files are allowed"
    if any(part.startswith(".") for part in rel.parts) or "secrets" in p.name.lower():
        return None, "Hidden folders/files and secrets are not allowed"
    return p, ""


@mcp.tool()
def save_note(path: str, content: str, overwrite: bool = False) -> str:
    """Save text (story outline, notes, character sheet) to a .md or .txt file inside the project
    folder, e.g. story/outline.md. Refuses to replace an existing file unless overwrite=true
    (the old one is then kept as a timestamped .bak copy)."""
    p, err = _note_path(path)
    if p is None:
        return err
    if len(content) > _NOTE_MAX:
        return f"Content too large (max {_NOTE_MAX} characters)"
    if p.exists():
        if not overwrite:
            return f"{p} already exists; pass overwrite=true to replace it (a backup is kept)"
        p.rename(p.with_name(f"{p.stem}.{datetime.now():%Y%m%d-%H%M%S}.bak{p.suffix}"))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    return f"Saved {len(content)} characters to {p}"


@mcp.tool()
def read_note(path: str) -> str:
    """Read a .md or .txt file from inside the project folder (e.g. PROJECT.md, notes.md,
    story/outline.md). Long files are truncated."""
    p, err = _note_path(path)
    if p is None:
        return err
    if not p.is_file():
        return f"Not found: {p}"
    text = p.read_text(errors="replace")
    if len(text) > 60_000:
        return text[:60_000] + f"\n\n[truncated, file has {len(text)} characters]"
    return text


def _resolve_input(p: str) -> Path:
    path = Path(p).expanduser()
    if path.is_absolute():
        return path
    for base in (PROJECT_DIR, _out_dir()):
        if (base / path).exists():
            return base / path
    return PROJECT_DIR / path


@mcp.tool()
def merge_videos(input_paths: list[str], output_path: str) -> str:
    """Concatenate mp4 clips, in the given order, into one mp4 with ffmpeg. Free (no API cost).
    input_paths: file paths; relative ones are looked up under the project folder, then the configured output folder.
    output_path: absolute path, a path with folders like ep10/ep10_final.mp4 (relative to the project
    folder), or a bare file name (saved in the configured output folder; see get_output_settings).
    Refuses to overwrite an existing file. Clips with different codecs/sizes are re-encoded."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return "ffmpeg not found on PATH"
    if len(input_paths) < 2:
        return "Need at least 2 input files"
    inputs = [_resolve_input(p) for p in input_paths]
    missing = [str(p) for p in inputs if not p.is_file()]
    if missing:
        return "Input file(s) not found: " + ", ".join(missing)
    final = _out_path(output_path, "merged", "")
    if final.exists():
        return f"Refusing to overwrite existing {final}; choose another output_path"
    dest = final if final.suffix == ".mp4" else final.with_name(final.stem + ".part.mp4")
    with tempfile.TemporaryDirectory() as td:
        lst = Path(td) / "list.txt"
        lst.write_text("".join("file '" + str(p).replace("'", "'\\''") + "'\n" for p in inputs))
        sigs = {_stream_signature(p) for p in inputs}
        compatible = len(sigs) == 1 and None not in sigs  # stream copy is only safe if all clips match
        fast = subprocess.run(
            [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(dest)],
            capture_output=True, text=True) if compatible else None
        if fast is not None and fast.returncode == 0:
            mode = "stream copy"
        else:
            dest.unlink(missing_ok=True)
            cmd = [ffmpeg, "-y"]
            for p in inputs:
                cmd += ["-i", str(p)]
            n = len(inputs)
            W, H = 854, 480
            probe = subprocess.run(
                [shutil.which("ffprobe") or "ffprobe", "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", str(inputs[0])],
                capture_output=True, text=True)
            if probe.returncode == 0 and "x" in probe.stdout:
                W, H = (int(v) for v in probe.stdout.strip().split("x")[:2])  # match first clip
            filt = "".join(
                f"[{i}:v]scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24[v{i}];"
                f"[{i}:a]aresample=44100[a{i}];" for i in range(n))
            filt += "".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[v][a]"
            cmd += ["-filter_complex", filt, "-map", "[v]", "-map", "[a]",
                    "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-c:a", "aac", str(dest)]
            slow = subprocess.run(cmd, capture_output=True, text=True)
            if slow.returncode != 0:
                dest.unlink(missing_ok=True)
                return "ffmpeg failed: " + slow.stderr[-500:]
            mode = "re-encoded"
    note = ""
    if dest != final:
        note = _convert(dest, final)
        if final.exists():
            dest.unlink(missing_ok=True)
            dest = final
        else:
            dest = dest.rename(final.with_suffix(".mp4"))
    return f"Merged {len(inputs)} clips ({mode}) into {dest}{note} ({dest.stat().st_size / 1e6:.1f} MB)"


def _srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def _duration(path: Path) -> float | None:
    r = subprocess.run([shutil.which("ffprobe") or "ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return None


STT_MODEL = "openai/whisper-large-v3"   # ~$0.03 per hour of audio
STT_MAX_SECONDS = 40 * 60               # keeps one call under ~2 cents
STT_CHUNK = 600                         # seconds per request, so no single upload gets large


@mcp.tool()
def make_captions(video_path: str, output_path: str | None = None, language: str | None = None,
                  model: str = STT_MODEL) -> str:
    """Write an .srt subtitle file for a video (or audio) file by transcribing its speech with OpenRouter.
    Costs about $0.03 per hour of audio (a 5 minute clip is under a cent); the real cost is reported.
    output_path defaults to the same name with .srt next to the video; an existing file is never overwritten.
    language = optional ISO code such as 'en' or 'ta' (otherwise detected). Limit 40 minutes per call.
    Burning captions into the picture is not supported (this ffmpeg has no subtitles filter)."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return "ffmpeg not found on PATH"
    src = _resolve_input(video_path)
    if not src.is_file():
        return f"Not found: {video_path}"
    dest = Path(output_path).expanduser() if output_path else src.with_suffix(".srt")
    if not dest.is_absolute():
        dest = PROJECT_DIR / dest
    if dest.suffix.lower() != ".srt":
        return "output_path must end in .srt"
    if dest.exists():
        return f"Refusing to overwrite existing {dest}; choose another output_path"
    dur = _duration(src)
    if dur is None:
        return "Could not read the file's duration (is it a valid video or audio file?)"
    if dur > STT_MAX_SECONDS:
        return f"Refused: {dur / 60:.0f} minutes is over the {STT_MAX_SECONDS // 60} minute limit per call"
    cues, cost, spoken = [], 0.0, False
    with tempfile.TemporaryDirectory() as td:
        for start in range(0, int(dur) + 1, STT_CHUNK):
            if start >= dur:
                break
            piece = Path(td) / f"p{start}.mp3"
            r = subprocess.run([ffmpeg, "-y", "-ss", str(start), "-t", str(STT_CHUNK), "-i", str(src), "-vn",
                                "-ac", "1", "-ar", "16000", "-b:a", "32k", str(piece)], capture_output=True, text=True)
            if r.returncode != 0 or not piece.exists() or piece.stat().st_size < 200:
                continue  # no audio in this stretch
            body = {"model": model, "response_format": "verbose_json",
                    "input_audio": {"data": base64.b64encode(piece.read_bytes()).decode(), "format": "mp3"}}
            if language:
                body["language"] = language
            resp = httpx.post(f"{BASE}/audio/transcriptions", headers=_headers(), json=body, timeout=300)
            if resp.status_code != 200:
                return "Transcription failed, " + _err(resp) + (f" (cost so far ${cost:.4f})" if cost else "")
            d = resp.json()
            cost += float((d.get("usage") or {}).get("cost") or 0)
            for seg in d.get("segments") or []:
                text = (seg.get("text") or "").strip()
                if float(seg.get("no_speech_prob") or 0) > 0.5 or float(seg.get("compression_ratio") or 0) > 2.4:
                    continue  # whisper invents text on silence and music; drop what it itself doubts
                if text:
                    cues.append((start + float(seg["start"]), start + float(seg["end"]), text))
                    spoken = True
    if not spoken:
        return f"No speech found, so no file was written. cost ${cost:.4f}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("".join(f"{i}\n{_srt_time(a)} --> {_srt_time(max(b, a + 0.2))}\n{t}\n\n"
                            for i, (a, b, t) in enumerate(cues, 1)), encoding="utf-8")
    return f"Wrote {dest} ({len(cues)} captions, {dur:.0f}s of audio, model {model}). cost ${cost:.4f}"


@mcp.tool()
def make_thumbnail(video_path: str, at_seconds: float | None = None, output_path: str | None = None) -> str:
    """Save one frame of a video as a JPEG thumbnail with ffmpeg. Free (no API cost).
    at_seconds defaults to the middle of the video. output_path defaults to the video's name + _thumb.jpg next to it.
    An existing file is never overwritten. To pick the best frame, make a few at different times and view them."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return "ffmpeg not found on PATH"
    src = _resolve_input(video_path)
    if not src.is_file():
        return f"Not found: {video_path}"
    dur = _duration(src)
    if dur is None:
        return "Could not read the file's duration (is it a valid video file?)"
    t = dur / 2 if at_seconds is None else float(at_seconds)
    if t < 0 or t >= dur:
        return f"at_seconds must be between 0 and {dur:.1f} (the video length)"
    dest = Path(output_path).expanduser() if output_path else src.with_name(src.stem + "_thumb.jpg")
    if not dest.is_absolute():
        dest = PROJECT_DIR / dest
    if dest.suffix.lower() not in (".jpg", ".jpeg", ".png"):
        return "output_path must end in .jpg or .png"
    if dest.exists():
        return f"Refusing to overwrite existing {dest}; choose another output_path"
    dest.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([ffmpeg, "-y", "-ss", f"{t:.3f}", "-i", str(src), "-frames:v", "1", "-q:v", "2", str(dest)],
                       capture_output=True, text=True)
    if r.returncode != 0 or not dest.exists():
        dest.unlink(missing_ok=True)
        return "ffmpeg could not extract a frame: " + (r.stderr.strip().splitlines() or ["unknown error"])[-1]
    return f"Wrote {dest} (frame at {t:.1f}s of {dur:.1f}s)."


IMAGE_DEFAULT = "google/gemini-2.5-flash-image"
IMAGE_TOKENS = 1300          # typical output tokens for one image on Gemini image models
_IMG_PRICES: dict[str, dict] = {}


def _image_pricing(model: str) -> dict | None:
    if not _IMG_PRICES:
        try:
            r = httpx.get(f"{BASE}/models", headers=_headers(), params={"output_modalities": "image"}, timeout=30)
            for m in r.json().get("data", []):
                _IMG_PRICES[m["id"]] = m.get("pricing") or {}
        except Exception:
            return None
    return _IMG_PRICES.get(model)


def _image_estimate(model: str) -> float | None:
    pr = _image_pricing(model)
    if not pr or not pr.get("image_output"):
        return None
    return IMAGE_TOKENS * float(pr["image_output"]) + 400 * float(pr.get("completion") or 0) + 500 * float(pr.get("prompt") or 0)


@mcp.tool()
def estimate_image(model: str = IMAGE_DEFAULT) -> str:
    """Free: estimate the cost of one generate_image call for a model (a typical image, not an exact price)."""
    est = _image_estimate(model)
    return (f"One image with {model}. " + (f"cost ${est:.4f} (estimate)" if est is not None
            else "cost unknown (not an image model, or pricing unavailable)"))


@mcp.tool()
def generate_image(prompt: str, output_path: str | None = None, model: str = IMAGE_DEFAULT,
                   reference_images: list[str] | None = None, aspect_ratio: str | None = None) -> str:
    """Generate one image from a text prompt and save it. PAID: roughly 4 cents with the default model; the user
    approves each call after seeing the estimate. Typical use: a first frame for a video shot.
    reference_images = up to 3 existing image files (relative to the project folder) to keep a character or style
    consistent; the model sees them. aspect_ratio e.g. '16:9', '9:16', '1:1' (default: model decides).
    output_path: file name or path (.png); relative paths are under the project folder; the default is the
    configured output folder. An existing file is never overwritten."""
    refs = []
    for r in (reference_images or [])[:3]:
        rp = _resolve_input(r)
        if not rp.is_file() or rp.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
            return f"Reference image not found or not png/jpg/webp: {r}"
        if rp.stat().st_size > 8_000_000:
            return f"Reference image over 8 MB: {r}"
        mime = mimetypes.guess_type(rp.name)[0] or "image/png"
        refs.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64," + base64.b64encode(rp.read_bytes()).decode()}})
    if output_path:
        dest = Path(output_path).expanduser()
        if not dest.is_absolute():
            dest = PROJECT_DIR / dest
    else:
        slug = re.sub(r"[^a-z0-9]+", "-", prompt.lower())[:40].strip("-") or "image"
        dest = _out_dir() / f"{datetime.now():%Y%m%d-%H%M%S}-{slug}.png"
    if dest.exists():
        return f"Refusing to overwrite existing {dest}; choose another output_path"
    body = {"model": model, "modalities": ["image", "text"],
            "messages": [{"role": "user", "content": ([{"type": "text", "text": prompt}] + refs) if refs else prompt}]}
    if aspect_ratio:
        body["image_config"] = {"aspect_ratio": aspect_ratio}
    resp = httpx.post(f"{BASE}/chat/completions", headers=_headers(), json=body, timeout=300)
    if resp.status_code != 200:
        return "Image generation failed, " + _err(resp)
    d = resp.json()
    cost = (d.get("usage") or {}).get("cost")
    cost_txt = f"cost ${float(cost):.4f}" if cost is not None else "cost unknown"
    try:
        msg = d["choices"][0]["message"]
        url = msg["images"][0]["image_url"]["url"]
        header, b64 = url.split(",", 1)
        data = base64.b64decode(b64)
    except (KeyError, IndexError, ValueError, TypeError):
        why = (d.get("choices") or [{}])[0].get("message", {}).get("content") or "no image in the response"
        return f"No image returned (the model said: {str(why)[:300]}). {cost_txt}"
    ext = {"image/jpeg": ".jpg", "image/webp": ".webp"}.get(header.split(";")[0].split(":")[-1], ".png")
    if dest.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp") or dest.suffix.lower() != ext:
        dest = dest.with_suffix(ext)
        if dest.exists():
            return f"Refusing to overwrite existing {dest}; choose another output_path. {cost_txt}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return f"Wrote {dest} ({len(data) // 1024} KB, model {model}). {cost_txt}"


def _read_project_file(name: str) -> str:
    f = PROJECT_DIR / name
    return f.read_text(errors="replace") if f.is_file() else ""


@mcp.resource("project://context", name="PROJECT.md", mime_type="text/markdown",
              description="The project brief (PROJECT.md in the folder ocode was launched from). Loaded into every chat.")
def project_context() -> str:
    return _read_project_file("PROJECT.md")


@mcp.prompt(name="episode_plan", description="Plan a new episode as numbered 10s shots, then save with save_shots")
def episode_plan(episode: str, premise: str) -> str:
    return (f"Plan episode '{episode}'. Premise: {premise}\n"
            "Use the cast, style rules and content limits from the project context (if there is one). "
            "Propose 3-6 shots of 10 seconds each in the shot-prompt format, show them to me, "
            "and wait for my approval before calling save_shots or generate_video.")


@mcp.prompt(name="story_outline", description="Outline a story as numbered chapters and save it as a note")
def story_outline(premise: str, chapters: str = "3", tone: str = "") -> str:
    return (f"Write a {chapters}-chapter story outline. Premise: {premise}. Tone: {tone or 'your choice, fitting the premise'}.\n"
            "For each chapter give a title and 2-3 sentences of what happens. Show me the outline and ask if I want changes. "
            "Once I approve, save it with save_note to story/outline.md.")


@mcp.prompt(name="story_chapter", description="Write one chapter from a saved outline and save it")
def story_chapter(chapter: str, outline_file: str = "story/outline.md") -> str:
    return (f"Read {outline_file} with read_note, then write chapter {chapter} in full (about 600-900 words), "
            "keeping names and facts consistent with the outline and any earlier chapters in story/. "
            f"Show it to me; after I approve, save it with save_note to story/chapter{int(chapter):02d}.md.") if chapter.isdigit() else "Chapter must be a number."


@mcp.prompt(name="podcast_script", description="Write a two-host podcast script and save it")
def podcast_script(topic: str, minutes: str = "5", hosts: str = "Asha and Ravi") -> str:
    return (f"Write a {minutes}-minute podcast script about: {topic}. Hosts: {hosts}. "
            "Format: a title, then segments (intro, 2-4 topic segments, outro), each line as 'NAME: text', "
            "natural spoken language, no stage directions inside spoken lines. About 150 spoken words per minute. "
            "If the topic needs current facts, use web_search first and keep the source URLs in a Sources list at the end. "
            "Show it to me; after I approve, save it with save_note to podcast/<short-name>.md.")


if __name__ == "__main__":
    mcp.run()

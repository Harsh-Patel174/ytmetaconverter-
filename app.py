import base64
import io
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import quote, urlparse

import imageio_ffmpeg
import requests
import yt_dlp
from flask import Flask, jsonify, render_template, request, send_file, Response
from mutagen.id3 import APIC, COMM, ID3, TALB, TDRC, TIT2, TPE1, WOAS, error as ID3Error
from PIL import Image

try:
    import deno as _deno_pkg
except ImportError:
    _deno_pkg = None

try:
    from yt_dlp.networking.impersonate import ImpersonateTarget
except ImportError:
    ImpersonateTarget = None

BASE_DIR = Path(__file__).resolve().parent
DOWNLOADS_DIR = BASE_DIR / "downloads"
DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)

FFMPEG_EXE = shutil.which("ffmpeg") or imageio_ffmpeg.get_ffmpeg_exe()
COOKIE_FILE_PATH: Path | None = None


def _init_cookie_file() -> Path | None:
    """Materialize YOUTUBE_COOKIES env var (raw Netscape or base64) to a temp file if provided."""
    raw = (os.environ.get("YOUTUBE_COOKIES") or "").strip()
    if not raw:
        return None
    text = raw
    if "Netscape HTTP Cookie File" not in raw and "\t" not in raw:
        try:
            text = base64.b64decode(raw).decode("utf-8", errors="ignore")
        except Exception:
            pass
    cookie_path = Path(tempfile.gettempdir()) / "ytmetaconverter_cookies.txt"
    cookie_path.write_text(text, encoding="utf-8")
    return cookie_path


COOKIE_FILE_PATH = _init_cookie_file()


def get_ytdlp_base_opts() -> dict:
    """Build yt-dlp options with bundled Deno JS runtime, Chrome TLS impersonation, and optional cookies."""
    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 15,
        "retries": 1,
    }
    js_runtimes: dict = {}
    deno_bin = None
    if _deno_pkg is not None:
        try:
            deno_bin = _deno_pkg.find_deno_bin()
        except Exception:
            deno_bin = None
    deno_bin = deno_bin or shutil.which("deno")
    if deno_bin:
        js_runtimes["deno"] = {"path": deno_bin}
    node_bin = shutil.which("node")
    if node_bin:
        js_runtimes["node"] = {"path": node_bin}
    if js_runtimes:
        opts["js_runtimes"] = js_runtimes

    if ImpersonateTarget is not None:
        opts["impersonate"] = ImpersonateTarget("chrome")

    if COOKIE_FILE_PATH and COOKIE_FILE_PATH.exists():
        opts["cookiefile"] = str(COOKIE_FILE_PATH)

    return opts


def extract_youtube_info(url: str, extra_opts: dict | None = None, download: bool = False) -> tuple[dict, str | None]:
    """Extract YouTube metadata/audio, falling back across player clients if YouTube blocks the default client."""
    base = get_ytdlp_base_opts()
    if extra_opts:
        base.update(extra_opts)

    client_profiles = [
        None,  # Default yt-dlp client selection (uses Deno EJS + Chrome impersonate)
        ["android_vr", "mweb"],
    ]

    last_err: Exception | None = None
    for clients in client_profiles:
        attempt_opts = dict(base)
        if clients is not None:
            attempt_opts["extractor_args"] = {"youtube": {"player_client": clients}}
        try:
            with yt_dlp.YoutubeDL(attempt_opts) as ydl:
                info = ydl.extract_info(url, download=download)
                prepared = ydl.prepare_filename(info) if download and info else None
                return info, prepared
        except yt_dlp.utils.DownloadError as exc:
            last_err = exc
            msg = str(exc)
            if (
                "Failed to extract any player response" in msg
                or "No player URL available" in msg
                or "HTTP Error 403" in msg
            ):
                continue
            raise

    if last_err:
        raise last_err
    raise RuntimeError("Could not extract video information.")

app = Flask(__name__)

# In-memory job registry protected by a lock
JOBS_LOCK = threading.Lock()
JOBS: dict[str, dict] = {}
JOB_TTL_SECONDS = 30 * 60  # Auto-clean files older than 30 minutes

ALLOWED_YT_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}

ALLOWED_THUMB_HOSTS = {
    "i.ytimg.com",
    "i9.ytimg.com",
    "img.youtube.com",
    "yt3.ggpht.com",
    "yt3.googleusercontent.com",
    "lh3.googleusercontent.com",
}

QUALITY_PRESETS = {
    "320k": {
        "label": "MP3 320 kbps (Original Max Quality)",
        "ext": "mp3",
        "ffmpeg_args": ["-c:a", "libmp3lame", "-b:a", "320k"],
    },
    "v0": {
        "label": "MP3 V0 VBR (~245 kbps Transparent)",
        "ext": "mp3",
        "ffmpeg_args": ["-c:a", "libmp3lame", "-q:a", "0"],
    },
    "192k": {
        "label": "MP3 192 kbps (Balanced)",
        "ext": "mp3",
        "ffmpeg_args": ["-c:a", "libmp3lame", "-b:a", "192k"],
    },
    "original": {
        "label": "Original Source Audio (Zero Re-encoding)",
        "ext": "original",
        "ffmpeg_args": [],
    },
}


def is_valid_youtube_url(url: str) -> bool:
    """Validate that the provided string is an HTTP(S) YouTube URL."""
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    return host in ALLOWED_YT_HOSTS


def sanitize_filename(name: str, fallback: str = "audio") -> str:
    """Sanitize a string into a safe Windows/POSIX filename without extension."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name or "").strip()
    cleaned = re.sub(r"\s+", " ", cleaned).strip(". ")
    if not cleaned:
        cleaned = fallback
    return cleaned[:150]


def format_duration(seconds: int | float | None) -> str:
    """Format seconds into H:MM:SS or M:SS."""
    if not seconds:
        return "0:00"
    total = int(round(seconds))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def pick_best_thumbnail(info: dict) -> str | None:
    """Select the highest-resolution thumbnail URL from yt-dlp metadata."""
    thumbnails = info.get("thumbnails") or []
    best_url = info.get("thumbnail")
    best_score = -1
    for thumb in thumbnails:
        url = thumb.get("url")
        if not url:
            continue
        width = thumb.get("width") or 0
        height = thumb.get("height") or 0
        pref = thumb.get("preference") or 0
        score = (width * height) + (pref * 10)
        if score > best_score:
            best_score = score
            best_url = url
    return best_url


def extract_best_audio_stream_meta(info: dict) -> dict:
    """Inspect yt-dlp formats and describe the highest-quality audio stream."""
    formats = info.get("formats") or []
    audio_only = [
        f for f in formats
        if f.get("acodec") and f.get("acodec") != "none" and (not f.get("vcodec") or f.get("vcodec") == "none")
    ]
    candidates = audio_only or [f for f in formats if f.get("acodec") and f.get("acodec") != "none"]
    if not candidates:
        return {"codec": "unknown", "abr": None, "asr": None, "ext": None}

    best = max(candidates, key=lambda f: (f.get("abr") or 0, f.get("tbr") or 0, f.get("asr") or 0))
    return {
        "codec": (best.get("acodec") or "unknown").split(".")[0],
        "abr": round(best["abr"]) if best.get("abr") else None,
        "asr": best.get("asr"),
        "ext": best.get("ext"),
    }


def parse_artist_and_title(info: dict) -> tuple[str, str]:
    """Infer clean artist and track title from yt-dlp metadata."""
    raw_title = (info.get("title") or "Untitled").strip()
    track = (info.get("track") or "").strip()
    artist = (info.get("artist") or info.get("creator") or "").strip()
    uploader = (info.get("uploader") or info.get("channel") or "").strip()

    if track and artist:
        return artist, track

    # Check common "Artist - Title" pattern if yt-dlp didn't populate track/artist
    if " - " in raw_title and not artist:
        parts = raw_title.split(" - ", 1)
        if 1 < len(parts[0]) <= 60 and len(parts[1]) > 1:
            return parts[0].strip(), parts[1].strip()

    return artist or uploader or "YouTube", track or raw_title


def fetch_thumbnail_jpeg(thumb_url: str | None, square_crop: bool = False) -> bytes | None:
    """Download a thumbnail URL and convert it to a clean JPEG byte buffer."""
    if not thumb_url:
        return None
    candidates = [thumb_url]
    if "maxresdefault" in thumb_url:
        candidates.append(thumb_url.replace("maxresdefault", "hqdefault"))

    for candidate in candidates:
        try:
            resp = requests.get(candidate, timeout=15)
            resp.raise_for_status()
            with Image.open(io.BytesIO(resp.content)) as img:
                rgb = img.convert("RGB")
                if square_crop:
                    w, h = rgb.size
                    side = min(w, h)
                    left = (w - side) // 2
                    top = (h - side) // 2
                    rgb = rgb.crop((left, top, left + side, top + side))
                out = io.BytesIO()
                rgb.save(out, format="JPEG", quality=95, optimize=True)
                return out.getvalue()
        except Exception:
            continue
    return None


def embed_mp3_metadata(
    mp3_path: Path,
    title: str,
    artist: str,
    album: str,
    year: str | None,
    source_url: str,
    cover_bytes: bytes | None,
) -> None:
    """Write ID3v2.3 tags and embedded Front Cover APIC art to an MP3 file."""
    try:
        tags = ID3(str(mp3_path))
    except ID3Error:
        tags = ID3()

    tags.delall("TIT2")
    tags.delall("TPE1")
    tags.delall("TALB")
    tags.delall("TDRC")
    tags.delall("COMM")
    tags.delall("WOAS")
    tags.delall("APIC")

    tags.add(TIT2(encoding=3, text=title))
    if artist:
        tags.add(TPE1(encoding=3, text=artist))
    if album:
        tags.add(TALB(encoding=3, text=album))
    if year:
        tags.add(TDRC(encoding=3, text=year))
    if source_url:
        tags.add(WOAS(url=source_url))
        tags.add(COMM(encoding=3, lang="eng", desc="Source", text=source_url))
    if cover_bytes:
        tags.add(
            APIC(
                encoding=3,
                mime="image/jpeg",
                type=3,  # Front cover
                desc="Cover",
                data=cover_bytes,
            )
        )

    tags.save(str(mp3_path), v2_version=3)


def update_job(job_id: str, **fields) -> None:
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id].update(fields)


def cleanup_old_jobs() -> None:
    now = time.time()
    to_remove: list[tuple[str, str | None]] = []
    with JOBS_LOCK:
        for jid, job in list(JOBS.items()):
            if now - job.get("created_at", now) > JOB_TTL_SECONDS:
                to_remove.append((jid, job.get("work_dir")))
        for jid, _ in to_remove:
            JOBS.pop(jid, None)
    for _, work_dir in to_remove:
        if work_dir and Path(work_dir).exists():
            shutil.rmtree(work_dir, ignore_errors=True)


def run_conversion_job(job_id: str, payload: dict) -> None:
    """Background worker that downloads best audio, transcodes, and embeds ID3 metadata."""
    work_dir = DOWNLOADS_DIR / job_id
    work_dir.mkdir(parents=True, exist_ok=True)
    update_job(job_id, work_dir=str(work_dir), status="downloading", stage_label="Connecting to YouTube...", progress=5)

    url = payload["url"]
    quality_key = payload.get("quality", "320k")
    preset = QUALITY_PRESETS.get(quality_key, QUALITY_PRESETS["320k"])
    embed_thumb = payload.get("embed_thumbnail", True)
    square_cover = payload.get("square_cover", False)

    try:
        def progress_hook(d: dict) -> None:
            status = d.get("status")
            if status == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                pct = (downloaded / total * 100.0) if total else 0.0
                # Map download 0-100% into overall 8%-70%
                overall = 8 + min(62, int(pct * 0.62))
                speed = d.get("speed")
                speed_str = f"{speed / (1024 * 1024):.1f} MB/s" if speed else ""
                eta = d.get("eta")
                eta_str = f"ETA {eta}s" if eta is not None else ""
                detail = " · ".join(p for p in [f"{pct:.0f}%", speed_str, eta_str] if p)
                update_job(
                    job_id,
                    status="downloading",
                    stage_label=f"Downloading original audio stream ({detail})" if detail else "Downloading original audio stream...",
                    progress=overall,
                )
            elif status == "finished":
                update_job(
                    job_id,
                    status="converting",
                    stage_label="Download complete. Preparing audio conversion...",
                    progress=72,
                )

        extra_opts = {
            "format": "bestaudio/best",
            "outtmpl": str(work_dir / "source.%(ext)s"),
            "progress_hooks": [progress_hook],
            "ffmpeg_location": FFMPEG_EXE,
        }

        info, prepared_name = extract_youtube_info(url, extra_opts=extra_opts, download=True)
        source_path = Path(prepared_name) if prepared_name else work_dir / "source"

        if not source_path.exists():
            # Fallback glob in case yt-dlp remuxed extension
            files = list(work_dir.glob("source.*"))
            if not files:
                raise RuntimeError("Downloaded source audio file was not found.")
            source_path = files[0]

        default_artist, default_title = parse_artist_and_title(info)
        title = (payload.get("title") or default_title).strip() or default_title
        artist = (payload.get("artist") or default_artist).strip() or default_artist
        album = (payload.get("album") or info.get("album") or info.get("channel") or "YouTube").strip()
        upload_date = info.get("upload_date") or ""
        year = upload_date[:4] if len(upload_date) >= 4 else None
        thumb_url = payload.get("thumbnail_url") or pick_best_thumbnail(info)
        webpage_url = info.get("webpage_url") or url

        safe_name = sanitize_filename(title, fallback=info.get("id") or "audio")

        if quality_key == "original":
            # Keep original audio container/codec without lossy re-encoding
            out_ext = source_path.suffix.lstrip(".") or "m4a"
            final_path = work_dir / f"{safe_name}.{out_ext}"
            shutil.move(str(source_path), str(final_path))
            update_job(job_id, status="tagging", stage_label="Finalizing original audio file...", progress=90)
        else:
            final_path = work_dir / f"{safe_name}.mp3"
            update_job(
                job_id,
                status="converting",
                stage_label=f"Converting to {preset['label']}...",
                progress=76,
            )

            cmd = [
                FFMPEG_EXE,
                "-y",
                "-i",
                str(source_path),
                "-vn",
                *preset["ffmpeg_args"],
                "-id3v2_version",
                "3",
                str(final_path),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if proc.returncode != 0 or not final_path.exists():
                raise RuntimeError(f"FFmpeg conversion failed: {proc.stderr[-400:]}")

            # Remove temporary raw source stream
            source_path.unlink(missing_ok=True)

            cover_bytes = None
            if embed_thumb:
                update_job(job_id, status="tagging", stage_label="Embedding Title, Artist & HD Thumbnail...", progress=90)
                cover_bytes = fetch_thumbnail_jpeg(thumb_url, square_crop=square_cover)
            else:
                update_job(job_id, status="tagging", stage_label="Embedding ID3 metadata tags...", progress=90)

            embed_mp3_metadata(
                mp3_path=final_path,
                title=title,
                artist=artist,
                album=album,
                year=year,
                source_url=webpage_url,
                cover_bytes=cover_bytes,
            )

        file_size = final_path.stat().st_size
        update_job(
            job_id,
            status="ready",
            stage_label="Ready to download!",
            progress=100,
            file_path=str(final_path),
            filename=final_path.name,
            file_size=file_size,
            title=title,
            artist=artist,
            album=album,
            thumbnail_embedded=bool(embed_thumb and quality_key != "original"),
        )
    except Exception as exc:
        update_job(
            job_id,
            status="error",
            stage_label="Conversion failed",
            error=str(exc),
            progress=0,
        )


@app.errorhandler(Exception)
def handle_unexpected_error(exc: Exception):
    """Ensure API routes always return JSON instead of Flask's HTML error page."""
    if request.path.startswith("/api/"):
        return jsonify({"error": f"Server error: {exc}"}), 500
    raise exc


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/health")
def health():
    return jsonify({
        "ok": True,
        "ffmpeg": Path(FFMPEG_EXE).name if FFMPEG_EXE else None,
        "yt_dlp": yt_dlp.version.__version__,
    })


@app.route("/api/info", methods=["POST"])
def video_info():
    cleanup_old_jobs()
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()

    if not is_valid_youtube_url(url):
        return jsonify({"error": "Please enter a valid YouTube or YouTube Music URL."}), 400

    try:
        info, _ = extract_youtube_info(url, extra_opts={"skip_download": True}, download=False)

        if not info:
            return jsonify({"error": "Could not retrieve video metadata."}), 404

        artist, title = parse_artist_and_title(info)
        thumb_url = pick_best_thumbnail(info)
        source_audio = extract_best_audio_stream_meta(info)

        return jsonify({
            "id": info.get("id"),
            "title": title,
            "raw_title": info.get("title"),
            "artist": artist,
            "album": info.get("album") or info.get("channel") or "YouTube",
            "channel": info.get("channel") or info.get("uploader"),
            "duration": info.get("duration") or 0,
            "duration_string": format_duration(info.get("duration")),
            "upload_date": info.get("upload_date"),
            "thumbnail": thumb_url,
            "webpage_url": info.get("webpage_url") or url,
            "source_audio": source_audio,
            "qualities": [
                {"id": key, "label": val["label"]} for key, val in QUALITY_PRESETS.items()
            ],
        })
    except yt_dlp.utils.DownloadError as exc:
        err_text = str(exc)
        if (
            "Failed to extract any player response" in err_text
            or "No player URL available" in err_text
            or "Sign in to confirm" in err_text
        ):
            return jsonify({
                "error": (
                    "YouTube blocked player extraction from this server IP. "
                    "If hosted on Render/cloud, add a YOUTUBE_COOKIES environment variable "
                    "(exported cookies.txt) in Render settings, or run locally."
                )
            }), 400
        return jsonify({"error": f"Unable to fetch video: {exc}"}), 400
    except Exception as exc:
        return jsonify({"error": f"Unexpected error: {exc}"}), 500


@app.route("/api/thumbnail")
def proxy_thumbnail():
    """Proxy YouTube thumbnails safely to avoid hotlink/CORS issues and offer direct download."""
    thumb_url = (request.args.get("url") or "").strip()
    download = request.args.get("download") == "1"
    name = sanitize_filename(request.args.get("name") or "thumbnail", fallback="thumbnail")

    try:
        parsed = urlparse(thumb_url)
    except ValueError:
        return jsonify({"error": "Invalid thumbnail URL"}), 400

    if parsed.scheme not in {"http", "https"} or (parsed.hostname or "").lower() not in ALLOWED_THUMB_HOSTS:
        return jsonify({"error": "Thumbnail host not allowed"}), 400

    jpeg_bytes = fetch_thumbnail_jpeg(thumb_url, square_crop=False)
    if not jpeg_bytes:
        return jsonify({"error": "Failed to fetch thumbnail"}), 502

    headers = {"Cache-Control": "public, max-age=3600"}
    if download:
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(name + '.jpg')}"
    return Response(jpeg_bytes, mimetype="image/jpeg", headers=headers)


@app.route("/api/convert", methods=["POST"])
def start_convert():
    cleanup_old_jobs()
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()

    if not is_valid_youtube_url(url):
        return jsonify({"error": "Please enter a valid YouTube URL."}), 400

    quality = data.get("quality", "320k")
    if quality not in QUALITY_PRESETS:
        quality = "320k"

    job_id = uuid.uuid4().hex[:12]
    with JOBS_LOCK:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "queued",
            "stage_label": "Queued conversion...",
            "progress": 2,
            "created_at": time.time(),
            "quality": quality,
        }

    thread = threading.Thread(target=run_conversion_job, args=(job_id, data), daemon=True)
    thread.start()

    return jsonify({"job_id": job_id})


@app.route("/api/status/<job_id>")
def job_status(job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return jsonify({"error": "Job not found"}), 404
        snapshot = {
            "job_id": job["job_id"],
            "status": job["status"],
            "stage_label": job.get("stage_label"),
            "progress": job.get("progress", 0),
            "filename": job.get("filename"),
            "file_size": job.get("file_size"),
            "title": job.get("title"),
            "artist": job.get("artist"),
            "album": job.get("album"),
            "thumbnail_embedded": job.get("thumbnail_embedded"),
            "error": job.get("error"),
            "download_url": f"/api/download/{job_id}" if job["status"] == "ready" else None,
        }
    return jsonify(snapshot)


@app.route("/api/download/<job_id>")
def download_file(job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job or job.get("status") != "ready":
            return jsonify({"error": "File not ready or expired"}), 404
        file_path = Path(job["file_path"])
        filename = job["filename"]

    if not file_path.exists():
        return jsonify({"error": "Converted file missing from disk"}), 404

    mimetype = "audio/mpeg" if file_path.suffix.lower() == ".mp3" else "application/octet-stream"
    return send_file(
        file_path,
        mimetype=mimetype,
        as_attachment=True,
        download_name=filename,
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5050))
    host = os.environ.get("HOST", "0.0.0.0" if "PORT" in os.environ else "127.0.0.1")
    app.run(host=host, port=port, debug=False, threaded=True)

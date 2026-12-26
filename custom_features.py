import os
import re
import glob
import html
import asyncio
import datetime
from urllib.parse import urljoin, urlparse
import httpx
from bs4 import BeautifulSoup
import yt_dlp
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from telethon.errors import FloodWaitError
from state_store import store

router = APIRouter(prefix="/api/custom", tags=["Future Features"])

WEB_WORK_DIR = "/tmp/tg_web_extractor"
os.makedirs(WEB_WORK_DIR, exist_ok=True)

_tg_client = None

REGISTERED_PLUGINS = [
    {
        "id": "health_check_plugin",
        "name": "Quick System Check",
        "description": "Check karta hai ki aapka future feature system 100% connected hai.",
        "endpoint": "/api/custom/quick-check",
        "method": "GET"
    },
    {
        "id": "web_video_extractor",
        "name": "Web-to-Telegram Deep Video Extractor",
        "description": "Kisi bhi webpage se bina play kiye hidden/embedded videos order mein nikal kar Telegram channel mein upload karein (Admin Panel ke Web Extractor tab mein active hai).",
        "endpoint": "/api/custom/web/status",
        "method": "GET"
    }
]


def init_custom_features(tg_client):
    global _tg_client
    _tg_client = tg_client


def verify_admin(x_admin_pass: str = Header(default="")):
    admin_pass = os.environ.get("ADMIN_PASS", "admin123")
    if x_admin_pass != admin_pass:
        raise HTTPException(status_code=403, detail="Unauthorized Admin")
    return True


@router.get("/list")
async def list_plugins(_: bool = Depends(verify_admin)):
    return {"plugins": REGISTERED_PLUGINS, "custom_data": store.data.get("custom_data", {})}


@router.get("/quick-check")
async def quick_check(_: bool = Depends(verify_admin)):
    return {
        "ok": True,
        "message": "Future Feature System + Web Extractor 100% active hai!"
    }


# =========================================================
# WEB-TO-TELEGRAM DEEP SCANNER & STRICT ORDER UPLOADER
# =========================================================

CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)

MEDIA_EXT_RE = re.compile(r"\.(mp4|m3u8|mpd|webm|mkv|mov)(\?|$|#)", re.IGNORECASE)
EMBED_HOST_RE = re.compile(
    r"(youtube\.com/embed|youtube-nocookie\.com/embed|youtu\.be/|player\.vimeo\.com|vimeo\.com/\d+|"
    r"iframe\.mediadelivery\.net|b-cdn\.net|cloudflarestream\.com|videodelivery\.net|"
    r"dailymotion\.com/embed|wistia\.net|fast\.wistia|jwplatform\.com|cdn\.jwplayer\.com|"
    r"loom\.com/embed|streamable\.com|drive\.google\.com/file)",
    re.IGNORECASE
)
RAW_URL_RE = re.compile(r'https?://[^\s"\'<>\\)\]]+', re.IGNORECASE)


def _get_ffmpeg_path():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _build_headers(page_url: str, cookie_str: str = "", auth_header: str = ""):
    headers = {
        "User-Agent": CHROME_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if page_url:
        headers["Referer"] = page_url
        parsed = urlparse(page_url)
        if parsed.scheme and parsed.netloc:
            headers["Origin"] = f"{parsed.scheme}://{parsed.netloc}"
    if cookie_str and cookie_str.strip():
        headers["Cookie"] = cookie_str.strip()
    if auth_header and auth_header.strip():
        headers["Authorization"] = auth_header.strip()
    return headers


def _unescape_text(raw: str) -> str:
    # JS/JSON ke andar chhupe escaped links (https:\/\/... ya \u002F) ko seedha URL banata hai
    s = html.unescape(raw or "")
    s = s.replace("\\/", "/").replace("\\u002F", "/").replace("\\u002f", "/")
    s = s.replace("\\u0026", "&").replace("\\u003D", "=").replace("\\u003d", "=")
    return s


def _clean_url(url: str, base_url: str) -> str:
    if not url:
        return ""
    u = url.strip().strip("\"'`.,;)")
    if u.startswith("//"):
        u = "https:" + u
    elif u.startswith("/"):
        u = urljoin(base_url, u)
    if not u.startswith(("http://", "https://")):
        return ""
    return u


def _is_candidate_video_url(u: str) -> str:
    low = u.lower()
    if any(low.endswith(ext) for ext in (".js", ".css", ".png", ".jpg", ".jpeg", ".svg", ".webp", ".ico", ".woff", ".woff2", ".gif")):
        return ""
    if MEDIA_EXT_RE.search(u):
        if ".m3u8" in low:
            return "hls_stream"
        if ".mpd" in low:
            return "dash_stream"
        return "direct_video"
    if EMBED_HOST_RE.search(u):
        return "embed_player"
    return ""


def _guess_title_from_url(u: str, fallback: str) -> str:
    path = urlparse(u).path.rstrip("/")
    name = path.split("/")[-1] if path else ""
    name = re.sub(r"\.(mp4|m3u8|mpd|webm|mkv|mov)$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"[_-]+", " ", name).strip()
    if len(name) >= 3 and name.lower() not in ("index", "master", "playlist", "manifest", "video", "stream"):
        return name[:90]
    return fallback


def _extract_ytdlp_info(page_url: str, headers: dict):
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "nocheckcertificate": True,
        "http_headers": headers,
        "socket_timeout": 20,
    }
    found = []
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(page_url, download=False)
            if not info:
                return found
            if "entries" in info and info["entries"]:
                for idx, entry in enumerate(info["entries"], start=1):
                    if not entry:
                        continue
                    v_url = entry.get("webpage_url") or entry.get("url")
                    if v_url:
                        found.append({
                            "title": entry.get("title") or f"Video #{idx}",
                            "url": v_url,
                            "source_type": "ytdlp_playlist"
                        })
            else:
                v_url = info.get("webpage_url") or info.get("url") or page_url
                found.append({
                    "title": info.get("title") or "Video #1",
                    "url": v_url,
                    "source_type": "ytdlp_direct"
                })
    except Exception:
        pass
    return found


async def deep_scan_webpage(page_url: str, cookie_str: str = "", auth_header: str = ""):
    headers = _build_headers(page_url, cookie_str, auth_header)
    seen = set()
    results = []

    def add_item(url_raw: str, title: str, source_type: str, base_u: str = page_url):
        clean = _clean_url(url_raw, base_u)
        if not clean or clean in seen:
            return
        seen.add(clean)
        results.append({
            "order": len(results) + 1,
            "title": (title or "").strip() or _guess_title_from_url(clean, f"Video #{len(results) + 1}"),
            "url": clean,
            "source_type": source_type
        })

    # 1. Pehle HTML + DOM + Hidden Scripts + Iframes scan karein (order preserve rahega)
    page_title = ""
    iframes_to_probe = []
    try:
        async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=25.0, verify=False) as hc:
            res = await hc.get(page_url)
            raw_html = res.text or ""
            soup = BeautifulSoup(raw_html, "html.parser")
            if soup.title and soup.title.string:
                page_title = soup.title.string.strip()

            # A) Direct <video>, <source>, <iframe>, <a> tags in exact top-to-bottom DOM order
            for tag in soup.find_all(["video", "source", "iframe", "a", "div", "li"]):
                tag_title = (
                    tag.get("data-title")
                    or tag.get("title")
                    or tag.get("aria-label")
                    or (tag.get_text(" ", strip=True)[:80] if tag.name in ("a", "li") else "")
                )

                # Saare possible attributes check karein (data-src, data-video, data-url, src, href)
                for attr in ("src", "data-src", "data-video", "data-video-url", "data-url", "data-stream", "href"):
                    val = tag.get(attr)
                    if not val or not isinstance(val, str):
                        continue
                    c_url = _clean_url(val, page_url)
                    if not c_url:
                        continue
                    kind = _is_candidate_video_url(c_url)
                    if kind:
                        add_item(c_url, tag_title, kind)
                    elif tag.name == "iframe" and len(iframes_to_probe) < 12:
                        iframes_to_probe.append((c_url, tag_title))

            # B) Hidden <script> tags / JSON state / Next.js __NEXT_DATA__ scan (bina play kiye hidden URLs)
            unescaped = _unescape_text(raw_html)
            for match in RAW_URL_RE.finditer(unescaped):
                cand = match.group(0).rstrip(".,;\"'")
                kind = _is_candidate_video_url(cand)
                if kind:
                    # Script mein URL ke aas-paas agar "title":"..." ho to pakdein
                    snippet = unescaped[max(0, match.start() - 250):min(len(unescaped), match.end() + 250)]
                    t_m = re.search(r'"(?:title|name|lesson_title|video_title)"\s*:\s*"([^"]{2,100})"', snippet, re.IGNORECASE)
                    near_title = t_m.group(1) if t_m else ""
                    add_item(cand, near_title, f"hidden_{kind}")

            # C) 1-level deep iframe scan (agar player alag iframe page ke andar chhupa ho)
            for iframe_url, if_title in iframes_to_probe:
                try:
                    ir = await hc.get(iframe_url, timeout=12.0)
                    i_text = _unescape_text(ir.text or "")
                    for match in RAW_URL_RE.finditer(i_text):
                        cand = match.group(0).rstrip(".,;\"'")
                        kind = _is_candidate_video_url(cand)
                        if kind:
                            add_item(cand, if_title, f"iframe_{kind}", base_u=iframe_url)
                except Exception:
                    pass
    except Exception as e:
        print(f"[WebScan] HTML scan warning: {e}")

    # 2. yt-dlp extractor bhi run karein (agar page supported platform ya playlist ho)
    ytdlp_items = await asyncio.to_thread(_extract_ytdlp_info, page_url, headers)
    for item in ytdlp_items:
        add_item(item["url"], item["title"], item["source_type"])

    # Order numbers re-index karein
    for idx, v in enumerate(results, start=1):
        v["order"] = idx

    return {
        "page_url": page_url,
        "page_title": page_title or page_url,
        "total_found": len(results),
        "videos": results
    }


def _parse_tg_ref(raw):
    val = str(raw).strip()
    val = re.sub(r"^https?://(t\.me|telegram\.me)/", "", val)
    val = val.split("/")[0].lstrip("@")
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    return val


class WebToTelegramEngine:
    def __init__(self):
        self.task = None
        self.stop_flag = False
        self.status = "idle"
        self.logs = []
        self.total_videos = 0
        self.uploaded_count = 0
        self.failed_queue = []
        self.pending_videos = []
        self.target_channel = ""
        self.page_url = ""
        self.cookie_str = ""
        self.auth_header = ""
        self.delay_sec = 3
        self.strict_order = True
        self.current = {
            "order": None,
            "title": "",
            "phase": "idle",
            "percent": 0.0
        }

    def log(self, text: str):
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        entry = f"[{ts}] {text}"
        self.logs.append(entry)
        if len(self.logs) > 80:
            self.logs = self.logs[-80:]
        print(f"[WebUploader] {entry}")

    def is_running(self):
        return self.task is not None and not self.task.done()

    async def _resolve_target(self, target_raw: str):
        if _tg_client is None:
            raise RuntimeError("Telegram client connect nahi hua! main.py mein init_custom_features(client) check karein.")
        ref = _parse_tg_ref(target_raw)
        try:
            return await _tg_client.get_entity(ref)
        except Exception:
            await _tg_client.get_dialogs()
            return await _tg_client.get_entity(ref)

    def _download_sync(self, video_item: dict, headers: dict):
        order = video_item["order"]
        url = video_item["url"]
        out_tmpl = os.path.join(WEB_WORK_DIR, f"web_{order}.%(ext)s")
        ffmpeg_exe = _get_ffmpeg_path()

        def progress_hook(d):
            if self.stop_flag:
                raise RuntimeError("Paused by user")
            if d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                dl = d.get("downloaded_bytes") or 0
                if total > 0:
                    self.current["percent"] = round((dl / total) * 100, 1)
            elif d.get("status") == "finished":
                self.current["percent"] = 100.0

        ydl_opts = {
            "outtmpl": out_tmpl,
            "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
            "merge_output_format": "mp4",
            "quiet": True,
            "no_warnings": True,
            "nocheckcertificate": True,
            "http_headers": headers,
            "progress_hooks": [progress_hook],
            "retries": 3,
            "fragment_retries": 5,
            "concurrent_fragment_downloads": 4,
        }
        if ffmpeg_exe:
            ydl_opts["ffmpeg_location"] = ffmpeg_exe

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
                if info and info.get("requested_downloads"):
                    fp = info["requested_downloads"][0].get("filepath")
                    if fp and os.path.exists(fp):
                        return fp
                candidate = ydl.prepare_filename(info) if info else ""
                if candidate and os.path.exists(candidate):
                    return candidate
        except Exception as ydl_err:
            if self.stop_flag:
                raise
            # Agar direct mp4/webm link par yt-dlp fail ho to raw HTTP stream fallback
            if MEDIA_EXT_RE.search(url) and ".m3u8" not in url.lower() and ".mpd" not in url.lower():
                raw_path = os.path.join(WEB_WORK_DIR, f"web_{order}.mp4")
                with httpx.stream("GET", url, headers=headers, follow_redirects=True, timeout=60.0, verify=False) as r:
                    r.raise_for_status()
                    total = int(r.headers.get("content-length", 0))
                    done = 0
                    with open(raw_path, "wb") as f:
                        for chunk in r.iter_bytes(chunk_size=512 * 1024):
                            if self.stop_flag:
                                raise RuntimeError("Paused by user")
                            f.write(chunk)
                            done += len(chunk)
                            if total > 0:
                                self.current["percent"] = round((done / total) * 100, 1)
                if os.path.exists(raw_path) and os.path.getsize(raw_path) > 0:
                    return raw_path
            raise ydl_err

        # Glob fallback agar merged extension .mp4/.mkv ban gaya ho
        matches = [p for p in glob.glob(os.path.join(WEB_WORK_DIR, f"web_{order}.*")) if not p.endswith(".part")]
        if matches:
            return matches[0]
        raise RuntimeError("Download complete par file nahi mili.")

    def _cleanup_order_files(self, order: int):
        for p in glob.glob(os.path.join(WEB_WORK_DIR, f"web_{order}.*")):
            try:
                os.remove(p)
            except Exception:
                pass

    async def start(self, config: dict):
        if self.is_running():
            return {"ok": False, "message": "Web Uploader pehle se chal raha hai."}

        is_resume = bool(config.get("resume_only"))
        if not is_resume:
            videos = config.get("videos") or []
            target = (config.get("target_channel") or "").strip()
            if not target:
                return {"ok": False, "message": "Target Telegram Channel ID (-100...) daalein."}
            if not videos:
                return {"ok": False, "message": "Pehle Deep Scan karke kam se kam 1 video select karein."}

            self.target_channel = target
            self.page_url = (config.get("page_url") or "").strip()
            self.cookie_str = (config.get("cookie_str") or "").strip()
            self.auth_header = (config.get("auth_header") or "").strip()
            self.delay_sec = max(1, int(config.get("delay_sec", 3)))
            self.strict_order = bool(config.get("strict_order", True))
            self.pending_videos = list(videos)
            self.failed_queue = []
            self.total_videos = len(videos)
            self.uploaded_count = 0
        else:
            if not self.pending_videos and not self.failed_queue:
                return {"ok": False, "message": "Resume karne ke liye koi pending ya failed video nahi hai."}

        self.stop_flag = False
        self.status = "running"
        self.task = asyncio.create_task(self._worker())
        return {"ok": True, "message": f"Web-to-Telegram Upload start ho gaya ({len(self.failed_queue) + len(self.pending_videos)} videos queue mein)!"}

    async def pause(self):
        self.stop_flag = True
        self.status = "paused"
        self.log("User ne Web Uploader pause kar diya.")
        return {"ok": True, "message": "Pause signal bhej diya gaya."}

    async def _process_one(self, dst_entity, video_item: dict):
        order = video_item["order"]
        title = video_item.get("title") or f"Video #{order}"
        headers = _build_headers(self.page_url or video_item["url"], self.cookie_str, self.auth_header)

        self._cleanup_order_files(order)
        file_path = None
        try:
            self.current = {"order": order, "title": title[:60], "phase": "downloading", "percent": 0.0}
            self.log(f"[#{order}] Download shuru: {title[:50]}")

            file_path = await asyncio.to_thread(self._download_sync, video_item, headers)
            if self.stop_flag:
                return False, "Paused by user"

            size_mb = round(os.path.getsize(file_path) / (1024 * 1024), 1)
            self.current["phase"] = f"uploading ({size_mb} MB)"
            self.current["percent"] = 0.0
            self.log(f"[#{order}] Telegram Target Channel mein upload ho raha hai ({size_mb} MB)...")

            def ul_cb(curr, total):
                if total:
                    self.current["percent"] = round((curr / total) * 100, 1)

            while True:
                try:
                    uploaded = await _tg_client.upload_file(file_path, part_size_kb=512, progress_callback=ul_cb)
                    caption = f"Index: {order:03d}\nTitle: {title}"
                    await _tg_client.send_file(
                        dst_entity,
                        uploaded,
                        caption=caption,
                        supports_streaming=True
                    )
                    break
                except FloodWaitError as fe:
                    wait_s = fe.seconds + 5
                    self.current["phase"] = f"floodwait ({wait_s}s)"
                    self.log(f"[#{order}] Telegram FloodWait: {wait_s}s ruk rahe hain...")
                    await asyncio.sleep(wait_s)

            self.current["percent"] = 100.0
            self.log(f"[#{order}] SUCCESS! Target channel mein upload ho gaya.")
            return True, ""

        except Exception as e:
            err = str(e)
            self.log(f"[#{order}] Error: {err[:140]}")
            return False, err[:160]
        finally:
            self._cleanup_order_files(order)

    async def _worker(self):
        try:
            dst_entity = await self._resolve_target(self.target_channel)
            self.log(f"Target connected: {getattr(dst_entity, 'title', self.target_channel)}")
        except Exception as e:
            self.status = "paused_on_error"
            self.log(f"Target Channel connect error: {e}")
            return

        # 1. Fail-First: pehle failed videos order mein poore karein
        self.failed_queue.sort(key=lambda x: x["video"]["order"])
        while self.failed_queue and not self.stop_flag:
            f_item = self.failed_queue[0]
            ok, err = await self._process_one(dst_entity, f_item["video"])
            if ok:
                self.failed_queue.pop(0)
                self.uploaded_count += 1
                await asyncio.sleep(self.delay_sec)
            else:
                if self.stop_flag:
                    self.status = "paused"
                    return
                f_item["error"] = err
                if self.strict_order:
                    self.status = "paused_on_error"
                    self.log(f"STRICT STOP: Video #{f_item['video']['order']} dobara fail hua.")
                    return
                break

        # 2. Pending videos exact order mein upload karein
        while self.pending_videos and not self.stop_flag:
            v = self.pending_videos[0]
            ok, err = await self._process_one(dst_entity, v)
            if ok:
                self.pending_videos.pop(0)
                self.uploaded_count += 1
                await asyncio.sleep(self.delay_sec)
            else:
                if self.stop_flag:
                    self.status = "paused"
                    return
                self.pending_videos.pop(0)
                self.failed_queue.append({"video": v, "error": err})
                if self.strict_order:
                    self.status = "paused_on_error"
                    self.log(f"STRICT STOP: Video #{v['order']} fail hua. Pehle ise poora karenge.")
                    return

        if not self.stop_flag:
            self.status = "completed"
            self.current = {"order": None, "title": "All Done", "phase": "completed", "percent": 100.0}
            self.log("SAARE SELECTED WEB VIDEOS TARGET CHANNEL MEIN UPLOAD HO GAYE!")

    def get_status(self):
        return {
            "status": self.status,
            "running": self.is_running(),
            "total_videos": self.total_videos,
            "uploaded_count": self.uploaded_count,
            "pending_count": len(self.pending_videos),
            "failed_queue": [
                {"order": x["video"]["order"], "title": x["video"]["title"], "error": x["error"]}
                for x in self.failed_queue
            ],
            "current": self.current,
            "logs": self.logs[-35:]
        }


web_uploader = WebToTelegramEngine()


@router.post("/web/scan")
async def web_scan_endpoint(request: Request, _: bool = Depends(verify_admin)):
    body = await request.json()
    page_url = (body.get("url") or "").strip()
    if not page_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Valid http:// ya https:// webpage URL daalein.")
    cookie_str = (body.get("cookie_str") or "").strip()
    auth_header = (body.get("auth_header") or "").strip()
    return await deep_scan_webpage(page_url, cookie_str, auth_header)


@router.post("/web/start")
async def web_start_endpoint(request: Request, _: bool = Depends(verify_admin)):
    body = await request.json()
    return await web_uploader.start(body)


@router.post("/web/pause")
async def web_pause_endpoint(_: bool = Depends(verify_admin)):
    return await web_uploader.pause()


@router.get("/web/status")
async def web_status_endpoint(_: bool = Depends(verify_admin)):
    return web_uploader.get_status()

import os
import re
import glob
import html
import json
import base64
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
        "name": "Web-to-Telegram Deep Video Extractor (React/API/Browser)",
        "description": "HTML, React JS bundles, JSON APIs, Base64 aur Headless Browser network sniffer se videos pakad kar Telegram channel mein upload karein.",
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
        "message": "Future Feature System + React/API/Browser Web Extractor 100% active hai!"
    }


# =========================================================
# WEB-TO-TELEGRAM DEEP SCANNER (HTML + REACT JS + API + PLAYWRIGHT)
# =========================================================

CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)

MEDIA_EXT_RE = re.compile(r"\.(mp4|m3u8|mpd|webm|mkv|mov)(\?|$|#)", re.IGNORECASE)
EMBED_HOST_RE = re.compile(
    r"(youtube\.com/embed|youtube-nocookie\.com/embed|youtu\.be/|youtube\.com/watch\?v=|"
    r"player\.vimeo\.com|vimeo\.com/\d+|iframe\.mediadelivery\.net|b-cdn\.net|"
    r"cloudflarestream\.com|videodelivery\.net|dailymotion\.com/embed|wistia\.net|"
    r"fast\.wistia|jwplatform\.com|cdn\.jwplayer\.com|loom\.com/embed|streamable\.com|"
    r"drive\.google\.com/file|mux\.com|vdocipher\.com|gumlet\.io|bunnycdn)",
    re.IGNORECASE
)
RAW_URL_RE = re.compile(r'https?://[^\s"\'<>\\)\]}]+', re.IGNORECASE)
B64_HTTP_RE = re.compile(r'(?:aHR0cHM6|aHR0cDov)[A-Za-z0-9+/=_-]{10,400}')
API_PATH_RE = re.compile(
    r'["\']((?:https?://[^\s"\'<>]+)?/(?:api|v1|v2|v3|graphql|rest/v1)/[a-zA-Z0-9_\-/?=&.%]+)["\']',
    re.IGNORECASE
)
API_VIDEO_HINT_RE = re.compile(
    r"(video|course|lesson|lecture|chapter|module|content|playlist|batch|class|media|stream|subject|topic)",
    re.IGNORECASE
)


def _get_ffmpeg_path():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _build_headers(page_url: str, cookie_str: str = "", auth_header: str = ""):
    headers = {
        "User-Agent": CHROME_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json,*/*;q=0.8",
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
    s = html.unescape(raw or "")
    s = s.replace("\\/", "/").replace("\\u002F", "/").replace("\\u002f", "/")
    s = s.replace("\\u0026", "&").replace("\\u003D", "=").replace("\\u003d", "=")
    return s


def _clean_url(url: str, base_url: str) -> str:
    if not url:
        return ""
    u = str(url).strip().strip("\"'`.,;)}")
    if u.startswith("//"):
        u = "https:" + u
    elif u.startswith("/"):
        u = urljoin(base_url, u)
    if not u.startswith(("http://", "https://")):
        return ""
    return u


def _is_candidate_video_url(u: str) -> str:
    low = u.lower()
    if any(low.endswith(ext) for ext in (
        ".js", ".css", ".png", ".jpg", ".jpeg", ".svg", ".webp", ".ico",
        ".woff", ".woff2", ".gif", ".ttf", ".map", ".json"
    )):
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
    if len(name) >= 3 and name.lower() not in ("index", "master", "playlist", "manifest", "video", "stream", "embed"):
        return name[:90]
    return fallback


def _decode_base64_urls(text: str):
    decoded_urls = []
    for match in B64_HTTP_RE.finditer(text or ""):
        token = match.group(0).replace("-", "+").replace("_", "/")
        pad = len(token) % 4
        if pad:
            token += "=" * (4 - pad)
        try:
            raw = base64.b64decode(token).decode("utf-8", errors="ignore")
            for um in RAW_URL_RE.finditer(raw):
                decoded_urls.append(um.group(0))
        except Exception:
            pass
    return decoded_urls


def _walk_json_for_videos(data, add_item, base_url: str, source_tag: str, inherited_title: str = "", depth: int = 0):
    if depth > 14 or data is None:
        return

    if isinstance(data, dict):
        # Is object ke andar agar title/name ho to usse pakad lein
        local_title = inherited_title
        for tk in ("title", "name", "lesson_title", "video_title", "lecture_title", "heading", "label", "chapter_name"):
            val = data.get(tk)
            if isinstance(val, str) and 2 <= len(val.strip()) <= 140:
                local_title = val.strip()
                break

        for k, v in data.items():
            k_low = str(k).lower()
            if isinstance(v, str):
                s_val = _unescape_text(v).strip()
                # Direct URL check
                if s_val.startswith(("http://", "https://", "//", "/")):
                    c_url = _clean_url(s_val, base_url)
                    kind = _is_candidate_video_url(c_url)
                    if kind:
                        add_item(c_url, local_title, f"{source_tag}_{kind}", base_u=base_url)
                # Base64 URL check inside JSON string
                elif s_val.startswith(("aHR0cHM6", "aHR0cDov")):
                    for du in _decode_base64_urls(s_val):
                        kind = _is_candidate_video_url(du)
                        if kind:
                            add_item(du, local_title, f"{source_tag}_b64_{kind}", base_u=base_url)
                # Bare YouTube/Vimeo video ID fields inside React JSON
                elif k_low in ("youtube_id", "yt_id", "youtubeid") and re.fullmatch(r"[A-Za-z0-9_-]{11}", s_val):
                    add_item(f"https://www.youtube.com/watch?v={s_val}", local_title, f"{source_tag}_yt_id", base_u=base_url)
                elif k_low in ("vimeo_id", "vimeoid") and re.fullmatch(r"\d{6,12}", s_val):
                    add_item(f"https://player.vimeo.com/video/{s_val}", local_title, f"{source_tag}_vimeo_id", base_u=base_url)
                # Agar string ke andar embedded JSON ya URLs pade hon
                elif "http" in s_val:
                    for um in RAW_URL_RE.finditer(s_val):
                        cand = um.group(0).rstrip(".,;\"'")
                        kind = _is_candidate_video_url(cand)
                        if kind:
                            add_item(cand, local_title, f"{source_tag}_{kind}", base_u=base_url)
            elif isinstance(v, (dict, list)):
                _walk_json_for_videos(v, add_item, base_url, source_tag, local_title, depth + 1)

    elif isinstance(data, list):
        for elem in data:
            _walk_json_for_videos(elem, add_item, base_url, source_tag, inherited_title, depth + 1)

    elif isinstance(data, str):
        s_val = _unescape_text(data).strip()
        if "http" in s_val:
            for um in RAW_URL_RE.finditer(s_val):
                cand = um.group(0).rstrip(".,;\"'")
                kind = _is_candidate_video_url(cand)
                if kind:
                    add_item(cand, inherited_title, f"{source_tag}_{kind}", base_u=base_url)


def _scan_raw_text_block(text: str, add_item, base_url: str, source_tag: str):
    unescaped = _unescape_text(text or "")
    for match in RAW_URL_RE.finditer(unescaped):
        cand = match.group(0).rstrip(".,;\"'")
        kind = _is_candidate_video_url(cand)
        if kind:
            snippet = unescaped[max(0, match.start() - 260):min(len(unescaped), match.end() + 260)]
            t_m = re.search(r'"(?:title|name|lesson_title|video_title|lecture_title)"\s*:\s*"([^"]{2,110})"', snippet, re.IGNORECASE)
            near_title = t_m.group(1) if t_m else ""
            add_item(cand, near_title, f"{source_tag}_{kind}", base_u=base_url)

    for b_url in _decode_base64_urls(unescaped):
        kind = _is_candidate_video_url(b_url)
        if kind:
            add_item(b_url, "", f"{source_tag}_b64_{kind}", base_u=base_url)


async def _sniff_js_bundles_and_apis(hc: httpx.AsyncClient, soup: BeautifulSoup, raw_html: str, page_url: str, add_item, meta: dict):
    parsed_page = urlparse(page_url)
    same_host = parsed_page.netloc.lower()
    js_urls = []
    seen_js = set()

    for sc in soup.find_all("script", src=True):
        s_url = _clean_url(sc.get("src"), page_url)
        if not s_url or s_url in seen_js:
            continue
        low = s_url.lower()
        # Analytics / third-party noise skip karein
        if any(skip in low for skip in ("google-analytics", "googletagmanager", "facebook.net", "clarity.ms", "hotjar", "sentry", "gtag")):
            continue
        p = urlparse(s_url)
        # Same domain ya app chunks ko priority dein
        if p.netloc.lower() == same_host or any(k in low for k in ("_next/static", "/assets/", "/static/js/", "bundle", "chunk", "app.")):
            seen_js.add(s_url)
            js_urls.append(s_url)

    discovered_apis = []
    seen_apis = set()

    def collect_api_candidates(text_src: str):
        for m in API_PATH_RE.finditer(text_src or ""):
            ep = m.group(1)
            # Dynamic template placeholders skip karein
            if "${" in ep or "{" in ep or "*" in ep:
                continue
            full_ep = _clean_url(ep, page_url)
            if full_ep and full_ep not in seen_apis and API_VIDEO_HINT_RE.search(full_ep):
                seen_apis.add(full_ep)
                discovered_apis.append(full_ep)

    collect_api_candidates(raw_html)

    # Max 6 JS bundles fetch karein (Render 512MB RAM safe)
    for js_u in js_urls[:6]:
        try:
            r = await hc.get(js_u, timeout=12.0)
            if r.status_code != 200 or len(r.content) > 2_200_000:
                continue
            meta["js_bundles_scanned"] += 1
            js_text = r.text or ""
            _scan_raw_text_block(js_text, add_item, page_url, "js_bundle")
            collect_api_candidates(js_text)
        except Exception:
            pass

    # Discovered JSON APIs ko auto-probe karein (max 8)
    for api_u in discovered_apis[:8]:
        try:
            ar = await hc.get(api_u, timeout=10.0)
            if ar.status_code != 200 or len(ar.content) > 3_000_000:
                continue
            ct = (ar.headers.get("content-type") or "").lower()
            meta["apis_probed"] += 1
            if "json" in ct or (ar.text or "").lstrip().startswith(("{", "[")):
                try:
                    jdata = ar.json()
                    _walk_json_for_videos(jdata, add_item, api_u, "api_sniff")
                except Exception:
                    _scan_raw_text_block(ar.text, add_item, api_u, "api_text")
        except Exception:
            pass


async def _playwright_headless_sniff(page_url: str, cookie_str: str, auth_header: str, add_item, meta: dict):
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        meta["browser_note"] = "Playwright installed nahi hai (JS+API Sniffer chala). Headless browser ke liye requirements.txt mein 'playwright' aur Render Build Command mein 'playwright install chromium' add karein."
        return

    meta["browser_used"] = True
    browser = None
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-setuid-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                    "--single-process"
                ]
            )
            extra_headers = {}
            if auth_header:
                extra_headers["Authorization"] = auth_header

            context = await browser.new_context(
                user_agent=CHROME_UA,
                extra_http_headers=extra_headers or None,
                ignore_https_errors=True
            )

            # Cookie string ko Playwright browser mein inject karein
            if cookie_str:
                parsed = urlparse(page_url)
                c_list = []
                for pair in cookie_str.split(";"):
                    if "=" in pair:
                        k, v = pair.split("=", 1)
                        k = k.strip()
                        if k:
                            c_list.append({
                                "name": k,
                                "value": v.strip(),
                                "domain": parsed.hostname,
                                "path": "/"
                            })
                if c_list:
                    try:
                        await context.add_cookies(c_list)
                    except Exception:
                        pass

            page = await context.new_page()

            # 1. Har outgoing request par video URL intercept karein
            def on_request(req):
                u = req.url
                kind = _is_candidate_video_url(u)
                if kind:
                    add_item(u, "", f"browser_req_{kind}", base_u=page_url)

            # 2. Har XHR/Fetch JSON response ko andar tak scan karein (bina play kiye)
            async def handle_response(resp):
                try:
                    u = resp.url
                    kind = _is_candidate_video_url(u)
                    if kind:
                        add_item(u, "", f"browser_resp_{kind}", base_u=page_url)
                        return

                    ct = (resp.headers.get("content-type") or "").lower()
                    if "json" in ct or resp.request.resource_type in ("xhr", "fetch"):
                        body_txt = await resp.text()
                        if len(body_txt) > 3_000_000:
                            return
                        meta["browser_api_hits"] += 1
                        if body_txt.lstrip().startswith(("{", "[")):
                            try:
                                j = json.loads(body_txt)
                                _walk_json_for_videos(j, add_item, u, "browser_json")
                                return
                            except Exception:
                                pass
                        _scan_raw_text_block(body_txt, add_item, u, "browser_xhr")
                except Exception:
                    pass

            page.on("request", on_request)
            page.on("response", lambda r: asyncio.create_task(handle_response(r)))

            await page.goto(page_url, wait_until="networkidle", timeout=35000)
            # Lazy-loaded React components trigger karne ke liye scroll karein
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await asyncio.sleep(2.5)

            rendered_html = await page.content()
            soup = BeautifulSoup(rendered_html, "html.parser")
            for tag in soup.find_all(["video", "source", "iframe", "a"]):
                t_title = tag.get("title") or tag.get("data-title") or tag.get("aria-label") or ""
                for attr in ("src", "data-src", "data-video", "href"):
                    val = tag.get(attr)
                    if val:
                        c_url = _clean_url(val, page_url)
                        kind = _is_candidate_video_url(c_url)
                        if kind:
                            add_item(c_url, t_title, f"browser_dom_{kind}", base_u=page_url)

            _scan_raw_text_block(rendered_html, add_item, page_url, "browser_dom")
            meta["browser_note"] = "Headless Chromium network + DOM sniff complete!"
    except Exception as e:
        meta["browser_note"] = f"Headless Browser error: {str(e)[:120]}"
    finally:
        if browser:
            try:
                await browser.close()
            except Exception:
                pass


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


async def deep_scan_webpage(
    page_url: str,
    cookie_str: str = "",
    auth_header: str = "",
    js_sniff: bool = True,
    use_browser: bool = False,
    extra_api_url: str = ""
):
    headers = _build_headers(page_url, cookie_str, auth_header)
    seen = set()
    results = []
    meta = {
        "js_bundles_scanned": 0,
        "apis_probed": 0,
        "browser_used": False,
        "browser_api_hits": 0,
        "browser_note": ""
    }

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

    page_title = ""
    iframes_to_probe = []

    try:
        async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=25.0, verify=False) as hc:
            # 0. Agar user ne direct Extra API/JSON URL diya ho to pehle use parse karein
            if extra_api_url and extra_api_url.startswith(("http://", "https://")):
                try:
                    er = await hc.get(extra_api_url, timeout=18.0)
                    meta["apis_probed"] += 1
                    etxt = er.text or ""
                    if etxt.lstrip().startswith(("{", "[")):
                        _walk_json_for_videos(json.loads(etxt), add_item, extra_api_url, "custom_api")
                    else:
                        _scan_raw_text_block(etxt, add_item, extra_api_url, "custom_api")
                except Exception as e:
                    print(f"[WebScan] Extra API warning: {e}")

            res = await hc.get(page_url)
            ct = (res.headers.get("content-type") or "").lower()
            raw_text = res.text or ""

            # 1. Agar main URL hi direct JSON API nikle
            if "json" in ct or raw_text.lstrip().startswith(("{", "[")):
                try:
                    _walk_json_for_videos(json.loads(raw_text), add_item, page_url, "direct_json")
                except Exception:
                    _scan_raw_text_block(raw_text, add_item, page_url, "direct_text")
            else:
                soup = BeautifulSoup(raw_text, "html.parser")
                if soup.title and soup.title.string:
                    page_title = soup.title.string.strip()

                # A) Exact top-to-bottom DOM tags
                for tag in soup.find_all(["video", "source", "iframe", "a", "div", "li"]):
                    tag_title = (
                        tag.get("data-title")
                        or tag.get("title")
                        or tag.get("aria-label")
                        or (tag.get_text(" ", strip=True)[:80] if tag.name in ("a", "li") else "")
                    )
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

                # B) Next.js __NEXT_DATA__ / application/json script blocks
                for sc in soup.find_all("script"):
                    sc_id = (sc.get("id") or "").lower()
                    sc_type = (sc.get("type") or "").lower()
                    sc_body = (sc.string or sc.get_text() or "").strip()
                    if not sc_body:
                        continue
                    if sc_id == "__next_data__" or "json" in sc_type:
                        try:
                            _walk_json_for_videos(json.loads(sc_body), add_item, page_url, "react_state")
                        except Exception:
                            pass

                # C) Raw HTML + inline scripts + Base64 URLs
                _scan_raw_text_block(raw_text, add_item, page_url, "hidden")

                # D) 1-level deep iframe scan
                for iframe_url, if_title in iframes_to_probe:
                    try:
                        ir = await hc.get(iframe_url, timeout=12.0)
                        _scan_raw_text_block(ir.text or "", add_item, iframe_url, "iframe")
                    except Exception:
                        pass

                # E) React/Vite JS Bundle + Auto API Endpoint Sniffer
                if js_sniff:
                    await _sniff_js_bundles_and_apis(hc, soup, raw_text, page_url, add_item, meta)
    except Exception as e:
        print(f"[WebScan] HTML/API scan warning: {e}")

    # 2. Headless Browser Mode (agar user ne ON kiya ho ya 0 videos mile hon aur Playwright available ho)
    if use_browser or len(results) == 0:
        if use_browser:
            await _playwright_headless_sniff(page_url, cookie_str, auth_header, add_item, meta)
        else:
            # Auto fallback sirf tab jab Playwright installed ho
            try:
                import playwright  # noqa: F401
                await _playwright_headless_sniff(page_url, cookie_str, auth_header, add_item, meta)
            except ImportError:
                pass

    # 3. yt-dlp extractor fallback
    ytdlp_items = await asyncio.to_thread(_extract_ytdlp_info, page_url, headers)
    for item in ytdlp_items:
        add_item(item["url"], item["title"], item["source_type"])

    for idx, v in enumerate(results, start=1):
        v["order"] = idx

    return {
        "page_url": page_url,
        "page_title": page_title or page_url,
        "total_found": len(results),
        "scan_meta": meta,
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
    js_sniff = body.get("js_sniff", True)
    use_browser = bool(body.get("use_browser", False))
    extra_api_url = (body.get("extra_api_url") or "").strip()
    return await deep_scan_webpage(
        page_url,
        cookie_str=cookie_str,
        auth_header=auth_header,
        js_sniff=js_sniff,
        use_browser=use_browser,
        extra_api_url=extra_api_url
    )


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

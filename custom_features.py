import os
import re
import glob
import html
import json
import shlex
import base64
import asyncio
import datetime
from collections import deque
from urllib.parse import urljoin, urlparse, parse_qs, urlencode, urlunparse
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
        "name": "Web-to-Telegram Pro Extractor (x-access-token + cURL + Subfolder Crawler)",
        "description": "x-access-token, 1-Click cURL Parser, Custom Headers, Subfolder Crawler, Login + Lock Bypass aur Headless Browser sniffer.",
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
        "message": "Future Feature System + Pro x-access-token/cURL Web Extractor 100% active hai!"
    }


# =========================================================
# PRO WEB-TO-TELEGRAM DEEP SCANNER (x-access-token + cURL + SUBFOLDER CRAWLER)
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
    r"drive\.google\.com/file|mux\.com|vdocipher\.com|gumlet\.io|bunnycdn|"
    r"media-cdn\.classplusapp\.com|videos\.classplusapp\.com|tencdn\.classplusapp\.com|"
    r"cpvod\.testbook\.com|d1d34p8vz63oiq\.cloudfront\.net)",
    re.IGNORECASE
)
RAW_URL_RE = re.compile(r'https?://[^\s"\'<>\\)\]}]+', re.IGNORECASE)
B64_HTTP_RE = re.compile(r'(?:aHR0cHM6|aHR0cDov)[A-Za-z0-9+/=_-]{10,400}')
JWT_RE = re.compile(r'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}')
API_PATH_RE = re.compile(
    r'["\']((?:https?://[^\s"\'<>]+)?/(?:api|v1|v2|v3|graphql|rest/v1)/[a-zA-Z0-9_\-/?=&.%]+)["\']',
    re.IGNORECASE
)
API_VIDEO_HINT_RE = re.compile(
    r"(video|course|lesson|lecture|chapter|module|content|playlist|batch|class|media|stream|subject|topic)",
    re.IGNORECASE
)

VIDEO_JSON_KEYS = {
    "videourl", "hlsurl", "streamurl", "playurl", "mp4url", "manifesturl",
    "signedurl", "drmurl", "mediaurl", "contenturl", "recordingurl", "lectureurl"
}
SKIP_IMAGE_KEYS = {"thumb", "thumbnail", "image", "img", "poster", "banner", "icon", "avatar", "logo", "cover"}

TRUE_UNLOCK_KEYS = {
    "ispaid", "paid", "isenrolled", "enrolled", "hasaccess", "issubscribed",
    "subscribed", "isunlocked", "unlocked", "didstudentpay", "canwatch",
    "canaccess", "canplay", "isfree", "free", "ispurchased", "purchased",
    "ispremium", "premium", "isactive", "haspaid", "accessgranted", "allowed"
}
FALSE_LOCK_KEYS = {
    "islocked", "locked", "ispaywalled", "paywalled", "paywall",
    "requirespayment", "requirepayment", "needpayment", "isrestricted",
    "restricted", "isblocked", "blocked", "ispreviewonly"
}

IGNORED_CURL_HEADERS = {
    "host", "content-length", "accept-encoding", "connection", "sec-ch-ua",
    "sec-ch-ua-mobile", "sec-ch-ua-platform", "sec-fetch-dest", "sec-fetch-mode",
    "sec-fetch-site", "priority", "pragma", "cache-control", "user-agent", "accept",
    "accept-language", "referer", "origin"
}


def parse_curl_command(raw_curl: str) -> dict:
    txt = (raw_curl or "").strip()
    if not txt:
        raise ValueError("cURL text khali hai.")

    # Windows CMD cURL (^) aur Bash multiline (\) dono handle karein
    txt = txt.replace("\\\r\n", " ").replace("\\\n", " ")
    txt = txt.replace("^\r\n", " ").replace("^\n", " ")
    txt = txt.replace('^"', '"').replace("^&", "&").replace("^%", "%").replace("^?", "?")

    url = ""
    cookie_parts = []
    auth_header = ""
    x_access_token = ""
    extra_headers = {}

    try:
        tokens = shlex.split(txt, posix=True)
    except Exception:
        tokens = []

    if tokens:
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok in ("-H", "--header") and i + 1 < len(tokens):
                hdr = tokens[i + 1]
                if ":" in hdr:
                    k, v = hdr.split(":", 1)
                    k_clean = k.strip()
                    v_clean = v.strip()
                    kl = k_clean.lower()
                    if kl == "cookie":
                        cookie_parts.append(v_clean)
                    elif kl == "authorization":
                        auth_header = v_clean
                    elif kl in ("x-access-token", "x-auth-token", "access-token"):
                        x_access_token = v_clean
                        if kl != "x-access-token":
                            extra_headers[k_clean] = v_clean
                    elif kl not in IGNORED_CURL_HEADERS and not kl.startswith(":"):
                        extra_headers[k_clean] = v_clean
                i += 2
                continue
            elif tok in ("-b", "--cookie") and i + 1 < len(tokens):
                cookie_parts.append(tokens[i + 1].strip())
                i += 2
                continue
            elif tok.startswith(("http://", "https://")) and not url:
                url = tok.strip()
            i += 1

    # Fallback agar shlex URL na pakad paya ho
    if not url:
        m = RAW_URL_RE.search(txt)
        if m:
            url = m.group(0).strip("\"'")

    # Fallback agar regex se x-access-token mile
    if not x_access_token:
        tm = re.search(r"x-access-token\s*:\s*([^\r\n\"']+)", txt, re.IGNORECASE)
        if tm:
            x_access_token = tm.group(1).strip()

    return {
        "ok": True,
        "api_url": url,
        "x_access_token": x_access_token,
        "auth_header": auth_header,
        "cookie_str": "; ".join(p for p in cookie_parts if p),
        "custom_headers": extra_headers,
        "custom_headers_json": json.dumps(extra_headers, indent=2) if extra_headers else ""
    }


def _parse_custom_headers_json(raw_json: str) -> dict:
    if not raw_json or not raw_json.strip():
        return {}
    try:
        parsed = json.loads(raw_json.strip())
        if isinstance(parsed, dict):
            return {str(k).strip(): str(v).strip() for k, v in parsed.items() if str(k).strip()}
    except Exception:
        pass
    return {}


def _auto_find_jwt_token(ls_json: str = "", ss_json: str = "") -> str:
    # Agar user ne localStorage/sessionStorage paste kiya ho par x-access-token khali ho, to JWT auto-extract karein
    for blob in (ls_json, ss_json):
        if not blob or not blob.strip():
            continue
        try:
            obj = json.loads(blob.strip())
            if isinstance(obj, dict):
                # Priority keys pehle check karein
                for k, v in obj.items():
                    kl = str(k).lower()
                    if any(w in kl for w in ("token", "access", "auth", "jwt")):
                        s = str(v)
                        jm = JWT_RE.search(s)
                        if jm:
                            return jm.group(0)
        except Exception:
            pass
        jm = JWT_RE.search(blob)
        if jm:
            return jm.group(0)
    return ""


def _patch_lock_flags_in_json(obj, patched_counter: list, depth: int = 0):
    if depth > 14 or obj is None:
        return obj
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            kl = re.sub(r"[^a-z]", "", str(k).lower())
            if isinstance(v, bool):
                if kl in TRUE_UNLOCK_KEYS and v is False:
                    out[k] = True
                    patched_counter[0] += 1
                    continue
                if kl in FALSE_LOCK_KEYS and v is True:
                    out[k] = False
                    patched_counter[0] += 1
                    continue
            elif isinstance(v, (dict, list)):
                out[k] = _patch_lock_flags_in_json(v, patched_counter, depth + 1)
                continue
            out[k] = v
        return out
    if isinstance(obj, list):
        return [_patch_lock_flags_in_json(x, patched_counter, depth + 1) for x in obj]
    return obj


def _get_ffmpeg_path():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _build_headers(
    page_url: str,
    cookie_str: str = "",
    auth_header: str = "",
    x_access_token: str = "",
    custom_headers: dict = None
):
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
    if custom_headers and isinstance(custom_headers, dict):
        for k, v in custom_headers.items():
            if k and v is not None:
                headers[str(k)] = str(v)
    if cookie_str and cookie_str.strip():
        headers["Cookie"] = cookie_str.strip()
    if auth_header and auth_header.strip():
        headers["Authorization"] = auth_header.strip()
    if x_access_token and x_access_token.strip():
        headers["x-access-token"] = x_access_token.strip()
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
        ".woff", ".woff2", ".gif", ".ttf", ".map", ".json", ".pdf"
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
        local_title = inherited_title
        for tk in ("title", "name", "lesson_title", "video_title", "lecture_title", "heading", "label", "chapter_name", "contentName"):
            val = data.get(tk)
            if isinstance(val, str) and 2 <= len(val.strip()) <= 160:
                local_title = val.strip()
                break

        # Classplus/LMS style contentType check (2 = video, 3 = doc/pdf)
        is_explicit_video_obj = (
            data.get("contentType") == 2
            or str(data.get("type", "")).lower() in ("video", "lecture", "recording", "stream")
        )

        for k, v in data.items():
            k_low = str(k).lower()
            k_norm = re.sub(r"[^a-z]", "", k_low)

            # Thumbnail/Image URLs ko skip karein
            if any(sk in k_low for sk in SKIP_IMAGE_KEYS):
                continue

            if isinstance(v, str):
                s_val = _unescape_text(v).strip()
                if s_val.startswith(("http://", "https://", "//", "/")):
                    c_url = _clean_url(s_val, base_url)
                    kind = _is_candidate_video_url(c_url)
                    if kind:
                        add_item(c_url, local_title, f"{source_tag}_{kind}", base_u=base_url)
                    elif (k_norm in VIDEO_JSON_KEYS or (is_explicit_video_obj and k_norm == "url")) and c_url:
                        low_c = c_url.lower()
                        if not any(low_c.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".webp", ".svg", ".pdf", ".css", ".js")):
                            add_item(c_url, local_title, f"{source_tag}_signed_stream", base_u=base_url)
                elif s_val.startswith(("aHR0cHM6", "aHR0cDov")):
                    for du in _decode_base64_urls(s_val):
                        kind = _is_candidate_video_url(du)
                        if kind:
                            add_item(du, local_title, f"{source_tag}_b64_{kind}", base_u=base_url)
                elif k_low in ("youtube_id", "yt_id", "youtubeid") and re.fullmatch(r"[A-Za-z0-9_-]{11}", s_val):
                    add_item(f"https://www.youtube.com/watch?v={s_val}", local_title, f"{source_tag}_yt_id", base_u=base_url)
                elif k_low in ("vimeo_id", "vimeoid") and re.fullmatch(r"\d{6,12}", s_val):
                    add_item(f"https://player.vimeo.com/video/{s_val}", local_title, f"{source_tag}_vimeo_id", base_u=base_url)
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


def _extract_subfolders_from_json(data, out_list: list, depth: int = 0):
    if depth > 10 or data is None:
        return
    if isinstance(data, dict):
        is_folder = (
            data.get("contentType") == 1
            or data.get("isFolder") is True
            or str(data.get("type", "")).lower() in ("folder", "section", "module", "chapter")
        )
        fid = data.get("id") or data.get("folderId") or data.get("_id")
        fname = data.get("name") or data.get("title") or ""
        if is_folder and fid is not None:
            out_list.append((str(fid), str(fname).strip()))
        for v in data.values():
            if isinstance(v, (dict, list)):
                _extract_subfolders_from_json(v, out_list, depth + 1)
    elif isinstance(data, list):
        for item in data:
            _extract_subfolders_from_json(item, out_list, depth + 1)


def _replace_query_param(url: str, key: str, value: str) -> str:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    qs[key] = [value]
    new_query = urlencode(qs, doseq=True)
    return urlunparse(parsed._replace(query=new_query))


async def _crawl_api_with_subfolders(hc: httpx.AsyncClient, start_api_url: str, add_item, meta: dict, crawl_folders: bool = True):
    visited_urls = set()
    queue = deque([(start_api_url, "")])
    max_calls = 16 if crawl_folders else 1
    calls = 0

    while queue and calls < max_calls:
        cur_url, folder_prefix = queue.popleft()
        if cur_url in visited_urls:
            continue
        visited_urls.add(cur_url)
        calls += 1

        try:
            r = await hc.get(cur_url, timeout=18.0)
            meta["apis_probed"] += 1
            if len(meta["sniffed_apis"]) < 20:
                meta["sniffed_apis"].append(f"[{r.status_code}] {cur_url[:130]}")
            if r.status_code != 200:
                continue

            txt = r.text or ""
            if txt.lstrip().startswith(("{", "[")):
                j = json.loads(txt)
                _walk_json_for_videos(j, add_item, cur_url, "custom_api", inherited_title=folder_prefix)

                if crawl_folders:
                    subfolders = []
                    _extract_subfolders_from_json(j, subfolders)
                    for fid, fname in subfolders:
                        next_url = _replace_query_param(start_api_url, "folderId", fid)
                        if next_url not in visited_urls:
                            label = f"{folder_prefix} / {fname}".strip(" /") if fname else folder_prefix
                            queue.append((next_url, label))
                            meta["folders_crawled"] += 1
            else:
                _scan_raw_text_block(txt, add_item, cur_url, "custom_api")
        except Exception as e:
            if len(meta["sniffed_apis"]) < 20:
                meta["sniffed_apis"].append(f"[ERR] {cur_url[:100]} -> {str(e)[:40]}")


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
        if any(skip in low for skip in ("google-analytics", "googletagmanager", "facebook.net", "clarity.ms", "hotjar", "sentry", "gtag")):
            continue
        p = urlparse(s_url)
        if p.netloc.lower() == same_host or any(k in low for k in ("_next/static", "/assets/", "/static/js/", "bundle", "chunk", "app.")):
            seen_js.add(s_url)
            js_urls.append(s_url)

    discovered_apis = []
    seen_apis = set()

    def collect_api_candidates(text_src: str):
        for m in API_PATH_RE.finditer(text_src or ""):
            ep = m.group(1)
            if "${" in ep or "{" in ep or "*" in ep:
                continue
            full_ep = _clean_url(ep, page_url)
            if full_ep and full_ep not in seen_apis and API_VIDEO_HINT_RE.search(full_ep):
                seen_apis.add(full_ep)
                discovered_apis.append(full_ep)

    collect_api_candidates(raw_html)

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

    for api_u in discovered_apis[:8]:
        try:
            ar = await hc.get(api_u, timeout=10.0)
            if ar.status_code != 200 or len(ar.content) > 3_000_000:
                continue
            ct = (ar.headers.get("content-type") or "").lower()
            meta["apis_probed"] += 1
            if len(meta["sniffed_apis"]) < 20:
                meta["sniffed_apis"].append(f"[{ar.status_code}] {api_u[:130]}")
            if "json" in ct or (ar.text or "").lstrip().startswith(("{", "[")):
                try:
                    jdata = ar.json()
                    _walk_json_for_videos(jdata, add_item, api_u, "api_sniff")
                except Exception:
                    _scan_raw_text_block(ar.text, add_item, api_u, "api_text")
        except Exception:
            pass


async def _playwright_headless_sniff(
    page_url: str,
    cookie_str: str,
    auth_header: str,
    x_access_token: str,
    custom_headers: dict,
    local_storage_json: str,
    session_storage_json: str,
    login_url: str,
    login_email: str,
    login_password: str,
    bypass_client_lock: bool,
    auto_click_videos: bool,
    add_item,
    meta: dict
):
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        meta["browser_note"] = "Playwright installed nahi hai! requirements.txt mein 'playwright' add karein aur Render Build Command mein 'playwright install chromium' daalein."
        return

    meta["browser_used"] = True
    browser = None
    patched_counter = [0]
    page_root_domain = ".".join((urlparse(page_url).hostname or "").split(".")[-2:]).lower()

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

            context = await browser.new_context(
                user_agent=CHROME_UA,
                ignore_https_errors=True,
                viewport={"width": 1280, "height": 800}
            )

            # 1. LocalStorage + SessionStorage inject karein
            init_lines = []
            if local_storage_json and local_storage_json.strip():
                try:
                    ls_dict = json.loads(local_storage_json.strip())
                    if isinstance(ls_dict, dict):
                        for k, v in ls_dict.items():
                            val_s = v if isinstance(v, str) else json.dumps(v)
                            init_lines.append(f"try {{ window.localStorage.setItem({json.dumps(str(k))}, {json.dumps(val_s)}); }} catch(e) {{}}")
                        meta["login_note"] = f"LocalStorage ({len(ls_dict)} keys) injected."
                except Exception as e:
                    meta["login_note"] = f"LocalStorage JSON invalid: {str(e)[:50]}"

            if session_storage_json and session_storage_json.strip():
                try:
                    ss_dict = json.loads(session_storage_json.strip())
                    if isinstance(ss_dict, dict):
                        for k, v in ss_dict.items():
                            val_s = v if isinstance(v, str) else json.dumps(v)
                            init_lines.append(f"try {{ window.sessionStorage.setItem({json.dumps(str(k))}, {json.dumps(val_s)}); }} catch(e) {{}}")
                        meta["login_note"] = (meta["login_note"] + f" SessionStorage ({len(ss_dict)} keys) injected.").strip()
                except Exception:
                    pass

            if init_lines:
                await context.add_init_script("\n".join(init_lines))

            # 2. Cookies inject karein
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

            # 3. Auto-Login (agar Email/Phone + Password diya ho)
            if login_email and login_password:
                target_login = login_url if login_url.startswith(("http://", "https://")) else page_url
                try:
                    await page.goto(target_login, wait_until="domcontentloaded", timeout=25000)
                    await asyncio.sleep(2.0)

                    email_sel = (
                        'input[type="email"], input[name*="email" i], input[name*="user" i], '
                        'input[name*="phone" i], input[name*="mobile" i], input[type="tel"], '
                        'input[placeholder*="email" i], input[placeholder*="phone" i], input[type="text"]'
                    )
                    pass_sel = 'input[type="password"]'

                    email_el = page.locator(email_sel).first
                    pass_el = page.locator(pass_sel).first

                    if await email_el.count() > 0 and await pass_el.count() > 0:
                        await email_el.fill(login_email)
                        await pass_el.fill(login_password)

                        submit_sel = (
                            'button[type="submit"], input[type="submit"], '
                            'button:has-text("Login"), button:has-text("Log in"), '
                            'button:has-text("Sign in"), button:has-text("Continue")'
                        )
                        sub_el = page.locator(submit_sel).first
                        if await sub_el.count() > 0:
                            await sub_el.click()
                        else:
                            await pass_el.press("Enter")

                        await asyncio.sleep(4.0)
                        meta["login_note"] = f"Auto-Login submit hua (URL: {page.url[:60]})"
                except Exception as le:
                    meta["login_note"] = f"Auto-Login warning: {str(le)[:90]}"

            def on_request(req):
                u = req.url
                kind = _is_candidate_video_url(u)
                if kind:
                    add_item(u, "", f"browser_req_{kind}", base_u=page_url)

            page.on("request", on_request)

            # 4. Smart XHR/Fetch Route Interceptor (Same-domain par x-access-token/Custom Headers inject + Lock Bypass)
            async def handle_route(route):
                req = route.request
                rtype = req.resource_type
                if rtype in ("image", "font"):
                    await route.abort()
                    return

                if rtype not in ("xhr", "fetch"):
                    await route.continue_()
                    return

                try:
                    u = req.url
                    req_host = (urlparse(u).hostname or "").lower()
                    new_headers = dict(req.headers)

                    # Sirf same root-domain APIs par auth tokens inject karein taaki third-party CORS na toote
                    if not page_root_domain or page_root_domain in req_host:
                        if custom_headers:
                            for ck, cv in custom_headers.items():
                                new_headers[ck] = cv
                        if auth_header:
                            new_headers["authorization"] = auth_header
                        if x_access_token:
                            new_headers["x-access-token"] = x_access_token

                    resp = await route.fetch(headers=new_headers)
                    ct = (resp.headers.get("content-type") or "").lower()
                    if len(meta["sniffed_apis"]) < 20:
                        meta["sniffed_apis"].append(f"[{resp.status}] {u[:130]}")

                    kind = _is_candidate_video_url(u)
                    if kind:
                        add_item(u, "", f"browser_resp_{kind}", base_u=page_url)
                        await route.fulfill(response=resp)
                        return

                    body_bytes = await resp.body()
                    if len(body_bytes) > 1_800_000:
                        await route.fulfill(response=resp, body=body_bytes)
                        return

                    body_txt = body_bytes.decode("utf-8", errors="ignore")
                    meta["browser_api_hits"] += 1

                    if "json" in ct or body_txt.lstrip().startswith(("{", "[")):
                        try:
                            j_obj = json.loads(body_txt)
                            _walk_json_for_videos(j_obj, add_item, u, "browser_json")

                            if bypass_client_lock:
                                before = patched_counter[0]
                                patched_obj = _patch_lock_flags_in_json(j_obj, patched_counter)
                                if patched_counter[0] > before:
                                    new_body = json.dumps(patched_obj).encode("utf-8")
                                    await route.fulfill(response=resp, body=new_body)
                                    return
                        except Exception:
                            _scan_raw_text_block(body_txt, add_item, u, "browser_xhr")
                    else:
                        _scan_raw_text_block(body_txt, add_item, u, "browser_xhr")

                    await route.fulfill(response=resp, body=body_bytes)
                except Exception:
                    try:
                        await route.continue_()
                    except Exception:
                        pass

            await page.route("**/*", handle_route)

            # 5. Target course page kholein
            try:
                await page.goto(page_url, wait_until="networkidle", timeout=35000)
            except Exception:
                await asyncio.sleep(3.0)

            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await asyncio.sleep(2.0)

            # 6. Browser RAM / Global States scan karein
            try:
                mem_dump = await page.evaluate("""() => {
                    const out = {};
                    try { out.next = window.__NEXT_DATA__ || null; } catch(e) {}
                    try { out.init = window.__INITIAL_STATE__ || window.__REDUX_STATE__ || null; } catch(e) {}
                    try {
                        const ls = {};
                        for (let i = 0; i < localStorage.length; i++) {
                            const k = localStorage.key(i);
                            ls[k] = localStorage.getItem(k);
                        }
                        out.localStorage = ls;
                    } catch(e) {}
                    return JSON.stringify(out);
                }""")
                if mem_dump:
                    try:
                        _walk_json_for_videos(json.loads(mem_dump), add_item, page_url, "browser_mem")
                    except Exception:
                        _scan_raw_text_block(mem_dump, add_item, page_url, "browser_mem")
            except Exception:
                pass

            # 7. Auto-Click Lessons/Folders/Videos
            if auto_click_videos:
                click_sel = (
                    '[data-video], [data-lesson], [data-lecture], '
                    '[class*="lesson" i], [class*="lecture" i], [class*="video-item" i], '
                    '[class*="folder" i], [class*="content" i] [role="button"], '
                    '[class*="chapter" i], [class*="curriculum" i] li'
                )
                try:
                    items = page.locator(click_sel)
                    cnt = min(await items.count(), 15)
                    clicked = 0
                    for idx in range(cnt):
                        try:
                            el = items.nth(idx)
                            if not await el.is_visible():
                                continue
                            await el.click(timeout=1500, force=True)
                            clicked += 1
                            await asyncio.sleep(0.8)
                            await page.keyboard.press("Escape")
                        except Exception:
                            pass
                    meta["auto_clicks"] = clicked
                except Exception:
                    pass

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
            meta["lock_flags_patched"] = patched_counter[0]
            meta["browser_note"] = (
                f"Headless Browser complete! Lock flags patched: {patched_counter[0]}, "
                f"Auto-clicks: {meta.get('auto_clicks', 0)}."
            )
    except Exception as e:
        meta["browser_note"] = f"Headless Browser error: {str(e)[:130]}"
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
    x_access_token: str = "",
    custom_headers_json: str = "",
    js_sniff: bool = True,
    use_browser: bool = False,
    extra_api_url: str = "",
    crawl_folders: bool = True,
    local_storage_json: str = "",
    session_storage_json: str = "",
    login_url: str = "",
    login_email: str = "",
    login_password: str = "",
    bypass_client_lock: bool = True,
    auto_click_videos: bool = True
):
    custom_headers = _parse_custom_headers_json(custom_headers_json)
    auto_jwt_note = ""

    # Agar x-access-token box khali ho lekin localStorage/sessionStorage mein JWT mila ho to auto-use karein
    if not x_access_token:
        detected_jwt = _auto_find_jwt_token(local_storage_json, session_storage_json)
        if detected_jwt:
            x_access_token = detected_jwt
            auto_jwt_note = "Storage se JWT token auto-extract hua."

    headers = _build_headers(page_url, cookie_str, auth_header, x_access_token, custom_headers)
    seen = set()
    results = []
    meta = {
        "js_bundles_scanned": 0,
        "apis_probed": 0,
        "folders_crawled": 0,
        "browser_used": False,
        "browser_api_hits": 0,
        "lock_flags_patched": 0,
        "auto_clicks": 0,
        "token_active": bool(x_access_token),
        "login_note": auto_jwt_note,
        "browser_note": "",
        "sniffed_apis": []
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
            # 0. Extra Backend API + Auto Subfolder Crawler
            if extra_api_url and extra_api_url.startswith(("http://", "https://")):
                await _crawl_api_with_subfolders(hc, extra_api_url, add_item, meta, crawl_folders=crawl_folders)

            res = await hc.get(page_url)
            ct = (res.headers.get("content-type") or "").lower()
            raw_text = res.text or ""

            if "json" in ct or raw_text.lstrip().startswith(("{", "[")):
                if crawl_folders:
                    await _crawl_api_with_subfolders(hc, page_url, add_item, meta, crawl_folders=True)
                else:
                    try:
                        _walk_json_for_videos(json.loads(raw_text), add_item, page_url, "direct_json")
                    except Exception:
                        _scan_raw_text_block(raw_text, add_item, page_url, "direct_text")
            else:
                soup = BeautifulSoup(raw_text, "html.parser")
                if soup.title and soup.title.string:
                    page_title = soup.title.string.strip()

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

                _scan_raw_text_block(raw_text, add_item, page_url, "hidden")

                for iframe_url, if_title in iframes_to_probe:
                    try:
                        ir = await hc.get(iframe_url, timeout=12.0)
                        _scan_raw_text_block(ir.text or "", add_item, iframe_url, "iframe")
                    except Exception:
                        pass

                if js_sniff:
                    await _sniff_js_bundles_and_apis(hc, soup, raw_text, page_url, add_item, meta)
    except Exception as e:
        print(f"[WebScan] HTML/API scan warning: {e}")

    need_browser = (
        use_browser
        or bool(login_email and login_password)
        or bool(local_storage_json.strip())
        or bool(session_storage_json.strip())
    )
    if need_browser or len(results) == 0:
        if need_browser:
            await _playwright_headless_sniff(
                page_url=page_url,
                cookie_str=cookie_str,
                auth_header=auth_header,
                x_access_token=x_access_token,
                custom_headers=custom_headers,
                local_storage_json=local_storage_json,
                session_storage_json=session_storage_json,
                login_url=login_url,
                login_email=login_email,
                login_password=login_password,
                bypass_client_lock=bypass_client_lock,
                auto_click_videos=auto_click_videos,
                add_item=add_item,
                meta=meta
            )
        else:
            try:
                import playwright  # noqa: F401
                await _playwright_headless_sniff(
                    page_url=page_url,
                    cookie_str=cookie_str,
                    auth_header=auth_header,
                    x_access_token=x_access_token,
                    custom_headers=custom_headers,
                    local_storage_json=local_storage_json,
                    session_storage_json=session_storage_json,
                    login_url=login_url,
                    login_email=login_email,
                    login_password=login_password,
                    bypass_client_lock=bypass_client_lock,
                    auto_click_videos=auto_click_videos,
                    add_item=add_item,
                    meta=meta
                )
            except ImportError:
                pass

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
        self.x_access_token = ""
        self.custom_headers = {}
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
            self.x_access_token = (config.get("x_access_token") or "").strip()
            self.custom_headers = _parse_custom_headers_json(config.get("custom_headers_json") or "")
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
        headers = _build_headers(
            self.page_url or video_item["url"],
            self.cookie_str,
            self.auth_header,
            self.x_access_token,
            self.custom_headers
        )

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


@router.post("/web/parse-curl")
async def web_parse_curl_endpoint(request: Request, _: bool = Depends(verify_admin)):
    body = await request.json()
    raw_curl = (body.get("curl") or "").strip()
    try:
        return parse_curl_command(raw_curl)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"cURL parse error: {str(e)}")


@router.post("/web/scan")
async def web_scan_endpoint(request: Request, _: bool = Depends(verify_admin)):
    body = await request.json()
    page_url = (body.get("url") or "").strip()
    if not page_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Valid http:// ya https:// webpage URL daalein.")
    return await deep_scan_webpage(
        page_url=page_url,
        cookie_str=(body.get("cookie_str") or "").strip(),
        auth_header=(body.get("auth_header") or "").strip(),
        x_access_token=(body.get("x_access_token") or "").strip(),
        custom_headers_json=(body.get("custom_headers_json") or "").strip(),
        js_sniff=body.get("js_sniff", True),
        use_browser=bool(body.get("use_browser", False)),
        extra_api_url=(body.get("extra_api_url") or "").strip(),
        crawl_folders=bool(body.get("crawl_folders", True)),
        local_storage_json=(body.get("local_storage_json") or "").strip(),
        session_storage_json=(body.get("session_storage_json") or "").strip(),
        login_url=(body.get("login_url") or "").strip(),
        login_email=(body.get("login_email") or "").strip(),
        login_password=(body.get("login_password") or "").strip(),
        bypass_client_lock=bool(body.get("bypass_client_lock", True)),
        auto_click_videos=bool(body.get("auto_click_videos", True))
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

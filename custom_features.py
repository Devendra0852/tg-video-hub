import os
import re
import glob
import html
import json
import time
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

os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.abspath("./pw-browsers"))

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
        "name": "Universal Web-to-Telegram Pro Extractor (Demo Cloner + Multi-LMS + Bulk + Skip)",
        "description": "Demo Video Blueprint Cloner, 1-Click cURL Parser, JWT Inspector, Multi-LMS Subfolder Crawler, Permanent Failed-Video Skip aur Bulk Uploader.",
        "endpoint": "/api/custom/web/status",
        "method": "GET"
    },
    {
        "id": "sim_guard_plugin",
        "name": "SIM-Guard & Fast Upload (cryptg) Check",
        "description": "Check karta hai ki cryptg active hai, TG_SESSION zinda hai, aur Bot backup ready hai ya nahi.",
        "endpoint": "/api/sim-guard/status",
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
        "message": "Future Feature System + Universal Web Extractor (with Permanent Skip) 100% active hai!"
    }


# =========================================================
# UNIVERSAL WEB-TO-TELEGRAM PRO EXTRACTOR
# =========================================================

CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)

MEDIA_EXT_RE = re.compile(r"\.(mp4|m3u8|mpd|webm|mkv|mov)(\?|$|#)", re.IGNORECASE)
EMBED_HOST_RE = re.compile(
    r"(youtube\.com/embed|youtube-nocookie\.com/embed|youtu\.be/|youtube\.com/watch\?v=|"
    r"player\.vimeo\.com|vimeo\.com/\d+|iframe\.mediadelivery\.net|b-cdn\.net|bunnycdn|"
    r"cloudflarestream\.com|videodelivery\.net|dailymotion\.com/embed|wistia\.net|"
    r"fast\.wistia|jwplatform\.com|cdn\.jwplayer\.com|loom\.com/embed|streamable\.com|"
    r"drive\.google\.com/file|mux\.com|vdocipher\.com|gumlet\.io|sproutvideo\.com|"
    r"vidyard\.com|brightcove\.net|kaltura\.com|cloudfront\.net|akamaized\.net|"
    r"media-cdn\.classplusapp\.com|akamai-cdn\.classplusapp\.com|videos\.classplusapp\.com|"
    r"tencdn\.classplusapp\.com|cpvod\.testbook\.com|d1d34p8vz63oiq\.cloudfront\.net|"
    r"penpencil\.co|pw\.live)",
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
    "signedurl", "drmurl", "mediaurl", "contenturl", "recordingurl", "lectureurl",
    "playbackurl", "m3u8url", "fileurl"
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
    "accept-language", "referer", "origin",
    "if-none-match", "if-modified-since", "if-match", "if-unmodified-since"
}

FOLDER_PARAM_CANDIDATES = (
    "folderId", "folder_id", "chapterId", "chapter_id",
    "sectionId", "section_id", "moduleId", "module_id",
    "subjectId", "subject_id", "topicId", "topic_id", "parentId"
)

SIGNER_ENDPOINT = "https://api.classplusapp.com/cams/uploader/video/jw-signed-url"


def _clean_token_str(tok: str) -> str:
    t = (tok or "").strip().strip("\"'`")
    if t.lower().startswith("bearer "):
        t = t[7:].strip()
    return t


def _decode_jwt_payload(token: str) -> dict:
    t = _clean_token_str(token)
    parts = t.split(".")
    if len(parts) != 3:
        return {}
    try:
        b64 = parts[1].replace("-", "+").replace("_", "/")
        pad = len(b64) % 4
        if pad:
            b64 += "=" * (4 - pad)
        raw = base64.b64decode(b64).decode("utf-8", errors="ignore")
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _inspect_jwt_token(token: str) -> tuple:
    clean = _clean_token_str(token)
    if not clean:
        return "", False, False, "[TOKEN] Khali hai (Public/Open site ya Demo Blueprint se scan chalega)."
    payload = _decode_jwt_payload(clean)
    if not payload:
        return clean, False, False, f"[TOKEN] Non-JWT token (len={len(clean)}) active hai."

    exp = payload.get("exp")
    now = int(time.time())
    is_expired = False
    exp_txt = "no-exp"
    if isinstance(exp, (int, float)):
        diff_min = int((exp - now) / 60)
        if exp < now:
            is_expired = True
            exp_txt = f"EXPIRED ({abs(diff_min)} min pehle)"
        else:
            exp_txt = f"ACTIVE ({diff_min} min baki)"

    keys_preview = [k for k in ("id", "userId", "orgId", "orgCode", "role", "type", "isGuest") if k in payload]
    summary_parts = [f"{k}={payload.get(k)}" for k in keys_preview[:5]]
    if not summary_parts:
        summary_parts = [f"keys={list(payload.keys())[:6]}"]

    return clean, True, is_expired, f"[TOKEN CHECK] {exp_txt} | " + ", ".join(summary_parts)


def _normalize_curl_text(raw_curl: str) -> str:
    txt = (raw_curl or "").strip()
    txt = txt.replace("\\\r\n", " ").replace("\\\n", " ")
    txt = txt.replace("^\r\n", " ").replace("^\n", " ")
    txt = txt.replace('^"', '"').replace("^&", "&").replace("^%", "%").replace("^?", "?")
    return txt


def parse_curl_command(raw_curl: str) -> dict:
    txt = _normalize_curl_text(raw_curl)
    if not txt:
        raise ValueError("cURL text khali hai.")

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
                        x_access_token = _clean_token_str(v_clean)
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

    if not url:
        m = RAW_URL_RE.search(txt)
        if m:
            url = m.group(0).strip("\"'")

    if not x_access_token:
        tm = re.search(r"x-access-token\s*:\s*([^\r\n\"']+)", txt, re.IGNORECASE)
        if tm:
            x_access_token = _clean_token_str(tm.group(1))

    return {
        "ok": True,
        "api_url": url,
        "x_access_token": x_access_token,
        "auth_header": auth_header,
        "cookie_str": "; ".join(p for p in cookie_parts if p),
        "custom_headers": extra_headers,
        "custom_headers_json": json.dumps(extra_headers, indent=2) if extra_headers else ""
    }


def parse_demo_signer_curl(raw_curl: str) -> dict:
    txt = _normalize_curl_text(raw_curl)
    if not txt:
        return {}

    method = "GET"
    url = ""
    headers = {}
    cookie_parts = []
    data_raw = ""

    try:
        tokens = shlex.split(txt, posix=True)
    except Exception:
        tokens = []

    skip_hdrs = {
        "host", "content-length", "accept-encoding", "connection",
        "if-none-match", "if-modified-since", "if-match", "if-unmodified-since",
        "sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform",
        "sec-fetch-dest", "sec-fetch-mode", "sec-fetch-site", "priority"
    }

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("-X", "--request") and i + 1 < len(tokens):
            method = tokens[i + 1].upper()
            i += 2
            continue
        elif tok in ("-H", "--header") and i + 1 < len(tokens):
            hdr = tokens[i + 1]
            if ":" in hdr:
                k, v = hdr.split(":", 1)
                kl = k.strip().lower()
                if kl == "cookie":
                    cookie_parts.append(v.strip())
                elif kl not in skip_hdrs and not kl.startswith(":"):
                    headers[k.strip()] = v.strip()
            i += 2
            continue
        elif tok in ("-b", "--cookie") and i + 1 < len(tokens):
            cookie_parts.append(tokens[i + 1].strip())
            i += 2
            continue
        elif tok in ("-d", "--data", "--data-raw", "--data-binary", "--data-urlencode") and i + 1 < len(tokens):
            data_raw = tokens[i + 1]
            if method == "GET":
                method = "POST"
            i += 2
            continue
        elif tok.startswith(("http://", "https://")) and not url:
            url = tok.strip()
        i += 1

    if not url:
        m = RAW_URL_RE.search(txt)
        if m:
            url = m.group(0).strip("\"'")

    if not url:
        return {}

    if cookie_parts:
        headers["Cookie"] = "; ".join(p for p in cookie_parts if p)
    headers.setdefault("User-Agent", CHROME_UA)

    parsed = urlparse(url)
    base_url = urlunparse(parsed._replace(query="", fragment=""))
    qs_raw = parse_qs(parsed.query, keep_blank_values=True)
    query_params = {k: (v[0] if v else "") for k, v in qs_raw.items()}

    json_body = None
    if data_raw and data_raw.lstrip().startswith("{"):
        try:
            loaded = json.loads(data_raw)
            if isinstance(loaded, dict):
                json_body = loaded
        except Exception:
            pass

    url_param_names = {"url", "videourl", "hlsurl", "streamurl", "src", "path", "link", "mediaurl", "fileurl"}
    id_param_names = {"contentid", "videoid", "lessonid", "lectureid", "itemid", "assetid", "mediaid", "id"}

    target_location = ""
    target_key = ""
    target_type = ""

    for k, v in query_params.items():
        kl = re.sub(r"[^a-z]", "", k.lower())
        if str(v).startswith(("http://", "https://")) or kl in url_param_names:
            target_location, target_key, target_type = "query", k, "URL"
            break

    if not target_key and isinstance(json_body, dict):
        for k, v in json_body.items():
            kl = re.sub(r"[^a-z]", "", k.lower())
            if isinstance(v, str) and (v.startswith(("http://", "https://")) or kl in url_param_names):
                target_location, target_key, target_type = "json", k, "URL"
                break

    if not target_key:
        for k in query_params.keys():
            kl = re.sub(r"[^a-z]", "", k.lower())
            if kl in id_param_names:
                target_location, target_key, target_type = "query", k, "ID"
                break

    if not target_key and isinstance(json_body, dict):
        for k in json_body.keys():
            kl = re.sub(r"[^a-z]", "", k.lower())
            if kl in id_param_names:
                target_location, target_key, target_type = "json", k, "ID"
                break

    return {
        "method": method,
        "base_url": base_url,
        "headers": headers,
        "query_params": query_params,
        "json_body": json_body,
        "data_raw": data_raw,
        "target_location": target_location,
        "target_key": target_key,
        "target_type": target_type
    }


def extract_demo_stream_blueprint(stream_url: str) -> dict:
    u = (stream_url or "").strip()
    if not u.startswith(("http://", "https://")):
        return {}
    parsed = urlparse(u)
    path_parts = [p for p in parsed.path.split("/") if p]
    suffix = "master.m3u8"
    if path_parts:
        if len(path_parts) >= 2 and path_parts[-2].lower() in ("hls", "dash", "stream", "video", "vod"):
            suffix = f"{path_parts[-2]}/{path_parts[-1]}"
        else:
            suffix = path_parts[-1]

    query = parsed.query or ""
    has_query_token = bool(
        query and any(k in query.lower() for k in ("hdnts", "token", "signature", "policy", "expires", "key", "auth", "wmsauthsign"))
    )
    return {
        "scheme": parsed.scheme or "https",
        "host": parsed.netloc,
        "suffix": suffix,
        "query": query,
        "has_query_token": has_query_token
    }


def _extract_signed_url_from_json(sj, depth: int = 0) -> str:
    if depth > 6 or sj is None:
        return ""
    if isinstance(sj, dict):
        for key in ("url", "signedUrl", "hlsUrl", "videoUrl", "streamUrl", "playUrl", "manifestUrl", "playbackUrl", "file"):
            val = sj.get(key)
            if isinstance(val, str) and val.startswith("http") and not _is_image_or_static(val):
                return val
        for sub_key in ("data", "drmUrls", "result", "response", "video", "stream"):
            sub = sj.get(sub_key)
            if isinstance(sub, (dict, list)):
                found = _extract_signed_url_from_json(sub, depth + 1)
                if found:
                    return found
        for k, v in sj.items():
            if any(sk in str(k).lower() for sk in SKIP_IMAGE_KEYS):
                continue
            if isinstance(v, str) and v.startswith("http") and MEDIA_EXT_RE.search(v):
                return v
            if isinstance(v, (dict, list)):
                found = _extract_signed_url_from_json(v, depth + 1)
                if found:
                    return found
    elif isinstance(sj, list):
        for item in sj[:6]:
            found = _extract_signed_url_from_json(item, depth + 1)
            if found:
                return found
    return ""


async def _replay_demo_signer(spec: dict, candidate_url: str = "", item_id: str = ""):
    if not spec or not spec.get("base_url"):
        return "", 0, "Demo signer blueprint empty"

    method = spec.get("method", "GET")
    base_url = spec["base_url"]
    headers = dict(spec.get("headers") or {})
    qparams = dict(spec.get("query_params") or {})
    jbody = dict(spec["json_body"]) if isinstance(spec.get("json_body"), dict) else None
    t_loc = spec.get("target_location")
    t_key = spec.get("target_key")
    t_type = spec.get("target_type")

    if t_type == "URL" and candidate_url:
        if t_loc == "query" and t_key:
            qparams[t_key] = candidate_url
        elif t_loc == "json" and t_key and jbody is not None:
            jbody[t_key] = candidate_url
    elif t_type == "ID" and item_id:
        if t_loc == "query" and t_key:
            qparams[t_key] = str(item_id)
        elif t_loc == "json" and t_key and jbody is not None:
            orig_val = jbody.get(t_key)
            jbody[t_key] = int(item_id) if (isinstance(orig_val, int) and str(item_id).isdigit()) else str(item_id)
    elif candidate_url:
        qparams["url"] = candidate_url

    try:
        async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=14.0, verify=False) as hc:
            if method == "POST":
                if jbody is not None:
                    sr = await hc.post(base_url, params=qparams or None, json=jbody)
                else:
                    sr = await hc.post(base_url, params=qparams or None, content=spec.get("data_raw") or "")
            else:
                sr = await hc.get(base_url, params=qparams or None)

            body_snip = (sr.text or "").strip()[:180]
            if sr.status_code == 200:
                try:
                    sj = sr.json()
                    signed = _extract_signed_url_from_json(sj)
                    if signed:
                        return signed, 200, ""
                except Exception:
                    pass
                for um in RAW_URL_RE.finditer(_unescape_text(sr.text or "")):
                    cand = um.group(0).rstrip(".,;\"'")
                    if _is_candidate_video_url(cand):
                        return cand, 200, ""
                return "", 200, body_snip
            return "", sr.status_code, body_snip
    except Exception as e:
        return "", 0, str(e)[:100]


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
    cp_keys = {"orgId", "userId", "studentId", "tutorId", "role", "id"}
    for blob in (ls_json, ss_json):
        if not blob or not blob.strip():
            continue
        for jm in JWT_RE.finditer(blob):
            cand = jm.group(0)
            payload = _decode_jwt_payload(cand)
            if payload and (cp_keys.intersection(payload.keys())):
                return cand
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
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }
    if page_url:
        parsed = urlparse(page_url)
        if "classplusapp.com" in (parsed.netloc or "").lower():
            headers["Origin"] = "https://web.classplusapp.com"
            headers["Referer"] = "https://web.classplusapp.com/"
        elif parsed.scheme and parsed.netloc:
            headers["Referer"] = page_url
            headers["Origin"] = f"{parsed.scheme}://{parsed.netloc}"

    if custom_headers and isinstance(custom_headers, dict):
        for k, v in custom_headers.items():
            kl = str(k).strip().lower()
            if k and v is not None and kl not in ("if-none-match", "if-modified-since", "if-match", "if-unmodified-since"):
                headers[str(k)] = str(v)
    if cookie_str and cookie_str.strip():
        headers["Cookie"] = cookie_str.strip()
    if auth_header and auth_header.strip():
        headers["Authorization"] = auth_header.strip()
    if x_access_token and x_access_token.strip():
        headers["x-access-token"] = _clean_token_str(x_access_token)
    return headers


def _build_clean_signer_headers(x_access_token: str, custom_headers: dict = None, api_version_override: str = None):
    api_ver = api_version_override or "28"
    if not api_version_override and isinstance(custom_headers, dict):
        for k, v in custom_headers.items():
            if str(k).lower() == "api-version" and v:
                api_ver = str(v).strip()
                break
    headers = {
        "x-access-token": _clean_token_str(x_access_token),
        "api-version": api_ver,
        "region": "IN",
        "Accept": "application/json, text/plain, */*",
        "User-Agent": CHROME_UA,
        "Origin": "https://web.classplusapp.com",
        "Referer": "https://web.classplusapp.com/",
    }
    if isinstance(custom_headers, dict):
        for k, v in custom_headers.items():
            if str(k).lower() in ("device-id", "org-id", "x-org-id") and v:
                headers[str(k)] = str(v).strip()
    return headers


def _build_cdn_headers(referer_url: str = ""):
    headers = {
        "User-Agent": CHROME_UA,
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if referer_url:
        headers["Referer"] = referer_url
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


def _is_image_or_static(u: str) -> bool:
    low = urlparse(u).path.lower()
    return any(low.endswith(ext) for ext in (
        ".js", ".css", ".png", ".jpg", ".jpeg", ".svg", ".webp", ".ico",
        ".woff", ".woff2", ".gif", ".ttf", ".map", ".json", ".pdf"
    ))


def _is_candidate_video_url(u: str) -> str:
    if not u or _is_image_or_static(u):
        return ""
    low = u.lower()
    if "/v2/course/content/get" in low or ("/api/v" in low and not MEDIA_EXT_RE.search(u)):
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
    if len(name) >= 3 and name.lower() not in ("index", "master", "playlist", "manifest", "video", "stream", "embed", "get"):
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

        is_explicit_video_obj = (
            data.get("contentType") == 2
            or str(data.get("type", "")).lower() in ("video", "lecture", "recording", "stream")
        )

        for k, v in data.items():
            k_low = str(k).lower()
            k_norm = re.sub(r"[^a-z]", "", k_low)

            if any(sk in k_low for sk in SKIP_IMAGE_KEYS):
                continue

            if isinstance(v, str):
                s_val = _unescape_text(v).strip()
                if s_val.startswith(("http://", "https://", "//", "/")):
                    c_url = _clean_url(s_val, base_url)
                    kind = _is_candidate_video_url(c_url)
                    if kind:
                        add_item(c_url, local_title, f"{source_tag}_{kind}", base_u=base_url)
                    elif (k_norm in VIDEO_JSON_KEYS or (is_explicit_video_obj and k_norm == "url")) and c_url and not _is_image_or_static(c_url):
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


# =========================================================
# DEMO-DRIVEN & CLASSPLUS MULTI-PATH RESOLVER
# =========================================================

def _derive_manifest_candidates_from_thumb(thumb_url: str, demo_stream_bp: dict = None):
    if not thumb_url or not thumb_url.startswith(("http://", "https://")):
        return []
    clean_thumb = thumb_url.split("?")[0].strip()
    if not re.search(r"\.(png|jpg|jpeg|webp)$", clean_thumb, re.IGNORECASE):
        return []

    base_dir = re.sub(r"/[^/]+\.(png|jpg|jpeg|webp)$", "", clean_thumb, flags=re.IGNORECASE)
    if not base_dir or base_dir == clean_thumb:
        return []

    parsed = urlparse(base_dir)
    host = (parsed.netloc or "").lower()
    path = parsed.path.rstrip("/")
    folder_slug = path.split("/")[-1] if path else ""
    bare_slug = folder_slug[:-5] if folder_slug.endswith("_encn") else folder_slug

    candidates = []
    seen_c = set()

    def push(pname, u):
        if u and u not in seen_c:
            seen_c.add(u)
            candidates.append((pname, u))

    if demo_stream_bp:
        d_suffix = demo_stream_bp.get("suffix") or "master.m3u8"
        d_host = (demo_stream_bp.get("host") or "").lower()
        d_scheme = demo_stream_bp.get("scheme") or "https"
        push("demo_same_host", f"{base_dir}/{d_suffix}")
        if d_host and d_host != host:
            push("demo_cdn_host", f"{d_scheme}://{d_host}{path}/{d_suffix}")
            push("demo_cdn_proxy", f"{d_scheme}://{d_host}/{host}{path}/{d_suffix}")

    push("same_master", f"{base_dir}/master.m3u8")
    push("same_index", f"{base_dir}/index.m3u8")
    push("same_playlist", f"{base_dir}/playlist.m3u8")
    push("same_hls_master", f"{base_dir}/hls/master.m3u8")

    if folder_slug:
        push("slug_m3u8", f"{base_dir}/{folder_slug}.m3u8")
    if bare_slug and bare_slug != folder_slug:
        push("bare_slug_m3u8", f"{base_dir}/{bare_slug}.m3u8")

    if "akamai-cdn.classplusapp.com" in host:
        push("mediacdn_master", f"https://media-cdn.classplusapp.com{path}/master.m3u8")
        push("mediacdn_proxy", f"https://media-cdn.classplusapp.com/{host}{path}/master.m3u8")
        push("tencdn_master", f"https://tencdn.classplusapp.com{path}/master.m3u8")
    elif "media-cdn.classplusapp.com" in host:
        push("akamai_master", f"https://akamai-cdn.classplusapp.com{path}/master.m3u8")
        push("tencdn_master", f"https://tencdn.classplusapp.com{path}/master.m3u8")

    if base_dir.endswith("_encn"):
        no_enc = base_dir[:-5]
        push("noenc_master", f"{no_enc}/master.m3u8")
        push("noenc_index", f"{no_enc}/index.m3u8")

    return candidates


def _apply_pattern_to_thumb(thumb_url: str, pattern_name: str, demo_stream_bp: dict = None) -> str:
    for pname, cand_url in _derive_manifest_candidates_from_thumb(thumb_url, demo_stream_bp):
        if pname == pattern_name:
            return cand_url
    cands = _derive_manifest_candidates_from_thumb(thumb_url, demo_stream_bp)
    return cands[0][1] if cands else ""


async def _sign_via_clean_request(params: dict, x_access_token: str, custom_headers: dict = None):
    if not x_access_token:
        return "", 0, "x-access-token khali hai"

    attempts = [
        _build_clean_signer_headers(x_access_token, custom_headers),
        _build_clean_signer_headers(x_access_token, None, api_version_override="28"),
    ]
    last_code, last_err = 0, ""
    for hdrs in attempts:
        try:
            async with httpx.AsyncClient(headers=hdrs, follow_redirects=True, timeout=12.0, verify=False) as shc:
                sr = await shc.get(SIGNER_ENDPOINT, params=params)
                last_code = sr.status_code
                body_snip = (sr.text or "").strip()[:180]
                if sr.status_code == 200:
                    try:
                        sj = sr.json()
                        signed = _extract_signed_url_from_json(sj)
                        if signed:
                            return signed, 200, ""
                        last_err = body_snip
                        if "bad token" not in body_snip.lower():
                            return "", 200, last_err
                    except Exception:
                        return "", 200, f"Non-JSON: {body_snip}"
                else:
                    last_err = body_snip
                    if sr.status_code not in (401, 403):
                        return "", sr.status_code, last_err
        except Exception as e:
            last_err = str(e)[:100]
    return "", last_code, last_err


async def _verify_hls_playable(stream_url: str, referer_hint: str = "") -> tuple:
    last_code = 0
    ref_options = ["", referer_hint or "https://web.classplusapp.com/"]
    for ref in ref_options:
        try:
            async with httpx.AsyncClient(
                headers=_build_cdn_headers(referer_url=ref),
                follow_redirects=True,
                timeout=10.0,
                verify=False
            ) as cdn_hc:
                r = await cdn_hc.get(stream_url)
                last_code = r.status_code
                if r.status_code == 200:
                    head = (r.text or "")[:500]
                    ct = (r.headers.get("content-type") or "").lower()
                    if "#EXTM3U" in head or "mpegurl" in ct or "video" in ct or "dash+xml" in ct:
                        return True, 200, ref
        except Exception:
            pass
    return False, last_code, ""


async def _resolve_video_smart(
    v: dict,
    meta: dict,
    cached_recipe: dict,
    x_access_token: str,
    custom_headers: dict,
    demo_signer_spec: dict = None,
    demo_stream_bp: dict = None,
    log_diag: bool = False
):
    if v["raw_url"]:
        if any(k in v["raw_url"] for k in ("Signature=", "Policy=", "hdnts=", "token=")):
            return v["raw_url"], v["raw_url"], "DIRECT", "UNLOCKED (Direct Signed API URL)"
        if demo_signer_spec:
            signed, _, _ = await _replay_demo_signer(demo_signer_spec, candidate_url=v["raw_url"], item_id=v.get("item_id", ""))
            if signed:
                meta["signed_urls_resolved"] += 1
                return signed, v["raw_url"], "DEMO_SIGNER_URL", "UNLOCKED (API URL + Demo Signer)"
        signed, code, _ = await _sign_via_clean_request({"url": v["raw_url"]}, x_access_token, custom_headers)
        if signed:
            meta["signed_urls_resolved"] += 1
            return signed, v["raw_url"], "URL", "UNLOCKED (API URL + signed)"
        return v["raw_url"], v["raw_url"], "DIRECT", f"Direct API URL (Sign {code})"

    if v["is_drm"]:
        return "", "", "", "DRM Protected (Widevine encrypted)"

    mode = cached_recipe.get("mode")
    if mode == "DEMO_SIGNER_ID" and demo_signer_spec and v.get("item_id"):
        signed, code, err = await _replay_demo_signer(demo_signer_spec, item_id=v["item_id"])
        if signed:
            meta["signed_urls_resolved"] += 1
            return signed, str(v["item_id"]), "DEMO_SIGNER_ID", "UNLOCKED via Demo Signer (ID)"
        return "", "", "", f"Demo Signer ID fail ({code}: {err[:60]})"

    if mode == "DEMO_SIGNER_URL" and demo_signer_spec and v["thumb_url"]:
        cand_url = _apply_pattern_to_thumb(v["thumb_url"], cached_recipe["pattern"], demo_stream_bp)
        signed, code, err = await _replay_demo_signer(demo_signer_spec, candidate_url=cand_url, item_id=v.get("item_id", ""))
        if signed:
            meta["signed_urls_resolved"] += 1
            return signed, cand_url, "DEMO_SIGNER_URL", f"UNLOCKED via Demo Signer ({cached_recipe['pattern']})"
        return "", "", "", f"Demo Signer fail ({code}: {err[:60]})"

    if mode == "DEMO_WILDCARD" and demo_stream_bp and v["thumb_url"]:
        cand_url = _apply_pattern_to_thumb(v["thumb_url"], cached_recipe["pattern"], demo_stream_bp)
        cloned = f"{cand_url}?{demo_stream_bp['query']}"
        return cloned, cloned, "DIRECT", f"UNLOCKED via Demo Wildcard Token ({cached_recipe['pattern']})"

    if mode == "THUMB_PATTERN" and v["thumb_url"]:
        cand_url = _apply_pattern_to_thumb(v["thumb_url"], cached_recipe["pattern"], demo_stream_bp)
        if not cand_url:
            return "", "", "", "Thumbnail parse fail"
        if cached_recipe.get("direct"):
            return cand_url, cand_url, "DIRECT", f"UNLOCKED via Thumbnail ({cached_recipe['pattern']} direct)"
        signed, code, err = await _sign_via_clean_request({"url": cand_url}, x_access_token, custom_headers)
        if signed:
            meta["signed_urls_resolved"] += 1
            return signed, cand_url, "URL", f"UNLOCKED via Thumbnail ({cached_recipe['pattern']} + signed)"
        return "", "", "", f"Sign fail ({code}: {err[:70]})"

    diag_notes = []
    candidates = _derive_manifest_candidates_from_thumb(v["thumb_url"], demo_stream_bp)

    if demo_signer_spec and demo_signer_spec.get("target_type") == "ID" and v.get("item_id"):
        signed, code, err = await _replay_demo_signer(demo_signer_spec, item_id=v["item_id"])
        if signed:
            ok, vcode, _ = await _verify_hls_playable(signed)
            if log_diag and len(meta["sniffed_apis"]) < 40:
                meta["sniffed_apis"].append(f"[DEMO-SIGN-ID {code} | CDN {vcode}] id={v['item_id']} -> {signed[:85]}")
            if ok:
                cached_recipe["mode"] = "DEMO_SIGNER_ID"
                meta["signed_urls_resolved"] += 1
                return signed, str(v["item_id"]), "DEMO_SIGNER_ID", "UNLOCKED via Demo Signer (ID + CDN 200)"
            diag_notes.append(f"DemoID:CDN={vcode}")
        else:
            if log_diag and len(meta["sniffed_apis"]) < 40:
                meta["sniffed_apis"].append(f"[DEMO-SIGN-ID {code}] id={v['item_id']} -> {err[:95]}")
            diag_notes.append(f"DemoID:{code}")

    if demo_signer_spec and candidates:
        for pname, cand_url in candidates[:6]:
            signed, code, err = await _replay_demo_signer(demo_signer_spec, candidate_url=cand_url, item_id=v.get("item_id", ""))
            if signed:
                ok, vcode, _ = await _verify_hls_playable(signed)
                if log_diag and len(meta["sniffed_apis"]) < 40:
                    meta["sniffed_apis"].append(f"[DEMO-SIGN {code} | CDN {vcode}] {pname} -> {signed[:85]}")
                if ok:
                    cached_recipe["mode"] = "DEMO_SIGNER_URL"
                    cached_recipe["pattern"] = pname
                    meta["signed_urls_resolved"] += 1
                    return signed, cand_url, "DEMO_SIGNER_URL", f"UNLOCKED via Demo Signer ({pname} + CDN 200)"
                diag_notes.append(f"DemoSign({pname}):CDN={vcode}")
            else:
                if log_diag and len(meta["sniffed_apis"]) < 40:
                    meta["sniffed_apis"].append(f"[DEMO-SIGN {code}] {pname} -> {err[:95]}")
                if "bad token" in (err or "").lower() or code in (401, 403):
                    diag_notes.append(f"DemoSigner rejected ({code}: {err[:45]})")
                    break

    if demo_stream_bp and demo_stream_bp.get("has_query_token") and candidates:
        for pname, cand_url in candidates[:5]:
            cloned = f"{cand_url}?{demo_stream_bp['query']}"
            ok, vcode, _ = await _verify_hls_playable(cloned)
            if log_diag and len(meta["sniffed_apis"]) < 40:
                meta["sniffed_apis"].append(f"[DEMO-TOKEN-CLONE | CDN {vcode}] {pname}")
            if ok:
                cached_recipe["mode"] = "DEMO_WILDCARD"
                cached_recipe["pattern"] = pname
                meta["signed_urls_resolved"] += 1
                return cloned, cloned, "DIRECT", f"UNLOCKED via Demo Wildcard Token ({pname} CDN 200)"

    bad_token_hit = False
    for pname, cand_url in candidates:
        if not bad_token_hit and x_access_token:
            signed, code, err = await _sign_via_clean_request({"url": cand_url}, x_access_token, custom_headers)
            if signed:
                ok, vcode, _ = await _verify_hls_playable(signed)
                if log_diag and len(meta["sniffed_apis"]) < 40:
                    meta["sniffed_apis"].append(f"[SIGN 200 | CDN {vcode}] {pname} -> {signed[:85]}")
                if ok:
                    cached_recipe["mode"] = "THUMB_PATTERN"
                    cached_recipe["pattern"] = pname
                    cached_recipe["direct"] = False
                    meta["signed_urls_resolved"] += 1
                    return signed, cand_url, "URL", f"UNLOCKED via {pname} (CDN 200)"
                diag_notes.append(f"{pname}:CDN={vcode}")
            else:
                if log_diag and len(meta["sniffed_apis"]) < 40:
                    meta["sniffed_apis"].append(f"[SIGN {code}] {pname} -> {err[:95]}")
                if "bad token" in (err or "").lower():
                    bad_token_hit = True
                    diag_notes.append("Signer ne token reject kiya (Server-side enrollment check)")
                else:
                    diag_notes.append(f"{pname}:{code}")

        if pname in ("demo_same_host", "same_master", "same_index", "mediacdn_master"):
            ok_d, _, _ = await _verify_hls_playable(cand_url)
            if ok_d:
                cached_recipe["mode"] = "THUMB_PATTERN"
                cached_recipe["pattern"] = pname
                cached_recipe["direct"] = True
                return cand_url, cand_url, "DIRECT", f"UNLOCKED via {pname} (Direct 200)"

        if bad_token_hit and pname in ("same_playlist", "same_index"):
            break

    summary_err = " | ".join(diag_notes[:3]) or "Server ne video URL lock rakha hai"
    return "", "", "", f"LOCKED ({summary_err})"


async def _parse_classplus_course_content(
    j_obj: dict,
    folder_prefix: str,
    cur_url: str,
    add_item,
    meta: dict,
    cached_recipe: dict,
    x_access_token: str,
    custom_headers: dict,
    demo_signer_spec: dict = None,
    demo_stream_bp: dict = None
):
    data_node = j_obj.get("data") if isinstance(j_obj, dict) else None
    items = None
    if isinstance(data_node, dict) and isinstance(data_node.get("courseContent"), list):
        items = data_node.get("courseContent")
    elif isinstance(j_obj, dict) and isinstance(j_obj.get("courseContent"), list):
        items = j_obj.get("courseContent")

    if not items:
        return []

    qs = parse_qs(urlparse(cur_url).query)
    course_id = (qs.get("courseId") or [""])[0]

    subfolders = []
    videos_to_resolve = []

    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        ctype = item.get("contentType")
        name = str(item.get("name") or item.get("title") or "Untitled").strip()
        full_name = f"{folder_prefix} / {name}".strip(" /") if folder_prefix else name
        item_id = item.get("id")
        is_locked = bool(item.get("isLocked") in (1, True, "1", "true"))

        if ctype == 1 and item_id is not None:
            subfolders.append((str(item_id), name))
            if len(meta["course_items"]) < 150:
                meta["course_items"].append({
                    "type": "FOLDER",
                    "name": full_name,
                    "locked": is_locked,
                    "status": f"Folder ID {item_id}"
                })
            continue

        raw_url = str(item.get("url") or "").strip()
        if not raw_url and isinstance(item.get("resources"), dict):
            raw_url = str(item["resources"].get("url") or "").strip()
        if not raw_url and isinstance(item.get("drmUrls"), dict):
            raw_url = str(item["drmUrls"].get("manifestUrl") or "").strip()

        thumb_url = str(item.get("thumbnailUrl") or item.get("thumbnail") or "").strip()
        is_drm = bool(item.get("drmProtected") in (1, True, "1", "true"))

        if ctype == 2 or (raw_url and not _is_image_or_static(raw_url)):
            videos_to_resolve.append({
                "idx": idx,
                "item_id": str(item_id) if item_id is not None else "",
                "course_id": course_id,
                "name": full_name,
                "raw_url": raw_url if (raw_url and not _is_image_or_static(raw_url)) else "",
                "thumb_url": thumb_url,
                "is_locked": is_locked,
                "is_drm": is_drm
            })
        elif ctype == 3:
            if len(meta["course_items"]) < 150:
                meta["course_items"].append({
                    "type": "DOC/PDF",
                    "name": full_name,
                    "locked": is_locked,
                    "status": "Document/PDF"
                })

    if not videos_to_resolve:
        return subfolders

    if not cached_recipe.get("mode") and not cached_recipe.get("failed_discovery"):
        for v in videos_to_resolve:
            if not v["raw_url"] and not v["is_drm"] and (v["thumb_url"] or v["item_id"]):
                res = await _resolve_video_smart(
                    v, meta, cached_recipe, x_access_token, custom_headers,
                    demo_signer_spec=demo_signer_spec, demo_stream_bp=demo_stream_bp, log_diag=True
                )
                v["_pre_resolved"] = res
                if not res[0]:
                    cached_recipe["failed_discovery"] = res[3]
                break

    sem = asyncio.Semaphore(6)

    async def resolve_one(v):
        if "_pre_resolved" in v:
            return v, v["_pre_resolved"]
        async with sem:
            if v["raw_url"] or cached_recipe.get("mode"):
                return v, await _resolve_video_smart(
                    v, meta, cached_recipe, x_access_token, custom_headers,
                    demo_signer_spec=demo_signer_spec, demo_stream_bp=demo_stream_bp, log_diag=False
                )
            return v, ("", "", "", cached_recipe.get("failed_discovery") or "SERVER LOCKED")

    resolved_list = await asyncio.gather(*(resolve_one(v) for v in videos_to_resolve))

    for v, (playable_url, raw_ref, sign_mode, status_note) in resolved_list:
        if playable_url:
            add_item(
                playable_url,
                v["name"],
                "demo_cloned_stream" if sign_mode.startswith("DEMO_") else ("classplus_stream" if not v["raw_url"] else "classplus_video"),
                base_u=cur_url,
                extra_fields={
                    "raw_url": raw_ref,
                    "sign_mode": sign_mode,
                    "item_id": v.get("item_id", ""),
                    "course_id": v.get("course_id", "")
                }
            )
            if len(meta["course_items"]) < 150:
                meta["course_items"].append({
                    "type": "VIDEO",
                    "name": v["name"],
                    "locked": False,
                    "status": status_note
                })
        else:
            meta["server_locked_videos"] += 1
            if len(meta["course_items"]) < 150:
                meta["course_items"].append({
                    "type": "VIDEO",
                    "name": v["name"],
                    "locked": True,
                    "status": status_note
                })

    return subfolders


def _extract_subfolders_from_json(data, out_list: list, depth: int = 0):
    if depth > 10 or data is None:
        return
    if isinstance(data, dict):
        is_folder = (
            data.get("contentType") == 1
            or data.get("isFolder") is True
            or str(data.get("type", "")).lower() in ("folder", "section", "module", "chapter", "subject", "topic")
        )
        fid = data.get("id") or data.get("folderId") or data.get("_id") or data.get("chapterId") or data.get("sectionId")
        fname = data.get("name") or data.get("title") or ""
        if is_folder and fid is not None:
            out_list.append((str(fid), str(fname).strip()))
        for v in data.values():
            if isinstance(v, (dict, list)):
                _extract_subfolders_from_json(v, out_list, depth + 1)
    elif isinstance(data, list):
        for item in data:
            _extract_subfolders_from_json(item, out_list, depth + 1)


def _detect_folder_param_key(url: str) -> str:
    qs = parse_qs(urlparse(url).query, keep_blank_values=True)
    for k in FOLDER_PARAM_CANDIDATES:
        if k in qs:
            return k
    return "folderId"


def _replace_query_param(url: str, key: str, value: str) -> str:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    qs[key] = [value]
    new_query = urlencode(qs, doseq=True)
    return urlunparse(parsed._replace(query=new_query))


async def _crawl_api_with_subfolders(
    hc: httpx.AsyncClient,
    start_api_url: str,
    add_item,
    meta: dict,
    x_access_token: str,
    custom_headers: dict,
    crawl_folders: bool = True,
    demo_signer_spec: dict = None,
    demo_stream_bp: dict = None
):
    visited_urls = set()
    queue = deque([(start_api_url, "")])
    max_calls = 40 if crawl_folders else 1
    calls = 0
    cached_recipe = {}
    folder_param_key = _detect_folder_param_key(start_api_url)

    while queue and calls < max_calls:
        cur_url, folder_prefix = queue.popleft()
        if cur_url in visited_urls:
            continue
        visited_urls.add(cur_url)
        calls += 1

        try:
            r = await hc.get(cur_url, timeout=18.0)
            meta["apis_probed"] += 1
            if len(meta["sniffed_apis"]) < 40:
                meta["sniffed_apis"].append(f"[{r.status_code}] {cur_url[:140]}")
            if r.status_code != 200:
                continue

            txt = r.text or ""
            if not meta["raw_json_sample"] and txt.strip():
                meta["raw_json_sample"] = txt[:2800]

            if txt.lstrip().startswith(("{", "[")):
                j = json.loads(txt)

                cp_folders = await _parse_classplus_course_content(
                    j, folder_prefix, cur_url, add_item, meta, cached_recipe,
                    x_access_token, custom_headers,
                    demo_signer_spec=demo_signer_spec, demo_stream_bp=demo_stream_bp
                )

                if not cp_folders and not meta["course_items"]:
                    _walk_json_for_videos(j, add_item, cur_url, "custom_api", inherited_title=folder_prefix)

                if crawl_folders:
                    subfolders = cp_folders if cp_folders else []
                    if not subfolders:
                        _extract_subfolders_from_json(j, subfolders)

                    for fid, fname in subfolders:
                        next_url = _replace_query_param(start_api_url, folder_param_key, fid)
                        if next_url not in visited_urls:
                            label = f"{folder_prefix} / {fname}".strip(" /") if fname else folder_prefix
                            queue.append((next_url, label))
                            meta["folders_crawled"] += 1
            else:
                _scan_raw_text_block(txt, add_item, cur_url, "custom_api")
        except Exception as e:
            if len(meta["sniffed_apis"]) < 40:
                meta["sniffed_apis"].append(f"[ERR] {cur_url[:100]} -> {str(e)[:50]}")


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
            if len(meta["sniffed_apis"]) < 40:
                meta["sniffed_apis"].append(f"[{ar.status_code}] {api_u[:140]}")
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
        meta["browser_note"] = "Playwright installed nahi hai (Direct API / JS Sniffer mode chala)."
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

            init_lines = []
            if local_storage_json and local_storage_json.strip():
                try:
                    ls_dict = json.loads(local_storage_json.strip())
                    if isinstance(ls_dict, dict):
                        for k, v in ls_dict.items():
                            val_s = v if isinstance(v, str) else json.dumps(v)
                            init_lines.append(f"try {{ window.localStorage.setItem({json.dumps(str(k))}, {json.dumps(val_s)}); }} catch(e) {{}}")
                        meta["login_note"] = f"LocalStorage ({len(ls_dict)} keys) injected."
                except Exception:
                    pass

            if session_storage_json and session_storage_json.strip():
                try:
                    ss_dict = json.loads(session_storage_json.strip())
                    if isinstance(ss_dict, dict):
                        for k, v in ss_dict.items():
                            val_s = v if isinstance(v, str) else json.dumps(v)
                            init_lines.append(f"try {{ window.sessionStorage.setItem({json.dumps(str(k))}, {json.dumps(val_s)}); }} catch(e) {{}}")
                except Exception:
                    pass

            if init_lines:
                await context.add_init_script("\n".join(init_lines))

            if cookie_str:
                parsed = urlparse(page_url)
                c_list = []
                for pair in cookie_str.split(";"):
                    if "=" in pair:
                        k, v = pair.split("=", 1)
                        k = k.strip()
                        if k:
                            c_list.append({"name": k, "value": v.strip(), "domain": parsed.hostname, "path": "/"})
                if c_list:
                    try:
                        await context.add_cookies(c_list)
                    except Exception:
                        pass

            page = await context.new_page()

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
                        sub_el = page.locator('button[type="submit"], input[type="submit"], button:has-text("Login"), button:has-text("Sign in")').first
                        if await sub_el.count() > 0:
                            await sub_el.click()
                        else:
                            await pass_el.press("Enter")
                        await asyncio.sleep(4.0)
                except Exception as le:
                    meta["login_note"] = f"Auto-Login warning: {str(le)[:80]}"

            def on_request(req):
                u = req.url
                kind = _is_candidate_video_url(u)
                if kind:
                    add_item(u, "", f"browser_req_{kind}", base_u=page_url)

            page.on("request", on_request)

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
                    if len(meta["sniffed_apis"]) < 40:
                        meta["sniffed_apis"].append(f"[{resp.status}] {u[:140]}")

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
                                    await route.fulfill(response=resp, body=json.dumps(patched_obj).encode("utf-8"))
                                    return
                        except Exception:
                            _scan_raw_text_block(body_txt, add_item, u, "browser_xhr")
                    await route.fulfill(response=resp, body=body_bytes)
                except Exception:
                    try:
                        await route.continue_()
                    except Exception:
                        pass

            await page.route("**/*", handle_route)
            try:
                await page.goto(page_url, wait_until="networkidle", timeout=35000)
            except Exception:
                await asyncio.sleep(3.0)

            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await asyncio.sleep(2.0)

            if auto_click_videos:
                click_sel = '[data-video], [data-lesson], [data-lecture], [class*="lesson" i], [class*="lecture" i], [class*="folder" i]'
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
                            await asyncio.sleep(0.7)
                            await page.keyboard.press("Escape")
                        except Exception:
                            pass
                    meta["auto_clicks"] = clicked
                except Exception:
                    pass

            rendered_html = await page.content()
            _scan_raw_text_block(rendered_html, add_item, page_url, "browser_dom")
            meta["lock_flags_patched"] = patched_counter[0]
            meta["browser_note"] = f"Headless Browser OK! Locks patched: {patched_counter[0]}"
    except Exception as e:
        meta["browser_note"] = f"Headless Browser skip: {str(e)[:120]}"
    finally:
        if browser:
            try:
                await browser.close()
            except Exception:
                pass


def _extract_ytdlp_info(page_url: str, headers: dict):
    low = page_url.lower()
    if any(k in low for k in ("api.classplusapp.com", "/v2/course/", "/api/", ".json")):
        return []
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
                    if v_url and _is_candidate_video_url(v_url):
                        found.append({
                            "title": entry.get("title") or f"Video #{idx}",
                            "url": v_url,
                            "source_type": "ytdlp_playlist"
                        })
            else:
                v_url = info.get("url") or ""
                ext = str(info.get("ext") or "").lower()
                if v_url and (ext in ("mp4", "m3u8", "webm", "mkv", "mov") or _is_candidate_video_url(v_url)):
                    found.append({
                        "title": info.get("title") or "Video #1",
                        "url": info.get("webpage_url") or v_url,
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
    auto_click_videos: bool = True,
    demo_signer_curl: str = "",
    demo_stream_url: str = ""
):
    custom_headers = _parse_custom_headers_json(custom_headers_json)
    auto_jwt_note = ""

    x_access_token = _clean_token_str(x_access_token)
    if not x_access_token:
        detected_jwt = _auto_find_jwt_token(local_storage_json, session_storage_json)
        if detected_jwt:
            x_access_token = detected_jwt
            auto_jwt_note = "Storage se JWT auto-extract hua."

    demo_signer_spec = parse_demo_signer_curl(demo_signer_curl) if demo_signer_curl else {}
    demo_stream_bp = extract_demo_stream_blueprint(demo_stream_url) if demo_stream_url else {}

    if not x_access_token and demo_signer_spec:
        for hk, hv in (demo_signer_spec.get("headers") or {}).items():
            if hk.lower() == "x-access-token" and hv:
                x_access_token = _clean_token_str(hv)
                break

    x_access_token, _, _, token_diag = _inspect_jwt_token(x_access_token)

    diag_init = [token_diag]
    demo_notes = []
    if demo_signer_spec:
        note = f"Demo Signer Ready: {demo_signer_spec['method']} {demo_signer_spec['base_url']} (param={demo_signer_spec['target_key'] or 'auto'}:{demo_signer_spec['target_type'] or 'URL'})"
        diag_init.append(f"[DEMO BLUEPRINT] {note}")
        demo_notes.append("Demo Signer ON")
    if demo_stream_bp:
        note = f"Demo Stream Pattern: host={demo_stream_bp['host']}, suffix={demo_stream_bp['suffix']}, token={'YES' if demo_stream_bp['has_query_token'] else 'NO'}"
        diag_init.append(f"[DEMO STREAM] {note}")
        demo_notes.append("Demo Stream ON")

    headers = _build_headers(page_url, cookie_str, auth_header, x_access_token, custom_headers)
    seen = set()
    results = []
    meta = {
        "js_bundles_scanned": 0,
        "apis_probed": 0,
        "folders_crawled": 0,
        "signed_urls_resolved": 0,
        "server_locked_videos": 0,
        "browser_used": False,
        "browser_api_hits": 0,
        "lock_flags_patched": 0,
        "auto_clicks": 0,
        "token_active": bool(x_access_token),
        "demo_note": ", ".join(demo_notes),
        "login_note": auto_jwt_note,
        "browser_note": "",
        "sniffed_apis": diag_init,
        "course_items": [],
        "raw_json_sample": ""
    }

    def add_item(url_raw: str, title: str, source_type: str, base_u: str = page_url, extra_fields: dict = None):
        clean = _clean_url(url_raw, base_u)
        if not clean or clean in seen or _is_image_or_static(clean):
            return
        seen.add(clean)
        entry = {
            "order": len(results) + 1,
            "title": (title or "").strip() or _guess_title_from_url(clean, f"Video #{len(results) + 1}"),
            "url": clean,
            "source_type": source_type
        }
        if extra_fields:
            entry.update(extra_fields)
        results.append(entry)

    page_title = ""
    iframes_to_probe = []
    crawled_primary_api = False

    try:
        async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=25.0, verify=False) as hc:
            if extra_api_url and extra_api_url.startswith(("http://", "https://")):
                await _crawl_api_with_subfolders(
                    hc, extra_api_url, add_item, meta, x_access_token, custom_headers,
                    crawl_folders=crawl_folders,
                    demo_signer_spec=demo_signer_spec, demo_stream_bp=demo_stream_bp
                )
                if extra_api_url.strip() == page_url.strip():
                    crawled_primary_api = True

            if not crawled_primary_api:
                res = await hc.get(page_url)
                ct = (res.headers.get("content-type") or "").lower()
                raw_text = res.text or ""

                if "json" in ct or raw_text.lstrip().startswith(("{", "[")):
                    await _crawl_api_with_subfolders(
                        hc, page_url, add_item, meta, x_access_token, custom_headers,
                        crawl_folders=crawl_folders,
                        demo_signer_spec=demo_signer_spec, demo_stream_bp=demo_stream_bp
                    )
                    crawled_primary_api = True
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

    is_direct_api_url = "api.classplusapp.com" in page_url.lower() or crawled_primary_api
    if use_browser and not is_direct_api_url:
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

    if not is_direct_api_url:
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
        self.skipped_videos = []
        self.pending_videos = []
        self.target_channel = ""
        self.page_url = ""
        self.cookie_str = ""
        self.auth_header = ""
        self.x_access_token = ""
        self.custom_headers = {}
        self.demo_signer_spec = {}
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

    async def _get_fresh_download_url(self, video_item: dict) -> str:
        raw_ref = (video_item.get("raw_url") or "").strip()
        sign_mode = (video_item.get("sign_mode") or "").strip()

        if sign_mode == "DEMO_SIGNER_URL" and self.demo_signer_spec and raw_ref:
            signed, _, _ = await _replay_demo_signer(self.demo_signer_spec, candidate_url=raw_ref, item_id=video_item.get("item_id", ""))
            if signed:
                return signed

        if sign_mode == "DEMO_SIGNER_ID" and self.demo_signer_spec and raw_ref:
            signed, _, _ = await _replay_demo_signer(self.demo_signer_spec, item_id=raw_ref)
            if signed:
                return signed

        if raw_ref and sign_mode == "URL" and self.x_access_token:
            try:
                signed, _, _ = await _sign_via_clean_request({"url": raw_ref}, self.x_access_token, self.custom_headers)
                if signed:
                    return signed
            except Exception:
                pass

        return video_item["url"]

    def _download_sync(self, order: int, download_url: str, headers: dict):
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

        base_opts = {
            "outtmpl": out_tmpl,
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
            base_opts["ffmpeg_location"] = ffmpeg_exe

        last_err = None
        for fmt in ("bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best", "best"):
            try:
                opts = dict(base_opts)
                opts["format"] = fmt
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(download_url, download=True)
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
                last_err = ydl_err

        if MEDIA_EXT_RE.search(download_url) and ".m3u8" not in download_url.lower() and ".mpd" not in download_url.lower():
            raw_path = os.path.join(WEB_WORK_DIR, f"web_{order}.mp4")
            with httpx.stream("GET", download_url, headers=headers, follow_redirects=True, timeout=60.0, verify=False) as r:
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

        matches = [p for p in glob.glob(os.path.join(WEB_WORK_DIR, f"web_{order}.*")) if not p.endswith(".part")]
        if matches:
            return matches[0]
        if last_err:
            raise last_err
        raise RuntimeError("Download complete par file nahi mili.")

    def _cleanup_order_files(self, order: int):
        for p in glob.glob(os.path.join(WEB_WORK_DIR, f"web_{order}.*")):
            try:
                os.remove(p)
            except Exception:
                pass

    def _purge_skipped_from_queues(self):
        skipped_orders = {s["order"] for s in self.skipped_videos}
        if not skipped_orders:
            return
        self.failed_queue = [x for x in self.failed_queue if x["video"]["order"] not in skipped_orders]
        self.pending_videos = [v for v in self.pending_videos if v["order"] not in skipped_orders]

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
                return {"ok": False, "message": "Pehle Deep Scan ya Bulk Import se kam se kam 1 video select karein."}

            self.target_channel = target
            self.page_url = (config.get("page_url") or "").strip()
            self.cookie_str = (config.get("cookie_str") or "").strip()
            self.auth_header = (config.get("auth_header") or "").strip()
            self.x_access_token = _clean_token_str(config.get("x_access_token") or "")
            self.custom_headers = _parse_custom_headers_json(config.get("custom_headers_json") or "")
            self.demo_signer_spec = parse_demo_signer_curl(config.get("demo_signer_curl") or "")
            self.delay_sec = max(1, int(config.get("delay_sec", 3)))
            self.strict_order = bool(config.get("strict_order", True))
            self.pending_videos = list(videos)
            self.failed_queue = []
            self.skipped_videos = []
            self.total_videos = len(videos)
            self.uploaded_count = 0
        else:
            # Skipped videos kabhi Retry Failed / Resume mein wapas nahi aayenge
            self._purge_skipped_from_queues()
            if not self.pending_videos and not self.failed_queue:
                return {"ok": False, "message": "Resume karne ke liye koi pending ya failed video nahi hai (skipped videos retry nahi hote)."}

        self.stop_flag = False
        self.status = "running"
        self.task = asyncio.create_task(self._worker())
        return {"ok": True, "message": f"Web-to-Telegram Upload start ho gaya ({len(self.failed_queue) + len(self.pending_videos)} videos queue mein)!"}

    async def skip_failed(self, order: int = None, auto_resume: bool = False):
        if not self.failed_queue:
            return {"ok": False, "message": "Skip karne ke liye koi failed video nahi hai."}

        self.failed_queue.sort(key=lambda x: x["video"]["order"])
        target_idx = 0
        if order is not None:
            target_idx = next(
                (i for i, x in enumerate(self.failed_queue) if x["video"]["order"] == order),
                -1
            )
            if target_idx == -1:
                return {"ok": False, "message": f"Video #{order} failed list mein nahi mila."}

        removed = self.failed_queue.pop(target_idx)
        vid = removed["video"]
        v_order = vid["order"]
        v_title = vid.get("title") or f"Video #{v_order}"

        if not any(s["order"] == v_order for s in self.skipped_videos):
            self.skipped_videos.append({
                "order": v_order,
                "title": v_title,
                "error": removed.get("error", "")
            })

        self._purge_skipped_from_queues()
        self._cleanup_order_files(v_order)
        self.log(f"[#{v_order}] PERMANENTLY SKIPPED: {v_title[:55]} (Retry Failed mein nahi aayega)")

        if auto_resume and not self.is_running():
            if self.failed_queue or self.pending_videos:
                self.stop_flag = False
                self.status = "running"
                self.task = asyncio.create_task(self._worker())
                return {
                    "ok": True,
                    "message": f"Video #{v_order} permanently skip ho gaya! Agle video se upload resume ho gaya hai."
                }
            self.status = "completed"
            self.current = {"order": None, "title": "All Done", "phase": "completed", "percent": 100.0}
            return {
                "ok": True,
                "message": f"Video #{v_order} skip ho gaya. Saare baaki videos complete ho chuke hain!"
            }

        if not self.is_running():
            if not self.failed_queue and not self.pending_videos:
                self.status = "completed"
                self.current = {"order": None, "title": "All Done", "phase": "completed", "percent": 100.0}
            elif not self.failed_queue:
                self.status = "paused"
                self.current = {"order": None, "title": f"Skipped #{v_order}", "phase": "paused", "percent": 0.0}

        return {
            "ok": True,
            "message": f"Video #{v_order} permanently skip ho gaya (ab Retry Failed mein nahi aayega). Aage badhne ke liye 'Retry Failed / Resume' dabayein."
        }

    async def pause(self):
        self.stop_flag = True
        self.status = "paused"
        self.log("User ne Web Uploader pause kar diya.")
        return {"ok": True, "message": "Pause signal bhej diya gaya."}

    async def _process_one(self, active_client, dst_entity, video_item: dict):
        order = video_item["order"]
        title = video_item.get("title") or f"Video #{order}"

        self._cleanup_order_files(order)
        file_path = None
        try:
            self.current = {"order": order, "title": title[:60], "phase": "signing & downloading", "percent": 0.0}
            fresh_url = await self._get_fresh_download_url(video_item)

            if "classplusapp.com" in fresh_url.lower() or "cloudfront.net" in fresh_url.lower() or "akamaized.net" in fresh_url.lower():
                dl_headers = _build_cdn_headers(referer_url="")
            else:
                dl_headers = _build_headers(
                    self.page_url or fresh_url,
                    self.cookie_str,
                    self.auth_header,
                    self.x_access_token,
                    self.custom_headers
                )

            self.log(f"[#{order}] Download shuru: {title[:50]}")
            file_path = await asyncio.to_thread(self._download_sync, order, fresh_url, dl_headers)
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
                    uploaded = await active_client.upload_file(file_path, part_size_kb=512, progress_callback=ul_cb)
                    caption = f"Index: {order:03d}\nTitle: {title}"
                    await active_client.send_file(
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
            try:
                from sim_guard import get_safe_uploader_and_entity
                active_client, dst_entity, mode_tag = await get_safe_uploader_and_entity(self.target_channel)
                self.log(f"Target connected ({mode_tag}): {getattr(dst_entity, 'title', self.target_channel)}")
            except ImportError:
                active_client = _tg_client
                dst_entity = await self._resolve_target(self.target_channel)
                self.log(f"Target connected (USER_SESSION): {getattr(dst_entity, 'title', self.target_channel)}")
        except Exception as e:
            self.status = "paused_on_error"
            self.log(f"Target Channel connect error: {e}")
            return

        self._purge_skipped_from_queues()
        self.failed_queue.sort(key=lambda x: x["video"]["order"])
        while self.failed_queue and not self.stop_flag:
            f_item = self.failed_queue[0]
            ok, err = await self._process_one(active_client, dst_entity, f_item["video"])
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
            ok, err = await self._process_one(active_client, dst_entity, v)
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
                    self.log(f"STRICT STOP: Video #{v['order']} fail hua. Pehle ise poora karein ya Skip dabayein.")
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
            "skipped_count": len(self.skipped_videos),
            "skipped_videos": self.skipped_videos[-50:],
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
        auto_click_videos=bool(body.get("auto_click_videos", True)),
        demo_signer_curl=(body.get("demo_signer_curl") or "").strip(),
        demo_stream_url=(body.get("demo_stream_url") or "").strip()
    )


@router.post("/web/start")
async def web_start_endpoint(request: Request, _: bool = Depends(verify_admin)):
    body = await request.json()
    return await web_uploader.start(body)


@router.post("/web/skip")
async def web_skip_endpoint(request: Request, _: bool = Depends(verify_admin)):
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    order = body.get("order")
    if order is not None:
        order = int(order)
    auto_resume = bool(body.get("auto_resume", False))
    return await web_uploader.skip_failed(order=order, auto_resume=auto_resume)


@router.post("/web/pause")
async def web_pause_endpoint(_: bool = Depends(verify_admin)):
    return await web_uploader.pause()


@router.get("/web/status")
async def web_status_endpoint(_: bool = Depends(verify_admin)):
    return web_uploader.get_status()

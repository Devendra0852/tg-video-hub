import os
import re
import time
import asyncio
import datetime
import httpx
import psutil
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request, Query, Header, Depends
from fastapi.responses import HTMLResponse, StreamingResponse, RedirectResponse
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.utils import get_peer_id
from telethon.errors import FileReferenceExpiredError

from state_store import store
from copier_engine import copier
from custom_features import router as custom_router, init_custom_features
from sim_guard import router as sim_guard_router, init_sim_guard

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
TG_SESSION = os.environ["TG_SESSION"]
ADMIN_PASS = os.environ.get("ADMIN_PASS", "admin123")

client = TelegramClient(StringSession(TG_SESSION), API_ID, API_HASH)

START_TIME = time.time()
MSG_CACHE = {}
CACHE_TTL = 1800
IST_OFFSET = datetime.timedelta(hours=5, minutes=30)

PING_STATS = {
    "last_ping_time": "Not pinged yet",
    "last_status": "Waiting",
    "ping_count": 0,
    "target_url": ""
}
ping_bg_task = None


async def do_self_ping():
    settings = store.data["settings"]
    app_url = (settings.get("app_url") or os.environ.get("RENDER_EXTERNAL_URL", "")).strip()
    if not app_url:
        PING_STATS["last_status"] = "App URL set nahi hai (Admin Settings mein daalein)"
        return PING_STATS

    health_url = f"{app_url.rstrip('/')}/health"
    PING_STATS["target_url"] = health_url
    try:
        async with httpx.AsyncClient(timeout=15.0) as hc:
            res = await hc.get(health_url)
            PING_STATS["ping_count"] += 1
            PING_STATS["last_ping_time"] = (datetime.datetime.utcnow() + IST_OFFSET).strftime("%Y-%m-%d %I:%M:%S %p")
            PING_STATS["last_status"] = f"OK ({res.status_code})"
    except Exception as e:
        PING_STATS["last_ping_time"] = (datetime.datetime.utcnow() + IST_OFFSET).strftime("%Y-%m-%d %I:%M:%S %p")
        PING_STATS["last_status"] = f"Error: {str(e)[:60]}"
    return PING_STATS


async def auto_ping_loop():
    await asyncio.sleep(20)
    while True:
        settings = store.data["settings"]
        interval_min = max(1, int(settings.get("ping_interval_minutes", 14)))
        if settings.get("auto_ping_enabled", True):
            await do_self_ping()
        await asyncio.sleep(interval_min * 60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global ping_bg_task
    await client.connect()
    init_custom_features(client)
    init_sim_guard(client)

    if await client.is_user_authorized():
        await store.load(client)
        ping_bg_task = asyncio.create_task(auto_ping_loop())

        if store.data["settings"].get("auto_resume_on_boot", True):
            if store.data["copier"].get("status") == "running":
                copier.log("Server restart detect hua! Last video se auto-resume kar rahe hain...")
                await copier.start(client)
    else:
        print("[SIM-Guard WARNING] TG_SESSION expired/logged out! Bot backup ya /api/sim-guard/relogin/send-otp use karein.")

    yield

    if ping_bg_task:
        ping_bg_task.cancel()
    await client.disconnect()


app = FastAPI(lifespan=lifespan)
app.include_router(custom_router)
app.include_router(sim_guard_router)


def require_admin(x_admin_pass: str = Header(default="")):
    if x_admin_pass != ADMIN_PASS:
        raise HTTPException(status_code=403, detail="Galat Admin Password!")
    return True


def parse_channel_input(raw: str):
    val = raw.strip()
    val = re.sub(r"^https?://(t\.me|telegram\.me)/", "", val)
    val = val.split("/")[0].lstrip("@")
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    return val


def format_duration(seconds):
    if not seconds:
        return "00:00"
    sec = int(seconds)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def extract_clean_title(raw_text: str, file_name: str, order: int):
    lines = [l.strip() for l in (raw_text or "").splitlines() if l.strip()]
    for l in lines:
        if re.match(r"^title\s*:", l, re.IGNORECASE):
            cleaned = re.sub(r"^title\s*:\s*", "", l, flags=re.IGNORECASE).strip()
            if cleaned:
                return cleaned
    for l in lines:
        if not re.match(r"^index\s*:", l, re.IGNORECASE):
            return l
    if lines:
        return lines[0]
    return file_name or f"Video #{order}"


async def resolve_entity(channel_ref):
    try:
        return await client.get_entity(channel_ref)
    except Exception:
        await client.get_dialogs()
        return await client.get_entity(channel_ref)


# === HEALTH ENDPOINT (AUTO-PING KE LIYE) ===
@app.get("/health")
async def health_check():
    return {
        "status": "awake",
        "uptime_sec": int(time.time() - START_TIME),
        "copier_status": store.data["copier"]["status"]
    }


# === PAGES ===
@app.get("/", response_class=HTMLResponse)
async def player_page():
    with open("player.html", "r", encoding="utf-8") as f:
        return f.read()


@app.get("/admin", response_class=HTMLResponse)
async def admin_page():
    with open("admin.html", "r", encoding="utf-8") as f:
        return f.read()


@app.get("/extractor")
async def extractor_redirect():
    return RedirectResponse(url="/admin#extractor")


# === PUBLIC CONFIG FOR PLAYER ===
@app.get("/api/public/config")
async def public_config():
    s = store.data["settings"]
    return {
        "site_name": s.get("site_name", "TG Video Hub"),
        "maintenance_mode": s.get("maintenance_mode", False)
    }


# === ADMIN APIS ===
@app.post("/api/admin/verify")
async def admin_verify(_: bool = Depends(require_admin)):
    return {"ok": True}


@app.get("/api/admin/status")
async def admin_status(_: bool = Depends(require_admin)):
    proc = psutil.Process(os.getpid())
    ram_mb = round(proc.memory_info().rss / (1024 * 1024), 1)
    return {
        "uptime_sec": int(time.time() - START_TIME),
        "ram_mb": ram_mb,
        "ping": PING_STATS,
        "settings": store.data["settings"],
        "copier": store.data["copier"],
        "copier_running": copier.is_running(),
        "current_task": copier.current_task,
        "logs": copier.logs[-35:]
    }


@app.post("/api/admin/ping-now")
async def admin_ping_now(_: bool = Depends(require_admin)):
    return await do_self_ping()


@app.post("/api/admin/settings")
async def admin_update_settings(request: Request, _: bool = Depends(require_admin)):
    body = await request.json()
    s = store.data["settings"]
    for key in ["site_name", "app_url", "auto_ping_enabled", "ping_interval_minutes", "maintenance_mode", "auto_resume_on_boot"]:
        if key in body:
            s[key] = body[key]
    await store.save(client)
    return {"ok": True, "settings": s}


@app.get("/api/admin/channels")
async def admin_list_channels(_: bool = Depends(require_admin)):
    items = []
    async for d in client.iter_dialogs(limit=150):
        if d.is_channel or d.is_group:
            items.append({
                "id": d.id,
                "name": d.name,
                "username": getattr(d.entity, "username", None) or ""
            })
    return {"channels": items}


@app.post("/api/admin/copier/start")
async def admin_copier_start(request: Request, _: bool = Depends(require_admin)):
    body = await request.json()
    return await copier.start(client, body)


@app.post("/api/admin/copier/pause")
async def admin_copier_pause(_: bool = Depends(require_admin)):
    return await copier.pause(client)


@app.post("/api/admin/copier/reset")
async def admin_copier_reset(_: bool = Depends(require_admin)):
    return await copier.reset(client)


# === CATALOG EXTRACTOR API ===
@app.post("/api/extract")
async def extract_catalog(request: Request, x_admin_pass: str = Header(default="")):
    body = await request.json()
    password = x_admin_pass or body.get("password", "")
    channel_input = body.get("channel", "")

    if password != ADMIN_PASS:
        raise HTTPException(status_code=403, detail="Galat Password!")
    if not channel_input.strip():
        raise HTTPException(status_code=400, detail="Channel username ya ID daalein.")

    try:
        target = parse_channel_input(channel_input)
        entity = await resolve_entity(target)
    except Exception as e:
        raise HTTPException(status_code=404, detail=f"Channel nahi mila: {str(e)}")

    peer_id = get_peer_id(entity)
    username = getattr(entity, "username", None) or ""
    channel_title = getattr(entity, "title", str(peer_id))

    videos = []
    order = 0

    async for msg in client.iter_messages(entity, reverse=True):
        mime = (msg.file.mime_type or "") if msg.file else ""
        is_video = bool(msg.video) or mime.startswith("video/")
        if not is_video:
            continue

        order += 1
        md_caption = (msg.text or "").strip()
        raw_caption = (msg.raw_text or "").strip()
        file_name = (msg.file.name or "") if msg.file else ""

        title = extract_clean_title(raw_caption, file_name, order)
        size_mb = round((msg.file.size or 0) / (1024 * 1024), 1) if msg.file else 0
        duration = format_duration(msg.file.duration if msg.file else 0)

        date_str = ""
        if msg.date:
            ist_dt = msg.date.replace(tzinfo=None) + IST_OFFSET
            date_str = ist_dt.strftime("%d %b, %I:%M %p")

        videos.append({
            "order": order,
            "msg_id": msg.id,
            "title": title,
            "caption": md_caption,
            "raw_caption": raw_caption,
            "duration": duration,
            "size_mb": size_mb,
            "date": date_str
        })

    return {
        "channel_id": peer_id,
        "channel_username": username,
        "channel_title": channel_title,
        "total_videos": len(videos),
        "videos": videos
    }


# === DIRECT VIDEO STREAMER ===
async def get_cached_message(channel_id: int, msg_id: int, username: str = "", force_refresh: bool = False):
    key = (channel_id, msg_id)
    now = time.time()
    if not force_refresh and key in MSG_CACHE:
        cached_msg, ts = MSG_CACHE[key]
        if now - ts < CACHE_TTL:
            return cached_msg

    ref = username if username else channel_id
    entity = await resolve_entity(ref)
    msg = await client.get_messages(entity, ids=msg_id)
    if not msg or not msg.media:
        raise HTTPException(status_code=404, detail="Video nahi mila ya delete ho gaya.")

    MSG_CACHE[key] = (msg, now)
    return msg


@app.get("/api/stream/{channel_id}/{msg_id}")
async def stream_video(
    channel_id: int,
    msg_id: int,
    request: Request,
    username: str = Query(default="")
):
    if store.data["settings"].get("maintenance_mode", False):
        raise HTTPException(status_code=503, detail="Site maintenance mein hai.")

    msg = await get_cached_message(channel_id, msg_id, username)
    file_size = msg.file.size
    mime_type = msg.file.mime_type or "video/mp4"

    range_header = request.headers.get("range")
    start = 0
    end = file_size - 1
    status_code = 200

    if range_header:
        range_val = range_header.replace("bytes=", "").strip()
        parts = range_val.split("-")
        start = int(parts[0]) if parts[0] else 0
        end = int(parts[1]) if len(parts) > 1 and parts[1] else file_size - 1
        end = min(end, file_size - 1)
        if start >= file_size:
            raise HTTPException(status_code=416, detail="Range not satisfiable")
        status_code = 206

    content_length = end - start + 1

    async def video_generator():
        nonlocal msg
        aligned_offset = (start // 4096) * 4096
        skip_bytes = start - aligned_offset
        remaining = content_length

        for attempt in range(2):
            try:
                first_chunk = True
                async for chunk in client.iter_download(
                    msg.media,
                    offset=aligned_offset,
                    request_size=512 * 1024
                ):
                    if first_chunk and skip_bytes > 0:
                        chunk = chunk[skip_bytes:]
                        first_chunk = False
                    else:
                        first_chunk = False

                    if not chunk:
                        continue

                    if len(chunk) > remaining:
                        yield chunk[:remaining]
                        remaining = 0
                        break
                    else:
                        yield chunk
                        remaining -= len(chunk)
                        if remaining <= 0:
                            break
                break
            except FileReferenceExpiredError:
                if attempt == 0 and remaining == content_length:
                    msg = await get_cached_message(channel_id, msg_id, username, force_refresh=True)
                    continue
                break

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(content_length),
        "Content-Type": mime_type,
    }
    if status_code == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"

    return StreamingResponse(video_generator(), status_code=status_code, headers=headers)

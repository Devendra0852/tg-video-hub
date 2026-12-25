import os
import re
import time
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.responses import HTMLResponse, StreamingResponse
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.utils import get_peer_id
from telethon.errors import FileReferenceExpiredError

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
TG_SESSION = os.environ["TG_SESSION"]
ADMIN_PASS = os.environ.get("ADMIN_PASS", "admin123")

client = TelegramClient(StringSession(TG_SESSION), API_ID, API_HASH)

# Video seek karte waqt Telegram par baar-baar call na jaye iske liye simple cache
MSG_CACHE = {}
CACHE_TTL = 1800  # 30 minute


@asynccontextmanager
async def lifespan(app: FastAPI):
    await client.connect()
    if not await client.is_user_authorized():
        raise RuntimeError("TG_SESSION valid nahi hai! Dobara generate karein.")
    yield
    await client.disconnect()


app = FastAPI(lifespan=lifespan)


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


async def resolve_entity(channel_ref):
    try:
        return await client.get_entity(channel_ref)
    except Exception:
        # Agar numeric ID cache mein nahi hai to ek baar dialogs refresh karein
        await client.get_dialogs()
        return await client.get_entity(channel_ref)


# === WEBSITE 2: PLAYER & SEARCH PAGE ===
@app.get("/", response_class=HTMLResponse)
async def player_page():
    with open("player.html", "r", encoding="utf-8") as f:
        return f.read()


# === WEBSITE 1: EXTRACTOR PAGE ===
@app.get("/extractor", response_class=HTMLResponse)
async def extractor_page():
    with open("extractor.html", "r", encoding="utf-8") as f:
        return f.read()


# === API 1: 10-15 SECOND CATALOG EXTRACTOR ===
@app.post("/api/extract")
async def extract_catalog(request: Request):
    body = await request.json()
    password = body.get("password", "")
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

    # reverse=True se upar se niche (1st post se last post) exact order mein aayega
    async for msg in client.iter_messages(entity, reverse=True):
        mime = (msg.file.mime_type or "") if msg.file else ""
        is_video = bool(msg.video) or mime.startswith("video/")
        if not is_video:
            continue

        order += 1
        full_caption = (msg.text or "").strip()
        first_line = full_caption.splitlines()[0].strip() if full_caption else ""
        file_name = (msg.file.name or "") if msg.file else ""

        title = first_line or file_name or f"Video #{order}"
        size_mb = round((msg.file.size or 0) / (1024 * 1024), 1) if msg.file else 0
        duration = format_duration(msg.file.duration if msg.file else 0)

        videos.append({
            "order": order,
            "msg_id": msg.id,
            "title": title,
            "caption": full_caption,
            "duration": duration,
            "size_mb": size_mb
        })

    return {
        "channel_id": peer_id,
        "channel_username": username,
        "channel_title": channel_title,
        "total_videos": len(videos),
        "videos": videos
    }


async def get_cached_message(channel_id: int, msg_id: int, username: str = "", force_refresh: bool = False):
    key = (channel_id, msg_id)
    now = time.time()
    if not force_refresh and key in MSG_CACHE:
        cached_msg, ts = MSG_CACHE[key]
        if now - ts < CACHE_TTL:
            return cached_msg

    # Public channel ho to username se turant mil jayega, warna numeric ID se
    ref = username if username else channel_id
    entity = await resolve_entity(ref)
    msg = await client.get_messages(entity, ids=msg_id)
    if not msg or not msg.media:
        raise HTTPException(status_code=404, detail="Video nahi mila ya delete ho gaya.")

    MSG_CACHE[key] = (msg, now)
    return msg


# === API 2: DIRECT TELEGRAM VIDEO STREAMER (SEEK SUPPORT KE SAATH) ===
@app.get("/api/stream/{channel_id}/{msg_id}")
async def stream_video(
    channel_id: int,
    msg_id: int,
    request: Request,
    username: str = Query(default="")
):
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
        # Telegram MTProto ko 4096 bytes aligned offset chahiye hota hai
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

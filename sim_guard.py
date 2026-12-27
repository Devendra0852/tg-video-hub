import os
import re
import time
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import SessionPasswordNeededError
from telethon.tl.functions.account import GetAuthorizationsRequest

router = APIRouter(prefix="/api/sim-guard", tags=["SIM Guard & Bot Backup"])

_user_client = None
_bot_client = None
_pending_otp = {}


def init_sim_guard(tg_client):
    global _user_client
    _user_client = tg_client


def _verify_admin(x_admin_pass: str = Header(default="")):
    admin_pass = os.environ.get("ADMIN_PASS", "admin123")
    if x_admin_pass != admin_pass:
        raise HTTPException(status_code=403, detail="Unauthorized Admin")
    return True


def _is_cryptg_active() -> bool:
    try:
        import cryptg  # noqa: F401
        return True
    except Exception:
        return False


async def get_bot_client():
    """SIM-Binding proof MTProto Bot client (supports up to 2 GB uploads)."""
    global _bot_client
    bot_token = (os.environ.get("BOT_TOKEN") or "").strip()
    if not bot_token:
        return None
    if _bot_client and _bot_client.is_connected():
        return _bot_client
    try:
        api_id = int(os.environ["API_ID"])
        api_hash = os.environ["API_HASH"]
        _bot_client = TelegramClient(StringSession(), api_id, api_hash)
        await _bot_client.start(bot_token=bot_token)
        return _bot_client
    except Exception as e:
        print(f"[SIM-Guard] Bot client start warning: {e}")
        _bot_client = None
        return None


def _parse_ref(raw):
    val = str(raw).strip()
    val = re.sub(r"^https?://(t\.me|telegram\.me)/", "", val)
    val = val.split("/")[0].lstrip("@")
    return int(val) if re.fullmatch(r"-?\d+", val) else val


async def get_safe_uploader_and_entity(target_raw: str):
    """
    1) Pehle SIM-proof Bot client try karta hai (agar BOT_TOKEN set ho aur Bot channel ka Admin ho).
    2) Warna automatically normal TG_SESSION user client par fallback kar deta hai.
    """
    ref = _parse_ref(target_raw)
    bot = await get_bot_client()
    if bot is not None:
        try:
            entity = await bot.get_entity(ref)
            return bot, entity, "BOT_MTPROTO (SIM-Proof)"
        except Exception as e:
            print(f"[SIM-Guard] Bot target resolve fallback ({e}) — User session use ho raha hai.")

    if _user_client is None:
        raise RuntimeError("Na Bot active hai aur na User TG_SESSION connected hai.")

    try:
        entity = await _user_client.get_entity(ref)
    except Exception:
        await _user_client.get_dialogs()
        entity = await _user_client.get_entity(ref)
    return _user_client, entity, "USER_SESSION"


@router.get("/status")
async def sim_guard_status(_: bool = Depends(_verify_admin)):
    user_ok = False
    user_info = ""
    active_sessions = 0
    user_err = ""

    if _user_client is not None:
        try:
            user_ok = await _user_client.is_user_authorized()
            if user_ok:
                me = await _user_client.get_me()
                user_info = f"{getattr(me, 'first_name', '')} (+{getattr(me, 'phone', 'hidden')})"
                auths = await _user_client(GetAuthorizationsRequest())
                active_sessions = len(auths.authorizations)
        except Exception as e:
            user_ok = False
            user_err = str(e)[:140]

    bot = await get_bot_client()
    bot_ok = bot is not None
    bot_name = ""
    if bot_ok:
        try:
            bme = await bot.get_me()
            bot_name = f"@{bme.username}"
        except Exception:
            pass

    advice = "Sab safe hai."
    if not user_ok:
        advice = "User TG_SESSION logout/expired hai! /api/sim-guard/relogin/send-otp se fresh session banayein."
    elif active_sessions > 4:
        advice = f"{active_sessions} linked sessions chal rahe hain — risk-based logout se bachne ke liye purane unused sessions Telegram app se hata dein."
    elif not bot_ok:
        advice = "User session healthy hai. Extra SIM-binding safety ke liye @BotFather se BOT_TOKEN banakar target channel ka Admin bana dein."

    return {
        "cryptg_fast_upload": _is_cryptg_active(),
        "user_session_alive": user_ok,
        "user_account": user_info,
        "linked_sessions_count": active_sessions,
        "user_error": user_err,
        "bot_backup_ready": bot_ok,
        "bot_username": bot_name,
        "advice": advice
    }


@router.post("/relogin/send-otp")
async def relogin_send_otp(request: Request, _: bool = Depends(_verify_admin)):
    body = await request.json()
    phone = (body.get("phone") or "").strip()
    if not phone.startswith("+"):
        raise HTTPException(status_code=400, detail="Phone number country code ke saath daalein (e.g. +919876543210).")

    api_id = int(os.environ["API_ID"])
    api_hash = os.environ["API_HASH"]
    tmp_client = TelegramClient(StringSession(), api_id, api_hash)
    await tmp_client.connect()
    sent = await tmp_client.send_code_request(phone)
    _pending_otp["active"] = {
        "client": tmp_client,
        "phone": phone,
        "hash": sent.phone_code_hash,
        "ts": time.time()
    }
    return {"ok": True, "message": f"Telegram app par OTP bhej diya gaya hai ({phone}). Ab /relogin/verify par code bhejein."}


@router.post("/relogin/verify")
async def relogin_verify(request: Request, _: bool = Depends(_verify_admin)):
    rec = _pending_otp.get("active")
    if not rec:
        raise HTTPException(status_code=400, detail="Pehle /relogin/send-otp call karein.")

    body = await request.json()
    code = str(body.get("code") or "").strip()
    password = (body.get("password") or "").strip()
    tmp_client = rec["client"]

    try:
        try:
            await tmp_client.sign_in(phone=rec["phone"], code=code, phone_code_hash=rec["hash"])
        except SessionPasswordNeededError:
            if not password:
                return {"ok": False, "need_2fa": True, "message": "2-Step Verification password bhi bhejein."}
            await tmp_client.sign_in(password=password)

        new_session = tmp_client.session.save()
        await tmp_client.disconnect()
        _pending_otp.pop("active", None)
        return {
            "ok": True,
            "new_tg_session": new_session,
            "message": "Naya TG_SESSION ban gaya! Ise Colab Secrets mein TG_SESSION ke andar update kar dein."
        }
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"OTP verify error: {str(e)}")

import os
import re
import asyncio
import datetime
from telethon.errors import FloodWaitError, FileReferenceExpiredError, MediaCaptionTooLongError
from state_store import store

WORK_DIR = "/tmp/tg_strict_copier"
os.makedirs(WORK_DIR, exist_ok=True)


def parse_ref(raw):
    val = str(raw).strip()
    val = re.sub(r"^https?://(t\.me|telegram\.me)/", "", val)
    val = val.split("/")[0].lstrip("@")
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    return val


def get_display_title(msg):
    raw = (getattr(msg, "raw_text", None) or getattr(msg, "message", None) or "").strip()
    lines = [l.strip() for l in raw.splitlines() if l.strip()]
    for l in lines:
        if re.match(r"^title\s*:", l, re.IGNORECASE):
            return re.sub(r"^title\s*:\s*", "", l, flags=re.IGNORECASE).strip()
    for l in lines:
        if not re.match(r"^index\s*:", l, re.IGNORECASE):
            return l
    if lines:
        return lines[0]
    if msg.file and msg.file.name:
        return msg.file.name
    return f"Msg #{msg.id}"


class StrictCopierEngine:
    def __init__(self):
        self.task = None
        self.stop_flag = False
        self.logs = []
        self.current_task = {
            "msg_id": None,
            "phase": "idle",
            "percent": 0.0,
            "title": ""
        }

    def log(self, text: str):
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        entry = f"[{ts}] {text}"
        self.logs.append(entry)
        if len(self.logs) > 80:
            self.logs = self.logs[-80:]
        print(entry)

    def is_running(self):
        return self.task is not None and not self.task.done()

    async def resolve_entity(self, client, raw_ref):
        ref = parse_ref(raw_ref)
        try:
            return await client.get_entity(ref)
        except Exception:
            await client.get_dialogs()
            return await client.get_entity(ref)

    async def start(self, client, config: dict = None):
        if self.is_running():
            return {"ok": False, "message": "Copier pehle se chal raha hai."}

        c = store.data["copier"]
        if config:
            if config.get("reset_progress"):
                start_id = max(1, int(config.get("start_msg_id", 1)))
                c["last_completed_id"] = start_id - 1
                c["copied_count"] = 0
                c["failed_queue"] = []
                c["last_error"] = ""

            if config.get("source_channel"):
                c["source_channel"] = str(config["source_channel"]).strip()
            if config.get("target_channel"):
                c["target_channel"] = str(config["target_channel"]).strip()
            if "start_msg_id" in config:
                c["start_msg_id"] = max(1, int(config["start_msg_id"]))
                if c["last_completed_id"] < c["start_msg_id"] - 1:
                    c["last_completed_id"] = c["start_msg_id"] - 1
            if "end_msg_id" in config:
                c["end_msg_id"] = max(0, int(config["end_msg_id"]))
            if "strict_order" in config:
                c["strict_order"] = bool(config["strict_order"])
            if "include_docs" in config:
                c["include_docs"] = bool(config["include_docs"])
            if "delay_sec" in config:
                c["delay_sec"] = max(1, int(config["delay_sec"]))

        if not c["source_channel"] or not c["target_channel"]:
            return {"ok": False, "message": "Source aur Target Channel dono bharna zaroori hai."}

        self.stop_flag = False
        c["status"] = "running"
        c["last_error"] = ""
        await store.save(client)

        self.task = asyncio.create_task(self._worker(client))
        return {"ok": True, "message": "Strict Copier start ho gaya!"}

    async def pause(self, client):
        self.stop_flag = True
        store.data["copier"]["status"] = "paused"
        await store.save(client)
        self.log("User ne Copier pause kar diya.")
        return {"ok": True, "message": "Pause signal bhej diya gaya hai."}

    async def reset(self, client):
        if self.is_running():
            return {"ok": False, "message": "Pehle Copier ko Pause karein, fir Reset karein."}
        c = store.data["copier"]
        c["last_completed_id"] = max(0, int(c.get("start_msg_id", 1)) - 1)
        c["copied_count"] = 0
        c["failed_queue"] = []
        c["status"] = "idle"
        c["last_error"] = ""
        self.current_task = {"msg_id": None, "phase": "idle", "percent": 0.0, "title": ""}
        await store.save(client)
        self.log("Copier progress reset ho gayi.")
        return {"ok": True, "message": "Progress reset ho gayi."}

    def _add_failed(self, msg_id: int, error_str: str):
        fq = store.data["copier"]["failed_queue"]
        for item in fq:
            if item["msg_id"] == msg_id:
                item["error"] = error_str
                item["attempts"] = item.get("attempts", 1) + 1
                fq.sort(key=lambda x: x["msg_id"])
                return
        fq.append({"msg_id": msg_id, "error": error_str, "attempts": 1})
        fq.sort(key=lambda x: x["msg_id"])

    def _remove_failed(self, msg_id: int):
        fq = store.data["copier"]["failed_queue"]
        store.data["copier"]["failed_queue"] = [x for x in fq if x["msg_id"] != msg_id]

    async def _send_with_exact_caption(self, client, dst_entity, uploaded, msg, is_video):
        raw_caption = msg.message or ""
        entities = msg.entities or None
        doc = getattr(msg, "document", None)

        base_kwargs = {
            "supports_streaming": is_video
        }
        if doc and getattr(doc, "attributes", None):
            base_kwargs["attributes"] = doc.attributes

        try:
            # 100% Exact text + original bold/links/formatting entities
            if entities:
                await client.send_file(
                    dst_entity,
                    uploaded,
                    caption=raw_caption,
                    formatting_entities=entities,
                    parse_mode=None,
                    **base_kwargs
                )
            else:
                await client.send_file(
                    dst_entity,
                    uploaded,
                    caption=raw_caption,
                    parse_mode=None,
                    **base_kwargs
                )
        except MediaCaptionTooLongError:
            # Agar caption 1024 char limit se bada ho to bina text khoye video + full caption bhejein
            short_cap = raw_caption[:1000] + "..."
            await client.send_file(dst_entity, uploaded, caption=short_cap, parse_mode=None, **base_kwargs)
            await client.send_message(dst_entity, raw_caption, formatting_entities=entities, parse_mode=None)
        except Exception as e:
            # Agar kisi custom entity se issue aaye to clean markdown fallback
            if entities and "ENTITY" in str(e).upper():
                await client.send_file(dst_entity, uploaded, caption=msg.text or raw_caption, **base_kwargs)
            else:
                raise

    async def _copy_single_message(self, client, src_entity, dst_entity, msg):
        title = get_display_title(msg)
        temp_path = os.path.join(WORK_DIR, f"msg_{msg.id}.tmp")

        for attempt in range(1, 4):
            if self.stop_flag:
                return False, "Paused by user"

            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except Exception:
                    pass

            try:
                self.current_task = {
                    "msg_id": msg.id,
                    "phase": f"downloading (try {attempt}/3)",
                    "percent": 0.0,
                    "title": title[:60]
                }
                self.log(f"[Msg {msg.id}] Download shuru (Try {attempt}/3): {title[:45]}")

                def dl_cb(curr, total):
                    if total:
                        self.current_task["percent"] = round((curr / total) * 100, 1)

                downloaded = await client.download_media(msg, file=temp_path, progress_callback=dl_cb)
                if not downloaded or not os.path.exists(downloaded):
                    return False, "Media download empty raha"

                if self.stop_flag:
                    return False, "Paused by user"

                self.current_task["phase"] = "uploading"
                self.current_task["percent"] = 0.0
                self.log(f"[Msg {msg.id}] Target channel mein full caption ke saath upload ho raha hai...")

                def ul_cb(curr, total):
                    if total:
                        self.current_task["percent"] = round((curr / total) * 100, 1)

                uploaded = await client.upload_file(downloaded, part_size_kb=512, progress_callback=ul_cb)

                mime = (msg.file.mime_type or "") if msg.file else ""
                is_video = bool(msg.video) or mime.startswith("video/")

                await self._send_with_exact_caption(client, dst_entity, uploaded, msg, is_video)
                self.current_task["percent"] = 100.0
                self.log(f"[Msg {msg.id}] SUCCESS! Video + Full Text copy complete.")
                return True, ""

            except FloodWaitError as e:
                wait_s = e.seconds + 5
                self.current_task["phase"] = f"floodwait ({wait_s}s)"
                self.log(f"[Msg {msg.id}] Telegram FloodWait: {wait_s} second ruk rahe hain...")
                await asyncio.sleep(wait_s)

            except FileReferenceExpiredError:
                self.log(f"[Msg {msg.id}] File reference expire hua, refresh kar rahe hain...")
                msg = await client.get_messages(src_entity, ids=msg.id)
                if not msg:
                    return False, "Message refresh fail (delete ho gaya?)"

            except Exception as e:
                err_msg = str(e)
                self.log(f"[Msg {msg.id}] Error (Try {attempt}/3): {err_msg}")
                if attempt < 3:
                    await asyncio.sleep(5 * attempt)
                else:
                    return False, err_msg

            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except Exception:
                        pass

        return False, "Max retries fail ho gaye"

    async def _worker(self, client):
        c = store.data["copier"]
        try:
            src_entity = await self.resolve_entity(client, c["source_channel"])
            dst_entity = await self.resolve_entity(client, c["target_channel"])
            self.log(f"Connected: {getattr(src_entity, 'title', c['source_channel'])} -> {getattr(dst_entity, 'title', c['target_channel'])}")
        except Exception as e:
            c["status"] = "paused_on_error"
            c["last_error"] = f"Channel connect error: {e}"
            await store.save(client)
            self.log(c["last_error"])
            return

        # === STEP 1: PEHLE SAARE FAILED VIDEOS ORDER MEIN POORE KAREIN ===
        c["failed_queue"].sort(key=lambda x: x["msg_id"])
        while c["failed_queue"] and not self.stop_flag:
            failed_item = c["failed_queue"][0]
            f_id = failed_item["msg_id"]
            self.log(f"[Fail-First Queue] Pehle failed Msg {f_id} ko poora kar rahe hain...")

            msg = await client.get_messages(src_entity, ids=f_id)
            if not msg or not msg.media:
                self.log(f"[Msg {f_id}] Source mein nahi mila, failed queue se hata rahe hain.")
                self._remove_failed(f_id)
                if f_id > c["last_completed_id"]:
                    c["last_completed_id"] = f_id
                await store.save(client)
                continue

            ok, err = await self._copy_single_message(client, src_entity, dst_entity, msg)
            if ok:
                self._remove_failed(f_id)
                if f_id > c["last_completed_id"]:
                    c["last_completed_id"] = f_id
                c["copied_count"] += 1
                await store.save(client)
                await asyncio.sleep(c.get("delay_sec", 3))
            else:
                if self.stop_flag:
                    break
                self._add_failed(f_id, err)
                c["last_error"] = f"Msg {f_id} dobara fail hua: {err}"
                if c.get("strict_order", True):
                    c["status"] = "paused_on_error"
                    await store.save(client)
                    self.log(f"STRICT ORDER STOP: Msg {f_id} fail raha, isliye agle video par nahi badh rahe.")
                    return
                await store.save(client)
                break

        if self.stop_flag:
            c["status"] = "paused"
            await store.save(client)
            return

        # === STEP 2: AB LAST COMPLETED ID KE AAGE SE EXACT ORDER MEIN CHALEIN ===
        end_id = int(c.get("end_msg_id", 0))
        include_docs = bool(c.get("include_docs", False))
        self.log(f"Msg ID {c['last_completed_id']} ke aage se sequential copy shuru...")

        async for msg in client.iter_messages(src_entity, min_id=c["last_completed_id"], reverse=True):
            if self.stop_flag:
                c["status"] = "paused"
                await store.save(client)
                return

            if end_id > 0 and msg.id > end_id:
                break

            mime = (msg.file.mime_type or "") if msg.file else ""
            is_video = bool(msg.video) or mime.startswith("video/")
            if not is_video and not (include_docs and msg.media):
                continue

            ok, err = await self._copy_single_message(client, src_entity, dst_entity, msg)
            if ok:
                c["last_completed_id"] = msg.id
                c["copied_count"] += 1
                await store.save(client)
                await asyncio.sleep(c.get("delay_sec", 3))
            else:
                if self.stop_flag:
                    c["status"] = "paused"
                    await store.save(client)
                    return

                self._add_failed(msg.id, err)
                c["last_error"] = f"Msg {msg.id} fail hua: {err}"
                if c.get("strict_order", True):
                    c["status"] = "paused_on_error"
                    await store.save(client)
                    self.log(f"STRICT ORDER STOP: Msg {msg.id} fail hua. Pehle isko poora karenge, tab aage badhenge.")
                    return
                else:
                    await store.save(client)

        if not self.stop_flag:
            c["status"] = "completed"
            self.current_task = {"msg_id": None, "phase": "completed", "percent": 100.0, "title": "All Done"}
            await store.save(client)
            self.log("SAARE VIDEOS ORDER MEIN COPY HO GAYE!")


copier = StrictCopierEngine()

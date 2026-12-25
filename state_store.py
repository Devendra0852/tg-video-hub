import json
import os
import asyncio

STATE_FILE = "hub_state.json"
STATE_TAG = "#TGHUB_STATE_V1"

DEFAULT_STATE = {
    "settings": {
        "site_name": "TG Video Hub",
        "app_url": "",
        "auto_ping_enabled": True,
        "ping_interval_minutes": 14,
        "maintenance_mode": False,
        "auto_resume_on_boot": True
    },
    "copier": {
        "source_channel": "",
        "target_channel": "",
        "start_msg_id": 1,
        "end_msg_id": 0,
        "strict_order": True,
        "include_docs": False,
        "delay_sec": 3,
        "last_completed_id": 0,
        "copied_count": 0,
        "failed_queue": [],
        "status": "idle",
        "last_error": ""
    },
    "custom_data": {}
}


def _deep_merge(base: dict, override: dict) -> dict:
    result = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = v
    return result


class StateStore:
    def __init__(self):
        self.data = json.loads(json.dumps(DEFAULT_STATE))
        self.tg_msg_id = None
        self._lock = asyncio.Lock()

    async def load(self, client):
        # 1. Pehle local file check karein
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, "r", encoding="utf-8") as f:
                    self.data = _deep_merge(DEFAULT_STATE, json.load(f))
            except Exception:
                pass

        # 2. Telegram Saved Messages se permanent backup load karein (Render restart proof)
        try:
            msgs = await client.get_messages("me", search=STATE_TAG, limit=1)
            if msgs and msgs[0].text:
                self.tg_msg_id = msgs[0].id
                lines = msgs[0].text.split("\n", 1)
                if len(lines) == 2:
                    cloud_data = json.loads(lines[1])
                    self.data = _deep_merge(DEFAULT_STATE, cloud_data)
                    self._write_local()
        except Exception as e:
            print(f"[StateStore] Cloud load warning: {e}")

        # Agar RENDER_EXTERNAL_URL env mila ho aur app_url khali ho to auto fill karein
        render_url = os.environ.get("RENDER_EXTERNAL_URL", "").strip()
        if render_url and not self.data["settings"].get("app_url"):
            self.data["settings"]["app_url"] = render_url

    def _write_local(self):
        try:
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2)
        except Exception:
            pass

    async def save(self, client):
        async with self._lock:
            self._write_local()
            # Failed errors ko compact rakhein taaki Telegram 4096 char limit cross na ho
            compact = json.loads(json.dumps(self.data))
            for item in compact["copier"].get("failed_queue", []):
                if "error" in item and len(str(item["error"])) > 120:
                    item["error"] = str(item["error"])[:120]
            compact["copier"]["failed_queue"] = compact["copier"].get("failed_queue", [])[:30]

            payload = f"{STATE_TAG}\n{json.dumps(compact, separators=(',', ':'))}"
            if len(payload) > 4000:
                compact["copier"]["failed_queue"] = compact["copier"]["failed_queue"][:10]
                payload = f"{STATE_TAG}\n{json.dumps(compact, separators=(',', ':'))}"

            try:
                if self.tg_msg_id:
                    await client.edit_message("me", self.tg_msg_id, payload)
                else:
                    sent = await client.send_message("me", payload)
                    self.tg_msg_id = sent.id
            except Exception as e:
                if "not modified" not in str(e).lower():
                    try:
                        sent = await client.send_message("me", payload)
                        self.tg_msg_id = sent.id
                    except Exception as e2:
                        print(f"[StateStore] Cloud save warning: {e2}")


store = StateStore()

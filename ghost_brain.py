import os
import re
import pty
import json
import glob
import time
import base64
import shutil
import select
import zipfile
import asyncio
import hashlib
import subprocess
from collections import deque
from urllib.parse import urljoin, urlparse, parse_qs, urlencode, urlunparse
import httpx
import yt_dlp
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from telethon.tl.types import DocumentAttributeVideo
from telethon.tl.functions.channels import GetFullChannelRequest

WORK_DIR = "/tmp/ghost_brain_v5"
UNPIN_DIR = "/tmp/ghost_unpin_factory"
TOOLS_DIR = "/tmp/sniper_tools"
os.makedirs(WORK_DIR, exist_ok=True)
os.makedirs(UNPIN_DIR, exist_ok=True)
os.makedirs(TOOLS_DIR, exist_ok=True)

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
BOT_TOKEN = os.environ["BOT_TOKEN"].strip()
TG_SESSION = (os.environ.get("TG_SESSION") or "").strip()
CONTROL_CHANNEL_ID = int(os.environ["CONTROL_CHANNEL_ID"])
DEFAULT_TARGET_ID = int(os.environ.get("TARGET_CHANNEL_ID", "0") or "0")

MAX_TG_MB = 1950
VIDEO_URL_RE = re.compile(r'https?://[^\s"\'<>\\]+\.(?:m3u8|mpd|mp4)(?:\?[^\s"\'<>\\]*)?', re.IGNORECASE)
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")

state = {
    "status": "idle",
    "paused": False,
    "skip_current": False,
    "current": "Waiting for #SNIPER_JOB ya #UNPIN_PART...",
    "uploaded": 0,
    "skipped": 0,
    "failed": 0,
    "live_headers": {},
    "done_ids": set(),
    "ledger_msg_id": None,
    "job_queue": deque(),
    "processed_job_msgs": set(),
    "unpin_buffers": {}
}


def _vid_fingerprint(item: dict) -> str:
    raw = str(item.get("id") or item.get("url") or "").strip()
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:14]


def _ffmpeg_bins():
    ff = shutil.which("ffmpeg")
    fp = shutil.which("ffprobe")
    if not ff:
        try:
            import imageio_ffmpeg
            ff = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            ff = "ffmpeg"
    return ff, fp


def _probe_video(path: str):
    _, fp = _ffmpeg_bins()
    if not fp:
        return 0, 1280, 720
    try:
        out = subprocess.check_output(
            [fp, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height:format=duration", "-of", "json", path],
            text=True, timeout=15
        )
        data = json.loads(out)
        streams = data.get("streams") or [{}]
        return (
            int(float(data.get("format", {}).get("duration") or 0)),
            int(streams[0].get("width") or 1280),
            int(streams[0].get("height") or 720),
        )
    except Exception:
        return 0, 1280, 720


def prepare_streamable_mp4(in_path: str, tag: str):
    ff, _ = _ffmpeg_bins()
    fast_path = os.path.join(WORK_DIR, f"{tag}_stream.mp4")
    thumb_path = os.path.join(WORK_DIR, f"{tag}_thumb.jpg")

    res = subprocess.run(
        [ff, "-y", "-i", in_path, "-c", "copy", "-movflags", "+faststart", fast_path],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    final_path = fast_path if (res.returncode == 0 and os.path.exists(fast_path) and os.path.getsize(fast_path) > 0) else in_path

    subprocess.run(
        [ff, "-y", "-ss", "00:00:03", "-i", final_path, "-vframes", "1", "-vf", "scale=320:-1", thumb_path],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    thumb = thumb_path if os.path.exists(thumb_path) and os.path.getsize(thumb_path) > 0 else None

    size_mb = os.path.getsize(final_path) / (1024 * 1024)
    if size_mb <= MAX_TG_MB:
        dur, w, h = _probe_video(final_path)
        return [(final_path, dur, w, h, thumb)]

    dur_total, _, _ = _probe_video(final_path)
    parts_count = int(size_mb // 1800) + 1
    seg_time = max(300, int((dur_total or 3600) / parts_count))
    seg_tmpl = os.path.join(WORK_DIR, f"{tag}_part_%02d.mp4")
    subprocess.run(
        [ff, "-y", "-i", final_path, "-c", "copy", "-map", "0", "-f", "segment",
         "-segment_time", str(seg_time), "-reset_timestamps", "1", "-movflags", "+faststart", seg_tmpl],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    parts = sorted(glob.glob(os.path.join(WORK_DIR, f"{tag}_part_*.mp4")))
    return [(p, *_probe_video(p), thumb) for p in parts] or [(final_path, dur_total, 1280, 720, thumb)]


# =========================================================
# 1. CLOUD APK FACTORY v5.1 (AUTO-MERGE .APKS + LATEST APKTOOL + 4-IN-1 PATCH)
# =========================================================

def _download_latest_github_jar(repo: str, dest_path: str, name_hint: str = ".jar") -> str:
    if os.path.exists(dest_path) and os.path.getsize(dest_path) > 100_000:
        return dest_path
    jar_url = ""
    try:
        with httpx.Client(follow_redirects=True, timeout=30.0) as hc:
            r = hc.get(f"https://api.github.com/repos/{repo}/releases/latest", headers={"User-Agent": "SniperFactory"})
            if r.status_code == 200:
                for asset in r.json().get("assets") or []:
                    u = asset.get("browser_download_url") or ""
                    if u.lower().endswith(".jar") and name_hint.lower() in u.lower():
                        jar_url = u
                        break
            if not jar_url:
                rel = hc.get(f"https://github.com/{repo}/releases/latest", headers={"User-Agent": "Mozilla/5.0"})
                tag = str(rel.url).rstrip("/").split("/")[-1]
                exp = hc.get(f"https://github.com/{repo}/releases/expanded_assets/{tag}", headers={"User-Agent": "Mozilla/5.0"})
                m = re.search(r'href="(/[^"]+\.jar)"', exp.text)
                if m:
                    jar_url = "https://github.com" + m.group(1)
            if jar_url:
                with hc.stream("GET", jar_url) as dl:
                    dl.raise_for_status()
                    with open(dest_path, "wb") as f:
                        for chunk in dl.iter_bytes(65536):
                            f.write(chunk)
                if os.path.getsize(dest_path) > 100_000:
                    return dest_path
    except Exception as e:
        print(f"[GhostBrain] Tool download note ({repo}): {e}")
    return ""


def _ensure_patch_tools():
    if not shutil.which("apk-mitm") or not shutil.which("java"):
        subprocess.run(
            "apt-get -qq update && apt-get -qq install -y openjdk-17-jdk-headless nodejs npm && npm install -g apk-mitm --silent",
            shell=True, check=True
        )
    apkeditor_jar = _download_latest_github_jar("REAndroid/APKEditor", os.path.join(TOOLS_DIR, "APKEditor.jar"), "apkeditor")
    apktool_jar = _download_latest_github_jar("iBotPeaches/Apktool", os.path.join(TOOLS_DIR, "apktool.jar"), "apktool")
    return apkeditor_jar, apktool_jar


def _merge_split_apks_sync(apks_path: str, job_dir: str, apkeditor_jar: str) -> str:
    """Split .apks zip ko 1 single installable .apk mein merge karta hai (Cloud AntiSplit)."""
    splits_dir = os.path.join(job_dir, "splits_extracted")
    os.makedirs(splits_dir, exist_ok=True)
    with zipfile.ZipFile(apks_path, "r") as zf:
        zf.extractall(splits_dir)

    apk_files = []
    for r, _, fs in os.walk(splits_dir):
        for f in fs:
            if f.lower().endswith(".apk"):
                apk_files.append(os.path.join(r, f))

    if not apk_files:
        raise RuntimeError(".apks archive ke andar koi .apk file nahi mili.")

    base_name = re.sub(r"\.(apks|xapk|apkm)$", "", os.path.basename(apks_path), flags=re.IGNORECASE)
    merged_apk = os.path.join(job_dir, f"{base_name}.apk")

    if len(apk_files) == 1:
        shutil.copy2(apk_files[0], merged_apk)
        return merged_apk

    if not apkeditor_jar:
        raise RuntimeError("APKEditor.jar download nahi hua (Split APK merge ke liye zaroori hai).")

    res = subprocess.run(
        ["java", "-Xmx3g", "-jar", apkeditor_jar, "m", "-i", splits_dir, "-o", merged_apk],
        capture_output=True, text=True, timeout=240
    )
    if res.returncode != 0 or not os.path.exists(merged_apk) or os.path.getsize(merged_apk) < 100_000:
        err_tail = (res.stderr or res.stdout or "")[-500:]
        raise RuntimeError(f"APKEditor split-merge fail:\n{err_tail}")
    return merged_apk


def _apply_stealth_smali_patches(decode_dir: str) -> dict:
    """
    4-in-1 Stealth Smali Patcher:
    1) FLAG_SECURE (0x2000 -> 0x0)
    2) VPN Detection Killer: hasTransport(0x4) -> false, tun0/ppp0 -> zzz0/zzz1
    3) Proxy Detection Killer: http.proxyHost / https.proxyHost -> http.nopeHost
    """
    stats = {"flag_secure": 0, "anti_vpn": 0, "anti_proxy": 0}
    vpn_transport_re = re.compile(
        r"(const/4\s+([vp]\d+),\s*0x4\s*\n\s*"
        r"invoke-virtual\s+\{[vp]\d+,\s*\2\},\s*Landroid/net/NetworkCapabilities;->hasTransport\(I\)Z\s*\n\s*)"
        r"move-result\s+([vp]\d+)"
    )

    for root, _, files in os.walk(decode_dir):
        for fn in files:
            if not fn.endswith(".smali"):
                continue
            fp = os.path.join(root, fn)
            try:
                txt = open(fp, "r", encoding="utf-8", errors="ignore").read()
                new_txt = txt

                if "0x2000" in new_txt and ("setFlags" in new_txt or "addFlags" in new_txt):
                    t2 = re.sub(r"(const/16\s+[vp]\d+,\s*)0x2000\b", r"\g<1>0x0", new_txt)
                    if t2 != new_txt:
                        stats["flag_secure"] += 1
                        new_txt = t2

                if "NetworkCapabilities;->hasTransport(I)Z" in new_txt:
                    t2, cnt = vpn_transport_re.subn(r"\g<1>const/4 \g<3>, 0x0", new_txt)
                    if cnt > 0:
                        stats["anti_vpn"] += cnt
                        new_txt = t2

                if "NetworkInterface" in new_txt and ('"tun0"' in new_txt or '"ppp0"' in new_txt):
                    t2 = new_txt.replace('"tun0"', '"zzz0"').replace('"ppp0"', '"zzz1"')
                    if t2 != new_txt:
                        stats["anti_vpn"] += 1
                        new_txt = t2

                if "getProperty" in new_txt and ("http.proxyHost" in new_txt or "https.proxyHost" in new_txt):
                    t2 = (
                        new_txt.replace('"http.proxyHost"', '"http.nopeHost"')
                        .replace('"https.proxyHost"', '"https.nopeHost"')
                        .replace('"http.proxyPort"', '"http.nopePort"')
                    )
                    if t2 != new_txt:
                        stats["anti_proxy"] += 1
                        new_txt = t2

                if new_txt != txt:
                    open(fp, "w", encoding="utf-8").write(new_txt)
            except Exception:
                pass
    return stats


def _run_apk_mitm_with_pty(cmd: list, cwd: str, work_tmp: str):
    """Real PTY ke saath apk-mitm --wait chalata hai taaki pause par 4-in-1 smali patch lag sake."""
    env = os.environ.copy()
    env["TMPDIR"] = work_tmp
    master_fd, slave_fd = pty.openpty()
    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env,
        stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
        close_fds=True
    )
    os.close(slave_fd)

    patch_stats = {"flag_secure": 0, "anti_vpn": 0, "anti_proxy": 0}
    patched_once = False
    logs = []
    deadline = time.time() + 360

    try:
        while time.time() < deadline:
            rlist, _, _ = select.select([master_fd], [], [], 1.0)
            if rlist:
                try:
                    chunk = os.read(master_fd, 4096).decode("utf-8", errors="ignore")
                except OSError:
                    break
                if not chunk:
                    break
                clean = ANSI_RE.sub("", chunk)
                logs.append(clean)
                joined_tail = "".join(logs[-12:]).lower()
                if not patched_once and ("press any key" in joined_tail or "press enter" in joined_tail or "waiting for you" in joined_tail):
                    patched_once = True
                    patch_stats = _apply_stealth_smali_patches(work_tmp)
                    time.sleep(0.5)
                    os.write(master_fd, b"\n")
            elif proc.poll() is not None:
                break
        proc.wait(timeout=30)
    finally:
        try:
            os.close(master_fd)
        except Exception:
            pass

    return proc.returncode, "".join(logs), patch_stats


def run_apk_unpin_sync(in_path: str, job_dir: str):
    apkeditor_jar, apktool_jar = _ensure_patch_tools()

    # Step 1: Agar Split .apks hai to pehle 1 single installable .apk mein merge karo!
    was_merged = False
    target_apk = in_path
    if in_path.lower().endswith((".apks", ".xapk", ".apkm")):
        target_apk = _merge_split_apks_sync(in_path, job_dir, apkeditor_jar)
        was_merged = True

    work_tmp = os.path.join(job_dir, "mitm_tmp")
    os.makedirs(work_tmp, exist_ok=True)

    base_cmd = ["apk-mitm"]
    if apktool_jar:
        base_cmd += ["--apktool", apktool_jar]

    # Step 2: Try with --wait + PTY (4-in-1 Stealth Smali Patch)
    rc, log_out, patch_stats = _run_apk_mitm_with_pty(base_cmd + ["--wait", target_apk], job_dir, work_tmp)
    patched = glob.glob(os.path.join(job_dir, "*-patched.apk"))

    # Step 3: Agar --wait fail ho to direct apk-mitm (SSL Unpin only) try karo
    if not patched:
        shutil.rmtree(work_tmp, ignore_errors=True)
        os.makedirs(work_tmp, exist_ok=True)
        env = os.environ.copy()
        env["TMPDIR"] = work_tmp
        res = subprocess.run(base_cmd + [target_apk], cwd=job_dir, env=env, capture_output=True, text=True, timeout=360)
        log_out = (res.stdout or "") + "\n" + (res.stderr or "")
        patched = glob.glob(os.path.join(job_dir, "*-patched.apk"))

    if not patched:
        clean_err = ANSI_RE.sub("", log_out).strip()[-700:]
        raise RuntimeError(f"apk-mitm fail ho gaya:\n{clean_err}")

    return patched[0], patch_stats, was_merged


async def handle_unpin_part(bot: TelegramClient, msg):
    txt = (msg.raw_text or "").strip()
    m = re.match(r"#UNPIN_PART\s+(\S+)\s+(\d+)/(\d+)\s+(.+)", txt)
    if not m or not msg.document:
        return False

    job_id, part_idx, total_parts, fname = m.group(1), int(m.group(2)), int(m.group(3)), m.group(4).strip()
    job_dir = os.path.join(UNPIN_DIR, job_id)
    os.makedirs(job_dir, exist_ok=True)

    part_path = os.path.join(job_dir, f"part_{part_idx:03d}")
    await bot.download_media(msg, file=part_path)

    buf = state["unpin_buffers"].setdefault(job_id, {"total": total_parts, "filename": fname, "parts": {}})
    buf["parts"][part_idx] = part_path

    if len(buf["parts"]) < total_parts:
        await bot.send_message(CONTROL_CHANNEL_ID, f"Cloud Factory v5.1: Part {len(buf['parts'])}/{total_parts} received ({fname})...")
        return True

    await bot.send_message(
        CONTROL_CHANNEL_ID,
        f"Cloud Factory v5.1: Saare parts mil gaye! Split-Merge + 4-in-1 Patch (SSL + Anti-VPN + Anti-Proxy + Anti-Blackscreen) chal raha hai ({fname})..."
    )
    joined_path = os.path.join(job_dir, fname)
    with open(joined_path, "wb") as out_f:
        for i in range(1, total_parts + 1):
            with open(buf["parts"][i], "rb") as pf:
                shutil.copyfileobj(pf, out_f)

    try:
        patched_file, st, was_merged = await asyncio.to_thread(run_apk_unpin_sync, joined_path, job_dir)
        ul = await bot.upload_file(patched_file, part_size_kb=512)
        merge_note = "Merged Split -> Single APK: YES\n" if was_merged else ""
        await bot.send_file(
            CONTROL_CHANNEL_ID,
            ul,
            caption=(
                f"READY TO INSTALL (1-Tap Single APK)!\n"
                f"File: `{os.path.basename(patched_file)}`\n"
                f"{merge_note}"
                f"SSL Pinning: REMOVED\n"
                f"FLAG_SECURE: {st['flag_secure']} | Anti-VPN: {st['anti_vpn']} | Anti-Proxy: {st['anti_proxy']}\n"
                f"(Purani original app uninstall karke seedha is APK ko tap karke install karein)"
            )
        )
    except Exception as e:
        await bot.send_message(CONTROL_CHANNEL_ID, f"Cloud APK Factory Error:\n`{str(e)[:900]}`")
    finally:
        state["unpin_buffers"].pop(job_id, None)
        shutil.rmtree(job_dir, ignore_errors=True)
    return True


# =========================================================
# 2. SERVER-SIDE 5-VECTOR ASSAULT & AUTO-RESIGNER
# =========================================================

async def replay_signer_blueprint(bp: dict, candidate_url: str = "", item_id: str = "", api_ver: str = None) -> str:
    if not bp or not bp.get("url"):
        return ""
    method = (bp.get("method") or "GET").upper()
    url = bp["url"]
    headers = dict(bp.get("headers") or {})
    body = bp.get("body") or ""
    if api_ver:
        headers["api-version"] = api_ver

    parsed = urlparse(url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    if candidate_url:
        qs["url"] = [candidate_url]
        url = urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))
    elif item_id:
        for k in list(qs.keys()):
            if k.lower() in ("contentid", "videoid", "lessonid", "lectureid", "id"):
                qs[k] = [str(item_id)]
        url = urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))
        if body.lstrip().startswith("{"):
            try:
                jb = json.loads(body)
                for k in ("contentId", "videoId", "lessonId", "lectureId", "id"):
                    if k in jb:
                        jb[k] = item_id
                        break
                body = json.dumps(jb)
            except Exception:
                pass

    try:
        async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=14.0, verify=False) as hc:
            r = await (hc.post(url, content=body) if method == "POST" else hc.get(url))
            if r.status_code == 200:
                clean = (r.text or "").replace("\\/", "/").replace("\\u0026", "&")
                m = VIDEO_URL_RE.search(clean)
                if m:
                    return m.group(0)
    except Exception:
        pass
    return ""


async def _verify_stream_alive(url: str, headers: dict) -> bool:
    try:
        async with httpx.AsyncClient(headers=headers or {"User-Agent": "Mozilla/5.0"}, follow_redirects=True, timeout=10.0, verify=False) as hc:
            r = await hc.get(url, headers={"Range": "bytes=0-1024"})
            if r.status_code in (200, 206):
                txt = (r.text or "")[:400]
                ct = (r.headers.get("content-type") or "").lower()
                return "#EXTM3U" in txt or "mpegurl" in ct or "video" in ct
    except Exception:
        pass
    return False


async def run_cloud_server_assault(job: dict) -> list:
    locked = job.get("locked_candidates") or []
    if not locked:
        return []
    bp = job.get("signer_blueprint") or {}
    demo_url = (job.get("demo_stream_url") or "").strip()
    hdrs = dict(state["live_headers"])

    demo_parsed = urlparse(demo_url) if demo_url.startswith("http") else None
    demo_query = demo_parsed.query if demo_parsed else ""
    demo_host = demo_parsed.netloc if demo_parsed else ""

    unlocked_videos = []
    for lc in locked:
        thumb = (lc.get("thumb_url") or "").split("?")[0]
        base_dir = re.sub(r"/[^/]+\.(png|jpg|jpeg|webp)$", "", thumb, flags=re.IGNORECASE) if thumb else ""
        item_id = str(lc.get("id") or "")
        title = lc.get("title") or "Unlocked Lecture"
        folder = lc.get("folder") or "Assault"

        found = ""
        if bp and item_id:
            for ver in (None, "28", "24", "20", "18"):
                cand = await replay_signer_blueprint(bp, item_id=item_id, api_ver=ver)
                if cand and await _verify_stream_alive(cand, hdrs):
                    found = cand
                    break

        if not found and base_dir.startswith("http"):
            p = urlparse(base_dir)
            mirrors = [
                f"{base_dir}/master.m3u8",
                f"{base_dir}/index.m3u8",
                f"https://media-cdn.classplusapp.com{p.path}/master.m3u8",
                f"https://tencdn.classplusapp.com{p.path}/master.m3u8",
            ]
            if demo_host and demo_host != p.netloc:
                mirrors.insert(0, f"https://{demo_host}{p.path}/master.m3u8")

            for m_url in mirrors:
                if demo_query:
                    with_tok = f"{m_url}?{demo_query}"
                    if await _verify_stream_alive(with_tok, hdrs):
                        found = with_tok
                        break
                if bp:
                    signed = await replay_signer_blueprint(bp, candidate_url=m_url)
                    if signed and await _verify_stream_alive(signed, hdrs):
                        found = signed
                        break
                if await _verify_stream_alive(m_url, hdrs):
                    found = m_url
                    break

        if found:
            unlocked_videos.append({"title": f"[{folder}] 🔓 {title}", "url": found, "id": item_id or found})

    return unlocked_videos


# =========================================================
# 3. AES-128 KEY VAULT DOWNLOADER (Offline Key Injection)
# =========================================================

def download_with_aes_vault_sync(url: str, tag: str, headers: dict, aes_keys: dict):
    ff, _ = _ffmpeg_bins()
    if aes_keys and ".m3u8" in url.lower():
        try:
            with httpx.Client(headers=headers, follow_redirects=True, timeout=20.0, verify=False) as hc:
                r = hc.get(url)
                if r.status_code == 200 and "#EXTM3U" in r.text:
                    playlist_url = str(r.url)
                    text = r.text

                    if "#EXT-X-STREAM-INF" in text:
                        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
                        best_u = ""
                        for ln in lines:
                            if not ln.startswith("#"):
                                best_u = urljoin(playlist_url, ln)
                        if best_u:
                            r2 = hc.get(best_u)
                            if r2.status_code == 200:
                                playlist_url = str(r2.url)
                                text = r2.text

                    if "#EXT-X-KEY" in text:
                        key_file = os.path.join(WORK_DIR, f"{tag}_aes.key")
                        uri_m = re.search(r'URI="([^"]+)"', text)
                        matched_b64 = ""
                        if uri_m:
                            abs_key_url = urljoin(playlist_url, uri_m.group(1))
                            matched_b64 = aes_keys.get(abs_key_url, "")
                            if not matched_b64:
                                for ku, kb in aes_keys.items():
                                    if urlparse(ku).path == urlparse(abs_key_url).path:
                                        matched_b64 = kb
                                        break
                        if not matched_b64 and len(aes_keys) == 1:
                            matched_b64 = next(iter(aes_keys.values()))

                        if matched_b64:
                            with open(key_file, "wb") as kf:
                                kf.write(base64.b64decode(matched_b64))

                            out_lines = []
                            for ln in text.splitlines():
                                s = ln.strip()
                                if s.startswith("#EXT-X-KEY"):
                                    s = re.sub(r'URI="[^"]+"', f'URI="file://{key_file}"', s)
                                    out_lines.append(s)
                                elif s and not s.startswith("#"):
                                    out_lines.append(urljoin(playlist_url, s))
                                else:
                                    out_lines.append(s)

                            local_m3u8 = os.path.join(WORK_DIR, f"{tag}_local.m3u8")
                            open(local_m3u8, "w", encoding="utf-8").write("\n".join(out_lines))
                            out_mp4 = os.path.join(WORK_DIR, f"{tag}.mp4")

                            cmd = [
                                ff, "-y",
                                "-allowed_extensions", "ALL",
                                "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
                                "-i", local_m3u8,
                                "-c", "copy", "-bsf:a", "aac_adtstoasc",
                                out_mp4
                            ]
                            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                            if res.returncode == 0 and os.path.exists(out_mp4) and os.path.getsize(out_mp4) > 50000:
                                return out_mp4
        except Exception as e:
            print(f"[GhostBrain] AES Vault fallback to yt-dlp: {e}")

    out_tmpl = os.path.join(WORK_DIR, f"{tag}.%(ext)s")
    opts = {
        "outtmpl": out_tmpl,
        "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "merge_output_format": "mp4",
        "quiet": True,
        "no_warnings": True,
        "nocheckcertificate": True,
        "http_headers": headers or {"User-Agent": "Mozilla/5.0"},
        "retries": 4,
        "fragment_retries": 6,
        "concurrent_fragment_downloads": 6,
        "ffmpeg_location": ff,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        if info and info.get("requested_downloads"):
            fp = info["requested_downloads"][0].get("filepath")
            if fp and os.path.exists(fp):
                return fp
        cand = ydl.prepare_filename(info) if info else ""
        if cand and os.path.exists(cand):
            return cand
    matches = [p for p in glob.glob(os.path.join(WORK_DIR, f"{tag}.*")) if not p.endswith(".part")]
    if matches:
        return matches[0]
    raise RuntimeError("Download ke baad file nahi mili.")


def cleanup_tag(tag: str):
    for p in glob.glob(os.path.join(WORK_DIR, f"{tag}*")):
        try:
            os.remove(p)
        except Exception:
            pass


# =========================================================
# 4. LEDGER, OFFLINE SWEEP & MAIN WORKER
# =========================================================

async def load_ledger(bot: TelegramClient):
    try:
        full = await bot(GetFullChannelRequest(CONTROL_CHANNEL_ID))
        pinned_id = getattr(full.full_chat, "pinned_msg_id", None)
        if pinned_id:
            msg = await bot.get_messages(CONTROL_CHANNEL_ID, ids=pinned_id)
            if msg and msg.raw_text and "#SNIPER_DONE_V1" in msg.raw_text:
                arr = json.loads(msg.raw_text.split("#SNIPER_DONE_V1", 1)[1].strip())
                state["done_ids"] = set(arr)
                state["ledger_msg_id"] = pinned_id
    except Exception as e:
        print(f"[GhostBrain] Ledger init note: {e}")


async def save_ledger(bot: TelegramClient):
    payload = "#SNIPER_DONE_V1\n" + json.dumps(list(state["done_ids"])[-220:])
    try:
        if state["ledger_msg_id"]:
            await bot.edit_message(CONTROL_CHANNEL_ID, state["ledger_msg_id"], payload)
        else:
            m = await bot.send_message(CONTROL_CHANNEL_ID, payload)
            await bot.pin_message(CONTROL_CHANNEL_ID, m.id, notify=False)
            state["ledger_msg_id"] = m.id
    except Exception:
        pass


async def extract_job_from_msg(client: TelegramClient, msg):
    txt = (msg.raw_text or "").strip()
    if "#TOKEN_UPDATE" in txt:
        try:
            j = json.loads(txt.split("#TOKEN_UPDATE", 1)[1].strip())
            state["live_headers"].update(j.get("headers") or {})
        except Exception:
            pass
        return None
    if "#SNIPER_JOB" not in txt or msg.id in state["processed_job_msgs"]:
        return None
    state["processed_job_msgs"].add(msg.id)
    if msg.document:
        raw_bytes = await client.download_media(msg, bytes)
        if raw_bytes:
            return json.loads(raw_bytes.decode("utf-8", errors="ignore"))
    json_part = txt.split("#SNIPER_JOB", 1)[1].strip()
    return json.loads(json_part) if json_part.startswith("{") else None


async def sweep_offline_jobs(bot: TelegramClient):
    if not TG_SESSION:
        return
    try:
        user = TelegramClient(StringSession(TG_SESSION), API_ID, API_HASH)
        await user.connect()
        if await user.is_user_authorized():
            msgs = [m async for m in user.iter_messages(CONTROL_CHANNEL_ID, limit=40)]
            for m in reversed(msgs):
                job = await extract_job_from_msg(user, m)
                if job:
                    state["job_queue"].append(job)
        await user.disconnect()
    except Exception as e:
        print(f"[GhostBrain] Offline sweep note: {e}")


async def process_job(bot: TelegramClient, job: dict):
    target_id = int(job.get("target_channel") or DEFAULT_TARGET_ID)
    if not target_id:
        await bot.send_message(CONTROL_CHANNEL_ID, "Target Channel ID missing!")
        return

    state["live_headers"].update(job.get("headers") or {})
    aes_keys = job.get("aes_keys") or {}
    signer_bp = job.get("signer_blueprint") or {}
    videos = list(job.get("videos") or [])
    pdfs = list(job.get("pdfs") or [])
    apis = list(job.get("apis") or [])

    if apis:
        try:
            from custom_features import deep_scan_webpage
            for a in apis[:3]:
                scan = await deep_scan_webpage(
                    page_url=a["url"],
                    auth_header=state["live_headers"].get("Authorization", ""),
                    x_access_token=state["live_headers"].get("x-access-token", ""),
                    cookie_str=state["live_headers"].get("Cookie", ""),
                    crawl_folders=True
                )
                for sv in scan.get("videos") or []:
                    videos.append({"order": len(videos) + 1, "title": sv["title"], "url": sv["url"], "id": sv.get("item_id") or sv["url"]})
        except Exception:
            pass

    if job.get("locked_candidates"):
        unlocked = await run_cloud_server_assault(job)
        if unlocked:
            videos.extend(unlocked)
            await bot.send_message(CONTROL_CHANNEL_ID, f"Cloud Server Assault: {len(unlocked)} locked videos unlocked!")

    await bot.send_message(
        CONTROL_CHANNEL_ID,
        f"Job v5.1 Started -> `{target_id}`\nVideos: {len(videos)} | PDFs: {len(pdfs)} | AES Keys: {len(aes_keys)}"
    )

    for idx, v in enumerate(videos, start=1):
        while state["paused"]:
            await asyncio.sleep(2)

        fp = _vid_fingerprint(v)
        if fp in state["done_ids"]:
            continue

        title = v.get("title") or f"Lecture #{idx}"
        url = v.get("url") or ""
        if not url:
            continue

        tag = f"gb5_{int(time.time())}_{idx}"
        state["status"] = "running"
        state["current"] = f"[{idx}/{len(videos)}] {title[:55]}"
        state["skip_current"] = False

        uploaded_ok = False
        last_err = ""
        for attempt in range(2):
            if state["skip_current"]:
                break
            try:
                dl_url = url
                if attempt == 1 and signer_bp:
                    refreshed = await replay_signer_blueprint(signer_bp, candidate_url=url.split("?")[0], item_id=str(v.get("id") or ""))
                    if refreshed:
                        dl_url = refreshed

                hdrs = dict(state["live_headers"])
                hdrs.setdefault("User-Agent", "Mozilla/5.0")
                raw_file = await asyncio.to_thread(download_with_aes_vault_sync, dl_url, tag, hdrs, aes_keys)
                if state["skip_current"]:
                    break

                parts = await asyncio.to_thread(prepare_streamable_mp4, raw_file, tag)
                for p_idx, (p_path, dur, w, h, thumb) in enumerate(parts, start=1):
                    part_suffix = f" (Part {p_idx}/{len(parts)})" if len(parts) > 1 else ""
                    caption = f"Index: {idx:03d}\nTitle: {title}{part_suffix}"
                    while True:
                        try:
                            ul = await bot.upload_file(p_path, part_size_kb=512)
                            await bot.send_file(
                                target_id,
                                ul,
                                caption=caption,
                                thumb=thumb,
                                supports_streaming=True,
                                attributes=[DocumentAttributeVideo(duration=dur, w=w, h=h, supports_streaming=True)]
                            )
                            break
                        except FloodWaitError as fe:
                            await asyncio.sleep(fe.seconds + 5)

                uploaded_ok = True
                break
            except Exception as e:
                last_err = str(e)[:150]
                if attempt == 0 and any(k in last_err.lower() for k in ("401", "403", "forbidden", "expired")):
                    await bot.send_message(
                        CONTROL_CHANNEL_ID,
                        f"Link/Token expire (`{title[:35]}`)! Auto-Resigner retry kar rahe hain (ya 15s mein phone se '🔑 Token' dabao)."
                    )
                    await asyncio.sleep(15)
                else:
                    break
            finally:
                cleanup_tag(tag)

        if state["skip_current"]:
            state["skipped"] += 1
            state["done_ids"].add(fp)
            await save_ledger(bot)
            await bot.send_message(CONTROL_CHANNEL_ID, f"Permanently Skipped: {title[:60]}")
        elif uploaded_ok:
            state["uploaded"] += 1
            state["done_ids"].add(fp)
            await save_ledger(bot)
            await asyncio.sleep(3)
        else:
            state["failed"] += 1
            await bot.send_message(CONTROL_CHANNEL_ID, f"Failed: {title[:55]}\nError: `{last_err}`")

    for p_idx, pdf in enumerate(pdfs, start=1):
        p_fp = _vid_fingerprint(pdf)
        if p_fp in state["done_ids"]:
            continue
        p_url = pdf.get("url") or ""
        p_title = pdf.get("title") or f"Notes #{p_idx}.pdf"
        p_path = os.path.join(WORK_DIR, f"note_{p_idx}.pdf")
        try:
            async with httpx.AsyncClient(headers=state["live_headers"], follow_redirects=True, timeout=40.0, verify=False) as hc:
                r = await hc.get(p_url)
                if r.status_code == 200 and len(r.content) > 500:
                    open(p_path, "wb").write(r.content)
                    await bot.send_file(target_id, p_path, caption=f"PDF Notes: {p_title}")
                    state["done_ids"].add(p_fp)
                    await save_ledger(bot)
        except Exception:
            pass
        finally:
            if os.path.exists(p_path):
                os.remove(p_path)

    state["status"] = "idle"
    state["current"] = "All jobs completed!"
    await bot.send_message(
        CONTROL_CHANNEL_ID,
        f"Job v5.1 Done! Uploaded: {state['uploaded']} | Skipped: {state['skipped']} | Failed: {state['failed']}"
    )


async def worker_loop(bot: TelegramClient):
    while True:
        if state["job_queue"] and not state["paused"]:
            await process_job(bot, state["job_queue"].popleft())
        await asyncio.sleep(2)


async def main():
    try:
        import cryptg  # noqa: F401
        cryptg_ok = True
    except Exception:
        cryptg_ok = False

    bot = TelegramClient(StringSession(), API_ID, API_HASH)
    await bot.start(bot_token=BOT_TOKEN)
    await load_ledger(bot)
    await sweep_offline_jobs(bot)

    @bot.on(events.NewMessage(chats=CONTROL_CHANNEL_ID))
    async def on_control_msg(ev):
        txt = (ev.raw_text or "").strip()
        if txt == "/status":
            await ev.reply(
                f"Ghost Brain v5.1 | Status: `{state['status']}` | Paused: `{state['paused']}`\n"
                f"cryptg Fast Upload: `{cryptg_ok}`\n"
                f"Current: {state['current']}\n"
                f"Uploaded: {state['uploaded']} | Skipped: {state['skipped']} | Failed: {state['failed']}\n"
                f"Queued Jobs: {len(state['job_queue'])}"
            )
            return
        if txt == "/pause":
            state["paused"] = True
            await ev.reply("Paused! Dubara chalane ke liye `/resume` bhejein.")
            return
        if txt == "/resume":
            state["paused"] = False
            await ev.reply("Resumed!")
            return
        if txt == "/skip":
            state["skip_current"] = True
            await ev.reply("Current video permanently skip mark ho gaya.")
            return
        if txt == "/queue":
            await ev.reply(f"Pending Jobs: {len(state['job_queue'])}")
            return

        if txt.startswith("#UNPIN_PART"):
            asyncio.create_task(handle_unpin_part(bot, ev.message))
            return

        job = await extract_job_from_msg(bot, ev.message)
        if job:
            state["job_queue"].append(job)
            await ev.reply(f"Job Queued (#{len(state['job_queue'])})!")

    asyncio.create_task(worker_loop(bot))
    await bot.send_message(
        CONTROL_CHANNEL_ID,
        f"Ghost Brain v5.1 Online! (cryptg={cryptg_ok} | Split-Merge + Latest Apktool + 4-in-1 Factory READY)\nCommands: /status /skip /pause /resume"
    )
    print("[GhostBrain v5.1] Listening on Telegram Control Channel...")
    await bot.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())

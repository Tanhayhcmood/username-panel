import asyncio
import json
import os
import re
import time
import urllib.error
import urllib.request

from telethon import TelegramClient, errors, events, functions
from telethon.sessions import StringSession

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
BOT_TOKEN = os.environ["BOT_TOKEN"]  # از @BotFather
OWNER_ID = int(os.environ["OWNER_ID"])  # آیدی عددی خودت (از @userinfobot)
CHECK_DELAY = float(os.environ.get("CHECK_DELAY", "0.5"))
# چند یوزرنیم همزمان چک بشن (۱ = تست‌شده؛ بیشتر فقط بعد از دیدن لاگ)
CHECK_CONCURRENCY = max(1, int(os.environ.get("CHECK_CONCURRENCY", "1")))
DATA_FILE = os.environ.get("DATA_FILE", "data.json")
PORT = os.environ.get("PORT")  # Render وب‌سرویس این رو ست می‌کنه

# ---------- ذخیره‌سازی ----------
state = {"session": "", "name": "", "targets": [], "armed": False}
if os.path.exists(DATA_FILE):
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            state.update(json.load(f))
    except Exception:
        pass


# سازگاری با نسخه‌ی قبلی (یک یوزرنیم)
if state.get("target") and not state.get("targets"):
    state["targets"] = [state["target"]]
state.pop("target", None)
state.setdefault("targets", [])

NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{4,31}")


def parse_names(text):
    """متن آزاد -> (یوزرنیم‌های معتبر بدون تکرار، موارد نامعتبر)."""
    good, bad, seen = [], [], set()
    for tok in re.split(r"[\s,،;|]+", text):
        tok = re.sub(r"^(https?://)?(t\.me/|telegram\.me/)", "", tok.strip()).lstrip("@")
        if not tok:
            continue
        if NAME_RE.fullmatch(tok):
            if tok.lower() not in seen:
                seen.add(tok.lower())
                good.append(tok)
        else:
            bad.append(tok)
    return good, bad


def save_state():
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)


# ---------- متغیرهای زمان اجرا ----------
bot = TelegramClient(StringSession(), API_ID, API_HASH)
extra_bots = []  # [(client, label)] ربات‌های چک‌کننده‌ی اضافه
user = None   # اکانت اصلی (همونی که یوزرنیم خالی داره)
task = None   # تسک اسنایپر
stats = {"checks": 0, "error": ""}
flow = {"step": None, "client": None, "phone": "", "hash": ""}


def running():
    return task is not None and not task.done()


# ---------- Bot API خام (برای دکمه‌های رنگی) ----------
async def api(method, **params):
    def _call():
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{BOT_TOKEN}/{method}",
            data=json.dumps(params).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as ex:
            try:
                return json.loads(ex.read())
            except Exception:
                return {"ok": False, "description": str(ex)}
        except Exception as ex:
            return {"ok": False, "description": str(ex)}

    return await asyncio.to_thread(_call)


def btn(text, data, style=None):
    b = {"text": text, "callback_data": data}
    if style:  # primary (آبی) | success (سبز) | danger (قرمز)
        b["style"] = style
    return b


def menu(styled=True):
    rows = [
        [btn("📱 ورود به اکانت", "login", "primary")],
        [btn("🎯 تنظیم لیست", "target", "primary"), btn("➕ افزودن", "add", "primary")],
        [btn("➖ حذف", "remove", "primary"), btn("🗑 پاک کردن لیست", "clear", "danger")],
        [btn("▶️ شروع", "start", "success"), btn("⏹ توقف", "stop", "danger")],
        [btn("🩺 تست آمادگی اکانت", "ready", "success")],
        [btn("⚡️ گرفتن الان", "grab", "primary")],
        [btn("📊 وضعیت", "status")],
        [btn("🚪 خروج از اکانت", "logout", "danger")],
    ]
    if not styled:
        for row in rows:
            for b in row:
                b.pop("style", None)
    return {"inline_keyboard": rows}


async def panel(chat_id, text):
    r = await api("sendMessage", chat_id=chat_id, text=text, reply_markup=menu())
    if not r.get("ok"):  # اگه style پشتیبانی نشد، بدون رنگ بفرست
        await api("sendMessage", chat_id=chat_id, text=text, reply_markup=menu(False))


async def panel_edit(chat_id, message_id, text):
    r = await api(
        "editMessageText", chat_id=chat_id, message_id=message_id,
        text=text, reply_markup=menu(),
    )
    if not r.get("ok") and "not modified" not in str(r.get("description", "")):
        await api(
            "editMessageText", chat_id=chat_id, message_id=message_id,
            text=text, reply_markup=menu(False),
        )


def status_text():
    acc = state["name"] or "— وارد نشده —"
    ts = state["targets"]
    if ts:
        shown = "\n".join(f"   • @{t}" for t in ts[:15])
        more = f"\n   … و {len(ts) - 15} مورد دیگه" if len(ts) > 15 else ""
        tgt = f"({len(ts)} مورد)\n{shown}{more}"
    else:
        tgt = "— لیست خالیه —"
    run = "🟢 در حال اجرا" if running() else "🔴 متوقف"
    txt = (
        "🎛 پنل مدیریت\n\n"
        f"👤 اکانت: {acc}\n"
        f"🎯 هدف‌ها: {tgt}\n"
        f"⚙️ وضعیت: {run}\n"
        f"🤖 ربات‌های چک‌کننده: {1 + len(extra_bots)}\n"
        f"🔁 تعداد چک: {stats['checks']}"
    )
    if running() and ts:
        bots = 1 + len(extra_bots)
        every = max(CHECK_DELAY, len(ts) * CHECK_DELAY / (CHECK_CONCURRENCY * bots))
        txt += f"\n⏱ هر یوزرنیم تقریباً هر {every:.1f} ثانیه چک می‌شه"
    if stats["error"]:
        txt += f"\n⚠️ آخرین خطا: {stats['error']}"
    return txt


# ---------- اتصال به اکانت ----------
async def ensure_user():
    global user
    if user is not None:
        return True
    if not state["session"]:
        return False
    c = TelegramClient(StringSession(state["session"]), API_ID, API_HASH)
    await c.connect()
    if not await c.is_user_authorized():
        await c.disconnect()
        state["session"] = ""
        state["name"] = ""
        state["armed"] = False
        save_state()
        return False
    user = c
    return True


# ---------- اسنایپر ----------
def start_sniper():
    global task
    state["armed"] = True
    save_state()
    task = asyncio.create_task(sniper())


def log(*args):
    print(time.strftime("%H:%M:%S"), *args, flush=True)


async def notify(text):
    await api("sendMessage", chat_id=OWNER_ID, text=text)


async def try_grab(target):
    """
    یک بار یوزرنیم رو ست می‌کنه. اگه تلگرام FloodWait داد صبر می‌کنه و دوباره
    می‌ره (چون یوزرنیم آزاده).
    True: گرفته شد | False: هنوز دست کس دیگه‌ست | "remove": قابل گرفتن نیست
    (نامعتبر یا فقط از Fragment).
    """
    while True:
        try:
            await user(functions.account.UpdateUsernameRequest(username=target))
            return True
        except errors.UsernameNotModifiedError:
            return True  # همین الان روی همین اکانته
        except errors.UsernameOccupiedError:
            return False
        except errors.UsernameInvalidError:
            return "remove"
        except errors.FloodWaitError as e:
            stats["error"] = f"FloodWait {e.seconds}s (set)"
            log(stats["error"])
            await notify(
                f"⚠️ @{target} آزاده ولی تلگرام ست کردن یوزرنیم رو روی این اکانت "
                f"حدود {e.seconds // 60} دقیقه بسته. بعد از این مدت خودم دوباره تلاش می‌کنم.\n"
                "اگه عجله داری، یوزرنیم رو با اکانت دیگه‌ای بگیر."
            )
            await asyncio.sleep(e.seconds + 1)
        except Exception as ex:
            text = f"{type(ex).__name__} {ex}".upper()
            if "PURCHASE" in text or "FRAGMENT" in text:
                return "remove"
            stats["error"] = str(ex)[:100]
            log("set error:", str(ex)[:200])
            return False


async def username_state(target, my_id, client=None):
    """
    وضعیت یوزرنیم رو با یکی از ربات‌های چک‌کننده می‌پرسه، نه با اکانت شخصی؛
    پس هیچ محدودیتی روی اکانت شما نمیاد. نتیجه: free | taken | mine
    """
    try:
        r = await (client or bot)(functions.contacts.ResolveUsernameRequest(username=target))
    except errors.UsernameNotOccupiedError:
        return "free"
    peer = getattr(r, "peer", None)
    if my_id is not None and getattr(peer, "user_id", None) == my_id:
        return "mine"
    return "taken"


async def start_checkers():
    """ربات‌های چک‌کننده‌ی اضافه (CHECK_BOT_TOKENS) رو روشن می‌کنه."""
    tokens = [t for t in re.split(r"[\s,;]+", os.environ.get("CHECK_BOT_TOKENS", "")) if t]
    failed = 0
    for i, tok in enumerate(dict.fromkeys(t for t in tokens if t != BOT_TOKEN), 1):
        try:
            c = TelegramClient(StringSession(), API_ID, API_HASH)
            await asyncio.wait_for(c.start(bot_token=tok), 40)
            me = await c.get_me()
            extra_bots.append((c, f"@{me.username}" if me.username else f"checker{i}"))
            log(f"checker bot ready: {extra_bots[-1][1]}")
        except Exception as ex:
            failed += 1
            log(f"checker bot #{i} failed: {type(ex).__name__}")  # توکن رو چاپ نمی‌کنیم
    return failed


async def sniper():
    """
    لیست یوزرنیم‌ها رو دورانی با ربات‌های چک‌کننده چک می‌کنه (اکانت شما هیچ
    درخواستی نمی‌فرسته). هر ربات سرعت و محدودیت خودش رو داره؛ اگه یکی
    FloodWait بخوره بقیه ادامه می‌دن. اولین یوزرنیمی که آزاد بشه یک بار
    روی اکانت ست می‌شه و ربات متوقف می‌شه (یک اکانت فقط یک یوزرنیم داره).
    """
    stats["checks"] = 0
    stats["error"] = ""
    cool = {}  # یوزرنیم -> (تا کی صبر کن، آخرین فاصله) بعد از باخت در ست کردن
    pos = 0
    pool = [{"client": bot, "label": "main"}] + [
        {"client": c, "label": lbl} for c, lbl in extra_bots
    ]
    t_start = time.monotonic()
    for i, c in enumerate(pool):  # شروع‌ها رو پخش کن تا چک‌ها پشت هم نیفتن
        c.update(
            until=0.0, delay=CHECK_DELAY, k=CHECK_CONCURRENCY,
            next=t_start + i * CHECK_DELAY / len(pool),
        )
    try:
        my_id = (await user.get_me()).id
    except Exception:
        my_id = None
    log(f"sniper start: {len(state['targets'])} targets, {len(pool)} checker bots, k={CHECK_CONCURRENCY}")
    blind_notified = False

    async def drop(t, why):
        state["targets"] = [x for x in state["targets"] if x.lower() != t.lower()]
        save_state()
        cool.pop(t.lower(), None)
        await notify(f"🗑 @{t} از لیست برداشته شد: {why}")

    while True:
        targets = list(state["targets"])
        if not targets:
            state["armed"] = False
            save_state()
            await notify("ℹ️ لیست یوزرنیم‌ها خالیه؛ ربات متوقف شد.")
            return
        now = time.monotonic()
        ready = [c for c in pool if c["until"] <= now and c["next"] <= now]
        if not ready:
            wake = min(max(c["until"], c["next"]) for c in pool)
            await asyncio.sleep(min(max(wake - now, 0.005), 1.0))
            continue
        blind_notified = False

        n = len(targets)
        jobs, scanned = [], 0
        for c in ready:
            got = 0
            while got < c["k"] and scanned < n:
                t = targets[(pos + scanned) % n]
                scanned += 1
                if cool.get(t.lower(), (0.0, 0.5))[0] <= now:
                    jobs.append((c, t))
                    got += 1
            if scanned >= n:
                break
        pos = (pos + scanned) % n
        if not jobs:
            await asyncio.sleep(0.2)
            continue
        used = {id(c): c for c, _ in jobs}.values()
        for c in used:
            c["next"] = now + c["delay"]

        results = await asyncio.gather(
            *(username_state(t, my_id, c["client"]) for c, t in jobs), return_exceptions=True
        )
        before = stats["checks"]
        stats["checks"] += len(jobs)
        if stats["checks"] // 200 != before // 200:
            log(f"checks={stats['checks']} targets={n} bots={len(pool)}")

        free, flooded = [], set()
        for (c, t), res in zip(jobs, results):
            if isinstance(res, errors.FloodWaitError):
                flooded.add(id(c))
                c["until"] = time.monotonic() + res.seconds + 1
                c["delay"] = min(c["delay"] * 1.5, 3.0)
                if c["k"] > 1:
                    c["k"] -= 1
                stats["error"] = f"FloodWait {res.seconds}s ({c['label']})"
                log(stats["error"])
            elif isinstance(res, errors.UsernameInvalidError):
                await drop(t, "یوزرنیم نامعتبره")
            elif isinstance(res, BaseException):
                c["until"] = time.monotonic() + 2
                stats["error"] = str(res)[:100]
                log("error:", str(res)[:200])
            elif res == "mine":
                state["armed"] = False
                save_state()
                await notify(f"ℹ️ @{t} همین الان روی اکانت خودته؛ ربات متوقف شد.")
                return
            elif res == "free":
                free.append(t)
            else:  # taken
                cool.pop(t.lower(), None)
        for c in used:
            if id(c) not in flooded:
                c["delay"] = max(CHECK_DELAY, c["delay"] * 0.995)  # کم‌کم به سرعت اولیه

        for t in free:
            t0 = time.monotonic()
            r = await try_grab(t)
            if r is True:
                took = time.monotonic() - t0
                state["armed"] = False
                save_state()
                log(f"grabbed @{t} in {took:.2f}s")
                await notify(
                    f"✅ @{t} روی اکانت ست شد! ({took:.2f} ثانیه)\n"
                    "ربات متوقف شد؛ یک اکانت فقط یک یوزرنیم می‌تونه داشته باشه و بقیه‌ی "
                    "لیست دست‌نخورده موند."
                )
                return
            if r == "remove":
                await drop(t, "نامعتبره یا فقط از Fragment قابل خریده")
            else:  # باختیم یا خطا: بین تلاش‌های ست فاصله بنداز تا اکانت محدود نشه
                prev = cool.get(t.lower(), (0.0, 0.5))[1]
                gap = min(prev * 2, 10.0)
                cool[t.lower()] = (time.monotonic() + gap, gap)

        # همه‌ی ربات‌ها همزمان محدود شدن: چند لحظه چیزی چک نمی‌شه، خبر بده
        now2 = time.monotonic()
        if not blind_notified and all(c["until"] > now2 for c in pool):
            blind_notified = True
            wait = int(min(c["until"] for c in pool) - now2)
            await notify(
                f"⚠️ همه‌ی ربات‌های چک‌کننده موقتاً محدود شدن؛ حدود {wait} ثانیه چیزی چک نمی‌شه. "
                "بعدش خودش ادامه می‌ده. (ربات چک‌کننده‌ی بیشتر یا فاصله‌ی بیشتر کمک می‌کنه.)"
            )


async def readiness():
    """
    بدون تغییر دادن چیزی بررسی می‌کنه که تلگرام ست کردن یوزرنیم رو روی این
    اکانت بسته یا نه: یوزرنیم فعلی رو دوباره ست می‌کنه (تغییری ایجاد نمی‌شه).
    """
    me = await user.get_me()
    try:
        await user(functions.account.UpdateUsernameRequest(username=me.username or ""))
    except errors.UsernameNotModifiedError:
        return True, "✅ اکانت آماده‌ست؛ ست کردن یوزرنیم محدود نیست."
    except errors.FloodWaitError as e:
        return False, (
            f"⛔ تلگرام ست کردن یوزرنیم رو روی این اکانت بسته: "
            f"{e.seconds // 60} دقیقه ({e.seconds} ثانیه) مونده."
        )
    except Exception as ex:
        return None, f"⚠️ نتیجه‌ی تست نامشخصه: {str(ex)[:100]}"
    return True, "✅ اکانت آماده‌ست؛ ست کردن یوزرنیم محدود نیست."


async def grab_now():
    """
    اول با ربات پنل می‌بینه کدوم یوزرنیم آزاده (بدون درخواست از اکانت)؛ فقط
    برای یک یوزرنیم آزاد، یک بار ست می‌کنه.
    """
    global task
    targets = list(state["targets"])
    if not targets:
        return "❌ لیست یوزرنیم‌ها خالیه."
    try:
        my_id = (await user.get_me()).id
    except Exception:
        my_id = None
    for t in targets:
        try:
            st = await username_state(t, my_id)
        except errors.FloodWaitError as e:
            return f"⏳ ربات پنل موقتاً محدوده ({e.seconds} ثانیه)."
        except Exception:
            continue
        if st == "mine":
            return f"ℹ️ @{t} همین الان روی اکانت خودته."
        if st != "free":
            continue
        try:
            await user(functions.account.UpdateUsernameRequest(username=t))
        except errors.UsernameNotModifiedError:
            pass
        except errors.UsernameOccupiedError:
            continue
        except errors.FloodWaitError as e:
            return f"⏳ تلگرام موقتاً ست کردن رو محدود کرده ({e.seconds} ثانیه)."
        except Exception as ex:
            return f"❌ خطا: {str(ex)[:100]}"
        state["armed"] = False
        save_state()
        if running():
            task.cancel()
        return f"✅ @{t} روی اکانت ست شد!"
    return f"هیچ‌کدوم از {len(targets)} یوزرنیم الان آزاد نیست (هیچ درخواستی به اکانت نرفت)."


# ---------- ورود با شماره ----------
async def finish_login(c):
    global user
    if user is not None and user is not c:
        await user.disconnect()
    user = c
    me = await c.get_me()
    state["session"] = c.session.save()
    state["name"] = f"{me.first_name or ''} (+{me.phone})"
    save_state()
    flow["step"] = None
    flow["client"] = None


async def cancel_flow():
    c = flow.get("client")
    flow["step"] = None
    flow["client"] = None
    if c is not None:
        try:
            await c.disconnect()
        except Exception:
            pass


# ---------- پیام‌ها ----------
@bot.on(events.NewMessage(incoming=True))
async def on_message(e):
    if e.sender_id != OWNER_ID or not e.is_private:
        return
    text = (e.raw_text or "").strip()
    step = flow["step"]

    if text == "/cancel":
        await cancel_flow()
        await e.respond("لغو شد.")
        await panel(e.chat_id, status_text())
        return

    if text in ("/start", "/status") or step is None:
        await cancel_flow()
        await panel(e.chat_id, status_text())
        return

    if step == "phone":
        try:
            c = TelegramClient(StringSession(), API_ID, API_HASH)
            await c.connect()
            sent = await c.send_code_request(text)
            flow.update(client=c, phone=text, hash=sent.phone_code_hash, step="code")
            await e.respond(
                "کد ورود به تلگرامت ارسال شد.\n"
                "⚠️ کد رو با فاصله یا خط تیره بفرست (مثلاً 1-2-3-4-5)، "
                "وگرنه تلگرام کد رو باطل می‌کنه.\n"
                "برای لغو: /cancel"
            )
        except Exception as ex:
            flow["step"] = None
            await e.respond(f"❌ خطا: {ex}")
            await panel(e.chat_id, status_text())

    elif step == "code":
        digits = re.sub(r"\D", "", text)
        try:
            await e.delete()
        except Exception:
            pass
        c = flow["client"]
        try:
            await c.sign_in(flow["phone"], digits, phone_code_hash=flow["hash"])
            await finish_login(c)
            await e.respond("✅ وارد شد.")
            await panel(e.chat_id, status_text())
        except errors.SessionPasswordNeededError:
            flow["step"] = "password"
            await e.respond("🔐 رمز تأیید دو مرحله‌ای رو بفرست:")
        except (errors.PhoneCodeInvalidError, errors.PhoneCodeExpiredError):
            await cancel_flow()
            await e.respond("❌ کد اشتباه یا منقضی شده. دوباره از منو شروع کن.")
            await panel(e.chat_id, status_text())
        except Exception as ex:
            await cancel_flow()
            await e.respond(f"❌ خطا: {ex}")
            await panel(e.chat_id, status_text())

    elif step == "password":
        try:
            await e.delete()
        except Exception:
            pass
        c = flow["client"]
        try:
            await c.sign_in(password=text)
            await finish_login(c)
            await e.respond("✅ وارد شد.")
            await panel(e.chat_id, status_text())
        except Exception as ex:
            await cancel_flow()
            await e.respond(f"❌ رمز اشتباهه یا خطا: {ex}")
            await panel(e.chat_id, status_text())

    elif step in ("target", "add", "remove"):
        flow["step"] = None
        good, bad = parse_names(text)
        if not good:
            await e.respond("❌ هیچ یوزرنیم معتبری پیدا نشد (۵ تا ۳۲ حرف، انگلیسی/عدد/_). چیزی عوض نشد.")
            await panel(e.chat_id, status_text())
            return
        if step == "target":
            state["targets"] = good
            note = f"🎯 لیست جدید: {len(good)} یوزرنیم"
        elif step == "add":
            have = {t.lower() for t in state["targets"]}
            added = [t for t in good if t.lower() not in have]
            state["targets"] = state["targets"] + added
            note = f"➕ {len(added)} یوزرنیم اضافه شد (کل: {len(state['targets'])})"
        else:
            rm = {t.lower() for t in good}
            before = len(state["targets"])
            state["targets"] = [t for t in state["targets"] if t.lower() not in rm]
            note = f"➖ {before - len(state['targets'])} یوزرنیم حذف شد (کل: {len(state['targets'])})"
        save_state()
        if bad:
            note += "\n⚠️ نامعتبر و نادیده گرفته شد: " + ", ".join(bad[:10])
        if running():
            note += "\n(ربات روشنه و همین الان لیست جدید رو چک می‌کنه)"
        await e.respond(note)
        await panel(e.chat_id, status_text())


# ---------- دکمه‌ها ----------
@bot.on(events.CallbackQuery)
async def on_button(e):
    global task, user
    if e.sender_id != OWNER_ID:
        return await e.answer("دسترسی نداری.", alert=True)
    d = e.data

    async def refresh():
        await panel_edit(e.chat_id, e.message_id, status_text())

    if d == b"login":
        flow["step"] = "phone"
        await e.answer()
        await e.respond(
            "شماره اکانت رو با کد کشور بفرست (مثلاً +98912xxxxxxx):\n"
            "برای لغو: /cancel"
        )

    elif d == b"target":
        flow["step"] = "target"
        await e.answer()
        await e.respond(
            "یوزرنیم‌ها رو بفرست؛ هر کدوم توی یک خط (یا با فاصله/ویرگول جدا).\n"
            "لیست قبلی با این لیست جایگزین می‌شه:"
        )

    elif d == b"add":
        flow["step"] = "add"
        await e.answer()
        await e.respond("یوزرنیم‌هایی که می‌خوای به لیست اضافه بشن رو بفرست:")

    elif d == b"remove":
        flow["step"] = "remove"
        await e.answer()
        await e.respond("یوزرنیم‌هایی که می‌خوای از لیست حذف بشن رو بفرست:")

    elif d == b"clear":
        state["targets"] = []
        save_state()
        await e.answer("لیست پاک شد 🗑")
        await refresh()

    elif d == b"start":
        if running():
            return await e.answer("از قبل در حال اجراست.", alert=True)
        if not await ensure_user():
            return await e.answer("اول وارد اکانت شو.", alert=True)
        if not state["targets"]:
            return await e.answer("اول لیست یوزرنیم‌ها رو تنظیم کن.", alert=True)
        start_sniper()
        await e.answer("شروع شد ✅")
        await refresh()

    elif d == b"ready":
        if not await ensure_user():
            return await e.answer("اول وارد اکانت شو.", alert=True)
        await e.answer("در حال تست 🩺")
        _, text = await readiness()
        await e.respond(text)
        await panel(e.chat_id, status_text())

    elif d == b"grab":
        if not await ensure_user():
            return await e.answer("اول وارد اکانت شو.", alert=True)
        if not state["targets"]:
            return await e.answer("اول لیست یوزرنیم‌ها رو تنظیم کن.", alert=True)
        await e.answer("در حال گرفتن ⚡️")
        await e.respond(await grab_now())
        await panel(e.chat_id, status_text())

    elif d == b"stop":
        state["armed"] = False
        save_state()
        if running():
            task.cancel()
        await e.answer("متوقف شد ⏹")
        await asyncio.sleep(0.2)
        await refresh()

    elif d == b"status":
        await e.answer()
        await refresh()

    elif d == b"logout":
        state["armed"] = False
        if running():
            task.cancel()
        if user is not None:
            try:
                await user.log_out()
            except Exception:
                pass
            user = None
        state["session"] = ""
        state["name"] = ""
        save_state()
        await e.answer("خارج شدی.")
        await refresh()


# ---------- وب‌سرور کوچک (فقط برای Render وب‌سرویس) ----------
async def keepalive():
    if not PORT:
        return

    async def handle(reader, writer):
        try:
            await reader.read(1024)
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\n\r\nok"
            )
            await writer.drain()
        finally:
            writer.close()

    await asyncio.start_server(handle, "0.0.0.0", int(PORT))


async def main():
    await bot.start(bot_token=BOT_TOKEN)
    await api(
        "setMyCommands",
        commands=[
            {"command": "start", "description": "باز کردن پنل"},
            {"command": "status", "description": "وضعیت"},
            {"command": "cancel", "description": "لغو ورود به اکانت"},
        ],
    )
    await ensure_user()
    failed = await start_checkers()
    if extra_bots or failed:
        msg = f"🤖 {len(extra_bots)} ربات چک‌کننده‌ی اضافه روشن شد (به‌علاوه‌ی ربات اصلی)."
        if failed:
            msg += f"\n⚠️ {failed} توکن کار نکرد (توکن اشتباه یا ربات حذف‌شده)."
        await api("sendMessage", chat_id=OWNER_ID, text=msg)
    # اگه قبل از ری‌استارت در حال انتظار بود، خودکار ادامه بده
    if state["armed"] and state["targets"] and user is not None:
        start_sniper()
        await api(
            "sendMessage", chat_id=OWNER_ID,
            text=f"🔄 ربات دوباره روشن شد و منتظر {len(state['targets'])} یوزرنیم هست.",
        )
    await keepalive()
    print("پنل آماده‌ست. توی تلگرام /start بزن.")
    await bot.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())

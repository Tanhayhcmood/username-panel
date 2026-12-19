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
DATA_FILE = os.environ.get("DATA_FILE", "data.json")
PORT = os.environ.get("PORT")  # Render وب‌سرویس این رو ست می‌کنه

# ---------- ذخیره‌سازی ----------
state = {"session": "", "name": "", "target": "", "armed": False}
if os.path.exists(DATA_FILE):
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            state.update(json.load(f))
    except Exception:
        pass


def save_state():
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)


# ---------- متغیرهای زمان اجرا ----------
bot = TelegramClient(StringSession(), API_ID, API_HASH)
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
        [btn("🎯 تنظیم یوزرنیم هدف", "target", "primary")],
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
    tgt = f"@{state['target']}" if state["target"] else "— تنظیم نشده —"
    run = "🟢 در حال اجرا" if running() else "🔴 متوقف"
    txt = (
        "🎛 پنل مدیریت\n\n"
        f"👤 اکانت: {acc}\n"
        f"🎯 هدف: {tgt}\n"
        f"⚙️ وضعیت: {run}\n"
        f"🔁 تعداد چک: {stats['checks']}"
    )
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
    می‌ره (چون یوزرنیم آزاده). True: گرفته شد | False: دست کس دیگه‌ست.
    """
    while True:
        try:
            await user(functions.account.UpdateUsernameRequest(username=target))
            return True
        except errors.UsernameNotModifiedError:
            return True  # همین الان روی همین اکانته
        except errors.UsernameOccupiedError:
            return False
        except errors.FloodWaitError as e:
            stats["error"] = f"FloodWait {e.seconds}s (set)"
            log(stats["error"])
            await notify(
                f"⚠️ @{target} آزاده ولی تلگرام ست کردن یوزرنیم رو روی این اکانت "
                f"حدود {e.seconds // 60} دقیقه بسته. بعد از این مدت خودم دوباره تلاش می‌کنم.\n"
                "اگه عجله داری، یوزرنیم رو با اکانت دیگه‌ای بگیر."
            )
            await asyncio.sleep(e.seconds + 1)


async def username_state(target, my_id):
    """
    وضعیت یوزرنیم رو با خود ربات پنل می‌پرسه، نه با اکانت شخصی؛ پس هیچ
    محدودیتی روی اکانت شما نمیاد. نتیجه: free | taken | mine
    """
    try:
        r = await bot(functions.contacts.ResolveUsernameRequest(username=target))
    except errors.UsernameNotOccupiedError:
        return "free"
    peer = getattr(r, "peer", None)
    if my_id is not None and getattr(peer, "user_id", None) == my_id:
        return "mine"
    return "taken"


async def sniper():
    """
    فقط وضعیت یوزرنیم رو (با ربات پنل) چک می‌کنه. اکانت شما هیچ درخواستی
    نمی‌فرسته تا وقتی یوزرنیم آزاد بشه؛ اون لحظه فقط یک بار ست می‌کنه.
    """
    target = state["target"]
    stats["checks"] = 0
    stats["error"] = ""
    delay = CHECK_DELAY
    try:
        my_id = (await user.get_me()).id
    except Exception:
        my_id = None
    log(f"sniper start @{target}")
    while True:
        try:
            stats["checks"] += 1
            if stats["checks"] % 200 == 0:
                log(f"checks={stats['checks']} delay={delay:.2f}")
            st = await username_state(target, my_id)
            if st == "mine":
                state["armed"] = False
                save_state()
                await notify(f"ℹ️ @{target} همین الان روی اکانت خودته.")
                return
            if st == "free":
                t0 = time.monotonic()
                if await try_grab(target):
                    took = time.monotonic() - t0
                    state["armed"] = False
                    save_state()
                    log(f"grabbed @{target} in {took:.2f}s")
                    await notify(f"✅ @{target} روی اکانت ست شد! ({took:.2f} ثانیه)")
                    return
                # یکی زودتر گرفت؛ ادامه می‌دیم
        except errors.UsernameInvalidError:
            state["armed"] = False
            save_state()
            await notify("❌ یوزرنیم نامعتبره.")
            return
        except errors.FloodWaitError as e:
            # محدودیت مال خود ربات پنله، نه اکانت شما
            stats["error"] = f"FloodWait {e.seconds}s (bot)"
            log(stats["error"])
            delay = min(delay * 1.5, 3.0)
            await asyncio.sleep(e.seconds + 1)
            continue
        except Exception as e:
            stats["error"] = str(e)[:100]
            log("error:", str(e)[:200])
            await asyncio.sleep(2)
            continue
        delay = max(CHECK_DELAY, delay * 0.995)  # کم‌کم به سرعت اولیه برگرد
        await asyncio.sleep(delay)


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
    """گرفتن فوری با یک تلاش (بعد از اینکه خودت یوزرنیم رو آزاد کردی)."""
    target = state["target"]
    try:
        await user(functions.account.UpdateUsernameRequest(username=target))
    except errors.UsernameNotModifiedError:
        pass
    except errors.UsernameOccupiedError:
        return "❌ هنوز آزاد نیست یا یکی گرفتتش. چند ثانیه بعد دوباره بزن."
    except errors.UsernameInvalidError:
        return "❌ یوزرنیم نامعتبره."
    except errors.FloodWaitError as e:
        return f"⏳ تلگرام موقتاً ست کردن رو محدود کرده ({e.seconds} ثانیه)."
    except Exception as ex:
        return f"❌ خطا: {str(ex)[:100]}"
    global task
    state["armed"] = False
    save_state()
    if running():
        task.cancel()
    return f"✅ @{target} روی اکانت ست شد!"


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

    elif step == "target":
        name = text.lstrip("@")
        flow["step"] = None
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", name):
            await e.respond("❌ یوزرنیم نامعتبره (۵ تا ۳۲ حرف، انگلیسی/عدد/_).")
        else:
            state["target"] = name
            save_state()
            await e.respond(f"🎯 هدف: @{name}")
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
        await e.respond("یوزرنیم هدف رو بفرست (مثلاً @myname):")

    elif d == b"start":
        if running():
            return await e.answer("از قبل در حال اجراست.", alert=True)
        if not await ensure_user():
            return await e.answer("اول وارد اکانت شو.", alert=True)
        if not state["target"]:
            return await e.answer("اول یوزرنیم هدف رو تنظیم کن.", alert=True)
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
        if not state["target"]:
            return await e.answer("اول یوزرنیم هدف رو تنظیم کن.", alert=True)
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
    # اگه قبل از ری‌استارت در حال انتظار بود، خودکار ادامه بده
    if state["armed"] and state["target"] and user is not None:
        start_sniper()
        await api(
            "sendMessage", chat_id=OWNER_ID,
            text=f"🔄 ربات دوباره روشن شد و منتظر @{state['target']} هست.",
        )
    await keepalive()
    print("پنل آماده‌ست. توی تلگرام /start بزن.")
    await bot.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())

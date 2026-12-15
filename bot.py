import asyncio
import sqlite3
import logging
import os
import random
import string
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from telegram import Update, ReplyKeyboardMarkup, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler, ConversationHandler,
    ContextTypes, CallbackQueryHandler, filters
)

# ═══════════════════════════════════════════════════════════
# ⬇️⬇️ فقط این دو خط را پر کنید ⬇️⬇️
BOT_TOKEN = "8902709800:AAF4a0qeKAQYDap2kcP1Heb_okF9tgfReG0"
ADMIN_ID  = 8401651348
# ═══════════════════════════════════════════════════════════

try:
    ADMIN_ID = int(ADMIN_ID)
except ValueError:
    raise ValueError("آیدی ادمین (ADMIN_ID) حتماً باید عدد باشد!")

logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logger = logging.getLogger(__name__)

MIN_WITHDRAW    = 1_000_000
MAX_WITHDRAW    = 50_000_000_000
REFERRAL_REWARD = 1_000_000

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, 'bot.db')

# ═══════════════ سرور سلامت (برای Render) ═══════════════
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-type', 'text/plain; charset=utf-8')
        self.end_headers()
        self.wfile.write(b'OK - Bot is running')

    def log_message(self, format, *args):
        # جلوگیری از پر شدن لاگ با درخواست‌های Health Check
        pass

def start_health_check_server():
    port = int(os.environ.get("PORT", "8080"))
    server = HTTPServer(('0.0.0.0', port), HealthCheckHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    logger.info(f"Health check server started on port {port}")

# ═══════════════ دیتابیس ═══════════════
def db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn

def init_db():
    conn = db()
    try:
        c = conn.cursor()
        c.execute('''CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY, username TEXT, balance INTEGER DEFAULT 0, referrer_id INTEGER)''')
        c.execute('''CREATE TABLE IF NOT EXISTS withdrawals (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, amount INTEGER,
            card TEXT, status TEXT DEFAULT 'pending', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
        c.execute('''CREATE TABLE IF NOT EXISTS gift_codes (
            code TEXT PRIMARY KEY, amount INTEGER, capacity INTEGER, used_count INTEGER DEFAULT 0)''')
        c.execute('''CREATE TABLE IF NOT EXISTS gift_code_uses (
            code TEXT, user_id INTEGER, used_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (code, user_id))''')
        conn.commit()
        logger.info("Database initialized successfully")
    finally:
        conn.close()

def ensure_user(uid, uname=None, ref=None):
    conn = db()
    try:
        c = conn.cursor()
        c.execute("SELECT 1 FROM users WHERE user_id=?", (uid,))
        if c.fetchone():
            if uname:
                c.execute("UPDATE users SET username=? WHERE user_id=? AND (username IS NULL OR username != ?)", (uname, uid, uname))
                conn.commit()
            return False
        c.execute("INSERT INTO users (user_id, username, referrer_id) VALUES (?,?,?)", (uid, uname, ref))
        conn.commit()
        logger.info(f"New user created: {uid}")
        return True
    finally:
        conn.close()

def get_user(uid):
    conn = db()
    try:
        c = conn.cursor()
        c.execute("SELECT * FROM users WHERE user_id=?", (uid,))
        return c.fetchone()
    finally:
        conn.close()

def add_balance(uid, amount):
    conn = db()
    try:
        c = conn.cursor()
        c.execute("UPDATE users SET balance = balance + ? WHERE user_id=?", (amount, uid))
        if c.rowcount == 0:
            c.execute("INSERT INTO users (user_id, balance) VALUES (?, ?)", (uid, amount))
            logger.info(f"User {uid} auto-created with balance {amount}")
        conn.commit()
        logger.info(f"Balance added: uid={uid}, amount={amount}")
    finally:
        conn.close()

def get_withdrawal(wid):
    conn = db()
    try:
        c = conn.cursor()
        c.execute("SELECT * FROM withdrawals WHERE id=?", (wid,))
        return c.fetchone()
    finally:
        conn.close()

def update_withdrawal_status(wid, status):
    conn = db()
    try:
        c = conn.cursor()
        c.execute("UPDATE withdrawals SET status=? WHERE id=?", (status, wid))
        conn.commit()
    finally:
        conn.close()

def atomic_withdraw(uid, amount, card):
    conn = db()
    try:
        c = conn.cursor()
        c.execute("UPDATE users SET balance = balance - ? WHERE user_id=? AND balance >= ?", (amount, uid, amount))
        if c.rowcount == 0:
            return None
        c.execute("INSERT INTO withdrawals (user_id, amount, card) VALUES (?,?,?)", (uid, amount, card))
        wid = c.lastrowid
        conn.commit()
        logger.info(f"Withdrawal created: wid={wid}, uid={uid}, amount={amount}")
        return wid
    finally:
        conn.close()

def create_gift_code_db(amount, capacity):
    conn = db()
    try:
        c = conn.cursor()
        for _ in range(10):
            code = ''.join(random.choices(string.ascii_uppercase + string.digits, k=10))
            try:
                c.execute("INSERT INTO gift_codes (code, amount, capacity) VALUES (?, ?, ?)", (code, amount, capacity))
                conn.commit()
                logger.info(f"Gift code created: {code}, amount={amount}, capacity={capacity}")
                return code
            except sqlite3.IntegrityError:
                continue
        return None
    finally:
        conn.close()

def atomic_redeem_code(uid, code_text):
    conn = db()
    try:
        c = conn.cursor()
        code_text = code_text.upper().strip()
        logger.info(f"Redeem attempt: uid={uid}, code={code_text}")

        c.execute("SELECT amount, capacity, used_count FROM gift_codes WHERE code=?", (code_text,))
        row = c.fetchone()
        if not row:
            logger.warning(f"Code not found: {code_text}")
            return False, "کد هدیه نامعتبر است."

        amount, capacity, used_count = row

        if capacity != -1 and used_count >= capacity:
            return False, "ظرفیت استفاده از این کد هدیه تکمیل شده است."

        c.execute("SELECT 1 FROM gift_code_uses WHERE code=? AND user_id=?", (code_text, uid))
        if c.fetchone():
            return False, "شما قبلاً از این کد هدیه استفاده کرده‌اید."

        c.execute("INSERT INTO gift_code_uses (code, user_id) VALUES (?,?)", (code_text, uid))
        c.execute("UPDATE gift_codes SET used_count = used_count + 1 WHERE code=?", (code_text,))
        c.execute("UPDATE users SET balance = balance + ? WHERE user_id=?", (amount, uid))
        if c.rowcount == 0:
            c.execute("INSERT INTO users (user_id, balance) VALUES (?, ?)", (uid, amount))

        conn.commit()
        logger.info(f"Code redeemed: uid={uid}, code={code_text}, amount={amount}")
        return True, amount
    except Exception as e:
        conn.rollback()
        logger.error(f"DB error in redeem_code: {e}")
        return False, "خطایی رخ داد. لطفا بعدا تلاش کنید."
    finally:
        conn.close()

# ═══════════════ ابزارها و کیبوردها ═══════════════
def get_main_keyboard(user_id):
    kb = [["💬 پشتیبانی", "👥 دعوت دوستان"], ["💰 موجودی", "🏧 برداشت"], ["🎁 کد هدیه"]]
    if user_id == ADMIN_ID:
        kb.append(["⚙️ پنل ادمین"])
    return ReplyKeyboardMarkup(kb, resize_keyboard=True)

cancel_kb = ReplyKeyboardMarkup([["❌ کنسل"]], resize_keyboard=True)

def to_english_digits(text):
    return text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))

SUPPORT_INPUT, WITHDRAW_AMOUNT, WITHDRAW_CARD, ADMIN_REPLY, USER_GIFT, ADMIN_GIFT_AMOUNT, ADMIN_GIFT_CAPACITY, ADMIN_GIFT_CONFIRM = range(8)

# ═══════════════ استارت و منو ═══════════════
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    user = update.effective_user

    ref_id = None
    if context.args and context.args[0].isdigit():
        rid = int(context.args[0])
        if rid != user.id and get_user(rid):
            ref_id = rid

    is_new = ensure_user(user.id, user.username, ref_id if ref_id else None)

    if is_new and ref_id:
        add_balance(ref_id, REFERRAL_REWARD)
        try:
            await context.bot.send_message(ref_id, f"🎉 یک کاربر جدید با لینک دعوت شما پیوست!\n💰 {REFERRAL_REWARD:,} میو پوینت اضافه شد.")
        except Exception as e:
            logger.error(f"Referral reward notification failed: {e}")

    await update.message.reply_text(
        "سلام گلاب به ربات میو پوینت رایگان خوش اومدی 🌸",
        reply_markup=get_main_keyboard(user.id)
    )
    return ConversationHandler.END

async def balance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    row = get_user(update.effective_user.id)
    bal = row[2] if row else 0
    await update.message.reply_text(
        f"💰 موجودی فعلی شما:\n\n{bal:,} میو پوینت",
        reply_markup=get_main_keyboard(update.effective_user.id)
    )

async def invite(update: Update, context: ContextTypes.DEFAULT_TYPE):
    me = await context.bot.get_me()
    link = f"https://t.me/{me.username}?start={update.effective_user.id}"
    await update.message.reply_text(
        f"👥 لینک دعوت اختصاصی شما:\n\n{link}\n\n🎁 با هر دعوت موفق، {REFERRAL_REWARD:,} میو پوینت دریافت کنید!",
        reply_markup=get_main_keyboard(update.effective_user.id)
    )

async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ دسترسی غیرمجاز.", reply_markup=get_main_keyboard(update.effective_user.id))
        return ConversationHandler.END

    admin_kb = ReplyKeyboardMarkup([["🎁 ساخت کد هدیه"], ["🔙 بازگشت به منو"]], resize_keyboard=True)
    await update.message.reply_text("به پنل ادمین خوش آمدید.", reply_markup=admin_kb)
    return ConversationHandler.END

async def back_to_main(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("منوی اصلی", reply_markup=get_main_keyboard(update.effective_user.id))
    return ConversationHandler.END

# ═══════════════ پشتیبانی ═══════════════
async def support_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("لطفا متن سوال خود را وارد کنید", reply_markup=cancel_kb)
    return SUPPORT_INPUT

async def support_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("به صفحه اصلی بازگشتید.", reply_markup=get_main_keyboard(update.effective_user.id))
    return ConversationHandler.END

async def support_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    text = update.message.text
    main_kb = get_main_keyboard(u.id)

    if not text:
        await update.message.reply_text("❌ لطفا فقط متن ارسال کنید.", reply_markup=cancel_kb)
        return SUPPORT_INPUT
    if "موجودی" in text:
        await balance(update, context)
        return ConversationHandler.END
    if "دعوت" in text:
        await invite(update, context)
        return ConversationHandler.END
    if "برداشت" in text:
        await withdraw_start(update, context)
        return WITHDRAW_AMOUNT
    if "کد هدیه" in text:
        await user_gift_start(update, context)
        return USER_GIFT
    if "پنل ادمین" in text and u.id == ADMIN_ID:
        await admin_panel(update, context)
        return ConversationHandler.END
    if "بازگشت" in text:
        await update.message.reply_text("منوی اصلی", reply_markup=main_kb)
        return ConversationHandler.END

    reply_btn = InlineKeyboardButton("✅ پاسخ به پیام", callback_data=f"reply_{u.id}")
    reply_kb = InlineKeyboardMarkup([[reply_btn]])

    try:
        await context.bot.send_message(
            ADMIN_ID,
            f"📩 پیام پشتیبانی جدید\n\n👤 آیدی: {u.id}\n🔗 یوزرنیم: @{u.username if u.username else 'ندارد'}\n\n💬 متن:\n{text}",
            reply_markup=reply_kb
        )
        await update.message.reply_text("✅ پیام شما برای پشتیبانی ارسال شد.", reply_markup=main_kb)
    except Exception as e:
        logger.error(f"Support message send error: {e}")
        await update.message.reply_text("❌ خطا در ارسال پیام.", reply_markup=main_kb)
    return ConversationHandler.END

# ═══════════════ پاسخ ادمین ═══════════════
async def admin_reply_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        await query.answer("⛔ دسترسی غیرمجاز", show_alert=True)
        return ConversationHandler.END

    try:
        parts = query.data.split("_")
        if len(parts) != 2:
            await query.answer("❌ داده نامعتبر")
            return ConversationHandler.END
        target_uid = int(parts[1])
        context.user_data['reply_to_user'] = target_uid
    except Exception as e:
        logger.error(f"Reply callback parse error: {e}")
        await query.answer("❌ داده نامعتبر")
        return ConversationHandler.END

    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass

    await query.answer()
    await context.bot.send_message(
        chat_id=ADMIN_ID,
        text=f"لطفا جواب خود را وارد کنید (برای کاربر {target_uid}):",
        reply_markup=cancel_kb
    )
    return ADMIN_REPLY

async def admin_reply_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    target_uid = context.user_data.get('reply_to_user')
    text = update.message.text

    if not text:
        await update.message.reply_text("❌ لطفا فقط متن ارسال کنید.", reply_markup=cancel_kb)
        return ADMIN_REPLY

    if text in ["⚙️ پنل ادمین", "🎁 ساخت کد هدیه", "🔙 بازگشت به منو"]:
        await update.message.reply_text("شما در حال پاسخ به کاربر هستید! ابتدا روی ❌ کنسل بزنید.", reply_markup=cancel_kb)
        return ADMIN_REPLY

    if not target_uid:
        await update.message.reply_text("❌ خطا: کاربر پیدا نشد.", reply_markup=get_main_keyboard(update.effective_user.id))
        return ConversationHandler.END

    try:
        await context.bot.send_message(chat_id=target_uid, text=f"📬 پاسخ پشتیبانی:\n\n{text}")
        await update.message.reply_text("✅ پاسخ پیام ارسال شد.", reply_markup=get_main_keyboard(update.effective_user.id))
    except Exception as e:
        logger.error(f"Admin reply send error: {e}")
        await update.message.reply_text("❌ ارسال پاسخ پیام با خطا مواجه شد.", reply_markup=get_main_keyboard(update.effective_user.id))

    context.user_data.clear()
    return ConversationHandler.END

# ═══════════════ سیستم کد هدیه (کاربر) ═══════════════
async def user_gift_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("لطفا کد هدیه ۱۰ رقمی خود را وارد کنید:", reply_markup=cancel_kb)
    return USER_GIFT

async def user_gift_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    u = update.effective_user
    main_kb = get_main_keyboard(u.id)

    if "موجودی" in text:
        await balance(update, context)
        return ConversationHandler.END
    if "دعوت" in text:
        await invite(update, context)
        return ConversationHandler.END
    if "پشتیبانی" in text:
        await support_start(update, context)
        return SUPPORT_INPUT
    if "برداشت" in text:
        await withdraw_start(update, context)
        return WITHDRAW_AMOUNT
    if "پنل ادمین" in text and u.id == ADMIN_ID:
        await admin_panel(update, context)
        return ConversationHandler.END
    if "بازگشت" in text or "کنسل" in text:
        await update.message.reply_text("لغو شد.", reply_markup=main_kb)
        return ConversationHandler.END

    success, result = atomic_redeem_code(u.id, text)
    if success:
        await update.message.reply_text(
            f"🎉 تبریک! کد هدیه با موفقیت ثبت شد.\n💰 {result:,} میو پوینت به موجودی شما اضافه شد.",
            reply_markup=main_kb
        )
        context.user_data.clear()
        return ConversationHandler.END
    else:
        await update.message.reply_text(
            f"❌ {result}\nلطفا کد را دوباره وارد کنید یا روی کنسل بزنید.",
            reply_markup=cancel_kb
        )
        return USER_GIFT

# ═══════════════ سیستم ساخت کد (ادمین) ═══════════════
async def admin_gift_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return ConversationHandler.END
    await update.message.reply_text("مقداری که کد هدیه به کاربر هدیه می‌دهد چقدر باشد؟", reply_markup=cancel_kb)
    return ADMIN_GIFT_AMOUNT

async def admin_gift_amount(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return ConversationHandler.END
    text = to_english_digits(update.message.text).replace(",", "").replace(" ", "").strip()

    if "پنل ادمین" in text or "بازگشت" in text:
        await admin_panel(update, context)
        return ConversationHandler.END
    if "کنسل" in text:
        await update.message.reply_text("لغو شد.", reply_markup=get_main_keyboard(ADMIN_ID))
        return ConversationHandler.END

    if not text.isdigit() or int(text) <= 0:
        await update.message.reply_text("❌ لطفا یک عدد بزرگتر از صفر ارسال کنید.")
        return ADMIN_GIFT_AMOUNT

    context.user_data['gift_amount'] = int(text)

    unlimited_kb = ReplyKeyboardMarkup([["♾ ظرفیت نامحدود"], ["❌ کنسل"]], resize_keyboard=True)
    await update.message.reply_text(
        "ظرفیت کد چقدر باشد؟ (اگر ۳ نفر بزنید، بعد از ۳ نفر کد باطل می‌شود)",
        reply_markup=unlimited_kb
    )
    return ADMIN_GIFT_CAPACITY

async def admin_gift_capacity(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return ConversationHandler.END
    text = to_english_digits(update.message.text).replace(",", "").replace(" ", "").strip()

    if "پنل ادمین" in text or "بازگشت" in text:
        await admin_panel(update, context)
        return ConversationHandler.END
    if "کنسل" in text:
        await update.message.reply_text("لغو شد.", reply_markup=get_main_keyboard(ADMIN_ID))
        return ConversationHandler.END

    capacity = 0
    if "نامحدود" in text:
        capacity = -1
    elif text.isdigit():
        capacity = int(text)
        if capacity <= 0:
            await update.message.reply_text("❌ ظرفیت باید بزرگتر از صفر باشد.")
            return ADMIN_GIFT_CAPACITY
    else:
        await update.message.reply_text("❌ لطفا یک عدد معتبر یا دکمه نامحدود را بزنید.")
        return ADMIN_GIFT_CAPACITY

    context.user_data['gift_capacity'] = capacity
    capacity_str = "نامحدود" if capacity == -1 else f"{capacity} نفر"

    btn_create = InlineKeyboardButton("✅ ساخت کد هدیه", callback_data="confirm_create_gift")
    btn_cancel = InlineKeyboardButton("❌ باطل کردن کد هدیه", callback_data="confirm_cancel_gift")

    await update.message.reply_text(
        f"اطلاعات کد هدیه:\n\n💰 مقدار: {context.user_data['gift_amount']:,} میو پوینت\n👥 ظرفیت: {capacity_str}\n\nآیا تایید می‌کنید؟",
        reply_markup=InlineKeyboardMarkup([[btn_create], [btn_cancel]])
    )
    return ADMIN_GIFT_CONFIRM

async def admin_gift_confirm_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        await query.answer("⛔ دسترسی غیرمجاز", show_alert=True)
        return ConversationHandler.END

    if query.data == "confirm_cancel_gift":
        try:
            await query.edit_message_text("ساخت کد هدیه لغو شد.", reply_markup=None)
        except Exception:
            pass
        await context.bot.send_message(ADMIN_ID, "به منو بازگشتید.", reply_markup=get_main_keyboard(ADMIN_ID))
        context.user_data.clear()
        return ConversationHandler.END

    elif query.data == "confirm_create_gift":
        amount = context.user_data.get('gift_amount')
        capacity = context.user_data.get('gift_capacity')

        if amount is None or capacity is None:
            try:
                await query.edit_message_text("❌ خطا در اطلاعات.", reply_markup=None)
            except Exception:
                pass
            return ConversationHandler.END

        code = create_gift_code_db(amount, capacity)

        if code is None:
            try:
                await query.edit_message_text("❌ خطا در ساخت کد. لطفا دوباره تلاش کنید.", reply_markup=None)
            except Exception:
                pass
            return ConversationHandler.END

        capacity_str = "نامحدود" if capacity == -1 else f"{capacity} نفر"

        try:
            await query.edit_message_text(
                f"✅ کد هدیه ساخته شد!\n\n🎁 کد: {code}\n\n💰 مقدار: {amount:,} میو پوینت\n👥 ظرفیت: {capacity_str}",
                reply_markup=None
            )
        except Exception as e:
            logger.error(f"Edit message failed: {e}")
            await context.bot.send_message(
                ADMIN_ID,
                f"✅ کد هدیه ساخته شد!\n\n🎁 کد: {code}\n\n💰 مقدار: {amount:,} میو پوینت\n👥 ظرفیت: {capacity_str}"
            )

        await context.bot.send_message(ADMIN_ID, "به منو بازگشتید.", reply_markup=get_main_keyboard(ADMIN_ID))
        context.user_data.clear()
        return ConversationHandler.END

async def admin_gift_confirm_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    text = update.message.text.strip()

    if "کنسل" in text:
        await update.message.reply_text("ساخت کد هدیه لغو شد.", reply_markup=get_main_keyboard(ADMIN_ID))
        context.user_data.clear()
        return ConversationHandler.END

    await update.message.reply_text(
        "لطفا یکی از دکمه‌های شیشه‌ای را بزنید.",
        reply_markup=cancel_kb
    )
    return ADMIN_GIFT_CONFIRM

# ═══════════════ برداشت ═══════════════
async def withdraw_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    row = get_user(update.effective_user.id)
    bal = row[2] if row else 0
    await update.message.reply_text(
        f"لطفا موجودی موردنظر خود را ارسال کنید\nحداقل برداشت {MIN_WITHDRAW:,} است\n\n💰 موجودی: {bal:,}",
        reply_markup=cancel_kb
    )
    return WITHDRAW_AMOUNT

async def withdraw_amount(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw_text = update.message.text
    text = to_english_digits(raw_text).replace(",", "").replace(".", "").replace(" ", "").strip()

    if "موجودی" in raw_text:
        await balance(update, context)
        return ConversationHandler.END
    if "دعوت" in raw_text:
        await invite(update, context)
        return ConversationHandler.END
    if "پشتیبانی" in raw_text:
        await support_start(update, context)
        return SUPPORT_INPUT
    if "کد هدیه" in raw_text:
        await user_gift_start(update, context)
        return USER_GIFT
    if "پنل ادمین" in raw_text and update.effective_user.id == ADMIN_ID:
        await admin_panel(update, context)
        return ConversationHandler.END

    if not text.isdigit():
        await update.message.reply_text("❌ لطفا فقط عدد ارسال کنید.")
        return WITHDRAW_AMOUNT

    amount = int(text)
    row = get_user(update.effective_user.id)
    bal = row[2] if row else 0

    if amount < MIN_WITHDRAW:
        await update.message.reply_text(f"❌ حداقل برداشت {MIN_WITHDRAW:,} است.")
        return WITHDRAW_AMOUNT
    if amount > MAX_WITHDRAW:
        await update.message.reply_text(f"❌ حداکثر برداشت {MAX_WITHDRAW:,} میو پوینت است.")
        return WITHDRAW_AMOUNT
    if amount > bal:
        await update.message.reply_text(f"❌ موجودی کافی نیست. موجودی شما: {bal:,}")
        return WITHDRAW_AMOUNT

    context.user_data['withdraw_amount'] = amount
    await update.message.reply_text("شماره کارت میویی خود را ارسال کنید", reply_markup=cancel_kb)
    return WITHDRAW_CARD

async def withdraw_card(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text, u = update.message.text.strip(), update.effective_user

    if "موجودی" in text:
        await balance(update, context)
        return ConversationHandler.END
    if "دعوت" in text:
        await invite(update, context)
        return ConversationHandler.END
    if "پشتیبانی" in text:
        await support_start(update, context)
        return SUPPORT_INPUT
    if "کد هدیه" in text:
        await user_gift_start(update, context)
        return USER_GIFT

    amount = context.user_data.get('withdraw_amount', 0)

    if amount < MIN_WITHDRAW:
        await update.message.reply_text("❌ خطای غیرمنتظره در مبلغ. لطفا از ابتدا تلاش کنید.", reply_markup=get_main_keyboard(u.id))
        return ConversationHandler.END

    wid = atomic_withdraw(u.id, amount, text)
    if wid is None:
        await update.message.reply_text("❌ موجودی کافی نیست.", reply_markup=get_main_keyboard(u.id))
        return ConversationHandler.END

    btn_ok = InlineKeyboardButton("✅ تایید", callback_data=f"wd_approve_{wid}")
    btn_no = InlineKeyboardButton("❌ رد", callback_data=f"wd_reject_{wid}")

    try:
        await context.bot.send_message(
            ADMIN_ID,
            f"کاربر {u.id} درخواست برداشت داد !\n\n~مبلغ : {amount:,}\n~شماره کارت : {text}\n\n🆔 شماره: {wid}",
            reply_markup=InlineKeyboardMarkup([[btn_ok, btn_no]])
        )
    except Exception as e:
        logger.error(f"Withdraw form send error: {e}")
        add_balance(u.id, amount)
        update_withdrawal_status(wid, 'failed')
        await update.message.reply_text("❌ خطا. مبلغ برگشت داده شد.", reply_markup=get_main_keyboard(u.id))
        return ConversationHandler.END

    await update.message.reply_text("برداشت شما در لیست انتظار رفت ✅", reply_markup=get_main_keyboard(u.id))
    context.user_data.clear()
    return ConversationHandler.END

# ═══════════════ پردازش تایید/رد برداشت ═══════════════
async def withdrawal_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        await query.answer("⛔ دسترسی غیرمجاز", show_alert=True)
        return

    try:
        parts = query.data.split("_")
        if len(parts) != 3:
            await query.answer("❌ داده نامعتبر", show_alert=True)
            return
        _, action, wid_str = parts
        wid = int(wid_str)
        row = get_withdrawal(wid)
    except Exception as e:
        logger.error(f"Withdrawal callback parse error: {e}")
        await query.answer("❌ داده نامعتبر", show_alert=True)
        return

    if not row:
        await query.answer("❌ درخواست یافت نشد", show_alert=True)
        return

    _, user_id, amount, card, status, _ = row

    if status != 'pending':
        await query.answer(f"⚠️ قبلا پردازش شده ({status}).", show_alert=True)
        return

    if action == "approve":
        update_withdrawal_status(row[0], 'approved')
        try:
            await context.bot.send_message(user_id, "✅ برداشت شما موفقیت آمیز بود.")
        except Exception:
            pass
        try:
            await query.edit_message_text(text=query.message.text + "\n\n✅ تایید شد.", reply_markup=None)
        except Exception:
            pass
        await query.answer("تایید شد.")
        logger.info(f"Withdrawal {wid} approved for user {user_id}")

    elif action == "reject":
        update_withdrawal_status(row[0], 'rejected')
        add_balance(user_id, amount)
        try:
            await context.bot.send_message(user_id, f"❌ برداشت با اختلال مواجه شد.\n💰 {amount:,} میو پوینت برگشت داده شد.")
        except Exception:
            pass
        try:
            await query.edit_message_text(text=query.message.text + "\n\n❌ رد شد و موجودی برگشت.", reply_markup=None)
        except Exception:
            pass
        await query.answer("رد شد.")
        logger.info(f"Withdrawal {wid} rejected for user {user_id}")

# ═══════════════ مدیریت خطاهای کلی ═══════════════
async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Bot error:", exc_info=context.error)

# ═══════════════ اجرا ═══════════════
def main():
    init_db()
    ensure_user(ADMIN_ID, None)
    logger.info(f"Admin ID ensured: {ADMIN_ID}")

    # سرور سلامت را قبل از بات راه‌اندازی کن (برای Render)
    start_health_check_server()

    app = Application.builder().token(BOT_TOKEN).build()

    admin_reply_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(admin_reply_callback, pattern=r"^reply_\d+$")],
        states={
            ADMIN_REPLY: [
                MessageHandler(filters.Regex("کنسل"), support_cancel),
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_reply_message)
            ]
        },
        fallbacks=[CommandHandler("start", start)],
        allow_reentry=True
    )

    admin_gift_conv = ConversationHandler(
        entry_points=[MessageHandler(filters.Regex("ساخت کد هدیه"), admin_gift_start)],
        states={
            ADMIN_GIFT_AMOUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_gift_amount)],
            ADMIN_GIFT_CAPACITY: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_gift_capacity)],
            ADMIN_GIFT_CONFIRM: [
                CallbackQueryHandler(admin_gift_confirm_callback, pattern=r"^confirm_"),
                MessageHandler(filters.Regex("کنسل"), support_cancel),
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_gift_confirm_text)
            ]
        },
        fallbacks=[CommandHandler("start", start)],
        allow_reentry=True
    )

    user_conv = ConversationHandler(
        entry_points=[
            MessageHandler(filters.Regex("پشتیبانی"), support_start),
            MessageHandler(filters.Regex("برداشت"), withdraw_start),
            MessageHandler(filters.Regex("کد هدیه"), user_gift_start),
        ],
        states={
            SUPPORT_INPUT: [
                MessageHandler(filters.Regex("کنسل"), support_cancel),
                MessageHandler(filters.TEXT & ~filters.COMMAND, support_message)
            ],
            WITHDRAW_AMOUNT: [
                MessageHandler(filters.Regex("کنسل"), support_cancel),
                MessageHandler(filters.TEXT & ~filters.COMMAND, withdraw_amount)
            ],
            WITHDRAW_CARD: [
                MessageHandler(filters.Regex("کنسل"), support_cancel),
                MessageHandler(filters.TEXT & ~filters.COMMAND, withdraw_card)
            ],
            USER_GIFT: [
                MessageHandler(filters.Regex("کنسل"), support_cancel),
                MessageHandler(filters.TEXT & ~filters.COMMAND, user_gift_code)
            ],
        },
        fallbacks=[CommandHandler("start", start)],
        allow_reentry=True
    )

    app.add_handler(admin_reply_conv)
    app.add_handler(admin_gift_conv)
    app.add_handler(user_conv)
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.Regex("موجودی"), balance))
    app.add_handler(MessageHandler(filters.Regex("دعوت دوستان"), invite))
    app.add_handler(MessageHandler(filters.Regex("پنل ادمین"), admin_panel))
    app.add_handler(MessageHandler(filters.Regex("بازگشت به منو"), back_to_main))
    app.add_handler(CallbackQueryHandler(withdrawal_callback, pattern=r"^wd_(approve|reject)_\d+$"))

    app.add_error_handler(error_handler)
    logger.info("مشتی بات ران شد 🚀")

    # 👇 برای Python 3.14
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()

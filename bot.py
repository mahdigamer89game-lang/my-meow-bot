#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import json
import logging
import os
import secrets
import psycopg2
from psycopg2.extras import RealDictCursor
from aiohttp import web

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    ReplyKeyboardMarkup, KeyboardButton,
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ContextTypes, filters,
)

from telethon import TelegramClient
from telethon.sessions import StringSession

# ==================== تنظیمات رندر (Environment Variables) ====================
TOKEN = os.environ.get("BOT_TOKEN", "8985946672:AAEE0OGCl9-et8VKhN_PmdGOWzgQ81xduC8")
DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://meowuser:AnrVtkzHOf2bmKtYjDSLuOaRzwnvv9P8@dpg-dbmpbkbm8hqs73b3f560-a/meowbot_ot06")
ADMIN_ID = int(os.environ.get("ADMIN_ID", "1713081033"))
CARD_NUMBER = "5047061673513814"
CARD_NAME = "صادقی"

API_ID = int(os.environ.get("API_ID", "3968109039681090"))
API_HASH = os.environ.get("API_HASH", "d6ba5b98765738ec07a49977e3b7f2a0")
SESSION_STRING = os.environ.get("SESSION_STRING", "YOUR_SESSION_STRING_HERE")
MEOW_GROUP = "https://t.me/+wVJGSw-tT1I4NGI0"

CHANNEL_1 = "@Channle_Meowie_Buy"
CHANNEL_2 = "@Meow_Point_Free"

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

# ==================== دیتابیس PostgreSQL ====================
def get_conn():
    return psycopg2.connect(DATABASE_URL)

def init_db():
    try:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("CREATE TABLE IF NOT EXISTS users (user_id BIGINT PRIMARY KEY)")
        alters = [
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS wallet BIGINT DEFAULT 0",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS full_name TEXT",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS username TEXT",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS notes TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS joined_at TIMESTAMP DEFAULT NOW()",
        ]
        for stmt in alters:
            cur.execute(stmt)

        cur.execute("""CREATE TABLE IF NOT EXISTS pending_charges (
            id SERIAL PRIMARY KEY, user_id BIGINT, amount BIGINT DEFAULT 0,
            card_photo TEXT, receipt_photo TEXT, status TEXT DEFAULT 'pending', 
            created_at TIMESTAMP DEFAULT NOW())""")

        cur.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
        cur.execute("""CREATE TABLE IF NOT EXISTS states (user_id BIGINT PRIMARY KEY, state TEXT, data TEXT)""")
        cur.execute("""CREATE TABLE IF NOT EXISTS orders (
            id SERIAL PRIMARY KEY, user_id BIGINT, amount REAL, price BIGINT, 
            card_number TEXT, status TEXT DEFAULT 'pending', created_at TIMESTAMP DEFAULT NOW())""")
        cur.execute("""CREATE TABLE IF NOT EXISTS transactions (
            id SERIAL PRIMARY KEY, user_id BIGINT, type TEXT, amount BIGINT, 
            description TEXT, created_at TIMESTAMP DEFAULT NOW())""")

        cur.execute("INSERT INTO settings (key, value) VALUES ('price_high', '2100') ON CONFLICT (key) DO NOTHING")
        cur.execute("INSERT INTO settings (key, value) VALUES ('price_low', '2500') ON CONFLICT (key) DO NOTHING")
        conn.commit()
        cur.close()
        conn.close()
    except Exception as e:
        logger.error(f"DB Init Error: {e}")

def db(query, params=(), one=False, many=False):
    conn = get_conn()
    cur = conn.cursor(cursor_factory=RealDictCursor)
    cur.execute(query, params)
    result = None
    if one: result = cur.fetchone()
    elif many: result = cur.fetchall()
    conn.commit()
    cur.close()
    conn.close()
    return result

def get_user(uid): return db("SELECT * FROM users WHERE user_id = %s", (uid,), one=True)
def get_setting(key, default=None):
    row = db("SELECT value FROM settings WHERE key = %s", (key,), one=True)
    return row["value"] if row else default
def set_setting(key, value): db("INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (key, str(value)))
def get_state(uid):
    row = db("SELECT state, data FROM states WHERE user_id = %s", (uid,), one=True)
    if not row: return None, None
    return row["state"], json.loads(row["data"]) if row["data"] else None
def set_state(uid, state, data=None):
    dj = json.dumps(data, ensure_ascii=False) if data else None
    db("INSERT INTO states (user_id, state, data) VALUES (%s, %s, %s) ON CONFLICT (user_id) DO UPDATE SET state = EXCLUDED.state, data = EXCLUDED.data", (uid, state, dj))
def clear_state(uid): db("DELETE FROM states WHERE user_id = %s", (uid,))
def add_tx(uid, ttype, amount, desc): db("INSERT INTO transactions (user_id, type, amount, description) VALUES (%s, %s, %s, %s)", (uid, ttype, amount, desc))
def is_admin(uid): return uid == ADMIN_ID

# ==================== کیبوردها ====================
def main_kb(adm=False):
    rows = [[KeyboardButton("🛒 خرید میو پوینت")], [KeyboardButton("💰 کیف پول"), KeyboardButton("📞 پشتیبانی")], [KeyboardButton("🔙 بازگشت")]]
    if adm: rows.append([KeyboardButton("🔐 پنل ادمین")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)

def wallet_kb(): return ReplyKeyboardMarkup([[KeyboardButton("💳 شارژ کیف پول")], [KeyboardButton("🔙 بازگشت")]], resize_keyboard=True)
def admin_kb(): return ReplyKeyboardMarkup([[KeyboardButton("📊 آمار")], [KeyboardButton("🔙 بازگشت")]], resize_keyboard=True)

def tier_kb():
    return InlineKeyboardMarkup([[InlineKeyboardButton("💎 بالای ۱۰۰ میلیون", callback_data="tier:high")], [InlineKeyboardButton("⚡️ پایین ۱۰۰ میلیون", callback_data="tier:low")], [InlineKeyboardButton("🔙 لغو", callback_data="cancel")]])

def pay_kb():
    return InlineKeyboardMarkup([[InlineKeyboardButton("💰 پرداخت با کیف پول", callback_data="pay_wallet")], [InlineKeyboardButton("🔙 لغو", callback_data="cancel")]])

# ==================== اتصال به ربات میو (Telethon) ====================
async def auto_meow_transfer(amount_millions, card_number):
    try:
        # روی سرور رندر نیازی به پروکسی نیست، اما اگه لوکال تست کردی پروکسی رو اضافه کن
        async with TelegramClient(StringSession(SESSION_STRING), API_ID, API_HASH) as client:
            entity = await client.get_entity(MEOW_GROUP)
            await client.send_message(entity, "بانک میویی")
            await asyncio.sleep(3)
            
            messages = await client.get_messages(entity, limit=5)
            clicked = False
            for msg in messages:
                if msg.buttons:
                    for row in msg.buttons:
                        for btn in row:
                            if "کارت به کارت" in btn.text:
                                await btn.click()
                                clicked = True
                                break
                    if clicked: break
            if not clicked: return False, "پنل بانک میویی یافت نشد."
            await asyncio.sleep(3)
            
            messages = await client.get_messages(entity, limit=5)
            reply_to = None
            for msg in messages:
                if msg.sender_id and msg.buttons:
                    reply_to = msg
                    break
            if not reply_to: return False, "پیام راهنما یافت نشد."
            
            text_to_send = f"{amount_millions}میلیون\n{card_number}"
            await reply_to.reply(text_to_send)
            await asyncio.sleep(3)
            
            messages = await client.get_messages(entity, limit=5)
            confirm_clicked = False
            for msg in messages:
                if msg.buttons:
                    for row in msg.buttons:
                        for btn in row:
                            if "✅" in btn.text or "تایید" in btn.text:
                                await btn.click()
                                confirm_clicked = True
                                break
                    if confirm_clicked: break
            if not confirm_clicked: return False, "دکمه تایید یافت نشد."
            await asyncio.sleep(4)
            
            messages = await client.get_messages(entity, limit=5)
            for msg in messages:
                if msg.text:
                    if "اطلاعات اشتباه" in msg.text:
                        return False, "اطلاعات اشتباه است (ربات میو کارت را قبول نکرد)."
                    if "موفقیت" in msg.text or "واریز شد" in msg.text:
                        return True, "واریز با موفقیت انجام شد."
            return False, "پاسخی از ربات میو دریافت نشد."
    except Exception as e:
        logger.error(f"Telethon Error: {e}")
        return False, f"خطای سیستمی: {str(e)}"

# ==================== استارت ====================
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tg_user = update.effective_user
    uid = tg_user.id
    user = get_user(uid)
    if not user:
        db("INSERT INTO users (user_id, full_name, username) VALUES (%s, %s, %s)", (uid, tg_user.full_name, tg_user.username))
    await update.message.reply_text(f"سلام {tg_user.first_name}! به ربات میو خوش آمدید 🐱", reply_markup=main_kb(is_admin(uid)))

# ==================== روتر متن ====================
async def text_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    text = update.message.text.strip()
    user = get_user(uid)
    if not user: return

    state, data = get_state(uid)

    if state == "awaiting_charge_amount":
        try:
            amt = int(text)
            if amt <= 0: raise ValueError
        except:
            await update.message.reply_text("لطفاً یک عدد معتبر (به تومان) وارد کنید:")
            return
        set_state(uid, "awaiting_charge_card", {"amount": amt})
        await update.message.reply_text("✅ مبلغ ثبت شد. حالا لطفاً **عکس کارت بانکی** خود را ارسال کنید:")
        return

    if state == "awaiting_buy_amount":
        try:
            amount = float(text)
            if amount <= 0: raise ValueError
        except:
            await update.message.reply_text("لطفاً یک عدد معتبر وارد کنید:")
            return
            
        tier = data["tier"]
        if tier == "high" and amount < 100:
            await update.message.reply_text("❌ شما گزینه «بالای ۱۰۰ میلیون» را انتخاب کردید. عدد باید ۱۰۰ یا بیشتر باشد:")
            return
        if tier == "low" and amount >= 100:
            await update.message.reply_text("❌ شما گزینه «پایین ۱۰۰ میلیون» را انتخاب کردید. عدد باید کمتر از ۱۰۰ باشد:")
            return

        rate = int(get_setting("price_high" if tier == "high" else "price_low"))
        price = int(amount * rate)
        
        set_state(uid, "awaiting_buy_card", {"tier": tier, "amount": amount, "price": price})
        await update.message.reply_text(f"مقدار: {amount} میلیون میو\nمبلغ: {price:,} تومان\n\nحالا لطفاً **شماره کارت میو** خود را وارد کنید:")
        return

    if state == "awaiting_buy_card":
        card = text.replace(" ", "").strip()
        price = data["price"]
        amount = data["amount"]
        
        if user["wallet"] < price:
            clear_state(uid)
            await update.message.reply_text(f"❌ موجودی کیف پول شما کافی نیست.\nموجودی: {user['wallet']:,}\nنیاز: {price:,}", reply_markup=main_kb(is_admin(uid)))
            return
            
        set_state(uid, "awaiting_payment", {"amount": amount, "price": price, "card": card})
        await update.message.reply_text(f"شماره کارت میو: {card}\n\nجهت پرداخت روی دکمه زیر کلیک کنید:", reply_markup=pay_kb())
        return

    if state == "awaiting_support":
        clear_state(uid)
        await context.bot.send_message(ADMIN_ID, f"📞 پیام پشتیبانی\n👤 کاربر: {uid}\n💬 {text}")
        await update.message.reply_text("✅ پیام ارسال شد.")
        return

    if text == "🛒 خرید میو پوینت":
        clear_state(uid)
        await update.message.reply_text("سطح خرید خود را انتخاب کنید:", reply_markup=tier_kb())
        return
    if text == "💰 کیف پول":
        clear_state(uid)
        await update.message.reply_text(f"💰 موجودی: {user['wallet']:,} تومان", reply_markup=wallet_kb())
        return
    if text == "💳 شارژ کیف پول":
        set_state(uid, "awaiting_charge_amount")
        await update.message.reply_text("لطفاً مبلغ مورد نظر (به تومان) را وارد کنید:")
        return
    if text == "📞 پشتیبانی":
        set_state(uid, "awaiting_support")
        await update.message.reply_text("پیام خود را بنویسید:")
        return
    if text == "🔙 بازگشت":
        clear_state(uid)
        await update.message.reply_text("منوی اصلی:", reply_markup=main_kb(is_admin(uid)))
        return

# ==================== روتر عکس (شارژ با رسید) ====================
async def photo_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    state, data = get_state(uid)

    if state == "awaiting_charge_card":
        set_state(uid, "awaiting_charge_receipt", {"amount": data["amount"], "card_photo": update.message.photo[-1].file_id})
        await update.message.reply_text("✅ عکس کارت دریافت شد. حالا لطفاً **عکس رسید پرداخت** را ارسال کنید:")
        return

    if state == "awaiting_charge_receipt":
        receipt_file = update.message.photo[-1].file_id
        card_file = data["card_photo"]
        amt = data["amount"]
        
        row = db("INSERT INTO pending_charges (user_id, amount, card_photo, receipt_photo) VALUES (%s, %s, %s, %s) RETURNING id", (uid, amt, card_file, receipt_file), one=True)
        charge_id = row["id"]
        clear_state(uid)
        await update.message.reply_text("✅ رسید شما ثبت شد و برای بررسی به ادمین ارسال شد.")
        
        user = get_user(uid)
        await context.bot.send_photo(ADMIN_ID, photo=card_file, caption=f"💳 کارت - شارژ #{charge_id}\n👤 کاربر: {uid}\n💰 مبلغ درخواستی: {amt:,} تومان")
        await context.bot.send_photo(ADMIN_ID, photo=receipt_file, caption=f"🧾 رسید - شارژ #{charge_id}\nلطفاً تایید یا رد کنید:", reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ تایید", callback_data=f"ch_ok:{charge_id}"), InlineKeyboardButton("❌ رد", callback_data=f"ch_no:{charge_id}")]
        ]))
        return

# ==================== روتر دکمه‌های شیشه‌ای ====================
async def callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    data = q.data

    # --- دکمه‌های خرید ---
    if data.startswith("tier:"):
        set_state(uid, "awaiting_buy_amount", {"tier": data.split(":")[1]})
        await q.message.reply_text("مقداری که می‌خواهید (به میلیون) را وارد کنید:")
        return
        
    if data == "pay_wallet":
        state, sdata = get_state(uid)
        if state != "awaiting_payment": return
        user = get_user(uid)
        if user["wallet"] < sdata["price"]:
            await q.message.reply_text("❌ موجودی کافی نیست.")
            return
            
        db("UPDATE users SET wallet = wallet - %s WHERE user_id = %s", (sdata["price"], uid))
        add_tx(uid, "purchase", -sdata["price"], f"خرید {sdata['amount']} میلیون")
        order = db("INSERT INTO orders (user_id, amount, price, card_number) VALUES (%s, %s, %s, %s) RETURNING id", (uid, sdata["amount"], sdata["price"], sdata["card"]), one=True)
        clear_state(uid)
        
        await q.message.reply_text("✅ پرداخت از کیف پول انجام شد. در انتظار تایید...")
        await context.bot.send_message(ADMIN_ID, f"🛒 سفارش #{order['id']}\n👤 {uid}\n📦 {sdata['amount']} میلیون\n💰 {sdata['price']:,} تومان\n💳 کارت: {sdata['card']}", reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ واریز شد", callback_data=f"ord_ok:{order['id']}")],
            [InlineKeyboardButton("⚠️ اطلاعات اشتباه", callback_data=f"ord_err:{order['id']}")]
        ]))
        return

    if data == "cancel":
        clear_state(uid)
        await q.message.reply_text("لغو شد.", reply_markup=main_kb(is_admin(uid)))
        return

    # --- دکمه‌های تایید/رد شارژ ---
    if data.startswith("ch_ok:"):
        cid = data.split(":")[1]
        row = db("SELECT * FROM pending_charges WHERE id = %s AND status = 'pending'", (cid,), one=True)
        if not row: return
        db("UPDATE pending_charges SET status = 'approved' WHERE id = %s", (cid,))
        db("UPDATE users SET wallet = wallet + %s WHERE user_id = %s", (row["amount"], row["user_id"]))
        add_tx(row["user_id"], "charge", row["amount"], "تایید رسید شارژ")
        await q.message.edit_caption(caption=f"{q.message.caption}\n\n✅ تایید شد.")
        try: await context.bot.send_message(row["user_id"], f"✅ شارژ شما به مبلغ {row['amount']:,} تومان تایید شد.")
        except: pass
        return
        
    if data.startswith("ch_no:"):
        cid = data.split(":")[1]
        db("UPDATE pending_charges SET status = 'rejected' WHERE id = %s", (cid,))
        await q.message.edit_caption(caption=f"{q.message.caption}\n\n❌ رد شد.")
        return

    # --- دکمه‌های تایید/رد سفارش ---
    if data.startswith("ord_ok:"):
        oid = data.split(":")[1]
        order = db("SELECT * FROM orders WHERE id = %s", (oid,), one=True)
        if not order: return
        
        await q.message.edit_text(f"{q.message.text}\n\n⏳ در حال ارسال خودکار به ربات میو...")
        
        success, msg = await auto_meow_transfer(order["amount"], order["card_number"])
        
        if success:
            db("UPDATE orders SET status = 'completed' WHERE id = %s", (oid,))
            await q.message.edit_text(f"{q.message.text}\n\n✅ {msg}")
            try: await context.bot.send_message(order["user_id"], f"🎉 سفارش شما تایید شد!\n{msg}")
            except: pass
        else:
            db("UPDATE orders SET status = 'failed' WHERE id = %s", (oid,))
            db("UPDATE users SET wallet = wallet + %s WHERE user_id = %s", (order["price"], order["user_id"]))
            add_tx(order["user_id"], "refund", order["price"], f"بازگشت وجه")
            await q.message.edit_text(f"{q.message.text}\n\n❌ {msg}\n💰 مبلغ برگشت داده شد.")
            try: await context.bot.send_message(order["user_id"], f"❌ واریز انجام نشد. مبلغ به کیف پول شما بازگشت.")
            except: pass
        return
        
    if data.startswith("ord_err:"):
        oid = data.split(":")[1]
        order = db("SELECT * FROM orders WHERE id = %s", (oid,), one=True)
        db("UPDATE orders SET status = 'error' WHERE id = %s", (oid,))
        db("UPDATE users SET wallet = wallet + %s WHERE user_id = %s", (order["price"], order["user_id"]))
        add_tx(order["user_id"], "refund", order["price"], f"بازگشت وجه اطلاعات اشتباه")
        await q.message.edit_text(f"{q.message.text}\n\n⚠️ مبلغ به کاربر بازگشت.")
        try: await context.bot.send_message(order["user_id"], "⚠️ شماره کارت میو اشتباه است. مبلغ بازگشت.")
        except: pass
        return

# ==================== وب سرور برای رندر ====================
async def health(request): return web.Response(text="Bot is alive")

async def post_init(application):
    app = web.Application()
    app.router.add_get("/", health)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info(f"Web server running on port {port}")

# ==================== اجرا ====================
def main():
    init_db()
    app = Application.builder().token(TOKEN).post_init(post_init).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CallbackQueryHandler(callback_router))
    app.add_handler(MessageHandler(filters.PHOTO, photo_router))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_router))

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    
    logger.info("Bot started...")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()

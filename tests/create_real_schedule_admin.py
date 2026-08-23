import asyncio
import json
import time
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.types import ReplyInlineMarkup
from pymongo import MongoClient

BOT_USERNAME = "serverkutelebot"

with open("/home/user/uploads/teleku_bot_final_koyeb_free_deployment_prompt_EN.json") as f:
    pdata = json.load(f)

req_vars = pdata["environment"]["required_variables"]
MONGO_URI = req_vars["MONGODB_URI"]

client_mongo = MongoClient(MONGO_URI)
db = client_mongo.get_default_database()

admin_acc = db.telegram_accounts.find_one({"user_id": 7120658872})
session_str = admin_acc.get("string_sesi") or admin_acc.get("session_string")
api_id = int(admin_acc.get("api_id", 2040))
api_hash = admin_acc.get("api_hash", "")

print(f"Testing Schedule with Admin: {admin_acc.get('name')} (@{admin_acc.get('username')}) ID: {admin_acc.get('user_id')}")

async def create_schedule():
    client = TelegramClient(StringSession(session_str), api_id, api_hash)
    await client.connect()
    is_auth = await client.is_user_authorized()
    if not is_auth:
        print("Error: Account not authorized!")
        return

    me = await client.get_me()
    print(f"Logged in as Admin: {me.first_name} (@{me.username}) ID:{me.id}")
    bot = await client.get_input_entity(BOT_USERNAME)

    async def get_latest_inline_msg(timeout=15, min_id=0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            msgs = await client.get_messages(bot, limit=5)
            for m in msgs:
                if m.id > min_id and not m.out and m.reply_markup:
                    return m
            await asyncio.sleep(0.5)
        return None

    async def send_and_wait(text, timeout=15):
        s = await client.send_message(bot, text)
        t0 = time.time()
        while time.time() - t0 < timeout:
            await asyncio.sleep(0.5)
            msgs = await client.get_messages(bot, limit=5)
            for m in msgs:
                if m.id > s.id and not m.out:
                    return m
        return None

    # Step 1: Send /start
    print("\n--- 1. Sending /start ---")
    s = await client.send_message(bot, "/start")
    await asyncio.sleep(2)
    msg_start = await get_latest_inline_msg(min_id=s.id)
    print(f"Bot response to /start:\n{msg_start.text[:180] if msg_start else 'None'}...")

    # Step 2: Click cat_automation
    print("\n--- 2. Clicking cat_automation ---")
    await msg_start.click(data=b"cat_automation")
    await asyncio.sleep(2)
    m_auto = await client.get_messages(bot, ids=msg_start.id)
    print(f"Automation submenu view:\n{m_auto.text[:180]}...")

    # Step 3: Click sub_auto_schedule
    print("\n--- 3. Clicking sub_auto_schedule ---")
    await m_auto.click(data=b"sub_auto_schedule")
    await asyncio.sleep(2)
    m_sch_menu = await client.get_messages(bot, ids=msg_start.id)
    print(f"Schedule submenu view:\n{m_sch_menu.text[:180]}...")

    # Step 4: Click sub_sch_create
    print("\n--- 4. Clicking sub_sch_create ---")
    await m_sch_menu.click(data=b"sub_sch_create")
    await asyncio.sleep(2)
    msgs = await client.get_messages(bot, limit=5)
    prompt_pilih = next(m for m in msgs if not m.out)
    print(f"Prompt Pilih Automation received:\n{prompt_pilih.text[:180]}...")

    # Step 5: Send "1" (Select automation #1)
    print("\n--- 5. Sending automation index: 1 ---")
    prompt_mode = await send_and_wait("1")
    print(f"Prompt Mode received:\n{prompt_mode.text if prompt_mode else 'None'}...")

    # Step 6: Send "⏱️ Interval (detik)"
    print("\n--- 6. Sending Mode: ⏱️ Interval (detik) ---")
    prompt_val = await send_and_wait("⏱️ Interval (detik)")
    print(f"Prompt Interval Value received:\n{prompt_val.text if prompt_val else 'None'}...")

    # Step 7: Send Interval Value "3600"
    print("\n--- 7. Sending Interval Value: 3600 ---")
    prompt_target = await send_and_wait("3600")
    print(f"Prompt Target received:\n{prompt_target.text if prompt_target else 'None'}...")

    # Step 8: Send Target "@SpamBot"
    print("\n--- 8. Sending Target: @SpamBot ---")
    prompt_scope = await send_and_wait("@SpamBot")
    print(f"Prompt Scope received:\n{prompt_scope.text if prompt_scope else 'None'}...")

    # Step 9: Send Scope "📋 Semua Akun"
    print("\n--- 9. Sending Scope: 📋 Semua Akun ---")
    prompt_conf = await send_and_wait("📋 Semua Akun")
    print(f"Prompt Confirm received:\n{prompt_conf.text if prompt_conf else 'None'}...")

    # Step 10: Send "✅ Ya, lanjutkan"
    print("\n--- 10. Sending Confirmation: ✅ Ya, lanjutkan ---")
    final_res = await send_and_wait("✅ Ya, lanjutkan")
    print(f"Final Schedule Save Result:\n{final_res.text if final_res else 'None'}...")

    # Step 11: Verify in DB
    sch = db.automation_schedules.find_one({"owner_user_id": 7120658872})
    if not sch:
        sch = db.automation_schedules.find_one()
    print("\n--- 11. Checking MongoDB automation_schedules ---")
    if sch:
        print(f"SUCCESS: Schedule found in DB! ID: {sch.get('id')}, AutoID: {sch.get('automation_id')}, Interval: {sch.get('schedule_value')}s, Target: {sch.get('target')}, Enabled: {sch.get('enabled')}")
    else:
        print("FAILED: Schedule record not found in DB!")

    # Step 12: Verify in Bot sub_sch_list
    print("\n--- 12. Verifying Schedule in Bot sub_sch_list ---")
    s_list = await client.send_message(bot, "/start")
    await asyncio.sleep(2)
    m_list_start = await get_latest_inline_msg(min_id=s_list.id)
    if m_list_start:
        await m_list_start.click(data=b"cat_automation")
        await asyncio.sleep(2)
        m_auto_list = await client.get_messages(bot, ids=m_list_start.id)
        await m_auto_list.click(data=b"sub_auto_schedule")
        await asyncio.sleep(2)
        m_sch_sub = await client.get_messages(bot, ids=m_list_start.id)
        await m_sch_sub.click(data=b"sub_sch_list")
        await asyncio.sleep(2)
        msgs_sch_list = await client.get_messages(bot, limit=5)
        m_sch_view = next(m for m in msgs_sch_list if not m.out)
        print(f"Schedule List View from Bot:\n{m_sch_view.text if m_sch_view else 'None'}...")

    await client.disconnect()

if __name__ == "__main__":
    asyncio.run(create_schedule())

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

# Use active admin account Mixuea (7120658872)
admin_acc = db.telegram_accounts.find_one({"user_id": 7120658872})
session_str = admin_acc.get("string_sesi") or admin_acc.get("session_string")
api_id = int(admin_acc.get("api_id", 2040))
api_hash = admin_acc.get("api_hash", "")

print(f"Testing with Admin Account: {admin_acc.get('name')} (@{admin_acc.get('username')}) User ID: {admin_acc.get('user_id')}")

async def create_automation():
    client = TelegramClient(StringSession(session_str), api_id, api_hash)
    await client.connect()
    is_auth = await client.is_user_authorized()
    if not is_auth:
        print("Error: Account not authorized!")
        return

    me = await client.get_me()
    print(f"Logged in as Admin: {me.first_name} (@{me.username}) ID:{me.id}")
    bot = await client.get_input_entity(BOT_USERNAME)

    async def get_latest_inline_msg(timeout=8, min_id=0):
        start = time.time()
        while time.time() - start < timeout:
            msgs = await client.get_messages(bot, limit=6)
            for m in msgs:
                if not m.out and m.id > min_id and m.reply_markup and isinstance(m.reply_markup, ReplyInlineMarkup):
                    return m
            await asyncio.sleep(0.5)
        msgs = await client.get_messages(bot, limit=6)
        for m in msgs:
            if not m.out and m.id > min_id and m.reply_markup:
                return m
        return None

    async def get_latest_bot_text_msg(timeout=8, min_id=0):
        start = time.time()
        while time.time() - start < timeout:
            msgs = await client.get_messages(bot, limit=5)
            for m in msgs:
                if not m.out and m.id > min_id:
                    return m
            await asyncio.sleep(0.5)
        return None

    # Step 1: Send /start
    print("\n--- 1. Sending /start ---")
    s = await client.send_message(bot, "/start")
    msg_start = await get_latest_inline_msg(min_id=s.id)
    print(f"Bot response to /start:\n{msg_start.text[:180]}...")

    # Step 2: Click '🤖 Automation' (cat_automation)
    print("\n--- 2. Clicking '🤖 Automation' (cat_automation) ---")
    await msg_start.click(data=b"cat_automation")
    await asyncio.sleep(1.5)
    m_auto = await client.get_messages(bot, ids=msg_start.id)
    print(f"Automation submenu view:\n{m_auto.text[:180]}...")

    # Step 3: Click '➕ Buat Automation' (sub_auto_create)
    print("\n--- 3. Clicking '➕ Buat Automation' (sub_auto_create) ---")
    await m_auto.click(data=b"sub_auto_create")
    await asyncio.sleep(1.5)
    prompt_name = await get_latest_bot_text_msg(min_id=s.id)
    print(f"Prompt Name received:\n{prompt_name.text if prompt_name else 'None'}...")

    # Step 4: Send Automation Name
    auto_name = f"Claim_Harian_{int(time.time()) % 10000}"
    print(f"\n--- 4. Sending Automation Name: '{auto_name}' ---")
    s_name = await client.send_message(bot, auto_name)
    await asyncio.sleep(1.5)
    step_menu = await get_latest_bot_text_msg(min_id=s_name.id)
    print(f"Step Builder Menu received:\n{step_menu.text if step_menu else 'None'}...")

    # Step 5: Add Step 1 - Send Text (/claim)
    print("\n--- 5. Adding Step 1: Send Text ('/claim') ---")
    s_btn1 = await client.send_message(bot, "✉️ Kirim Teks")
    await asyncio.sleep(1.5)
    s_txt1 = await client.send_message(bot, "/claim")
    await asyncio.sleep(1.5)
    step1_resp = await get_latest_bot_text_msg(min_id=s_txt1.id)
    print(f"Step 1 added response:\n{step1_resp.text if step1_resp else 'None'}...")

    # Step 6: Add Step 2 - Delay (3 seconds)
    print("\n--- 6. Adding Step 2: Delay (3 seconds) ---")
    s_btn2 = await client.send_message(bot, "⏱️ Delay")
    await asyncio.sleep(1.5)
    s_txt2 = await client.send_message(bot, "3")
    await asyncio.sleep(1.5)
    step2_resp = await get_latest_bot_text_msg(min_id=s_txt2.id)
    print(f"Step 2 added response:\n{step2_resp.text if step2_resp else 'None'}...")

    # Step 7: Add Step 3 - Send Text (/status)
    print("\n--- 7. Adding Step 3: Send Text ('/status') ---")
    s_btn3 = await client.send_message(bot, "✉️ Kirim Teks")
    await asyncio.sleep(1.5)
    s_txt3 = await client.send_message(bot, "/status")
    await asyncio.sleep(1.5)
    step3_resp = await get_latest_bot_text_msg(min_id=s_txt3.id)
    print(f"Step 3 added response:\n{step3_resp.text if step3_resp else 'None'}...")

    # Step 8: Save Automation
    print("\n--- 8. Saving Automation ('💾 Simpan Automation') ---")
    s_save = await client.send_message(bot, "💾 Simpan Automation")
    await asyncio.sleep(2)
    save_resp = await get_latest_bot_text_msg(min_id=s_save.id)
    print(f"Save response:\n{save_resp.text if save_resp else 'None'}...")

    # Step 9: Verify in Database
    print("\n--- 9. Verifying in MongoDB Database ---")
    saved_doc = db.automations.find_one({"name": auto_name, "owner_user_id": me.id})
    if saved_doc:
        print(f"✅ SUCCESS! Found in database:")
        print(f"   • ID: {saved_doc.get('id')}")
        print(f"   • Name: {saved_doc.get('name')}")
        print(f"   • Owner ID: {saved_doc.get('owner_user_id')}")
        print(f"   • Total Steps: {len(saved_doc.get('steps', []))}")
        for idx, st in enumerate(saved_doc.get('steps', []), 1):
            print(f"     Step {idx}: type={st.get('type')}, value={st.get('value')}")
    else:
        print("❌ FAILED: Not found in database!")

    # Step 10: Verify in Bot's '📋 Daftar Automation'
    print("\n--- 10. Verifying in Bot '📋 Daftar Automation' ---")
    s_list = await client.send_message(bot, "/start")
    m_list_start = await get_latest_inline_msg(min_id=s_list.id)
    await m_list_start.click(data=b"cat_automation")
    await asyncio.sleep(1.5)
    m_auto_list = await client.get_messages(bot, ids=m_list_start.id)
    await m_auto_list.click(data=b"sub_auto_list")
    await asyncio.sleep(2)
    m_autolist_view = await get_latest_bot_text_msg(min_id=s_list.id)
    if not m_autolist_view:
        m_autolist_view = await client.get_messages(bot, ids=m_list_start.id)
    print(f"Daftar Automation View:\n{m_autolist_view.text if m_autolist_view else 'None'}...")
    if auto_name in (m_autolist_view.text if m_autolist_view else ""):
        print(f"✅ SUCCESS! Script '{auto_name}' confirmed visible in Telegram Bot list!")

    await client.disconnect()

if __name__ == "__main__":
    asyncio.run(create_automation())

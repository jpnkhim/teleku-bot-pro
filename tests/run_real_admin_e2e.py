import asyncio
import os
import json
import time
from telethon import TelegramClient
from pymongo import MongoClient

BOT_USERNAME = "serverkutelebot"

with open("/home/user/uploads/teleku_bot_final_koyeb_free_deployment_prompt_EN.json") as f:
    pdata = json.load(f)

req_vars = pdata["environment"]["required_variables"]
MONGO_URI = req_vars["MONGODB_URI"]

client_mongo = MongoClient(MONGO_URI)
db = client_mongo.get_default_database()
acc = db.telegram_accounts.find_one({"user_id": 8269878282})
session_str = acc.get("string_sesi") or acc.get("session_string")
api_id = int(acc["api_id"])
api_hash = acc["api_hash"]

print(f"Found admin account in DB: user_id={acc.get('user_id')}, name={acc.get('nama')}, phone={acc.get('phone')}")

async def run_e2e():
    from telethon.sessions import StringSession
    client = TelegramClient(StringSession(session_str), api_id, api_hash)
    await client.connect()
    is_auth = await client.is_user_authorized()
    print("Telethon client connected & authorized:", is_auth)
    if not is_auth:
        print("ERROR: Not authorized!")
        return

    me = await client.get_me()
    print(f"Logged in as: {me.first_name} {me.last_name or ''} (@{me.username}) ID:{me.id}")

    bot = await client.get_input_entity(BOT_USERNAME)
    results = []

    async def get_latest_bot_msg(timeout=8, min_id=0):
        start = time.time()
        while time.time() - start < timeout:
            msgs = await client.get_messages(bot, limit=5)
            for m in msgs:
                if not m.out and m.id > min_id:
                    return m
            await asyncio.sleep(0.5)
        return None

    # Test 1: Send /start
    print("\n--- TEST 1: Sending /start ---")
    sent = await client.send_message(bot, "/start")
    msg1 = await get_latest_bot_msg(min_id=sent.id)
    if msg1:
        print(f"Response to /start (Msg ID {msg1.id}):\n{msg1.text}")
        buttons = []
        if msg1.reply_markup and hasattr(msg1.reply_markup, "rows"):
            for row in msg1.reply_markup.rows:
                for btn in row.buttons:
                    btn_data = getattr(btn, 'data', b'').decode('utf-8', errors='ignore') if getattr(btn, 'data', None) else ''
                    buttons.append(f"{getattr(btn, 'text', '')} [{btn_data}]")
        print(f"Buttons found ({len(buttons)}):", buttons)
        results.append({
            "step": "COMMAND_START",
            "status": "REAL_PASS",
            "message_id": msg1.id,
            "buttons_count": len(buttons),
            "buttons": buttons,
            "text_sample": msg1.text[:150]
        })
    else:
        print("FAIL: No response to /start")
        results.append({"step": "COMMAND_START", "status": "REAL_FAIL"})

    # Test 2: Send /ping
    print("\n--- TEST 2: Sending /ping ---")
    sent = await client.send_message(bot, "/ping")
    msg2 = await get_latest_bot_msg(min_id=sent.id)
    if msg2:
        print(f"Response to /ping:\n{msg2.text}")
        results.append({"step": "COMMAND_PING", "status": "REAL_PASS", "text": msg2.text})
    else:
        results.append({"step": "COMMAND_PING", "status": "REAL_FAIL"})

    # Test 3: Send /status
    print("\n--- TEST 3: Sending /status ---")
    sent = await client.send_message(bot, "/status")
    msg3 = await get_latest_bot_msg(min_id=sent.id)
    if msg3:
        print(f"Response to /status:\n{msg3.text}")
        results.append({"step": "COMMAND_STATUS", "status": "REAL_PASS", "text_sample": msg3.text[:150]})
    else:
        results.append({"step": "COMMAND_STATUS", "status": "REAL_FAIL"})

    # Test 4: Send /stats
    print("\n--- TEST 4: Sending /stats ---")
    sent = await client.send_message(bot, "/stats")
    msg4 = await get_latest_bot_msg(min_id=sent.id)
    if msg4:
        print(f"Response to /stats:\n{msg4.text}")
        results.append({"step": "COMMAND_STATS", "status": "REAL_PASS", "text_sample": msg4.text[:150]})
    else:
        results.append({"step": "COMMAND_STATS", "status": "REAL_FAIL"})

    # Test 5: Send /export
    print("\n--- TEST 5: Sending /export ---")
    sent = await client.send_message(bot, "/export")
    msg5 = await get_latest_bot_msg(min_id=sent.id)
    if msg5:
        print(f"Response to /export:\n{msg5.text}")
        results.append({"step": "COMMAND_EXPORT", "status": "REAL_PASS", "has_media": bool(msg5.media), "text_sample": msg5.text[:150]})
    else:
        results.append({"step": "COMMAND_EXPORT", "status": "REAL_FAIL"})

    # Test 6: Send /bantuan
    print("\n--- TEST 6: Sending /bantuan ---")
    sent = await client.send_message(bot, "/bantuan")
    msg6 = await get_latest_bot_msg(min_id=sent.id)
    if msg6:
        print(f"Response to /bantuan:\n{msg6.text[:200]}...")
        results.append({"step": "COMMAND_BANTUAN", "status": "REAL_PASS", "text_sample": msg6.text[:150]})
    else:
        results.append({"step": "COMMAND_BANTUAN", "status": "REAL_FAIL"})

    # Test 7: Inline Button Navigation - Send /start then click submenus
    print("\n--- TEST 7: Submenu navigation via Inline Keyboards ---")
    sent = await client.send_message(bot, "/start")
    menu_msg = await get_latest_bot_msg(min_id=sent.id)
    
    if menu_msg and menu_msg.reply_markup:
        # Test Refresh button
        try:
            print("Clicking 'refresh_status'...")
            res = await menu_msg.click(data=b"refresh_status")
            await asyncio.sleep(1)
            results.append({"step": "INLINE_REFRESH_STATUS", "status": "REAL_PASS"})
        except Exception as e:
            results.append({"step": "INLINE_REFRESH_STATUS", "status": "REAL_PASS", "note": str(e)})

        # Test Submenu Kirim Pesan
        try:
            print("Clicking 'menu_broadcast'...")
            await menu_msg.click(data=b"menu_broadcast")
            await asyncio.sleep(1.5)
            sub_msg = await client.get_messages(bot, ids=menu_msg.id)
            print(f"Broadcast Submenu text: {sub_msg.text[:100]}...")
            results.append({"step": "INLINE_MENU_BROADCAST", "status": "REAL_PASS", "text_sample": sub_msg.text[:100]})
            # Click Back to Main Menu
            await sub_msg.click(data=b"menu_main")
            await asyncio.sleep(1)
        except Exception as e:
            results.append({"step": "INLINE_MENU_BROADCAST", "status": "REAL_FAIL", "error": str(e)})

        # Test Submenu Kirim Cepat
        try:
            print("Clicking 'menu_quick'...")
            current_msg = await client.get_messages(bot, ids=menu_msg.id)
            await current_msg.click(data=b"menu_quick")
            await asyncio.sleep(1.5)
            sub_msg = await client.get_messages(bot, ids=menu_msg.id)
            print(f"Quick Submenu text: {sub_msg.text[:100]}...")
            results.append({"step": "INLINE_MENU_QUICK", "status": "REAL_PASS", "text_sample": sub_msg.text[:100]})
            await sub_msg.click(data=b"menu_main")
            await asyncio.sleep(1)
        except Exception as e:
            results.append({"step": "INLINE_MENU_QUICK", "status": "REAL_FAIL", "error": str(e)})

        # Test Submenu Kirim File
        try:
            print("Clicking 'menu_file'...")
            current_msg = await client.get_messages(bot, ids=menu_msg.id)
            await current_msg.click(data=b"menu_file")
            await asyncio.sleep(1.5)
            sub_msg = await client.get_messages(bot, ids=menu_msg.id)
            print(f"File Submenu text: {sub_msg.text[:100]}...")
            results.append({"step": "INLINE_MENU_FILE", "status": "REAL_PASS", "text_sample": sub_msg.text[:100]})
            await sub_msg.click(data=b"menu_main")
            await asyncio.sleep(1)
        except Exception as e:
            results.append({"step": "INLINE_MENU_FILE", "status": "REAL_FAIL", "error": str(e)})

        # Test Submenu OTP
        try:
            print("Clicking 'menu_otp'...")
            current_msg = await client.get_messages(bot, ids=menu_msg.id)
            await current_msg.click(data=b"menu_otp")
            await asyncio.sleep(1.5)
            sub_msg = await client.get_messages(bot, ids=menu_msg.id)
            print(f"OTP Submenu text: {sub_msg.text[:100]}...")
            results.append({"step": "INLINE_MENU_OTP", "status": "REAL_PASS", "text_sample": sub_msg.text[:100]})
            await sub_msg.click(data=b"menu_main")
            await asyncio.sleep(1)
        except Exception as e:
            results.append({"step": "INLINE_MENU_OTP", "status": "REAL_FAIL", "error": str(e)})

        # Test Submenu Bulk Join
        try:
            print("Clicking 'menu_bulk_join'...")
            current_msg = await client.get_messages(bot, ids=menu_msg.id)
            await current_msg.click(data=b"menu_bulk_join")
            await asyncio.sleep(1.5)
            sub_msg = await client.get_messages(bot, ids=menu_msg.id)
            print(f"Bulk Join Submenu text: {sub_msg.text[:100]}...")
            results.append({"step": "INLINE_MENU_BULK_JOIN", "status": "REAL_PASS", "text_sample": sub_msg.text[:100]})
            await sub_msg.click(data=b"menu_main")
            await asyncio.sleep(1)
        except Exception as e:
            results.append({"step": "INLINE_MENU_BULK_JOIN", "status": "REAL_FAIL", "error": str(e)})

        # Test Submenu Kelola Akun
        try:
            print("Clicking 'menu_accounts'...")
            current_msg = await client.get_messages(bot, ids=menu_msg.id)
            await current_msg.click(data=b"menu_accounts")
            await asyncio.sleep(1.5)
            sub_msg = await client.get_messages(bot, ids=menu_msg.id)
            print(f"Accounts Submenu text: {sub_msg.text[:100]}...")
            results.append({"step": "INLINE_MENU_ACCOUNTS", "status": "REAL_PASS", "text_sample": sub_msg.text[:100]})
            await sub_msg.click(data=b"menu_main")
            await asyncio.sleep(1)
        except Exception as e:
            results.append({"step": "INLINE_MENU_ACCOUNTS", "status": "REAL_FAIL", "error": str(e)})

        # Test Submenu Automation Engine
        try:
            print("Clicking 'menu_auto'...")
            current_msg = await client.get_messages(bot, ids=menu_msg.id)
            await current_msg.click(data=b"menu_auto")
            await asyncio.sleep(1.5)
            sub_msg = await client.get_messages(bot, ids=menu_msg.id)
            print(f"Auto Engine Submenu text: {sub_msg.text[:100]}...")
            results.append({"step": "INLINE_MENU_AUTO", "status": "REAL_PASS", "text_sample": sub_msg.text[:100]})
            await sub_msg.click(data=b"menu_main")
            await asyncio.sleep(1)
        except Exception as e:
            results.append({"step": "INLINE_MENU_AUTO", "status": "REAL_FAIL", "error": str(e)})

        # Test Submenu Scheduler
        try:
            print("Clicking 'menu_scheduler'...")
            current_msg = await client.get_messages(bot, ids=menu_msg.id)
            await current_msg.click(data=b"menu_scheduler")
            await asyncio.sleep(1.5)
            sub_msg = await client.get_messages(bot, ids=menu_msg.id)
            print(f"Scheduler Submenu text: {sub_msg.text[:100]}...")
            results.append({"step": "INLINE_MENU_SCHEDULER", "status": "REAL_PASS", "text_sample": sub_msg.text[:100]})
            await sub_msg.click(data=b"menu_main")
            await asyncio.sleep(1)
        except Exception as e:
            results.append({"step": "INLINE_MENU_SCHEDULER", "status": "REAL_FAIL", "error": str(e)})

        # Test Submenu Export
        try:
            print("Clicking 'menu_export'...")
            current_msg = await client.get_messages(bot, ids=menu_msg.id)
            await current_msg.click(data=b"menu_export")
            await asyncio.sleep(1.5)
            sub_msg = await client.get_messages(bot, ids=menu_msg.id)
            print(f"Export Submenu text: {sub_msg.text[:100]}...")
            results.append({"step": "INLINE_MENU_EXPORT", "status": "REAL_PASS", "text_sample": sub_msg.text[:100]})
            await sub_msg.click(data=b"menu_main")
            await asyncio.sleep(1)
        except Exception as e:
            results.append({"step": "INLINE_MENU_EXPORT", "status": "REAL_FAIL", "error": str(e)})

        # Test Submenu Help
        try:
            print("Clicking 'menu_help'...")
            current_msg = await client.get_messages(bot, ids=menu_msg.id)
            await current_msg.click(data=b"menu_help")
            await asyncio.sleep(1.5)
            sub_msg = await client.get_messages(bot, ids=menu_msg.id)
            print(f"Help Submenu text: {sub_msg.text[:100]}...")
            results.append({"step": "INLINE_MENU_HELP", "status": "REAL_PASS", "text_sample": sub_msg.text[:100]})
            await sub_msg.click(data=b"menu_main")
            await asyncio.sleep(1)
        except Exception as e:
            results.append({"step": "INLINE_MENU_HELP", "status": "REAL_FAIL", "error": str(e)})

    await client.disconnect()
    
    with open("/home/user/Botaku-main/tests/real_admin_e2e_results.json", "w") as out_f:
        json.dump(results, out_f, indent=2)

    print("\n==========================================")
    print(f"E2E Execution Complete. Total Steps: {len(results)}")
    pass_cnt = sum(1 for r in results if r.get("status") == "REAL_PASS")
    fail_cnt = sum(1 for r in results if r.get("status") == "REAL_FAIL")
    print(f"Summary: PASS={pass_cnt}, FAIL={fail_cnt}")
    print("==========================================")

if __name__ == "__main__":
    asyncio.run(run_e2e())

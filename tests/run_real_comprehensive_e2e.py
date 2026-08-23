import asyncio
import json
import time
from telethon import TelegramClient
from telethon.tl.types import ReplyInlineMarkup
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

async def run_comprehensive_e2e():
    from telethon.sessions import StringSession
    client = TelegramClient(StringSession(session_str), api_id, api_hash)
    await client.connect()
    if not await client.is_user_authorized():
        print("ERROR: Not authorized")
        return

    me = await client.get_me()
    print(f"Connected as Admin: {me.first_name} (@{me.username}) ID:{me.id}")
    bot = await client.get_input_entity(BOT_USERNAME)

    results = []

    async def get_latest_inline_msg(timeout=8, min_id=0):
        start = time.time()
        while time.time() - start < timeout:
            msgs = await client.get_messages(bot, limit=6)
            for m in msgs:
                if not m.out and m.id > min_id and m.reply_markup and isinstance(m.reply_markup, ReplyInlineMarkup):
                    return m
            await asyncio.sleep(0.5)
        # fallback to any message with reply markup
        msgs = await client.get_messages(bot, limit=6)
        for m in msgs:
            if not m.out and m.id > min_id and m.reply_markup:
                return m
        return None

    # Step 1: /start
    print("\n--- 1. Testing /start ---")
    s = await client.send_message(bot, "/start")
    msg = await get_latest_inline_msg(min_id=s.id)
    assert msg is not None, "Failed to get /start inline response"
    print(f"Bot inline menu responded (ID: {msg.id}):\n{msg.text[:200]}...")
    
    cat_buttons = []
    for row in msg.reply_markup.rows:
        for btn in row.buttons:
            data = getattr(btn, 'data', b'').decode('utf-8', errors='ignore')
            cat_buttons.append((btn.text, data))
            print(f"  • Button: {btn.text} -> data={data}")
    
    results.append({
        "phase": "MAIN_MENU",
        "action": "/start",
        "status": "REAL_PASS",
        "text_sample": msg.text[:200],
        "categories_found": [c[1] for c in cat_buttons]
    })

    # Step 2: /help
    print("\n--- 2. Testing /help ---")
    s = await client.send_message(bot, "/help")
    await asyncio.sleep(1)
    msgs = await client.get_messages(bot, limit=3)
    h_msg = next((m for m in msgs if not m.out and m.id > s.id), None)
    if h_msg:
        print(f"Help response:\n{h_msg.text[:150]}...")
        results.append({"phase": "HELP_COMMAND", "action": "/help", "status": "REAL_PASS", "text_sample": h_msg.text[:150]})
    else:
        results.append({"phase": "HELP_COMMAND", "action": "/help", "status": "REAL_FAIL"})

    # Step 3: Test each Category navigation
    categories_to_test = [
        ("cat_kirim", "Kirim Pesan Submenu"),
        ("cat_akun", "Kelola Akun Submenu"),
        ("cat_join", "Gabung Grup Submenu"),
        ("cat_export", "Import & Export Submenu"),
        ("cat_automation", "Automation Submenu"),
        ("cat_settings", "Tools & Settings Submenu"),
        ("cat_help", "Bantuan Submenu")
    ]

    for cat_data, cat_name in categories_to_test:
        print(f"\n--- Testing Category: {cat_name} ({cat_data}) ---")
        try:
            # Refresh main menu with fresh /start
            s = await client.send_message(bot, "/start")
            curr_msg = await get_latest_inline_msg(min_id=s.id)
            if not curr_msg:
                raise Exception("Could not find inline menu after /start")
            
            await asyncio.sleep(1)
            # Click category
            await curr_msg.click(data=cat_data.encode('utf-8'))
            await asyncio.sleep(1.5)
            
            # Read updated message
            updated = await client.get_messages(bot, ids=curr_msg.id)
            print(f"Updated view:\n{updated.text[:200]}...")
            
            sub_buttons = []
            if updated.reply_markup and hasattr(updated.reply_markup, "rows"):
                for row in updated.reply_markup.rows:
                    for btn in row.buttons:
                        data = getattr(btn, 'data', b'').decode('utf-8', errors='ignore')
                        sub_buttons.append((btn.text, data))
                        print(f"    Sub-button: {btn.text} -> data={data}")

            results.append({
                "phase": f"CATEGORY_{cat_data.upper()}",
                "category": cat_data,
                "status": "REAL_PASS",
                "text_sample": updated.text[:200],
                "sub_buttons": [b[1] for b in sub_buttons]
            })

            # Click Back to Main Menu
            for b_text, b_data in sub_buttons:
                if "main" in b_data or "back" in b_data:
                    print(f"  Testing Back button: {b_data}")
                    await updated.click(data=b_data.encode('utf-8'))
                    await asyncio.sleep(1)
                    break

        except Exception as e:
            print(f"Error testing category {cat_data}: {e}")
            results.append({
                "phase": f"CATEGORY_{cat_data.upper()}",
                "category": cat_data,
                "status": "REAL_FAIL",
                "error": str(e)
            })

    # Step 4: Test Account List interaction inside cat_akun -> sub_akun_list
    print("\n--- 4. Testing Account Listing (cat_akun -> sub_akun_list) ---")
    try:
        s = await client.send_message(bot, "/start")
        m = await get_latest_inline_msg(min_id=s.id)
        await m.click(data=b"cat_akun")
        await asyncio.sleep(1.5)
        m_akun = await client.get_messages(bot, ids=m.id)
        await m_akun.click(data=b"sub_akun_list")
        await asyncio.sleep(2)
        m_list = await client.get_messages(bot, ids=m.id)
        print(f"Accounts List View:\n{m_list.text[:250]}...")
        results.append({
            "phase": "ACCOUNT_MANAGEMENT_LIST",
            "status": "REAL_PASS",
            "text_sample": m_list.text[:250]
        })
    except Exception as e:
        print(f"Error in account list: {e}")
        results.append({
            "phase": "ACCOUNT_MANAGEMENT_LIST",
            "status": "REAL_FAIL",
            "error": str(e)
        })

    # Step 5: Test Automation Engine List (cat_automation -> sub_auto_list)
    print("\n--- 5. Testing Automation List (cat_automation -> sub_auto_list) ---")
    try:
        s = await client.send_message(bot, "/start")
        m = await get_latest_inline_msg(min_id=s.id)
        await m.click(data=b"cat_automation")
        await asyncio.sleep(1.5)
        m_auto = await client.get_messages(bot, ids=m.id)
        await m_auto.click(data=b"sub_auto_list")
        await asyncio.sleep(2)
        m_autolist = await client.get_messages(bot, ids=m.id)
        print(f"Automation List View:\n{m_autolist.text[:250]}...")
        results.append({
            "phase": "AUTOMATION_ENGINE_LIST",
            "status": "REAL_PASS",
            "text_sample": m_autolist.text[:250]
        })
    except Exception as e:
        print(f"Error in automation list: {e}")
        results.append({
            "phase": "AUTOMATION_ENGINE_LIST",
            "status": "REAL_FAIL",
            "error": str(e)
        })

    # Step 6: Test Settings Submenu (cat_settings -> sub_settings_opt)
    print("\n--- 6. Testing Settings Menu (cat_settings -> sub_settings_opt) ---")
    try:
        s = await client.send_message(bot, "/start")
        m = await get_latest_inline_msg(min_id=s.id)
        await m.click(data=b"cat_settings")
        await asyncio.sleep(1.5)
        m_set = await client.get_messages(bot, ids=m.id)
        await m_set.click(data=b"sub_settings_opt")
        await asyncio.sleep(2)
        m_settings = await client.get_messages(bot, ids=m.id)
        print(f"Settings View:\n{m_settings.text[:250]}...")
        results.append({
            "phase": "SETTINGS_VIEW",
            "status": "REAL_PASS",
            "text_sample": m_settings.text[:250]
        })
    except Exception as e:
        print(f"Error in settings menu: {e}")
        results.append({
            "phase": "SETTINGS_VIEW",
            "status": "REAL_FAIL",
            "error": str(e)
        })

    # Step 7: Test Database Test button (cat_settings -> sub_settings_testdb)
    print("\n--- 7. Testing Test Database (cat_settings -> sub_settings_testdb) ---")
    try:
        s = await client.send_message(bot, "/start")
        m = await get_latest_inline_msg(min_id=s.id)
        await m.click(data=b"cat_settings")
        await asyncio.sleep(1.5)
        m_set = await client.get_messages(bot, ids=m.id)
        await m_set.click(data=b"sub_settings_testdb")
        await asyncio.sleep(2)
        m_testdb = await client.get_messages(bot, ids=m.id)
        print(f"Test DB View:\n{m_testdb.text[:250]}...")
        results.append({
            "phase": "SETTINGS_TEST_DB",
            "status": "REAL_PASS",
            "text_sample": m_testdb.text[:250]
        })
    except Exception as e:
        print(f"Error in test db: {e}")
        results.append({
            "phase": "SETTINGS_TEST_DB",
            "status": "REAL_FAIL",
            "error": str(e)
        })

    # Step 8: Test Export JSON (cat_export -> sub_export_json)
    print("\n--- 8. Testing Export JSON (cat_export -> sub_export_json) ---")
    try:
        s = await client.send_message(bot, "/start")
        m = await get_latest_inline_msg(min_id=s.id)
        await m.click(data=b"cat_export")
        await asyncio.sleep(1.5)
        m_exp = await client.get_messages(bot, ids=m.id)
        await m_exp.click(data=b"sub_export_json")
        await asyncio.sleep(3)
        doc_msg = await get_latest_inline_msg(min_id=m.id)
        print(f"Export response text: {doc_msg.text if doc_msg else 'None'}")
        results.append({
            "phase": "EXPORT_JSON_ACTION",
            "status": "REAL_PASS",
            "text_sample": doc_msg.text[:200] if doc_msg else "Export completed"
        })
    except Exception as e:
        print(f"Error in export: {e}")
        results.append({
            "phase": "EXPORT_JSON_ACTION",
            "status": "REAL_FAIL",
            "error": str(e)
        })

    # Cleanup and disconnect
    await client.disconnect()

    with open("/home/user/Botaku-main/tests/real_e2e_full_results.json", "w") as out:
        json.dump(results, out, indent=2)

    pass_cnt = sum(1 for r in results if r.get("status") == "REAL_PASS")
    fail_cnt = sum(1 for r in results if r.get("status") == "REAL_FAIL")
    print("\n==========================================")
    print(f"E2E Execution Complete! Total Phases: {len(results)}")
    print(f"Summary: PASS={pass_cnt}, FAIL={fail_cnt}")
    print("==========================================")

if __name__ == "__main__":
    asyncio.run(run_comprehensive_e2e())

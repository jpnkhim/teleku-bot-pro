import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from botaku.handlers.settings import bot_settings_menu, bot_settings_choice, bot_settings_value
from botaku.handlers.schedule import (
    bot_sch_daftar,
    bot_sch_toggle_menu,
    bot_sch_toggle_pilih,
    bot_sch_delete_menu,
    bot_sch_delete_pilih,
)
from botaku.handlers.automation import bot_auto_hapus_menu, bot_auto_delete_pilih
from botaku.handlers.menu import bot_submenu_callback
from botaku.states import STATE_MAIN_MENU, STATE_SETTINGS_MENU, STATE_SETTINGS_VALUE, STATE_SCH_TOGGLE_PILIH, STATE_SCH_DELETE_PILIH, STATE_AUTO_DELETE_PILIH


@pytest.mark.asyncio
async def test_settings_menu_and_update_flow():
    # 1. bot_settings_menu
    update = MagicMock()
    update.callback_query = MagicMock()
    update.callback_query.message = MagicMock()
    update.callback_query.data = "sub_settings_opt"
    update.effective_user.id = 6653894459
    context = MagicMock()
    context.user_data = {}

    st = await bot_settings_menu(update, context)
    assert st == STATE_SETTINGS_MENU

    # 2. bot_settings_choice for choice "2" (kirim_delay)
    update_choice = MagicMock()
    update_choice.message = None
    update_choice.callback_query = MagicMock()
    update_choice.callback_query.data = "menu_opt:2"
    update_choice.callback_query.message = MagicMock()

    st2 = await bot_settings_choice(update_choice, context)
    assert st2 == STATE_SETTINGS_VALUE
    assert context.user_data.get("settings_choice") == "2"

    # 3. bot_settings_value
    update_val = MagicMock()
    update_val.message = MagicMock()
    update_val.message.text = "5"
    update_val.effective_chat = MagicMock()

    st3 = await bot_settings_value(update_val, context)
    assert st3 == STATE_MAIN_MENU
    assert context.user_data["settings"]["kirim_delay"] == 5


@pytest.mark.asyncio
async def test_schedule_interactive_callbacks():
    mock_schedules = [
        {
            "id": "sch-001",
            "user_id": 6653894459,
            "automation_id": "aut-001",
            "automation_name": "Test Auto",
            "schedule_type": "interval",
            "schedule_value": "60",
            "enabled": True,
        }
    ]

    with patch("botaku.handlers.schedule.schedule_list", return_value=mock_schedules), \
         patch("botaku.handlers.schedule.schedule_toggle", return_value=(True, False)), \
         patch("botaku.handlers.schedule.schedule_delete", return_value=True):

        update = MagicMock()
        update.effective_user.id = 6653894459
        update.callback_query = MagicMock()
        update.callback_query.data = "sub_sch_toggle"
        update.callback_query.message = MagicMock()
        context = MagicMock()
        context.user_data = {}

        # Toggle menu
        st = await bot_sch_toggle_menu(update, context)
        assert st == STATE_SCH_TOGGLE_PILIH

        # Toggle pilih action
        update_tog = MagicMock()
        update_tog.effective_user.id = 6653894459
        update_tog.callback_query = MagicMock()
        update_tog.callback_query.data = "sch_tog_act:sch-001"
        update_tog.callback_query.message = MagicMock()
        update_tog.message = None

        st2 = await bot_sch_toggle_pilih(update_tog, context)
        assert st2 == STATE_SCH_TOGGLE_PILIH

        # Delete menu
        st_del = await bot_sch_delete_menu(update, context)
        assert st_del == STATE_SCH_DELETE_PILIH

        # Delete confirmation action
        update_del_conf = MagicMock()
        update_del_conf.effective_user.id = 6653894459
        update_del_conf.callback_query = MagicMock()
        update_del_conf.callback_query.data = "sch_del_conf:sch-001"
        update_del_conf.callback_query.message = MagicMock()
        update_del_conf.message = None

        st_conf = await bot_sch_delete_pilih(update_del_conf, context)
        assert st_conf == STATE_SCH_DELETE_PILIH

        # Delete execute action
        update_del_exe = MagicMock()
        update_del_exe.effective_user.id = 6653894459
        update_del_exe.callback_query = MagicMock()
        update_del_exe.callback_query.data = "sch_del_exe:sch-001"
        update_del_exe.callback_query.message = MagicMock()
        update_del_exe.message = None

        st_exe = await bot_sch_delete_pilih(update_del_exe, context)
        assert st_exe == STATE_MAIN_MENU


@pytest.mark.asyncio
async def test_automation_interactive_delete():
    mock_autos = [
        {
            "id": "aut-100",
            "user_id": 6653894459,
            "name": "Auto Script A",
            "steps": [{"action": "send_text", "text": "Hi"}],
        }
    ]

    with patch("botaku.handlers.automation.automation_list", return_value=mock_autos), \
         patch("botaku.handlers.automation.automation_delete", return_value=True):

        update = MagicMock()
        update.effective_user.id = 6653894459
        update.callback_query = MagicMock()
        update.callback_query.data = "sub_auto_delete"
        update.callback_query.message = MagicMock()
        context = MagicMock()
        context.user_data = {}

        st = await bot_auto_hapus_menu(update, context)
        assert st == STATE_AUTO_DELETE_PILIH

        # Click delete confirmation
        update_conf = MagicMock()
        update_conf.effective_user.id = 6653894459
        update_conf.callback_query = MagicMock()
        update_conf.callback_query.data = "aut_del_conf:aut-100"
        update_conf.callback_query.message = MagicMock()
        update_conf.message = None

        st2 = await bot_auto_delete_pilih(update_conf, context)
        assert st2 == STATE_AUTO_DELETE_PILIH

        # Click delete execute
        update_exe = MagicMock()
        update_exe.effective_user.id = 6653894459
        update_exe.callback_query = MagicMock()
        update_exe.callback_query.data = "aut_del_exe:aut-100"
        update_exe.callback_query.message = MagicMock()
        update_exe.message = None

        st3 = await bot_auto_delete_pilih(update_exe, context)
        assert st3 == STATE_MAIN_MENU


@pytest.mark.asyncio
async def test_submenu_callbacks_routing():
    update = MagicMock()
    update.effective_user.id = 6653894459
    update.callback_query = MagicMock()
    update.callback_query.message = MagicMock()
    context = MagicMock()
    context.user_data = {}

    # Test back main
    update.callback_query.data = "sub_back_main"
    st = await bot_submenu_callback(update, context)
    assert st == STATE_MAIN_MENU

    # Test testdb
    update.callback_query.data = "sub_settings_testdb"
    st2 = await bot_submenu_callback(update, context)
    assert st2 == STATE_MAIN_MENU

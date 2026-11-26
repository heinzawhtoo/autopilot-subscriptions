from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, BotCommandScopeChat, BotCommandScopeDefault

from bot.handlers import (
    admin_menu,
    admin_offline,
    admin_topup,
    admin_users,
    admin_vip,
    user_menu,
    user_shop,
    user_wallet,
)
from bot.middlewares.admin_only import IsAdminFilter
from config import (
    ADMIN_IDS,
    BOT_TOKEN,
    DB_PATH,
    OUTLINE_API_URL,
    OUTLINE_CERT_SHA256,
    SCHEMA_PATH,
)
from database.db import Database
from services.cloudflare_sync import CloudflareSyncService
from services.outline_api import OutlineClient
from services.provisioning import ProvisioningService
from services.scheduler import BotScheduler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


async def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is missing in .env")
    if not ADMIN_IDS:
        raise RuntimeError("ADMIN_IDS is missing in .env")

    # Initialize database, migrations, default plans, and payment settings
    db = Database(db_path=DB_PATH, schema_path=SCHEMA_PATH)
    await db.init_db()
    await db.seed_default_plans()
    await db.seed_default_settings()

    outline = OutlineClient(
        api_url=OUTLINE_API_URL,
        cert_sha256=OUTLINE_CERT_SHA256,
    )
    cf_sync = CloudflareSyncService(db=db, outline=outline)
    prov = ProvisioningService(db=db, outline=outline, cf_sync=cf_sync)

    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())

    # Inject shared services into handlers
    dp["db"] = db
    dp["outline"] = outline
    dp["cf_sync"] = cf_sync
    dp["prov"] = prov

    # Register Admin routers protected by IsAdminFilter
    admin_root = Router(name="admin_root")
    admin_root.message.filter(IsAdminFilter())
    admin_root.callback_query.filter(IsAdminFilter())
    admin_root.include_routers(
        admin_menu.router,
        admin_topup.router,
        admin_offline.router,
        admin_users.router,
        admin_vip.router,
    )
    dp.include_router(admin_root)

    # Register public User routers
    dp.include_routers(
        user_menu.router,
        user_wallet.router,
        user_shop.router,
    )

    user_commands = [
        BotCommand(command="start", description="ပင်မမီနူး ဖွင့်ရန်"),
    ]
    admin_commands = [
        BotCommand(command="start", description="ပင်မမီနူး ဖွင့်ရန်"),
        BotCommand(command="admin", description="Admin Control Panel"),
    ]
    await bot.set_my_commands(user_commands, scope=BotCommandScopeDefault())
    for admin_id in ADMIN_IDS:
        try:
            await bot.set_my_commands(
                admin_commands, scope=BotCommandScopeChat(chat_id=admin_id)
            )
        except Exception as exc:
            logger.warning("Could not set admin commands for chat %s: %s", admin_id, exc)

    # Start background scheduler (auto-expiry, reminders, daily backups)
    scheduler = BotScheduler(bot=bot, db=db, prov=prov, cf_sync=cf_sync)
    scheduler.start()

    logger.info("Starting Outline VPN Bot (Admins: %s)...", ADMIN_IDS)
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot)
    finally:
        scheduler.shutdown()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())


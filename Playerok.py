import os
import uuid
import logging
from html import escape

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart
from aiogram.types import (
    Message, CallbackQuery,
    InlineKeyboardMarkup, InlineKeyboardButton,
)
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web


BOT_TOKEN = os.getenv("BOT_TOKEN")
WEBHOOK_HOST = os.getenv("WEBHOOK_URL") or os.getenv("RENDER_EXTERNAL_URL")
WEBHOOK_PATH = "/webhook"
PORT = int(os.getenv("PORT", 10000))

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

router = Router()
deals: dict[str, dict] = {}


class CreateDeal(StatesGroup):
    waiting_nft = State()
    waiting_price = State()


# ---------- Старт ----------
@router.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()

    args = message.text.split(maxsplit=1)
    if len(args) > 1:
        deal_id = args[1].strip()
        deal = deals.get(deal_id)
        if not deal:
            await message.answer("❌ Сделка не найдена.")
            return
        if deal["status"] != "active":
            await message.answer("⛔ Эта сделка уже не активна.")
            return
        if deal["creator_id"] == message.from_user.id:
            await message.answer("⚠️ Вы не можете принять свою же сделку.")
            return

        deal["taker_id"] = message.from_user.id
        deal["status"] = "in_progress"

        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Я передал NFT", callback_data=f"confirm_{deal_id}")]
        ])
        await message.answer(
            f"🔗 Ссылка на NFT: {escape(deal['nft_link'])}\n"
            f"💰 Цена: {deal['price']} ⭐\n\n"
            f"📦 Передайте NFT для получения звёзд.\n"
            f"После передачи нажмите кнопку ниже.",
            reply_markup=kb,
            disable_web_page_preview=True,
        )
        return

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💸 Создать сделку", callback_data="create_deal")]
    ])
    await message.answer(
        "👋 Привет, это бот для сделок Playerok!\n"
        "Нажми снизу чтобы создать ссылку.",
        reply_markup=kb,
    )


# ---------- Создание сделки ----------
@router.callback_query(F.data == "create_deal")
async def create_deal(call: CallbackQuery, state: FSMContext):
    await call.message.edit_text("🔗 Отправьте ссылку на NFT:")
    await state.set_state(CreateDeal.waiting_nft)
    await call.answer()


@router.message(CreateDeal.waiting_nft)
async def got_nft(message: Message, state: FSMContext):
    await state.update_data(nft_link=message.text.strip())
    await message.answer("💰 Введите цену в звёздах (только число):")
    await state.set_state(CreateDeal.waiting_price)


@router.message(CreateDeal.waiting_price)
async def got_price(message: Message, state: FSMContext):
    text = message.text.strip()
    if not text.isdigit() or int(text) <= 0:
        await message.answer("⚠️ Введите корректную цену (положительное число):")
        return

    data = await state.get_data()
    deal_id = uuid.uuid4().hex[:10]
    deals[deal_id] = {
        "nft_link": data["nft_link"],
        "price": int(text),
        "creator_id": message.from_user.id,
        "taker_id": None,
        "status": "active",
    }
    await state.clear()

    me = await message.bot.get_me()
    link = f"https://t.me/{me.username}?start={deal_id}"

    await message.answer(
        f"✅ Сделка создана!\n\n"
        f"🔗 Ссылка на NFT: {escape(data['nft_link'])}\n"
        f"💰 Цена: {text} ⭐\n\n"
        f"📤 Ссылка для покупателя:\n<code>{escape(link)}</code>\n\n"
        f"Отправьте её покупателю.",
        disable_web_page_preview=True,
    )


# ---------- Подтверждение ----------
@router.callback_query(F.data.startswith("confirm_"))
async def confirm_deal(call: CallbackQuery):
    deal_id = call.data.split("_", 1)[1]
    deal = deals.get(deal_id)

    if not deal:
        await call.answer("Сделка не найдена", show_alert=True)
        return
    if deal["status"] != "in_progress":
        await call.answer("Сделка уже завершена", show_alert=True)
        return
    if deal["taker_id"] != call.from_user.id:
        await call.answer("Это не ваша сделка", show_alert=True)
        return

    deal["status"] = "done"

    await call.message.edit_text(
        f"✅ Покупатель подтвердил передачу NFT!\n\n"
        f"🔗 Ссылка: {escape(deal['nft_link'])}\n"
        f"💰 Цена: {deal['price']} ⭐\n\n"
        f"📦 Продавец, проверьте получение NFT."
    )

    try:
        await call.bot.send_message(
            deal["creator_id"],
            f"🎉 Покупатель подтвердил передачу NFT по сделке!\n"
            f"🔗 Ссылка: {escape(deal['nft_link'])}\n"
            f"💰 Цена: {deal['price']} ⭐",
        )
    except Exception:
        log.exception("Failed to notify creator")


# ---------- Служебные endpoints ----------
async def health(request: web.Request) -> web.Response:
    return web.Response(text="ok")


async def webhook_info(request: web.Request) -> web.Response:
    bot: Bot = request.app["bot"]
    try:
        info = await bot.get_webhook_info()
        return web.json_response({
            "url": info.url,
            "pending_updates": info.pending_update_count,
            "last_error_date": info.last_error_date.isoformat() if info.last_error_date else None,
            "last_error_message": info.last_error_message,
        })
    except Exception as e:
        log.exception("get_webhook_info failed")
        return web.json_response({"error": str(e)}, status=500)


# ---------- Сборка приложения ----------
def build_app() -> web.Application:
    # aiogram 3.23: parse_mode задаётся через DefaultBotProperties, а не в Bot(...)
    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)

    app = web.Application()
    app["bot"] = bot

    async def on_startup(app: web.Application) -> None:
        if not WEBHOOK_HOST:
            log.error("Neither WEBHOOK_URL nor RENDER_EXTERNAL_URL is set")
            return
        url = f"{WEBHOOK_HOST.rstrip('/')}{WEBHOOK_PATH}"
        try:
            await bot.delete_webhook()
            await bot.set_webhook(url)
            info = await bot.get_webhook_info()
            log.info("Webhook set to: %s", info.url)
            log.info("Pending updates: %s", info.pending_update_count)
        except Exception:
            log.exception("Failed to set webhook")

    async def on_shutdown(app: web.Application) -> None:
        try:
            await bot.delete_webhook()
        except Exception:
            log.exception("Failed to delete webhook")
        await bot.session.close()

    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)

    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    app.router.add_get("/webhook-info", webhook_info)

    SimpleRequestHandler(dispatcher=dp, bot=bot).register(app, path=WEBHOOK_PATH)
    setup_application(app, dp, bot=bot)

    return app


def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN not set")
    app = build_app()
    web.run_app(app, host="0.0.0.0", port=PORT)


if __name__ == "__main__":
    main()
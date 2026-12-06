import os
import uuid
import logging

from aiogram import Bot, Dispatcher, F, Router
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

# Render сам подставляет URL сервиса в RENDER_EXTERNAL_URL.
# Можно задать свой WEBHOOK_URL в переменных окружения.
WEBHOOK_HOST = os.getenv("WEBHOOK_URL") or os.getenv("RENDER_EXTERNAL_URL")
WEBHOOK_PATH = "/webhook"
PORT = int(os.getenv("PORT", 10000))


logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

router = Router()

# Хранилище сделок в памяти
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
            await message.answer("Сделка не найдена.")
            return
        if deal["status"] != "active":
            await message.answer("Эта сделка уже не активна.")
            return
        if deal["creator_id"] == message.from_user.id:
            await message.answer("Вы не можете принять свою же сделку.")
            return

        deal["taker_id"] = message.from_user.id
        deal["status"] = "in_progress"

        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Я передал NFT", callback_data=f"confirm_{deal_id}")]
        ])
        await message.answer(
            f"Ссылка на NFT: {deal['nft_link']}\n"
            f"Цена: {deal['price']} звёзд\n\n"
            f"Передайте NFT для получения звёзд.\n"
            f"После передачи нажмите кнопку ниже.",
            reply_markup=kb,
            disable_web_page_preview=True,
        )
        return

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Создать сделку", callback_data="create_deal")]
    ])
    await message.answer(
        "Привет, это бот для сделок Playerok!\n"
        "Нажми снизу чтобы создать ссылку.",
        reply_markup=kb,
    )


# ---------- Создание сделки ----------
@router.callback_query(F.data == "create_deal")
async def create_deal(call: CallbackQuery, state: FSMContext):
    await call.message.edit_text("Отправьте ссылку на NFT:")
    await state.set_state(CreateDeal.waiting_nft)
    await call.answer()


@router.message(CreateDeal.waiting_nft)
async def got_nft(message: Message, state: FSMContext):
    await state.update_data(nft_link=message.text.strip())
    await message.answer("Введите цену в звёздах (только число):")
    await state.set_state(CreateDeal.waiting_price)


@router.message(CreateDeal.waiting_price)
async def got_price(message: Message, state: FSMContext):
    text = message.text.strip()
    if not text.isdigit() or int(text) <= 0:
        await message.answer("Введите корректную цену (положительное число):")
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
        f"Сделка создана.\n\n"
        f"Ссылка на NFT: {data['nft_link']}\n"
        f"Цена: {text} звёзд\n\n"
        f"Ссылка для покупателя:\n<code>{link}</code>\n\n"
        f"Отправьте её покупателю.",
        disable_web_page_preview=True,
    )


# ---------- Подтверждение передачи ----------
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
        f"Покупатель подтвердил передачу NFT.\n\n"
        f"Ссылка: {deal['nft_link']}\n"
        f"Цена: {deal['price']} звёзд\n\n"
        f"Продавец, проверьте получение NFT."
    )

    try:
        await call.bot.send_message(
            deal["creator_id"],
            f"Покупатель подтвердил передачу NFT по сделке.\n"
            f"Ссылка: {deal['nft_link']}\n"
            f"Цена: {deal['price']} звёзд",
        )
    except Exception:
        pass


# ---------- Health check для Render ----------
async def health(request: web.Request) -> web.Response:
    return web.Response(text="ok")


# ---------- Webhook startup / shutdown ----------
async def on_startup(bot: Bot):
    if not WEBHOOK_HOST:
        raise RuntimeError(
            "Не задан ни RENDER_EXTERNAL_URL, ни WEBHOOK_URL. "
            "Webhook некуда регистрировать."
        )
    url = f"{WEBHOOK_HOST.rstrip('/')}{WEBHOOK_PATH}"
    await bot.set_webhook(url, drop_pending_updates=True)
    log.info("Webhook установлен: %s", url)


async def on_shutdown(bot: Bot):
    await bot.delete_webhook()
    log.info("Webhook удалён")


def build_app() -> web.Application:
    bot = Bot(BOT_TOKEN)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)

    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)

    app = web.Application()

    # /health — чтобы Render мог проверять сервис
    app.router.add_get("/", health)
    app.router.add_get("/health", health)

    # Обработчик webhook-апдейтов от Telegram
    SimpleRequestHandler(dispatcher=dp, bot=bot).register(app, path=WEBHOOK_PATH)
    setup_application(app, dp, bot=bot)

    return app


def main():
    if not BOT_TOKEN:
        raise SystemExit("Не задан BOT_TOKEN в переменных окружения")

    app = build_app()
    web.run_app(app, host="0.0.0.0", port=PORT)


if __name__ == "__main__":
    main()
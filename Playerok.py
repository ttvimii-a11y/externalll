import os
import uuid
import asyncio

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart
from aiogram.types import (
    Message, CallbackQuery,
    InlineKeyboardMarkup, InlineKeyboardButton,
)
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage

BOT_TOKEN = os.getenv("BOT_TOKEN")

router = Router()

# Хранилище сделок в памяти (для продакшена лучше БД)
deals: dict[str, dict] = {}


class CreateDeal(StatesGroup):
    waiting_nft = State()
    waiting_price = State()


# ---------- Старт ----------
@router.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()

    # Если в /start пришёл ID сделки — значит перешли по ссылке покупателя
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

    # Обычный старт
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


# ---------- Запуск ----------
async def main():
    if not BOT_TOKEN:
        raise SystemExit("Не задан BOT_TOKEN в переменных окружения")

    bot = Bot(BOT_TOKEN)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)

    await bot.delete_webhook(drop_pending_updates=True)
    print("Бот запущен")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
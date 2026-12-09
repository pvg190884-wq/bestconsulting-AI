"""Dzen Service — генерация и планирование серии статей для Яндекс.Дзен."""
import json
from datetime import datetime
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.base import _get_engine
from app.services.llm_service import LLMService
from app.config import settings
from app.services.telegram_service import send_message, send_document
from app.utils.logger import setup_logging

logger = setup_logging()

FOUNDER_TELEGRAM_ID = "5718678440"
ARTICLES_PER_DAY = 2

# ============================================================
# НОВАЯ КОНТЕНТ-СТРАТЕГИЯ (по итогам аудита канала)
#
# Позиционирование: медиа про эксперименты с ИИ, практическую пользу
# и реальные истории — НЕ футурология, НЕ философия, НЕ эссе.
#
# Контентная матрица (доля от 60 статей):
#   ИИ в обычной жизни   — 15 (25%)
#   ИИ для работы        — 15 (25%)
#   Проверяем ИИ          — 12 (20%)
#   Ошибки и опасности    —  9 (15%)
#   Бизнес + ИИ            —  6 (10%)
#   Будущее ИИ (в меру)    —  3 (5%)
#
# (stage, stage_title, angle) — 15 этапов × ~4 угла = 60 статей.
# Каждый angle уже сформулирован по формуле заголовка:
# конкретный человек/действие + конкретный результат.
# ============================================================
CONTENT_PLAN = [
    (1, "ИИ в обычной жизни: первые шаги", "Я неделю работал с ИИ вместо Google — что оказалось быстрее и почему"),
    (1, "ИИ в обычной жизни: первые шаги", "7 вещей, которые ChatGPT уже делает лучше человека — с примерами"),
    (1, "ИИ в обычной жизни: первые шаги", "Эти 7 слов в запросе к ChatGPT резко меняют качество ответа"),
    (1, "ИИ в обычной жизни: первые шаги", "Как разговаривать с ChatGPT, чтобы он наконец делал то, что вам нужно"),

    (2, "ИИ сделал это за меня", "ИИ написал мне резюме — я отправил его работодателю, вот что было дальше"),
    (2, "ИИ сделал это за меня", "ИИ составил мне план питания на неделю — проверил на себе"),
    (2, "ИИ сделал это за меня", "ИИ проанализировал мой сайт — вот что он нашёл"),
    (2, "ИИ сделал это за меня", "ИИ подготовил презентацию за 20 минут — сравнил с тем, что сделал бы сам"),

    (3, "ИИ в быту", "5 бытовых задач, которые ИИ решает быстрее, чем поиск в интернете"),
    (3, "ИИ в быту", "Как ИИ помогает планировать поездку — проверил на реальном маршруте"),
    (3, "ИИ в быту", "ИИ как личный помощник: что реально работает, а что маркетинг"),
    (3, "ИИ в быту", "Как объяснить ИИ задачу так, чтобы он понял с первого раза"),

    (4, "ИИ и ежедневные решения", "5 решений, которые уже нельзя бездумно отдавать ИИ"),
    (4, "ИИ и ежедневные решения", "Почему ChatGPT иногда уверенно врёт — и как это заметить"),
    (4, "ИИ и ежедневные решения", "10 ошибок, из-за которых ChatGPT отвечает ерунду"),

    (5, "ИИ для работы: что можно делегировать", "Какие задачи на работе уже можно полностью отдать ИИ"),
    (5, "ИИ для работы: что можно делегировать", "Я дал ИИ рабочую задачу, на которую обычно уходит 2 часа — что получилось"),
    (5, "ИИ для работы: что можно делегировать", "5 профессий, где ИИ уже экономит людям часы работы"),
    (5, "ИИ для работы: что можно делегировать", "Какие навыки станут бесполезными из-за ИИ раньше всего"),

    (6, "ИИ и профессии", "Я попросил ИИ прожить мой рабочий день — результат удивил"),
    (6, "ИИ и профессии", "Почему сотрудники, которые слишком быстро привыкают к ИИ, начинают ошибаться чаще"),
    (6, "ИИ и профессии", "ИИ начал делать не то, что вы просили — вот почему это происходит"),
    (6, "ИИ и профессии", "Что реально меняется в вашей профессии из-за ИИ прямо сейчас"),

    (7, "ИИ и продуктивность", "Как ИИ экономит время на рутинных задачах — проверил на реальной неделе"),
    (7, "ИИ и продуктивность", "5 автоматизаций с ИИ, которые окупаются за один день"),
    (7, "ИИ и продуктивность", "Что лучше: делать самому или доверить ИИ — тест на реальной задаче"),
    (7, "ИИ и продуктивность", "Как выстроить рабочий день так, чтобы ИИ реально разгружал, а не мешал"),

    (8, "ИИ и качество работы", "Когда доверять ответу ИИ, а когда обязательно перепроверять"),
    (8, "ИИ и качество работы", "Правило «второй пары глаз» при работе с ИИ на практике"),
    (8, "ИИ и качество работы", "Кейсы, где слепое доверие ИИ обошлось дорого — и как этого избежать"),

    (9, "Проверяем ИИ: сравнение моделей", "Я дал одну задачу ChatGPT, Claude и Gemini — победитель удивил"),
    (9, "Проверяем ИИ: сравнение моделей", "Сравнил 3 нейросети на одной реальной рабочей задаче"),
    (9, "Проверяем ИИ: сравнение моделей", "Какая модель ИИ реально лучше пишет тексты — проверил вслепую"),
    (9, "Проверяем ИИ: сравнение моделей", "Дешёвая модель против дорогой: разница на практике оказалась не той, что ожидал"),

    (10, "Проверяем ИИ: реальные задачи", "Может ли ChatGPT найти ошибку в договоре? Проверил на реальном документе"),
    (10, "Проверяем ИИ: реальные задачи", "Сможет ли ИИ определить, кто врёт? Устроил эксперимент"),
    (10, "Проверяем ИИ: реальные задачи", "Я попросил ИИ оценить мой рабочий день — он нашёл то, чего я не замечал"),
    (10, "Проверяем ИИ: реальные задачи", "Может ли ИИ заменить маркетолога? Проверил на реальном задании"),

    (11, "Проверяем ИИ: деньги и бизнес-эксперименты", "Я дал ИИ 1000 рублей и попросил придумать способ заработать"),
    (11, "Проверяем ИИ: деньги и бизнес-эксперименты", "Я попросил ИИ написать бизнес-план — потом проверил его на практике"),
    (11, "Проверяем ИИ: деньги и бизнес-эксперименты", "Проверил, может ли ИИ вести переговоры за меня"),
    (11, "Проверяем ИИ: деньги и бизнес-эксперименты", "Дал ИИ реальный рекламный бюджет — вот что он предложил"),

    (12, "Ошибки и опасности ИИ", "5 случаев, когда ИИ сделал не то, что от него хотели"),
    (12, "Ошибки и опасности ИИ", "Человек попросил ИИ помочь — и получил совет, который едва не привёл к катастрофе"),
    (12, "Ошибки и опасности ИИ", "Реальные случаи, когда ИИ выдумал факты — и как это распознать"),
    (12, "Ошибки и опасности ИИ", "Мошенничество с ИИ: как подделывают голос и лицо — и что с этим делать"),

    (13, "ИИ и доверие", "Как проверить, не врёт ли вам чат-бот — простой чек-лист"),
    (13, "ИИ и доверие", "Почему бизнес доверяет ИИ больше, чем стоило бы"),
    (13, "ИИ и доверие", "Что происходит, если ИИ дать больше свободы — реальный эксперимент"),
    (13, "ИИ и доверие", "Разница между ИИ-ассистентом и решающим органом — почему это важно"),
    (13, "ИИ и доверие", "Что делать, если ИИ дал вредный совет — разбор на реальном случае"),

    (14, "Бизнес + ИИ", "Чек-лист: готов ли ваш бизнес к внедрению ИИ"),
    (14, "Бизнес + ИИ", "Кейс: как малый бизнес сэкономил на ИИ реальные деньги"),
    (14, "Бизнес + ИИ", "Кейс, где ставка на ИИ обернулась провалом — разбор ошибок"),
    (14, "Бизнес + ИИ", "Что делать бизнесу уже сейчас, не дожидаясь полной ясности с ИИ"),
    (14, "Бизнес + ИИ", "3 инструмента с ИИ, которые окупаются в первый месяц использования"),
    (14, "Бизнес + ИИ", "Как ИИ меняет найм персонала — что уже происходит в реальных компаниях"),

    (15, "Будущее ИИ (в меру)", "Что произойдёт, если ИИ сможет сам ставить себе задачи"),
    (15, "Будущее ИИ (в меру)", "Я дал ИИ право принимать решения — вот что произошло"),
    (15, "Будущее ИИ (в меру)", "3 сценария того, как изменится ваша работа за 5 лет — без паники и без иллюзий"),
]

TOTAL_ARTICLES = len(CONTENT_PLAN)

_scheduler = None


def _session_maker():
    engine = _get_engine()
    return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_setting(db: AsyncSession, key: str) -> str | None:
    result = await db.execute(text("SELECT value FROM app_settings WHERE key = :k"), {"k": key})
    row = result.first()
    return row[0] if row else None


async def set_setting(db: AsyncSession, key: str, value: str):
    await db.execute(text("""
        INSERT INTO app_settings (key, value, updated_at) VALUES (:k, :v, NOW())
        ON CONFLICT (key) DO UPDATE SET value = :v, updated_at = NOW()
    """), {"k": key, "v": value})
    await db.commit()


async def ensure_seeded(db: AsyncSession):
    result = await db.execute(text("SELECT COUNT(*) FROM dzen_content_plan"))
    count = result.scalar()
    if count and count > 0:
        return
    for idx, (stage, stage_title, angle) in enumerate(CONTENT_PLAN, start=1):
        await db.execute(text("""
            INSERT INTO dzen_content_plan (sequence, stage, stage_title, angle, status)
            VALUES (:seq, :stage, :stage_title, :angle, 'pending')
        """), {"seq": idx, "stage": stage, "stage_title": stage_title, "angle": angle})
    await db.commit()
    logger.info(f"[Dzen] План серии засеян: {len(CONTENT_PLAN)} статей")


async def get_progress(db: AsyncSession) -> dict:
    result = await db.execute(text("""
        SELECT status, COUNT(*) FROM dzen_content_plan GROUP BY status
    """))
    by_status = {row[0]: row[1] for row in result.fetchall()}
    total = sum(by_status.values())
    return {"total": total, "by_status": by_status}


async def get_next_pending(db: AsyncSession, n: int) -> list[dict]:
    result = await db.execute(text("""
        SELECT id, sequence, stage, stage_title, angle 
        FROM dzen_content_plan 
        WHERE status = 'pending' 
        ORDER BY sequence ASC 
        LIMIT :n
    """), {"n": n})
    return [dict(row._mapping) for row in result.fetchall()]


async def mark_generated(db: AsyncSession, plan_id: int, article_title: str):
    await db.execute(text("""
        UPDATE dzen_content_plan 
        SET status = 'generated', article_title = :title, generated_at = NOW() 
        WHERE id = :id
    """), {"title": article_title, "id": plan_id})
    await db.commit()


# ============================================================
# НОВАЯ ИНСТРУКЦИЯ ДЛЯ LLM (по итогам аудита канала)
#
# Ключевые изменения относительно старой версии:
# 1. Прямой запрет на абстрактные/философские заголовки и эссе-стиль.
# 2. Обязательная формула заголовка: конкретный человек/действие +
#    конкретный результат (не рассуждение, а репортаж/кейс/тест).
# 3. Учёт рубрики этапа (stage_title) — модель должна писать в стиле
#    именно этой рубрики ("Проверяем ИИ" = гипотеза → эксперимент →
#    результат → неожиданный вывод; "ИИ сделал это за меня" = задача →
#    действие ИИ → результат на практике → стоило ли того).
# 4. Явное ТЗ на обложку: одна сцена + один конфликт + 2-5 слов текста,
#    без перегруза (раньше image_prompt формировался произвольно).
# 5. Первый абзац обязан открываться конкретной ситуацией, а не общим
#    рассуждением об ИИ.
# ============================================================
ARTICLE_INSTRUCTION = (
    "Ты — редактор канала Bestconsulting на Дзен. Позиционирование канала: "
    "медиа про эксперименты с ИИ, практическую пользу и реальные истории. "
    "Канал НЕ про футурологию и НЕ про философию ИИ — это репортажный, "
    "практический формат. Текущий год — 2026. Никогда не упоминай 2025 год "
    "или более ранние периоды как актуальные/текущие — все примеры, цифры "
    "и события описывай применительно к 2026 году и будущим годам (2027, "
    "2028 и далее), либо в общих формулировках без привязки к конкретному "
    "прошедшему году.\n\n"
    "ФОРМУЛА ЗАГОЛОВКА (обязательно): конкретный человек/действие + "
    "конкретный результат. Например: «Я сделал X с ИИ — вот что произошло», "
    "«5 X, которые ИИ уже делает лучше человека», «Почему ИИ делает X — и "
    "как это заметить». ЗАПРЕЩЕНО: абстрактные философские заголовки вида "
    "«Кто принимает решение — вы или ИИ?», «В какой момент ИИ перестаёт "
    "быть предсказуемым», рассуждения о будущем человечества без "
    "конкретного кейса.\n\n"
    "СТИЛЬ РУБРИКИ: пиши строго в стиле этапа, который тебе передан "
    "(stage_title). Если это «Проверяем ИИ» — строй текст как гипотеза → "
    "эксперимент → результат → неожиданный вывод, от первого лица. Если "
    "это «ИИ сделал это за меня» — строй как задача → что сделал ИИ → что "
    "получилось на практике → стоило ли это того. Для остальных рубрик — "
    "конкретный кейс или практический разбор, не эссе.\n\n"
    "ТРЕБОВАНИЯ ДЗЕНА (обязательно соблюдать): заголовок не длиннее 128 "
    "символов, НЕ вводит в заблуждение, честный, но цепляющий; внутри "
    "текста НЕТ ссылок на сайты; объём 600-1000 слов; живой стиль, "
    "конкретные примеры, риторические вопросы к читателю. Первый абзац "
    "должен открываться конкретной ситуацией или действием автора (не "
    "общим рассуждением об ИИ) — он станет описанием карточки и должен "
    "быть сильным крючком.\n\n"
    "ПРО СПОРНЫЕ И СПЕКУЛЯТИВНЫЕ ТЕМЫ (риски ИИ, сценарии будущего и "
    "т.п.), если они уместны в статье: излагай их ЧЕСТНО как мнения и "
    "оценки конкретных экспертов/школ мысли, а не как свершившийся факт. "
    "Используй формулировки вида «часть исследователей считает, что...», "
    "«по мнению...», «один из возможных сценариев». Никогда не утверждай "
    "спекулятивное будущее как уже происходящее.\n\n"
    "Ответь СТРОГО валидным JSON без markdown и пояснений, в формате: "
    '{"title_options": ["вариант1", "вариант2", "вариант3"], "article_text": "полный текст статьи", '
    '"description": "краткое описание для превью, 150-200 символов", "tags": ["тег1", "тег2", "тег3"]}'
)


async def generate_article_for_item(item: dict, llm: LLMService) -> dict:
    """Генерирует статью по одному пункту плана. Возвращает attachments + заголовок."""
    if not settings.LLM_ENABLED:
        raise RuntimeError("Генерация Дзен отключена: LLM_ENABLED=false")
    user_prompt = (
        f"Этап {item['stage']} серии, рубрика: «{item['stage_title']}». "
        f"Угол подачи этой конкретной статьи (используй как основу заголовка "
        f"и сюжет статьи, но можешь сформулировать заголовок ещё точнее по "
        f"формуле из инструкции): {item['angle']}."
    )

    result = await llm.generate("openai", [
        {"role": "system", "content": ARTICLE_INSTRUCTION},
        {"role": "user", "content": user_prompt},
    ], temperature=0.7)

    raw = result["content"].strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:].strip()
    data = json.loads(raw)

    titles = data.get("title_options", [])
    article_text = data.get("article_text", "")
    description = data.get("description", "")
    tags = data.get("tags", [])

    chosen_title = titles[0] if titles else item["angle"]

    txt_content = (
        f"=== BESTCONSULTING — Дзен, статья #{item['sequence']}/{TOTAL_ARTICLES} ===\n"
        f"Этап {item['stage']}: {item['stage_title']}\n\n"
        "ВАРИАНТЫ ЗАГОЛОВКА:\n"
        + "\n".join(f"{i + 1}. {t}" for i, t in enumerate(titles)) + "\n\n"
        f"ОПИСАНИЕ (для превью):\n{description}\n\n"
        f"ТЕГИ:\n{', '.join(tags)}\n\n"
        "======================\n"
        "ТЕКСТ СТАТЬИ:\n"
        "======================\n\n"
        f"{article_text}"
    )

    attachments = [{"bytes": txt_content.encode("utf-8"), "filename": f"статья_{item['sequence']:03d}.txt"}]

    return {"title": chosen_title, "attachments": attachments}


async def run_daily_batch():
    """Вызывается планировщиком дважды в день — генерирует ARTICLES_PER_DAY статей и шлёт основателю."""
    if not settings.LLM_ENABLED:
        logger.info("[Dzen] Пропуск: LLM отключён, платная генерация запрещена")
        return
    Session = _session_maker()
    async with Session() as db:
        try:
            enabled = await get_setting(db, "dzen_enabled")
            if enabled != "true":
                return

            await ensure_seeded(db)
            items = await get_next_pending(db, ARTICLES_PER_DAY)
            if not items:
                await send_message(
                    int(FOUNDER_TELEGRAM_ID),
                    f"📭 Серия статей для Дзен полностью сгенерирована ({TOTAL_ARTICLES}/{TOTAL_ARTICLES})."
                )
                await set_setting(db, "dzen_enabled", "false")
                return

            llm = LLMService()

            for item in items:
                try:
                    result = await generate_article_for_item(item, llm)
                    await send_message(
                        int(FOUNDER_TELEGRAM_ID),
                        f"📝 Статья #{item['sequence']}/{TOTAL_ARTICLES} (этап {item['stage']}: {item['stage_title']})\n«{result['title']}»"
                    )
                    for att in result["attachments"]:
                        await send_document(int(FOUNDER_TELEGRAM_ID), att["bytes"], att["filename"])
                    await mark_generated(db, item["id"], result["title"])
                except Exception as e:
                    logger.error(f"[Dzen] Ошибка генерации статьи #{item['sequence']}: {e}")
                    await send_message(int(FOUNDER_TELEGRAM_ID), f"❌ Ошибка генерации статьи #{item['sequence']}: {str(e)[:200]}")
        except Exception as e:
            logger.error(f"[Dzen] Критическая ошибка daily batch: {e}")


def _ensure_scheduler_started():
    global _scheduler
    if not settings.LLM_ENABLED:
        logger.info("[Dzen] Планировщик не запускается: LLM отключён")
        return
    if _scheduler is not None:
        return
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from apscheduler.triggers.cron import CronTrigger

    _scheduler = AsyncIOScheduler()
    _scheduler.add_job(run_daily_batch, CronTrigger(hour=10, minute=0), id="dzen_morning")
    _scheduler.add_job(run_daily_batch, CronTrigger(hour=16, minute=0), id="dzen_evening")
    _scheduler.start()
    logger.info("[Dzen] Планировщик запущен: 10:00 и 16:00 (время сервера)")


async def start_series(db: AsyncSession) -> str:
    if not settings.LLM_ENABLED:
        return "Серия Дзен не запущена: генеративные функции временно отключены. План и сохранённые статьи не удалены."
    await ensure_seeded(db)
    await set_setting(db, "dzen_enabled", "true")
    _ensure_scheduler_started()
    progress = await get_progress(db)
    return (
        f"✅ Серия запущена. Всего статей: {progress['total']}. "
        f"По {ARTICLES_PER_DAY} статьи в день (10:00 и 16:00), придут сюда в чат."
    )


async def stop_series(db: AsyncSession) -> str:
    await set_setting(db, "dzen_enabled", "false")
    return "⏸ Серия приостановлена. Возобновить — командой /дзен_старт."


async def status_series(db: AsyncSession) -> str:
    await ensure_seeded(db)
    progress = await get_progress(db)
    enabled = await get_setting(db, "dzen_enabled")
    by_status = progress["by_status"]
    return (
        f"📊 Статус серии Дзен:\n"
        f"• Всего: {progress['total']}\n"
        f"• Сгенерировано: {by_status.get('generated', 0)}\n"
        f"• Осталось: {by_status.get('pending', 0)}\n"
        f"• Активна: {'да' if enabled == 'true' else 'нет'}"
    )

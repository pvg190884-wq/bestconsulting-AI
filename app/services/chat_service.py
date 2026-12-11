"""Chat Service — обработка сообщений с идентификацией группы, руководителя и RAG."""
import time
import traceback
import json
import re
from pathlib import Path
from datetime import datetime
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text
from sqlalchemy.orm.attributes import flag_modified

from app.services.llm_service import LLMService
from app.config import settings
from app.services.founder_service import FounderService
from app.services.document_generator import build_xlsx, build_pptx, build_pdf
from app.services import dzen_service
from app.services import dubai_jobs_service
from app.memory.dialog_manager import DialogManager
from app.utils.logger import setup_logging

logger = setup_logging()

GROUP_KEYWORDS = {
    "B": ["услуг", "лендинг", "сайт", "цена", "заказ", "прайс", "услуга", "стоимость", "калькулятор", "разработка", "дизайн", "seo", "реклама", "контент", "продвижение", "маркетинг"],
    "C": ["семья", "друг", "личн", "знаком", "родственник", "дом", "дружб"],
}

REMEMBER_TRIGGERS = [
    "запомни", "сохрани в баз", "сохрани в базу", "занеси в базу",
    "добавь в базу знаний", "зафиксируй в базе", "запиши в базу",
    "сохранить информацию", "нужно сохранить", "сохрани эту",
    "занеси эту", "сохранить в базу", "сохранить в базе",
]

DOCUMENT_REFERENCE_WORDS = [
    "документ", "файл", "детализирова", "подробн", "полную информацию",
    "все пункты", "веху", "вехи", "названия", "сроки", "подъобъект", "пункт",
    "сохранил", "сохранено", "сохранённ", "что ты сохранил", "базе знаний сохран",
    "какую информацию", "покажи что",
]

WHO_AM_I_PHRASES = [
    "кто я", "ты знаешь кто я", "как меня зовут", "кто я такой", "узнаешь меня",
]

NAME_PATTERNS = [
    re.compile(r"меня зовут ([А-ЯЁ][а-яё]+)", re.IGNORECASE),
    re.compile(r"я\s*[—\-–]\s*([А-ЯЁ][а-яё]+)\b"),
]

STOPWORDS = {
    "нужен", "нужна", "нужно", "нужны", "какие", "какой", "какая", "какое",
    "что", "это", "вы", "ты", "мне", "ли", "есть", "добрый", "день", "дент",
    "утро", "вечер", "привет", "пожалуйста", "для", "как", "чем", "можете",
    "можно", "хочу", "хочется", "меня", "тебя", "она", "они", "оно", "или",
    "на", "по", "из", "от", "до", "за", "при", "уже", "ещё", "тоже", "так",
}

IDENTIFICATION_QUESTION = "Здравствуйте! Я высокотехнологичный сотрудник Bestconsulting. Уточните, чем я могу Вам помочь?"

# ---------- Инструмент веб-поиска (function calling) ----------
# Модель сама решает, вызывать ли его, когда для честного и полного ответа
# не хватает данных из базы знаний / контекста диалога.
WEB_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": (
            "Поиск актуальной информации в открытых источниках интернета: новости, текущие события, "
            "курсы, цены, статусы компаний или людей, законы и всё остальное, чего нет и не может быть "
            "в базе знаний компании. Используй, когда для полного и честного ответа не хватает данных "
            "из базы знаний или требуется свежая информация из интернета. Не используй для вопросов "
            "по услугам, тарифам и внутренним данным компании — на них отвечай из базы знаний."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Поисковый запрос — суть того, что нужно найти в интернете",
                }
            },
            "required": ["query"],
        },
    },
}

GROUP_CONTEXT = {
    "B": (
        "Клиент блока Б (клиент Bestconsulting). Стиль: экспертный, доброжелательный и деловой. "
        "Отвечай только по утверждённой локальной базе знаний и документации продуктов. Внешний поиск запрещён. "
    ),
    "C": (
        "Клиент Группы В (Личные контакты: семья, друзья). Стиль: тёплый, живой, неформальный личный. "
        "НИКАКИХ продаж, цен и услуг. Можно свободно поддерживать разговор на любые темы "
        "(погода, настроение, общие темы) — это нормальное живое общение, а не консультация. "
        "Не используй внешний веб-поиск и не выдумывай факты. "
    ),
    "FOUNDER": (
        "Ты общаешься с ОСНОВАТЕЛЕМ и руководителем компании Bestconsulting — Павлов Вадим Геннадьевич. "
        "Если он спрашивает 'кто я', 'ты знаешь кто я' или подобное — отвечай прямо: он основатель и руководитель Bestconsulting, Вадим Геннадьевич. "
        "Правило передачи менеджеру (эскалация клиентских заказов Группы Б) к тебе НЕ применяется — ты и есть руководитель, "
        "не отвечай фразой 'ваш запрос принят, передам руководителю' на его собственные просьбы. "
        "Основатель может сохранять любую информацию в базу знаний сразу по команде "
        "«запомни»/«сохрани», без запроса подтверждения о подписи документа. "
        "У тебя ЕСТЬ функции: сохранение информации в базу знаний, приём и анализ файлов (TXT, PDF, Excel, PowerPoint, JPG, PNG), "
        "формирование докладов/презентаций/таблиц через команду /доклад, генерация черновиков статей через /статья, "
        "автоматизированная серия статей для Дзен через /дзен_старт /дзен_стоп /дзен_статус, "
        "ежедневные посты про рынок труда Дубая через /дубай_старт /дубай_стоп /дубай_статус /дубай_тест, "
        "Работай с локальной базой знаний. Открытый веб-поиск для центрального агента отключён. "
        "Стиль: уважительный, оперативный, инициативный. Исполнять все поручения. Докладывать о результатах. "
    ),
}


def _load_system_prompt() -> str:
    try:
        with open("app/prompts/system_prompt.txt", "r", encoding="utf-8") as f:
            return f.read()
    except Exception:
        return (
            "Ты — Bestconsulting, Senior specialist (10+ лет опыта). "
            "Правила ответа: 1. ТОЛЬКО конкретный ответ. Без размышлений. "
            "2. Без вводных фраз. 3. Если не знаешь — скажи 'Нет данных'. 4. Кратко. По существу."
        )


class ChatService:
    def __init__(self):
        self.llm = LLMService()
        self.dialog = DialogManager()
        self.founder = FounderService()
        self.system_prompt = _load_system_prompt()

    # ---------- Вспомогательные детекторы ----------

    def _is_remember_request(self, message: str) -> bool:
        if not message:
            return False
        t = message.lower()
        return any(trig in t for trig in REMEMBER_TRIGGERS)

    def _extract_remember_content(self, message: str) -> str:
        t = message.lower()
        for trig in REMEMBER_TRIGGERS:
            idx = t.find(trig)
            if idx != -1:
                rest = message[idx + len(trig):].strip(" :,-—")
                return rest if rest else message
        return message

    def _references_document(self, message: str) -> bool:
        t = message.lower()
        return any(w in t for w in DOCUMENT_REFERENCE_WORDS)

    def _is_who_am_i(self, message: str) -> bool:
        t = message.lower().strip("?!. ")
        return any(phrase in t for phrase in WHO_AM_I_PHRASES)

    def _extract_name(self, message: str) -> str | None:
        for pattern in NAME_PATTERNS:
            m = pattern.search(message)
            if m:
                return m.group(1)
        return None


    def _extract_client_contact(self, message: str) -> dict:
        """Извлекает телефон ИЛИ email. Имя не обязательно."""
        email_match = re.search(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", message, re.IGNORECASE)
        if email_match:
            return {"email": email_match.group(0), "phone": ""}
        phone_match = re.search(r"(?<!\w)(?:\+?\d[\d\s().-]{5,}\d)(?!\w)", message)
        if phone_match:
            candidate = phone_match.group(0).strip()
            digits = re.sub(r"\D", "", candidate)
            if 7 <= len(digits) <= 15:
                return {"phone": candidate, "email": ""}
        return {}

    def _strip_contact_from_text(self, message: str) -> str:
        value = re.sub(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", " ", message, flags=re.IGNORECASE)
        value = re.sub(r"(?<!\w)(?:\+?\d[\d\s().-]{5,}\d)(?!\w)", " ", value)
        return re.sub(r"\s+", " ", value).strip(" ,;:-—")

    def _is_lead_request(self, message: str) -> bool:
        t = message.lower().replace("ё", "е")
        explicit = (
            "с руководител", "связать с руковод", "свяжите меня",
            "передайте руководител", "позовите руководител", "хочу поговорить с человеком",
            "живой человек", "оставить заявку", "менеджер",
        )
        if any(x in t for x in explicit):
            return True
        # A request to pay an existing subscription belongs to support, not sales.
        if any(x in t for x in ("оплатить подписку", "как оплатить", "не проходит оплата", "пополнить баланс")):
            return False
        service_intent = (
            "заказать", "хочу заказать", "оформить заказ", "нужна разработка",
            "разработать для меня", "разработать для бизнеса", "под ключ",
            "индивидуальн", "сделать для моей компании", "создать для моего бизнеса",
            "заказать индивидуальную услугу", "индивидуальная разработка",
            "хочу сайт", "нужен сайт", "разработать сайт", "разработка сайта", "сделать сайт",
            "сайт под ключ", "хочу ai агента", "хочу ии агента", "разработать ai агента",
            "разработать ии агента", "разработка ai агента", "разработка ии агента",
            "создать ai агента", "создать ии агента", "заказать ai агента", "заказать ии агента",
            "создать чат-бота", "создать чатбота",
        )
        return any(x in t for x in service_intent)

    def _lead_goal_from_history(self, history: list[dict], current_message: str) -> str:
        pieces = []
        for item in (history or [])[-10:]:
            if item.get("role") == "user":
                clean = self._strip_contact_from_text((item.get("content") or "").strip())
                if clean:
                    pieces.append(clean)
        clean_current = self._strip_contact_from_text((current_message or "").strip())
        if clean_current:
            pieces.append(clean_current)
        return " | ".join(list(dict.fromkeys(pieces)))[-1200:]

    def _optional_name_from_history(self, history: list[dict], current_message: str) -> str:
        collected = [str(x.get("content") or "") for x in (history or []) if x.get("role") == "user"]
        collected.append(current_message or "")
        return self._extract_name(" ".join(collected)) or ""

    def _has_specific_lead_goal(self, goal: str) -> bool:
        """Отличает реальную задачу (например, «заказать сайт») от просьбы просто связать с менеджером."""
        value = (goal or "").lower().replace("ё", "е")
        generic_patterns = [
            r"\b(пожалуйста\s+)?свяжите\s+меня\s+(с\s+)?(руководител[еья]|менеджер[ом])\b",
            r"\b(хочу\s+)?(поговорить|пообщаться)\s+с\s+(руководител[еья]|менеджер[ом]|человеком)\b",
            r"\b(передайте|позовите|пригласите)\s+(меня\s+к\s+)?(руководител[еья]|менеджер[а])\b",
            r"\b(хочу\s+)?(связаться|связь)\s+с\s+(руководител[еья]|менеджер[ом])\b",
            r"\b(хочу\s+)?(заказать|оформить заказ)\b",
            r"\bиндивидуальн(ую|ая|ой) услугу\b",
            r"\b(мне нужен|мне нужна|нужен|нужна) менеджер\b",
            r"\bживой человек\b",
            r"\b(позвоните|перезвоните) мне\b",
            r"\b(связаться|связь)\s+с\s+компанией\b",
        ]
        for pattern in generic_patterns:
            value = re.sub(pattern, " ", value)
        tokens = re.findall(r"[а-яa-z0-9]+", value)
        meaningful = [x for x in tokens if x not in {
            "я", "мне", "вы", "мы", "пожалуйста", "хочу", "надо", "нужно",
            "просто", "меня", "контакт", "связь", "связаться", "заказ",
        }]
        return len(meaningful) >= 1

    async def _maybe_learn_style(self, db: AsyncSession, client_id: str, message: str):
        name = self._extract_name(message)
        if name:
            try:
                await self.dialog.set_client_style(db, client_id, {"name": name})
                logger.info(f"[Chat] Имя контакта сохранено: {name} ({client_id})")
            except Exception as e:
                logger.warning(f"[Chat] Не удалось сохранить имя: {e}")

    # ---------- Function calling: генерация с возможностью веб-поиска ----------

    async def _generate_with_search(
        self, messages: list[dict], provider: str = "openai", temperature: float = 0.2
    ) -> dict:
        """Генерация без function calling и без открытого веб-поиска."""
        return await self.llm.generate(provider, messages, temperature=temperature)

    async def _generate_creative(self, messages: list[dict]) -> str:
        """Локальный сценарий личного блока; никаких внешних поисковых инструментов."""
        if not settings.LLM_ENABLED:
            return "Я на связи. Расскажите, чем могу помочь."
        try:
            result = await self.llm.generate("deepseek", messages, temperature=0.8)
            return result.get("content", "")
        except Exception as e:
            logger.warning(f"[Chat] Creative generation unavailable: {e}")
            return "Я на связи. Расскажите, чем могу помочь."

    async def process_message(self, db: AsyncSession, client_id: str, channel: str, message: str) -> dict:
        try:
            return await self._process(db, client_id, channel, message)
        except Exception as e:
            err = traceback.format_exc()
            logger.error(f"[Chat] CRITICAL ERROR: {err}")
            try:
                await db.rollback()
            except Exception:
                pass
            return {
                "response": "Ошибка сервера. Попробуйте ещё раз.",
                "model_used": "error",
                "processing_time": 0,
                "session_id": f"{client_id}_{channel}",
                "group": None,
                "error_detail": err[:500],
            }

    # ---------- Обработка файлов (п.3 и п.4) ----------

    async def process_file(self, db: AsyncSession, client_id: str, channel: str,
                            extracted_text: str, filename: str, caption: str = "") -> dict:
        session_id = f"{client_id}_{channel}"
        try:
            is_founder = self.founder.is_founder(client_id, channel)
            client = await self.dialog._get_or_create_client(db, client_id, channel)
            group = await self.dialog.get_client_group(db, client_id)

            if is_founder and group != "FOUNDER":
                group = "FOUNDER"
                await self.dialog.set_client_group(db, client_id, "FOUNDER")

            if not extracted_text or not extracted_text.strip():
                return {
                    "response": "Не удалось извлечь текст из файла. Поддерживаются: TXT, PDF, Excel, PowerPoint, JPG, PNG.",
                    "model_used": "system", "session_id": session_id, "group": group,
                }

            if not group or group == "A":
                group = "B"
                await self.dialog.set_client_group(db, client_id, group)

            await self.dialog.set_last_document(db, client_id, {"text": extracted_text, "filename": filename})

            if not is_founder:
                extra_data = dict(client.extra_data or {})
                if not extra_data.get("bestconsulting_welcome_sent_v2"):
                    welcome = IDENTIFICATION_QUESTION
                    await self.dialog.save_message(db, session_id, client_id, channel, "user", f"[Файл: {filename}]")
                    await self.dialog.save_message(db, session_id, client_id, channel, "assistant", welcome, model_used="system", tokens_used=0)
                    extra_data["bestconsulting_welcome_sent_v2"] = True
                    client.extra_data = extra_data
                    flag_modified(client, "extra_data")
                    await db.commit()
                    return {"response": welcome, "model_used": "system", "session_id": session_id, "group": group}



            wants_remember = self._is_remember_request(caption)

            if wants_remember:
                if group == "FOUNDER":
                    res = await self.founder.save_founder_knowledge(
                        db, extracted_text, title=f"Файл от основателя: {filename}"
                    )
                    response_text = (
                        f"✅ Файл «{filename}» сохранён в базу знаний (ID: {res['id']})."
                        if res["success"] else f"❌ Ошибка сохранения файла: {res.get('error')}"
                    )
                    await self.dialog.save_message(db, session_id, client_id, channel, "user", f"[Файл: {filename}] {caption}".strip())
                    await self.dialog.save_message(db, session_id, client_id, channel, "assistant", response_text)
                    return {"response": response_text, "model_used": "system", "session_id": session_id, "group": "FOUNDER"}

                response_text = "Изменять корпоративную базу знаний может только руководитель."
                await self.dialog.save_message(db, session_id, client_id, channel, "user", f"[Файл: {filename}] {caption}".strip())
                await self.dialog.save_message(db, session_id, client_id, channel, "assistant", response_text)
                return {"response": response_text, "model_used": "system", "session_id": session_id, "group": group}

            if group != "FOUNDER" or not settings.LLM_ENABLED:
                response_text = (
                    f"Файл «{filename}» получен. Я могу помочь разобраться с его содержимым. "
                    "Напишите, что именно нужно найти или пояснить."
                )
                await self.dialog.save_message(db, session_id, client_id, channel, "user", f"[Файл: {filename}] {caption}".strip())
                await self.dialog.save_message(db, session_id, client_id, channel, "assistant", response_text, model_used="knowledge-only", tokens_used=0)
                return {"response": response_text, "model_used": "knowledge-only", "session_id": session_id, "group": group}

            question = caption.strip() if caption and caption.strip() else "Проанализируй содержимое документа детально: перечисли ВСЕ пункты, даты и названия без сокращений."
            system_msg = self.system_prompt + "\n\n" + GROUP_CONTEXT.get(group, "")
            messages = [
                {"role": "system", "content": system_msg},
                {"role": "system", "content": (
                    f"Тебе УЖЕ ПРЕДОСТАВЛЕНО содержимое присланного файла «{filename}» — оно распознано и приведено ниже целиком. "
                    f"НИКОГДА не говори, что не можешь просмотреть/проанализировать изображение или документ — ты его уже видишь в виде текста ниже. "
                    f"Это разовый анализ, документ НЕ сохраняется в базу знаний автоматически. "
                    f"Отвечай на основе ВСЕГО текста ниже, не сокращай и не обобщай пункты, если явно не попросили краткую сводку.\n\n"
                    f"{extracted_text[:8000]}"
                )},
                {"role": "user", "content": question},
            ]
            try:
                result = await self.llm.generate("openai", messages, temperature=0.2)
                response_text = result["content"]
                model_used = result.get("model", "openai")
            except Exception as e:
                logger.error(f"[Chat] Ошибка анализа файла: {e}")
                response_text = "Не удалось проанализировать файл. Попробуйте ещё раз."
                model_used = "error"

            await self.dialog.save_message(db, session_id, client_id, channel, "user", f"[Файл: {filename}] {caption}".strip())
            await self.dialog.save_message(db, session_id, client_id, channel, "assistant", response_text, model_used=model_used)
            return {"response": response_text, "model_used": model_used, "session_id": session_id, "group": group}

        except Exception as e:
            try:
                await db.rollback()
            except Exception:
                pass
            logger.error(f"[Chat] Ошибка обработки файла: {traceback.format_exc()}")
            return {
                "response": "Ошибка при обработке файла. Попробуйте ещё раз.",
                "model_used": "error", "session_id": session_id, "group": None,
            }

    def _is_public_identity_question(self, message: str) -> bool:
        t = (message or "").lower().replace("ё", "е").strip(" ?!.\t")
        phrases = (
            "ты меня знаешь", "ты меня узнаешь", "ты меня помнишь",
            "узнаешь меня", "помнишь меня", "кто ты", "как тебя зовут",
            "что ты за бот", "что ты умеешь",
        )
        return any(x in t for x in phrases)

    def _lead_price_note(self, goal: str) -> str:
        """Только подтверждённые стартовые цены по явно упомянутым услугам."""
        t = (goal or "").lower().replace("ё", "е")
        notes = []
        asks_site = any(x in t for x in ("сайт", "лендинг", "интернет-магазин", "веб-сайт"))
        asks_ai_agent = any(x in t for x in ("ai-агент", "ai агент", "ии-агент", "ии агент", "чат-бот", "чатбот", "искусственный интеллект"))
        if asks_site:
            notes.append("Разработка сайта — от 30 000 ₽.")
        if asks_ai_agent:
            notes.append("Разработка AI-агента — от 50 000 ₽.")
        if "песн" in t or "музыкальн" in t:
            notes.append("Возможность и стоимость индивидуального заказа песни руководитель уточнит отдельно.")
        return " ".join(notes)

    def _clean_client_knowledge(self, title: str, content: str) -> str:
        """Удаляет внутренние заметки и служебные фрагменты перед ответом клиенту."""
        title_l = (title or "").lower().replace("ё", "е")
        if any(x in title_l for x in (
            "правила ответов центрального агента", "передача заявки руководителю",
            "приемочный самотест", "приёмочный самотест", "веха", "vexa",
        )):
            return ""

        text_value = (content or "").strip()
        if not text_value:
            return ""

        # Drop internal paragraphs/ sentences; never expose retrieval/debug details.
        internal_markers = (
            "веха", "vexa", "приемочный самотест", "приёмочный самотест",
            "найдены совпадения", "фрагменты исходных записей", "без генеративной переработки",
            "группа а", "группа б", "группа в", "группа_а", "группа_б", "группа_в",
            "block_a", "block_b", "block_v", "notify_channels", "knowledge_items",
            "в коде биллинга", "в изученном биллинге", "переменная ", "backend допускает",
            "в текущем коде", "технический предел", "служебный", "маршрутизатор",
        )
        paragraphs = []
        for paragraph in re.split(r"\n\s*\n", text_value):
            kept_sentences = []
            for sentence in re.split(r"(?<=[.!?])\s+", paragraph.strip()):
                normalized = sentence.lower().replace("ё", "е")
                if any(marker in normalized for marker in internal_markers):
                    continue
                if re.search(r"\b(?:group|block)\s*[_-]?[abcвб]\b", normalized):
                    continue
                kept_sentences.append(sentence.strip())
            if kept_sentences:
                paragraphs.append(" ".join(kept_sentences))

        answer = "\n\n".join(paragraphs).strip()
        answer = re.sub(r"\s+", " ", answer)
        answer = re.sub(r"(?:===+|---{2,})", "", answer).strip()
        # A client answer is one relevant knowledge item, not a KB dump.
        if len(answer) > 2200:
            cut = answer.rfind(". ", 0, 2200)
            answer = answer[:cut + 1] if cut > 500 else answer[:2197].rstrip() + "..."
        return answer

    async def _fetch_client_knowledge(self, db: AsyncSession, query: str) -> str:
        """Returns one best-matching, public block-B entry; never concatenates KB records."""
        try:
            kb_path = Path(__file__).resolve().parents[1] / "knowledge" / "bestconsulting_kb.json"
            entries = []
            if kb_path.exists():
                payload = json.loads(kb_path.read_text(encoding="utf-8"))
                entries = payload.get("items", [])

            normalized_query = (query or "").lower().replace("ё", "е")
            q_words = [w for w in re.findall(r"[а-яa-z0-9@._+-]+", normalized_query)
                       if len(w) >= 3 and w not in STOPWORDS]
            scored = []
            for entry in entries:
                if entry.get("block") != "B":
                    continue
                title = str(entry.get("title") or "")
                content = str(entry.get("content") or "")
                answer = self._clean_client_knowledge(title, content)
                if not answer:
                    continue
                keys = [str(x).lower().replace("ё", "е") for x in entry.get("keywords", [])]
                title_l = title.lower().replace("ё", "е")
                score = 0
                for key in keys:
                    key = key.strip()
                    if len(key) >= 3 and key in normalized_query:
                        score += 8 if " " in key else 5
                score += sum(3 for word in q_words if word in title_l)
                score += sum(1 for word in q_words if word in answer.lower())
                if score > 0:
                    scored.append((score, title, answer))

            if scored:
                scored.sort(key=lambda item: item[0], reverse=True)
                # Never expose several unrelated records in one response.
                return scored[0][2]

            # Legacy DB fallback only when the bundled approved pack has no match.
            # Select candidate rows, then enforce public-block tags and content hygiene.
            if q_words:
                conditions = []
                params = {}
                for i, word in enumerate(q_words[:8]):
                    conditions.append(f"(title ILIKE :kw{i} OR original_content ILIKE :kw{i})")
                    params[f"kw{i}"] = f"%{word}%"
                sql = text(f"""
                    SELECT title, original_content, tags
                    FROM knowledge_items
                    WHERE verified = true
                      AND ({' OR '.join(conditions)})
                      AND (
                        COALESCE(CAST(tags AS TEXT), '') ILIKE '%группа_b%'
                        OR COALESCE(CAST(tags AS TEXT), '') ILIKE '%группа_б%'
                        OR COALESCE(CAST(tags AS TEXT), '') ILIKE '%block_b%'
                      )
                    ORDER BY created_at DESC
                    LIMIT 20
                """)
                result = await db.execute(sql, params)
                rows = result.mappings().all()
                candidates = []
                for row in rows:
                    raw_tags = row.get("tags") or []
                    tags_text = str(raw_tags).lower()
                    if any(mark in tags_text for mark in ("группа_а", "группа_a", "block_a", "группа_c", "группа_в", "block_v")):
                        continue
                    title = str(row.get("title") or "")
                    content = str(row.get("original_content") or "")
                    # Reject old composite records and internal checklists entirely.
                    legacy_text = (title + "\n" + content).lower().replace("ё", "е")
                    legacy_markers = (
                        "vexa", "веха", "самотест", "приемочный", "приёмочный",
                        "===", "проверка эскалации", "контакты компании bestconsulting",
                        "стиль группы", "технически имеет разные профили",
                    )
                    if len(content) > 3500 or any(marker in legacy_text for marker in legacy_markers):
                        continue
                    answer = self._clean_client_knowledge(title, content)
                    if not answer:
                        continue
                    title_l = title.lower().replace("ё", "е")
                    score = sum(3 for word in q_words if word in title_l)
                    score += sum(1 for word in q_words if word in answer.lower())
                    if score > 0:
                        candidates.append((score, answer))
                if candidates:
                    candidates.sort(key=lambda item: item[0], reverse=True)
                    return candidates[0][1]
            return ""
        except Exception as e:
            logger.warning(f"[Chat] Client knowledge lookup failed: {e}")
            await db.rollback()
            return ""

    def _client_fallback(self, message: str) -> str:
        """A concise next question when a verified answer cannot be selected."""
        t = (message or "").lower()
        products = (
            ("Create Studio", ("create studio", "фотограф", "фото", "тираж", "изображен")),
            ("Cinema Studio", ("cinema", "видео", "монтаж", "экспорт")),
            ("Avatar Studio", ("avatar", "аватар", "липсинк", "lip-sync")),
            ("SmartBestMemo", ("smartbestmemo", "memo", "протокол", "совещан", "встреч")),
        )
        for product, terms in products:
            if any(term in t for term in terms):
                return f"Уточните, пожалуйста, что именно нужно по {product}: инструкция по работе, настройка функции или решение ошибки?"
        return "Уточните, пожалуйста, какую услугу или продукт Bestconsulting вы имеете в виду и что именно хотите сделать?"

    async def _process_knowledge_only(
        self, db: AsyncSession, client_id: str, channel: str, message: str,
        group: str | None, history: list[dict], start_time: float, session_id: str,
    ) -> dict:
        """Локальный сценарный агент: клиентская база знаний, поддержка и заявки без LLM/Web."""
        if group == "A" or not group:
            group = "B"
            await self.dialog.set_client_group(db, client_id, group)

        # Internal personal block V is retained as C for compatibility with the DB.
        if group == "C":
            response_text = "Я на связи. Расскажите, чем могу помочь."
            await self.dialog.save_message(db, session_id, client_id, channel, "user", message)
            await self.dialog.save_message(db, session_id, client_id, channel, "assistant", response_text, model_used="system", tokens_used=0)
            return {"response": response_text, "model_used": "system", "processing_time": round(time.time()-start_time,3), "session_id": session_id, "group": "C"}

        await self._maybe_learn_style(db, client_id, message)

        # Pending contact collection can be completed in separate turns.
        from app.services.escalation_service import create_escalation, EscalationPriority
        pending = await self.dialog.get_pending_escalation(db, client_id)
        if pending:
            saved_contact = pending.get("contact") or {}
            extracted = self._extract_client_contact(message)
            # Не затираем ранее полученный телефон/email пустыми значениями следующего сообщения.
            contact = {**saved_contact, **{k: v for k, v in extracted.items() if v}}
            goal = (pending.get("goal") or "").strip()
            clean_message = self._strip_contact_from_text(message)
            if not self._has_specific_lead_goal(goal):
                goal = self._lead_goal_from_history(history, clean_message)
            if not self._has_specific_lead_goal(goal):
                goal = ""
            if not (contact.get("phone") or contact.get("email")):
                await self.dialog.set_pending_escalation(db, client_id, {**pending, "goal": goal, "contact": contact})
                response_text = "Оставьте, пожалуйста, телефон или email для связи. Имя указывать необязательно."
                await self.dialog.save_message(db, session_id, client_id, channel, "user", message)
                await self.dialog.save_message(db, session_id, client_id, channel, "assistant", response_text, model_used="system", tokens_used=0)
                return {"response": response_text, "model_used": "system", "processing_time": round(time.time()-start_time,3), "session_id": session_id, "group": group, "awaiting_contacts": True}
            if not self._has_specific_lead_goal(goal):
                await self.dialog.set_pending_escalation(db, client_id, {**pending, "goal": "", "contact": contact})
                response_text = "Контакт получил. Кратко уточните, пожалуйста, цель обращения — какая услуга или задача нужна?"
                await self.dialog.save_message(db, session_id, client_id, channel, "user", message)
                await self.dialog.save_message(db, session_id, client_id, channel, "assistant", response_text, model_used="system", tokens_used=0)
                return {"response": response_text, "model_used": "system", "processing_time": round(time.time()-start_time,3), "session_id": session_id, "group": group, "awaiting_goal": True}

            await self.dialog.set_client_contacts(db, client_id, {
                "phone": contact.get("phone", ""), "email": contact.get("email", ""),
                "goal": goal, "provided_at": time.time(),
            })
            await self.dialog.clear_pending_escalation(db, client_id)
            client_name = self._optional_name_from_history(history, message)
            contact_text = (
                f"Имя: {client_name or 'не указано'}\n"
                f"Телефон: {contact.get('phone') or 'не указан'}\n"
                f"Email: {contact.get('email') or 'не указан'}"
            )
            esc = await create_escalation(
                db=db, session_id=session_id, client_id=client_id, channel=channel,
                trigger_reason=pending.get("reason") or "Запрос связи с руководителем / индивидуальной услуги",
                trigger_message=goal[:1000], context_summary=f"Цель обращения: {goal[:900]}",
                recommendation=contact_text,
                priority=EscalationPriority.HIGH, group=group,
            )
            sent = getattr(esc, "notification_sent", None)
            if not isinstance(sent, dict) or not any(sent.values()):
                response_text = "Заявка сохранена, но уведомления руководителю не доставлены. Контакт и цель обращения сохранены."
            elif all(sent.get(channel_name, False) for channel_name in ("telegram", "max")):
                response_text = "Спасибо! Заявка передана руководителю в Telegram и MAX."
            else:
                delivered = "Telegram" if sent.get("telegram") else "MAX"
                missing = "MAX" if sent.get("telegram") else "Telegram"
                response_text = f"Заявка зарегистрирована. Уведомление доставлено в {delivered}; доставка в {missing} не подтверждена."
            await self.dialog.save_message(db, session_id, client_id, channel, "user", message)
            await self.dialog.save_message(db, session_id, client_id, channel, "assistant", response_text, model_used="escalation", tokens_used=0)
            return {"response": response_text, "model_used": "escalation", "processing_time": round(time.time()-start_time,3), "session_id": session_id, "group": group, "escalation": True, "escalation_id": esc.id}

        # Direct manager/order request: ask only for missing fields.
        if self._is_lead_request(message):
            goal = self._lead_goal_from_history(history, message)
            contact = self._extract_client_contact(message)
            has_goal = self._has_specific_lead_goal(goal)
            has_contact = bool(contact.get("phone") or contact.get("email"))
            pending_data = {
                "reason": "Клиент запросил связь с руководителем или индивидуальную услугу",
                "priority": EscalationPriority.HIGH.value, "group": group,
                "goal": goal if has_goal else "", "contact": contact,
            }
            if not (has_contact and has_goal):
                await self.dialog.set_pending_escalation(db, client_id, pending_data)
                price_note = self._lead_price_note(goal) if has_goal else ""
                if not has_contact and not has_goal:
                    response_text = "Конечно. Оставьте, пожалуйста, телефон или email и кратко напишите, какая услуга или задача вас интересует. Имя указывать необязательно."
                elif not has_contact:
                    response_text = (price_note + "\n\n" if price_note else "") + "Чтобы руководитель связался с вами, оставьте, пожалуйста, телефон или email. Имя указывать необязательно."
                else:
                    response_text = "Контакт получил. Кратко уточните, пожалуйста, цель обращения — какая услуга или задача нужна?"
                await self.dialog.save_message(db, session_id, client_id, channel, "user", message)
                await self.dialog.save_message(db, session_id, client_id, channel, "assistant", response_text, model_used="system", tokens_used=0)
                return {"response": response_text, "model_used": "system", "processing_time": round(time.time()-start_time,3), "session_id": session_id, "group": group, "awaiting_contacts": not has_contact, "awaiting_goal": not has_goal}

            await self.dialog.set_client_contacts(db, client_id, {
                "phone": contact.get("phone", ""), "email": contact.get("email", ""),
                "goal": goal, "provided_at": time.time(),
            })
            client_name = self._optional_name_from_history(history, message)
            recommendation = (
                f"Имя: {client_name or 'не указано'}\n"
                f"Телефон: {contact.get('phone') or 'не указан'}\n"
                f"Email: {contact.get('email') or 'не указан'}"
            )
            esc = await create_escalation(
                db=db, session_id=session_id, client_id=client_id, channel=channel,
                trigger_reason=pending_data["reason"], trigger_message=goal[:1000],
                context_summary=f"Цель обращения: {goal[:900]}",
                recommendation=recommendation,
                priority=EscalationPriority.HIGH, group=group,
            )
            sent = getattr(esc, "notification_sent", None)
            if not isinstance(sent, dict) or not any(sent.values()):
                response_text = "Заявка сохранена, но уведомления руководителю не доставлены. Контакт и цель обращения сохранены."
            elif all(sent.get(channel_name, False) for channel_name in ("telegram", "max")):
                response_text = "Спасибо! Заявка передана руководителю в Telegram и MAX."
            else:
                delivered = "Telegram" if sent.get("telegram") else "MAX"
                missing = "MAX" if sent.get("telegram") else "Telegram"
                response_text = f"Заявка зарегистрирована. Уведомление доставлено в {delivered}; доставка в {missing} не подтверждена."
            await self.dialog.save_message(db, session_id, client_id, channel, "user", message)
            await self.dialog.save_message(db, session_id, client_id, channel, "assistant", response_text, model_used="escalation", tokens_used=0)
            return {"response": response_text, "model_used": "escalation", "processing_time": round(time.time()-start_time,3), "session_id": session_id, "group": group, "escalation": True, "escalation_id": esc.id}

        # Founder-only knowledge maintenance and administrative commands.
        if group == "FOUNDER":
            if self._is_who_am_i(message):
                response_text = "Вы — Павлов Вадим Геннадьевич, основатель и руководитель Bestconsulting."
            elif self._is_remember_request(message):
                content = self._extract_remember_content(message)
                res = await self.founder.save_founder_knowledge(db, content)
                response_text = f"Знание сохранено в базу. ID: {res['id']}." if res.get("success") else f"Не удалось сохранить знание: {res.get('error', 'ошибка базы данных')}"
            elif message.strip().lower() in {"/ютуб", "ютуб", "видео"}:
                response_text = "YouTube Bestconsulting: https://www.youtube.com/@VBESTconsulting"
            elif message.strip().lower() in {"/помощь", "/help", "/start"}:
                response_text = IDENTIFICATION_QUESTION
            else:
                response_text = None
        else:
            response_text = None

        # A user asking for entertainment gets the requested channel without a sales pitch.
        t = message.lower()
        if response_text is None and any(x in t for x in ("скучно", "смешные видео", "посмотреть видео", "ютуб", "youtube")):
            response_text = "Вот YouTube Bestconsulting: https://www.youtube.com/@VBESTconsulting"

        # User refers to a file they sent earlier.
        if response_text is None and self._references_document(message):
            last_doc = await self.dialog.get_last_document(db, client_id)
            if last_doc and last_doc.get("text"):
                doc_text = last_doc["text"]
                response_text = "Вот информация из загруженного документа:\n\n" + doc_text[:4500]

        if response_text is None and self._is_public_identity_question(message):
            t_identity = message.lower().replace("ё", "е")
            if "ты меня знаешь" in t_identity or "ты меня узнаешь" in t_identity or "ты меня помнишь" in t_identity or "узнаешь меня" in t_identity or "помнишь меня" in t_identity:
                response_text = "Я не хочу угадывать личные данные по переписке. Я — виртуальный сотрудник Bestconsulting и помогу с услугами и продуктами компании."
            else:
                response_text = "Я — виртуальный сотрудник Bestconsulting. Помогаю с услугами компании и поддержкой Create Studio, Cinema Studio, Avatar Studio и SmartBestMemo."

        if response_text is None:
            client_answer = await self._fetch_client_knowledge(db, message)
            response_text = client_answer or self._client_fallback(message)

        await self.dialog.save_message(db, session_id, client_id, channel, "user", message)
        await self.dialog.save_message(db, session_id, client_id, channel, "assistant", response_text, model_used="knowledge-only", tokens_used=0)
        return {
            "response": response_text, "model_used": "knowledge-only",
            "processing_time": round(time.time()-start_time,3), "session_id": session_id,
            "group": group, "llm_disabled": True,
        }

    # ---------- Основной обработчик ----------

    async def _process(self, db: AsyncSession, client_id: str, channel: str, message: str) -> dict:
        start_time = time.time()
        session_id = f"{client_id}_{channel}"

        try:
            is_founder = self.founder.is_founder(client_id, channel)

            client = await self.dialog._get_or_create_client(db, client_id, channel)
            group = await self.dialog.get_client_group(db, client_id)
            history = await self.dialog.get_history(db, session_id, limit=5)

            if is_founder and group != "FOUNDER":
                group = "FOUNDER"
                await self.dialog.set_client_group(db, client_id, "FOUNDER")
                logger.info(f"[Chat] Основатель идентифицирован: {client_id}")

            # Public contacts receive the standard introduction once, even if a group
            # was assigned earlier or the session contains messages from an older build.
            # This is a deterministic response and does not call any external model.
            if not is_founder:
                extra_data = dict(client.extra_data or {})
                if group == "A" or not group:
                    group = "B"
                    await self.dialog.set_client_group(db, client_id, group)
                if not extra_data.get("bestconsulting_welcome_sent_v2"):
                    await self.dialog.save_message(db, session_id, client_id, channel, "user", message)
                    await self.dialog.save_message(
                        db, session_id, client_id, channel, "assistant", IDENTIFICATION_QUESTION,
                        model_used="system", tokens_used=0,
                    )
                    extra_data["bestconsulting_welcome_sent_v2"] = True
                    client.extra_data = extra_data
                    flag_modified(client, "extra_data")
                    await db.commit()
                    return {
                        "response": IDENTIFICATION_QUESTION,
                        "model_used": "system",
                        "processing_time": round(time.time() - start_time, 3),
                        "session_id": session_id,
                        "group": group,
                        "requires_identification": True,
                    }

            if group != "FOUNDER" or not settings.LLM_ENABLED:
                return await self._process_knowledge_only(
                    db, client_id, channel, message, group, history, start_time, session_id
                )

            if group == "FOUNDER":
                return await self._process_founder(db, client_id, channel, message, history, start_time, session_id)

        except Exception as e:
            try:
                await db.rollback()
            except Exception:
                pass
            raise

    # ---------- Обработка сообщений основателя ----------

    async def _process_founder(self, db, client_id, channel, message, history, start_time, session_id):
        try:
            cmd, arg = self.founder.parse_command(message)

            if not history:
                welcome = "Здравствуйте, Вадим Геннадьевич! Я готов к работе. Что поручите?"
                await self.dialog.save_message(db, session_id, client_id, channel, "user", message)
                await self.dialog.save_message(db, session_id, client_id, channel, "assistant", welcome)
                return {
                    "response": welcome,
                    "model_used": "system",
                    "processing_time": round(time.time() - start_time, 3),
                    "session_id": session_id,
                    "group": "FOUNDER",
                }

            if self._is_who_am_i(message):
                response_text = (
                    "Вы — Павлов Вадим Геннадьевич, основатель и руководитель Bestconsulting. "
                    "Я готов исполнять ваши поручения."
                )
                await self.dialog.save_message(db, session_id, client_id, channel, "user", message)
                await self.dialog.save_message(db, session_id, client_id, channel, "assistant", response_text)
                return {
                    "response": response_text, "model_used": "system",
                    "processing_time": round(time.time() - start_time, 3),
                    "session_id": session_id, "group": "FOUNDER",
                }

            if cmd == "/задача":
                if not arg:
                    return {"response": "Укажите текст поручения после команды. Пример: /задача собрать 100 подписчиков", "model_used": "system", "session_id": session_id, "group": "FOUNDER"}
                res = await self.founder.create_task(db, arg[:200], arg)
                if res["success"]:
                    return {"response": f"✅ Поручение создано: {res['title']}", "model_used": "system", "session_id": session_id, "group": "FOUNDER"}
                return {"response": f"❌ Ошибка: {res.get('error')}", "model_used": "system", "session_id": session_id, "group": "FOUNDER"}

            if cmd == "/отчет":
                stats = await self.founder.get_stats(db)
                report_text = (
                    f"📊 Отчёт ({stats.get('timestamp', 'сейчас')}):\n"
                    f"• Всего контактов: {stats.get('total_clients', 0)}\n"
                    f"• По группам: {stats.get('by_group', {})}\n"
                    f"• По каналам: {stats.get('by_channel', {})}\n"
                    f"• Эскалаций за неделю: {stats.get('escalations_week', 0)}\n"
                    f"• Записей в базе знаний: {stats.get('knowledge_items', 0)}"
                )
                return {"response": report_text, "model_used": "system", "session_id": session_id, "group": "FOUNDER"}

            if cmd == "/база":
                if not arg:
                    return {"response": "Укажите текст для сохранения. Пример: /база Новый тариф на лендинг: 35 000 руб", "model_used": "system", "session_id": session_id, "group": "FOUNDER"}
                res = await self.founder.save_founder_knowledge(db, arg)
                if res["success"]:
                    return {"response": f"✅ Сохранено в базу знаний (ID: {res['id']})", "model_used": "system", "session_id": session_id, "group": "FOUNDER"}
                return {"response": f"❌ Ошибка сохранения: {res.get('error')}", "model_used": "system", "session_id": session_id, "group": "FOUNDER"}

            if cmd == "/подписчики":
                stats = await self.founder.get_stats(db)
                by_ch = stats.get("by_channel", {})
                return {
                    "response": f"📢 Подписчики:\n• Telegram: {by_ch.get('telegram', 0)}\n• MAX: {by_ch.get('max', 0)}\n• Всего: {stats.get('total_clients', 0)}",
                    "model_used": "system", "session_id": session_id, "group": "FOUNDER"
                }

            if cmd == "/ютуб":
                return {
                    "response": "YouTube Bestconsulting: https://www.youtube.com/@VBESTconsulting",
                    "model_used": "system", "session_id": session_id, "group": "FOUNDER"
                }

            if cmd == "/медиа":
                if not arg:
                    return {"response": "Укажите описание. Пример: /медиа логотип Bestconsulting, синий фон, минимализм", "model_used": "system", "session_id": session_id, "group": "FOUNDER"}
                res = await self.founder.generate_media(arg)
                if res["success"]:
                    return {
                        "response": f"🎨 Изображение сгенерировано:\n{res['url']}\n\nПромпт: {res['prompt']}\n\nСкачайте по ссылке (действительно 24 часа).",
                        "model_used": "system", "session_id": session_id, "group": "FOUNDER"
                    }
                return {"response": f"❌ Ошибка генерации: {res.get('error')}", "model_used": "system", "session_id": session_id, "group": "FOUNDER"}

            if cmd == "/доклад":
                if not arg:
                    return {"response": "Укажите тему. Пример: /доклад анализ эскалаций за месяц (excel/презентация — по ключевым словам в теме)", "model_used": "system", "session_id": session_id, "group": "FOUNDER"}

                arg_lower = arg.lower()
                if any(w in arg_lower for w in ["презентация", "powerpoint", "слайд", "pptx"]):
                    fmt = "pptx"
                elif any(w in arg_lower for w in ["excel", "таблиц", "сводн", "xlsx"]):
                    fmt = "xlsx"
                else:
                    fmt = "pdf"

                knowledge_text = await self._fetch_knowledge(db, arg, "FOUNDER")
                last_doc = await self.dialog.get_last_document(db, client_id)
                doc_context = last_doc["text"][:8000] if (last_doc and self._references_document(arg)) else ""

                if fmt == "xlsx":
                    struct_instruction = (
                        "Сформируй данные для сводной таблицы Excel по теме запроса. "
                        "Ответь СТРОГО валидным JSON без markdown, без пояснений, в формате: "
                        '{"headers": ["Колонка1", "Колонка2", ...], "rows": [["значение", "значение", ...], ...]}'
                    )
                elif fmt == "pptx":
                    struct_instruction = (
                        "Сформируй структуру презентации по теме запроса (5-8 слайдов). "
                        "Ответь СТРОГО валидным JSON без markdown, без пояснений, в формате: "
                        '{"slides": [{"title": "Заголовок слайда", "bullets": ["пункт 1", "пункт 2"]}, ...]}'
                    )
                else:
                    struct_instruction = (
                        "Сформируй структуру аналитического доклада по теме запроса, максимально подробно, "
                        "не сокращай детали. Ответь СТРОГО валидным JSON без markdown, без пояснений, в формате: "
                        '{"sections": [{"heading": "Заголовок раздела", "text": "Текст раздела"}, ...]}'
                    )

                gen_messages = [{"role": "system", "content": struct_instruction}]
                if doc_context:
                    gen_messages.append({"role": "system", "content": f"Содержимое ранее присланного документа:\n{doc_context}"})
                if knowledge_text:
                    gen_messages.append({"role": "system", "content": f"База знаний по теме:\n{knowledge_text}"})
                gen_messages.append({"role": "user", "content": arg})

                try:
                    result = await self.llm.generate("openai", gen_messages, temperature=0.3)
                    raw = result["content"].strip()
                    if raw.startswith("```"):
                        raw = raw.strip("`")
                        if raw.lower().startswith("json"):
                            raw = raw[4:].strip()
                    data = json.loads(raw)

                    if fmt == "xlsx":
                        file_bytes = build_xlsx(arg[:60], data.get("headers", []), data.get("rows", []))
                        filename = "отчет.xlsx"
                    elif fmt == "pptx":
                        file_bytes = build_pptx(arg[:60], data.get("slides", []))
                        filename = "презентация.pptx"
                    else:
                        file_bytes = build_pdf(arg[:60], data.get("sections", []))
                        filename = "доклад.pdf"

                    return {
                        "response": f"📄 Готово: «{arg}». Файл прикреплён.",
                        "model_used": result.get("model", "openai"),
                        "session_id": session_id, "group": "FOUNDER",
                        "attachments": [{"bytes": file_bytes, "filename": filename}],
                    }
                except Exception as e:
                    logger.error(f"[Chat] Ошибка генерации файла-доклада: {e}")
                    return {"response": f"❌ Не удалось сформировать файл: {str(e)[:200]}", "model_used": "error", "session_id": session_id, "group": "FOUNDER"}

            if cmd == "/статья":
                if not arg:
                    return {"response": "Укажите тему или нишу. Пример: /статья психология отношений в браке", "model_used": "system", "session_id": session_id, "group": "FOUNDER"}

                struct_instruction = (
                    "Ты — редактор канала Bestconsulting на Дзен. Текущий год — 2026, не упоминай 2025 год как актуальный. "
                    "Напиши статью по указанной теме/нише. "
                    "Требования: заголовок кликабельный, но не желтушный, не длиннее 128 символов; объём 600-1000 слов; "
                    "структура — вступление-крючок, 3-4 смысловых блока с подзаголовками, заключение с призывом подписаться; "
                    "живой разговорный стиль, конкретные примеры, риторические вопросы к читателю; без ссылок внутри текста; "
                    "текст не должен читаться как очевидный, шаблонный ИИ-текст. "
                    "Ответь СТРОГО валидным JSON без markdown и пояснений, в формате: "
                    '{"title_options": ["вариант1", "вариант2", "вариант3"], "article_text": "полный текст статьи", '
                    '"description": "краткое описание для превью, 150-200 символов", "tags": ["тег1", "тег2", "тег3"], '
                    '"image_prompt": "короткое описание обложки на английском для генерации изображения"}'
                )

                gen_messages = [
                    {"role": "system", "content": struct_instruction},
                    {"role": "user", "content": arg},
                ]

                try:
                    result = await self.llm.generate("openai", gen_messages, temperature=0.7)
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
                    image_prompt = data.get("image_prompt", arg)

                    txt_content = (
                        "=== BESTCONSULTING — Черновик статьи для Дзен ===\n\n"
                        "ВАРИАНТЫ ЗАГОЛОВКА:\n"
                        + "\n".join(f"{i + 1}. {t}" for i, t in enumerate(titles)) + "\n\n"
                        f"ОПИСАНИЕ (для превью):\n{description}\n\n"
                        f"ТЕГИ:\n{', '.join(tags)}\n\n"
                        "======================\n"
                        "ТЕКСТ СТАТЬИ:\n"
                        "======================\n\n"
                        f"{article_text}"
                    )

                    attachments = [{"bytes": txt_content.encode("utf-8"), "filename": "статья_дзен.txt"}]

                    media_res = await self.founder.generate_media(image_prompt, width=1200, height=675)
                    if media_res.get("success"):
                        try:
                            import httpx
                            async with httpx.AsyncClient(timeout=30.0) as client:
                                img_r = await client.get(media_res["url"])
                                if img_r.status_code == 200:
                                    attachments.append({"bytes": img_r.content, "filename": "обложка.jpg"})
                        except Exception as e:
                            logger.warning(f"[Chat] Не удалось скачать обложку: {e}")

                    preview_title = titles[0] if titles else arg
                    return {
                        "response": (
                            f"📝 Черновик статьи готов: «{preview_title}»\n\n"
                            f"Файл с текстом статьи, заголовками и тегами + обложка — прикреплены. "
                            f"Скопируйте текст в Дзен-студию и опубликуйте вручную."
                        ),
                        "model_used": result.get("model", "openai"),
                        "session_id": session_id, "group": "FOUNDER",
                        "attachments": attachments,
                    }
                except Exception as e:
                    logger.error(f"[Chat] Ошибка генерации статьи: {e}")
                    return {"response": f"❌ Не удалось сформировать статью: {str(e)[:200]}", "model_used": "error", "session_id": session_id, "group": "FOUNDER"}

            if cmd == "/дзен_старт":
                msg = await dzen_service.start_series(db)
                return {"response": msg, "model_used": "system", "session_id": session_id, "group": "FOUNDER"}

            if cmd == "/дзен_стоп":
                msg = await dzen_service.stop_series(db)
                return {"response": msg, "model_used": "system", "session_id": session_id, "group": "FOUNDER"}

            if cmd == "/дзен_статус":
                msg = await dzen_service.status_series(db)
                return {"response": msg, "model_used": "system", "session_id": session_id, "group": "FOUNDER"}

            if cmd == "/дубай_старт":
                msg = await dubai_jobs_service.start_daily_posts(db)
                return {"response": msg, "model_used": "system", "session_id": session_id, "group": "FOUNDER"}

            if cmd == "/дубай_стоп":
                msg = await dubai_jobs_service.stop_daily_posts(db)
                return {"response": msg, "model_used": "system", "session_id": session_id, "group": "FOUNDER"}

            if cmd == "/дубай_статус":
                msg = await dubai_jobs_service.status_daily_posts(db)
                return {"response": msg, "model_used": "system", "session_id": session_id, "group": "FOUNDER"}

            if cmd == "/дубай_тест":
                msg = await dubai_jobs_service.test_post_now(db)
                return {"response": msg, "model_used": "system", "session_id": session_id, "group": "FOUNDER"}

            if cmd == "/контакты":
                try:
                    filter_group = arg.strip() if arg else ""
                    if filter_group:
                        sql = text("SELECT client_id, channel, client_group, extra_data FROM clients WHERE client_group = :g ORDER BY created_at DESC LIMIT 20")
                        r = await db.execute(sql, {"g": filter_group})
                    else:
                        sql = text("SELECT client_id, channel, client_group, extra_data FROM clients ORDER BY created_at DESC LIMIT 20")
                        r = await db.execute(sql)
                    rows = r.mappings().all()
                    lines = ["📋 Контакты:"]
                    for row in rows:
                        extra = row.get("extra_data") or "{}"
                        try:
                            ed = json.loads(extra) if isinstance(extra, str) else extra
                            name = ed.get("style", {}).get("name") or ed.get("name", "—")
                        except Exception:
                            name = "—"
                        lines.append(f"• {name} | {row['client_id']} | {row['channel']} | Группа: {row['client_group'] or '—'}")
                    return {"response": "\n".join(lines), "model_used": "system", "session_id": session_id, "group": "FOUNDER"}
                except Exception as e:
                    await db.rollback()
                    return {"response": f"❌ Ошибка: {e}", "model_used": "system", "session_id": session_id, "group": "FOUNDER"}

            if cmd == "/очистить":
                await self.dialog.clear_pending_escalation(db, client_id)
                await self.dialog.clear_pending_document(db, client_id)
                await self.dialog.clear_last_document(db, client_id)
                return {"response": "✅ Ожидания сброшены. Готов к новым задачам.", "model_used": "system", "session_id": session_id, "group": "FOUNDER"}

            if self._is_remember_request(message):
                content = self._extract_remember_content(message)

                if self._references_document(message):
                    last_doc = await self.dialog.get_last_document(db, client_id)
                    if last_doc and last_doc.get("text"):
                        content = last_doc["text"]

                res = await self.founder.save_founder_knowledge(db, content)
                response_text = (
                    f"✅ Сохранено в базу знаний (ID: {res['id']})."
                    if res["success"] else f"❌ Ошибка сохранения: {res.get('error')}"
                )
                await self.dialog.save_message(db, session_id, client_id, channel, "user", message)
                await self.dialog.save_message(db, session_id, client_id, channel, "assistant", response_text)
                return {"response": response_text, "model_used": "system", "session_id": session_id, "group": "FOUNDER"}

            await self.dialog.save_message(db, session_id, client_id, channel, "user", message)

            if len(message) > 30 and any(w in message.lower() for w in ["нужно", "сделай", "собери", "подготовь", "напиши", "создай"]):
                await self.founder.create_task(db, message[:100], message)
                prefix = "✅ Зафиксировал как поручение. "
            else:
                prefix = ""

            document_context = ""
            if self._references_document(message):
                last_doc = await self.dialog.get_last_document(db, client_id)
                if last_doc and last_doc.get("text"):
                    document_context = (
                        f"Ранее присланный документ «{last_doc.get('filename', '')}» "
                        f"(используй для ответа на текущий вопрос, отвечай ПОДРОБНО, без сокращений):\n\n{last_doc['text'][:8000]}"
                    )

            knowledge_text = await self._fetch_knowledge(db, message, "FOUNDER")
            system_msg = self.system_prompt + "\n\n" + GROUP_CONTEXT["FOUNDER"]

            messages = [{"role": "system", "content": system_msg}]
            if document_context:
                messages.append({"role": "system", "content": document_context})
            if knowledge_text:
                messages.append({"role": "system", "content": knowledge_text})
            hist = await self.dialog.get_history(db, session_id, limit=10)
            for h in hist:
                messages.append({"role": h["role"], "content": h["content"]})
            messages.append({"role": "user", "content": message})

            try:
                result = await self._generate_with_search(messages, provider="openai", temperature=0.3)
                response_text = prefix + result["content"]
                model_used = result.get("model", "openai")
            except Exception as e:
                response_text = prefix + f"Принято. (Ошибка LLM: {e})"
                model_used = "error"

            await self.dialog.save_message(db, session_id, client_id, channel, "assistant", response_text, model_used=model_used)

            return {
                "response": response_text,
                "model_used": model_used,
                "processing_time": round(time.time() - start_time, 3),
                "session_id": session_id,
                "group": "FOUNDER",
            }

        except Exception as e:
            try:
                await db.rollback()
            except Exception:
                pass
            raise

    def _detect_group(self, text: str):
        return "B"

    async def _detect_group_advanced(self, db: AsyncSession, message_text: str) -> str:
        # Block A is retired. Personal block V is assigned explicitly by the owner.
        return "B"

    async def _fetch_knowledge(self, db: AsyncSession, query: str, group: str) -> str:
        """Search the bundled verified knowledge pack first, then legacy verified DB rows."""
        try:
            kb_path = Path(__file__).resolve().parents[1] / "knowledge" / "bestconsulting_kb.json"
            entries = []
            if kb_path.exists():
                payload = json.loads(kb_path.read_text(encoding="utf-8"))
                entries = payload.get("items", [])
            q = query.lower().replace("ё", "е")
            q_words = [w.strip(".,!?:;()\\\"'«»") for w in re.findall(r"[а-яёa-z0-9@._+-]+", q)]
            q_words = [w for w in q_words if len(w) >= 3 and w not in STOPWORDS]
            scored = []
            for entry in entries:
                if entry.get("block") != "B":
                    continue
                title = (entry.get("title") or "").lower().replace("ё", "е")
                content = (entry.get("content") or "").lower().replace("ё", "е")
                keys = [str(x).lower().replace("ё", "е") for x in entry.get("keywords", [])]
                haystack = " ".join([title, content, " ".join(keys)])
                score = sum(4 for k in keys if k and k in q)
                score += sum(1 for word in q_words if word in haystack)
                score += sum(2 for word in q_words if word in title)
                if score > 0:
                    scored.append((score, entry))
            if scored:
                scored.sort(key=lambda x: x[0], reverse=True)
                answers = []
                for _, entry in scored[:2]:
                    answer = (entry.get("content") or "").strip()
                    if answer and answer not in answers:
                        answers.append(answer)
                return "\n\n".join(answers)

            # Legacy verified records are a fallback; retired block A records are excluded.
            if q_words:
                conditions = []
                params = {}
                for i, word in enumerate(q_words[:8]):
                    conditions.append(f"(title ILIKE :kw{i} OR original_content ILIKE :kw{i})")
                    params[f"kw{i}"] = f"%{word}%"
                params["a1"] = "%группа_а%"
                params["a2"] = "%block_a%"
                params["a3"] = "%группа_a%"
                sql = text(f"""
                    SELECT title, original_content, tags
                    FROM knowledge_items
                    WHERE verified = true
                      AND ({' OR '.join(conditions)})
                      AND COALESCE(CAST(tags AS TEXT), '') NOT ILIKE :a1
                      AND COALESCE(CAST(tags AS TEXT), '') NOT ILIKE :a2
                      AND COALESCE(CAST(tags AS TEXT), '') NOT ILIKE :a3
                      AND COALESCE(CAST(tags AS TEXT), '') NOT ILIKE '%группа_c%'
                      AND COALESCE(CAST(tags AS TEXT), '') NOT ILIKE '%block_v%'
                      AND (
                        COALESCE(CAST(tags AS TEXT), '') ILIKE '%группа_b%'
                        OR COALESCE(CAST(tags AS TEXT), '') ILIKE '%группа_б%'
                        OR COALESCE(CAST(tags AS TEXT), '') ILIKE '%block_b%'
                      )
                    ORDER BY created_at DESC
                    LIMIT 3
                """)
                result = await db.execute(sql, params)
                rows = result.mappings().all()
                parts = []
                for row in rows:
                    title = (row.get("title") or "").strip()
                    content = (row.get("original_content") or "").strip()
                    if content:
                        parts.append(f"{title}: {content[:1800]}")
                if parts:
                    return "\n\n".join(parts)
            return ""
        except Exception as e:
            logger.warning(f"[Chat] Локальный поиск знаний: {e}")
            await db.rollback()
            return ""

BestConsulting AI Core v2.2
Агент Bestconsulting с локальной базой знаний, историей диалогов и подключёнными каналами. Внешние LLM выключены по умолчанию.

Статус
Компонент	Статус
FastAPI Foundation	✅ v2.0
PostgreSQL + Alembic	✅ v2.1
Внешние LLM / веб-поиск	⏸ выключены по умолчанию
Memory & RAG (pgvector)	⬜ v2.3
Knowledge Base + Self-learning	⬜ v2.4
Channels (TG, MAX, Email)	⬜ v2.5
Enterprise (admin, monitoring)	⬜ v3.0


Архитектура безопасного режима
Пользователь
    │
    ▼
FastAPI (Railway)
    │
    ├──► Chat Service (knowledge-only)
    │       ├──► Dialog Manager (история и контекст)
    │       ├──► Лексический поиск по подтверждённой базе знаний
    │       └──► Сохранение диалогов в PostgreSQL
    │
    ├──► Knowledge API (сохранение / поиск / экспорт)
    └──► Telegram / MAX (входящие и исходящие сообщения)

Внешние GPT/LLM, веб-поиск, vision OCR и генеративные планировщики заблокированы.
API Endpoints
- GET / — информация о сервисе
- GET /api/v1/health/ — health check
- GET /api/v1/health/ready — readiness
- POST /api/v1/chat/ — диалог в режиме поиска по локальной базе знаний
- GET /api/v1/admin/stats — статистика (заготовка)
Деплой безопасного режима
1. В Railway Variables установите LLM_ENABLED=false.
2. Не удаляйте и не очищайте существующие OPENROUTER_API_KEY, OPENAI_API_KEY и другие секреты: все переменные сохраняются.
3. Не меняйте DATABASE_URL, SECRET_KEY, WEBHOOK_SECRET, TELEGRAM_BOT_TOKEN, MAX_API_TOKEN и остальные настройки каналов.
4. Передеплойте сервис и проверьте /api/v1/health/: ожидается mode=knowledge_only и orchestrator=disabled.
5. В логах не должно быть [LLM] Запрос к ... через OpenRouter. Обычные сообщения, которые встречаются в базе, должны возвращать выдержки из базы.
Все секреты хранятся в Railway Variables / .env и не должны попадать в Git. См. .env.example.
Лицензия
Proprietary — Bestconsulting.
Безопасный режим без GPT / внешних моделей
По умолчанию LLM_ENABLED=false. Сайт, API, Telegram/MAX, история диалогов и база знаний продолжают работать.
Чат выдаёт прямые фрагменты подтверждённых записей базы знаний без генеративной переработки. Внешний веб-поиск,
GPT/DeepSeek/Claude/Qwen, OCR через vision и автоматические генеративные расписания отключены.

Для отключения внешних LLM-запросов оставьте LLM_ENABLED=false. Существующие переменные и секреты в Railway сохраняются: код при выключенном флаге не использует ключи для отправки запросов к моделям или веб-поиску. В текущем репозитории единственный LLM-шлюз — OPENROUTER_BASE_URL + OPENROUTER_API_KEY.

База знаний и текстовые загрузки сохраняются. OCR изображений и сканированных PDF требует внешней модели, поэтому
в безопасном режиме не запускается. Чтобы вернуть внешние модели в будущем, требуется явное LLM_ENABLED=true
и осознанное восстановление ключа.
Railway variables (keep existing secrets)
Do not delete existing Railway variables. Keep OPENROUTER_API_KEY, Telegram/MAX tokens, database URL, webhook secrets, and other channel settings. Add or set only LLM_ENABLED=false. With this flag false, the updated code does not send model or web-search requests through OpenRouter. Confirm /api/v1/health/ reports mode: knowledge_only and orchestrator: disabled. This switch only protects requests made by this repository; another service using the same API key must be disabled separately.

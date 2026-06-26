# Автоотчёты

Telegram-бот для сбора чеков, распознавания расходов и генерации Word/Excel отчётов с фотографиями чеков.

## Быстрый старт за 5 шагов

1. Создай бота через `@BotFather` в Telegram и получи токен.
2. Скопируй `.env.example` в `.env`.
3. Укажи `TELEGRAM_BOT_TOKEN=твой_токен`.
4. Установи зависимости: `pip install -r requirements.txt`.
5. Запусти бота: `python main.py`.

На Windows удобнее запускать через виртуальное окружение:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

Или одной командой:

```powershell
.\run_bot.ps1
```

Для запуска с OCR:

```powershell
.\run_bot.ps1 -WithOcr
```

Если нужно заново обновить зависимости:

```powershell
.\run_bot.ps1 -Reinstall
```

OCR можно поставить отдельно, когда нужен автопарсинг чеков:

```powershell
pip install -r requirements-ocr.txt
```

Без OCR бот всё равно работает: если чек не распознан, он попросит ввести сумму вручную.

## Деплой на бесплатный хостинг

### Railway

1. Создай приватный GitHub-репозиторий и отправь туда проект.
2. В Railway выбери `Deploy from GitHub repo`.
3. Добавь переменную окружения `TELEGRAM_BOT_TOKEN`.
4. Для хранения файлов подключи persistent volume и укажи `STORAGE_DIR`.
5. Start command уже указан в `railway.json`: `python main.py`.

### Render

1. Создай `Background Worker`.
2. Подключи GitHub-репозиторий.
3. Build command: `pip install -r requirements.txt` или `pip install -r requirements-ocr.txt`, если нужен OCR.
4. Start command: `python main.py`.
5. Добавь `TELEGRAM_BOT_TOKEN` и при необходимости `ADMIN_TELEGRAM_ID`.

## Команды

- `/start` — приветствие
- `/register` — регистрация пользователя
- `/login PIN` — вход по PIN
- `/new_report DD.MM` — новый отчёт
- `/add` — добавить расход вручную без фото чека
- `/status` — краткая сводка
- `/list` — список расходов
- `/categories` — расходы по категориям
- `/budget сумма` — изменить бюджет
- `/export word` — Word отчёт
- `/export excel` — Excel отчёт
- `/export both` — оба файла
- `/close_report` — закрыть текущий отчёт
- `/history` — закрытые отчёты
- `/help` — справка
- `/whoami` — показать Telegram ID для настройки админа
- `/admin users|stats|broadcast|delete_user` — команды владельца бота

## Хранение данных

- SQLite база создаётся автоматически при первом запуске.
- Оригиналы чеков сохраняются в `storage/receipts/[user_id]/[period]/original`.
- Обработанные изображения сохраняются в `storage/receipts/[user_id]/[period]/processed`.
- Готовые отчёты сохраняются в `storage/exports/[user_id]`.

## Для передачи другу или коллеге

Другой пользователь просто пишет боту `/start`, регистрируется через `/register` и ведёт свои отчёты. Данные пользователей разделены по Telegram ID.

## Безопасность

- Токены и ID администратора хранятся только в `.env`.
- PIN-коды сохраняются в базе только в виде bcrypt-хеша.
- Файлы базы данных, чеков и экспортов не должны попадать в git.

## Проверка проекта

Для запуска тестов установи dev-зависимости:

```powershell
pip install -r requirements-dev.txt
pytest
```

Перед деплоем можно выполнить быструю проверку окружения:

```powershell
python healthcheck.py
```

## Админ-панель

Добавь в `.env` переменную `ADMIN_TELEGRAM_ID` со своим Telegram ID.

- `/admin users` — последние активные пользователи
- `/admin stats` — общая статистика
- `/admin broadcast текст` — сообщение всем активным пользователям
- `/admin delete_user id` — удалить пользователя и его данные

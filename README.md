# Autoreports

Telegram-бот для сбора чеков, учета расходов и генерации отчетов Word/Excel с фотографиями чеков.

Проект рассчитан на запуск как long-running worker: локально через PowerShell-скрипт, в production на Railway или Render.

## Быстрый локальный запуск

1. Создайте бота через `@BotFather` и получите токен.
2. Скопируйте `.env.example` в `.env`.
3. Заполните `TELEGRAM_BOT_TOKEN`.
4. Запустите:

```powershell
.\run_bot.ps1
```

Скрипт сам перейдет в папку проекта, создаст `.venv`, установит зависимости и запустит бота.

Полезные режимы:

```powershell
.\run_bot.ps1 -WithOcr
.\run_bot.ps1 -Reinstall
.\run_bot.ps1 -WithOcr -Reinstall
```

- `-WithOcr` ставит зависимости для OCR-распознавания чеков.
- `-Reinstall` переустанавливает зависимости в текущем виртуальном окружении.

Без OCR бот тоже работает: если чек не распознан автоматически, пользователь сможет ввести сумму вручную.

## Ручной локальный запуск

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -u main.py
```

Для OCR:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-ocr.txt
.\.venv\Scripts\python.exe -u main.py
```

## Переменные окружения

Базовый набор переменных находится в `.env.example`.

- `TELEGRAM_BOT_TOKEN` - токен Telegram-бота. Обязателен.
- `ADMIN_TELEGRAM_ID` - Telegram ID владельца бота. Нужен только для админ-команд.
- `DATABASE_PATH` - путь к SQLite-базе.
- `STORAGE_DIR` - папка для чеков и готовых отчетов.
- `LOG_LEVEL` - уровень логирования, например `INFO` или `DEBUG`.

Для локальной разработки достаточно значений по умолчанию:

```env
DATABASE_PATH=autoreports.db
STORAGE_DIR=storage
LOG_LEVEL=INFO
```

Для Railway/Render с постоянным диском лучше указывать пути внутри mounted volume, например `/data/autoreports.db` и `/data/storage`.

## Проверка перед деплоем

Перед публикацией можно выполнить:

```powershell
.\.venv\Scripts\python.exe healthcheck.py
```

Проверка делает следующее:

- читает настройки окружения;
- проверяет, что `TELEGRAM_BOT_TOKEN` задан;
- создает рабочие папки;
- проверяет запись в `STORAGE_DIR`;
- инициализирует SQLite-базу;
- пробует создать тестовые Word и Excel отчеты.

Если все хорошо, команда завершится сообщением `healthcheck ok`.

## Railway

Проект запускается как worker-процесс без веб-сервера.

`railway.json` задает production-команду:

```json
{
  "deploy": {
    "startCommand": "python -u main.py"
  }
}
```

Настройка Railway:

1. Подключите GitHub-репозиторий.
2. Убедитесь, что корневая папка сервиса указывает на папку проекта `autoreports`, если репозиторий содержит несколько проектов.
3. Добавьте переменные окружения:
   - `TELEGRAM_BOT_TOKEN`
   - `ADMIN_TELEGRAM_ID`, если нужны админ-команды
   - `DATABASE_PATH`
   - `STORAGE_DIR`
   - `LOG_LEVEL`
4. Если данные должны сохраняться между перезапусками, подключите persistent volume.
5. Для volume используйте, например:

```env
DATABASE_PATH=/data/autoreports.db
STORAGE_DIR=/data/storage
LOG_LEVEL=INFO
```

Важно: без persistent volume SQLite-база, загруженные чеки и готовые отчеты могут пропасть при пересборке или переносе сервиса.

## Render

На Render создавайте сервис типа `Background Worker`.

Рекомендуемые настройки:

- Runtime: Python 3
- Build command: `pip install -r requirements.txt`
- Start command: `python -u main.py`

Если нужен OCR, build command можно заменить на:

```bash
pip install -r requirements-ocr.txt
```

Для постоянного хранения подключите Render Disk и направьте туда пути:

```env
DATABASE_PATH=/data/autoreports.db
STORAGE_DIR=/data/storage
LOG_LEVEL=INFO
```

## Procfile

`Procfile` оставлен для платформ, которые читают Heroku-style конфигурацию:

```Procfile
worker: python -u main.py
```

## Команды бота

- `/start` - приветствие.
- `/register` - регистрация пользователя.
- `/login PIN` - вход по PIN.
- `/new_report DD.MM` - новый отчет.
- `/add` - добавить расход вручную.
- `/status` - краткая сводка.
- `/list` - список расходов.
- `/categories` - расходы по категориям.
- `/budget сумма` - изменить бюджет.
- `/export word` - Word-отчет.
- `/export excel` - Excel-отчет.
- `/export both` - оба файла.
- `/close_report` - закрыть текущий отчет.
- `/history` - закрытые отчеты.
- `/help` - справка.
- `/whoami` - показать Telegram ID для настройки администратора.
- `/admin users|stats|broadcast|delete_user` - команды владельца бота.

## Хранение данных

- SQLite-база создается автоматически при первом запуске.
- Оригиналы чеков сохраняются в `storage/receipts/[user_id]/[period]/original`.
- Обработанные изображения сохраняются в `storage/receipts/[user_id]/[period]/processed`.
- Готовые отчеты сохраняются в `storage/exports/[user_id]`.
- Логи пишутся в `logs/`.

В production для `DATABASE_PATH` и `STORAGE_DIR` используйте persistent volume/disk.

## Безопасность

- Не коммитьте `.env`, базу данных, чеки, отчеты и логи.
- Храните `TELEGRAM_BOT_TOKEN` только в `.env` или переменных окружения платформы.
- `ADMIN_TELEGRAM_ID` не является секретом уровня токена, но его тоже лучше держать в переменных окружения.
- PIN-коды пользователей сохраняются в базе в виде bcrypt-хеша.

## Разработка и тесты

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest
```

Минимальная проверка синтаксиса deploy-critical файлов:

```powershell
.\.venv\Scripts\python.exe -m py_compile healthcheck.py config.py main.py
```

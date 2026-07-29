# Autoreports

Telegram-бот для сбора чеков, учета расходов и генерации отчетов Word/Excel с фотографиями чеков.

Проект рассчитан на запуск как long-running worker: локально через PowerShell-скрипт, в production на Railway или Render.

## Быстрый локальный запуск

1. Создайте бота через `@BotFather` и получите токен.
2. Скопируйте `.env.example` в `.env`.
3. Заполните `TELEGRAM_BOT_TOKEN` только в локальном `.env`.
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

OCR использует Tesseract 5 через `pytesseract`. Помимо Python-зависимостей в системе должны быть установлены сам Tesseract и языковые данные `rus`, `kaz` и `eng`.

### Безопасная обработка изображений

- Перед загрузкой пользователь выбирает режим. Безопасный первый вариант — уже отсканированный/электронный чек без обрезки; автообрезка включается только для обычного фото с фоном.
- Электронный чек всегда пересобирается из неизменённого оригинала и не обрезается.
- QR-код определяется по трём структурным квадратам даже тогда, когда декодирование не сработало, и не может быть принят за границы бумажного чека.
- Перед продолжением бот показывает итоговый кадр: его можно подтвердить, сбросить к стандартному повороту 90° вправо, повернуть вправо, влево, на 180° или вернуть оригинал без обрезки.
- OCR читает отдельный вертикальный PNG без отчётного поворота и повторного JPEG-сжатия.
- Усиленные OCR-проходы и проверка переворота запускаются только при слабом первом результате.
- Скан лучше отправлять как файл PNG/JPEG, чтобы Telegram не уменьшал качество.

### Аудит изображений из готового Word-отчёта

Проверить старый отчёт можно без базы данных и без изменения исходного DOCX:

```powershell
.\.venv\Scripts\python.exe scripts\audit_report_images.py "C:\path\report.docx" `
  --issue "4=QR-only" `
  --issue "25=QR-only" `
  --issue "31=upside_down"
```

Скрипт извлекает копии изображений в порядке их появления, создаёт контактные листы и `audit.json` без OCR-текста и финансовых значений. Результаты пишутся в игнорируемую Git папку `storage/report_docx_audit`; исходный отчёт не меняется.

## Переменные окружения

Базовый набор переменных находится в `.env.example`.

В `.env.example` должны быть только имена переменных и безопасные примеры. Реальные токены, пароли, OAuth client secrets и приватные ключи храните только в локальном `.env`, переменных окружения Railway/Render или менеджере секретов.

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

Для Railway/Render с постоянным диском лучше указывать пути внутри mounted volume. Ниже в разделах Railway и Render приведены конкретные примеры mount path.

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

`railway.json` устанавливает Python-зависимости, а `railpack.json` добавляет Tesseract и русско-казахские языковые данные в runtime-образ:

```json
{
  "build": {
    "builder": "RAILPACK",
    "buildCommand": "pip install -r requirements-ocr.txt"
  },
  "deploy": {
    "startCommand": "python -u main.py"
  }
}
```

```json
{
  "$schema": "https://schema.railpack.com",
  "deploy": {
    "aptPackages": [
      "tesseract-ocr",
      "tesseract-ocr-rus",
      "tesseract-ocr-kaz"
    ]
  }
}
```

Такой режим ставит базовые зависимости и `pytesseract`, а Tesseract 5 работает на CPU без PaddlePaddle и `libpaddle.so`. Распознавание использует языки `rus+kaz+eng`; если системный бинарник недоступен, бот сохраняет ручной ввод суммы как запасной путь.

Настройка Railway:

1. Подключите GitHub-репозиторий.
2. Убедитесь, что корневая папка сервиса указывает на папку проекта `autoreports`, если репозиторий содержит несколько проектов.
3. Добавьте переменные окружения в разделе Variables. Не вставляйте секреты в код, README или чат:
   - `TELEGRAM_BOT_TOKEN`
   - `ADMIN_TELEGRAM_ID`, если нужны админ-команды
   - `DATABASE_PATH`
   - `STORAGE_DIR`
   - `LOG_LEVEL`
4. Если данные должны сохраняться между перезапусками, подключите persistent volume. Railway автоматически передает путь volume в `RAILWAY_VOLUME_MOUNT_PATH`, но для этого проекта проще явно задать `DATABASE_PATH` и `STORAGE_DIR`.
5. Для volume используйте, например:

```env
DATABASE_PATH=/data/autoreports.db
STORAGE_DIR=/data/storage
LOG_LEVEL=INFO
```

Важно: без persistent volume SQLite-база, загруженные чеки и готовые отчеты могут пропасть при пересборке или переносе сервиса.

## Render

На Render создавайте сервис типа `Background Worker`.

Рекомендуемые настройки для полного режима с OCR:

- Runtime: Python 3
- Build command: `pip install -r requirements-ocr.txt`
- Start command: `python -u main.py`

Для Render дополнительно установите системные пакеты Tesseract 5 и языковые данные `rus` и `kaz` в используемом образе.

Для облегченного режима без автоматического OCR build command можно заменить на:

```bash
pip install -r requirements.txt
```

В облегченном режиме бот не падает: если распознавание недоступно, он попросит ввести сумму вручную.

Для постоянного хранения подключите Render Disk и направьте туда пути. Render сохраняет между деплоями только файлы внутри mount path диска; остальная файловая система временная.

```env
DATABASE_PATH=/var/data/autoreports.db
STORAGE_DIR=/var/data/storage
LOG_LEVEL=INFO
```

Если при создании диска выбран другой mount path, используйте его вместо `/var/data`.

## Публикация в GitHub из Codex

Локальная копия может иметь коммиты, которых еще нет на GitHub. Самый быстрый безопасный способ публикации из этой среды - авторизовать Git Credential Manager через device flow:

```powershell
git credential-manager github login --device --username urazbayevi2404-droid
git push
```

Команда не требует передавать пароль в чат: она показывает одноразовый код и ссылку GitHub, где нужно подтвердить вход в браузере. После успешной авторизации следующие `git push` обычно выполняются без повторного входа.

Для GitHub, Railway, Render и Google-аккаунтов используйте OAuth/device-flow авторизацию в браузере или официальные коннекторы. Не передавайте логины, пароли, recovery codes, PAT-токены и приватные ключи в чат или файлы репозитория.

GitHub Connector в Codex подходит для чтения репозитория, PR и точечных изменений файлов через API. Для публикации уже созданной локальной истории коммитов быстрее и надежнее использовать обычный `git push` после device-flow авторизации.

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
- `/retry_pending` - повторить сохранение чеков, которые попали в очередь после временной ошибки.
- `/help` - справка.
- `/whoami` - показать Telegram ID для настройки администратора.
- `/admin users|stats|broadcast|delete_user` - команды владельца бота.

## Хранение данных

- SQLite-база создается автоматически при первом запуске.
- Оригиналы чеков сохраняются в `storage/receipts/[user_id]/[period]/original`.
- Обработанные изображения сохраняются в `storage/receipts/[user_id]/[period]/processed`.
- Готовые отчеты сохраняются в `storage/exports/[user_id]`.
- Если подтвержденный чек временно не удалось записать в базу, бот сохраняет черновик в SQLite-очередь `pending_jobs`; пользователь может повторить сохранение командой `/retry_pending`.
- Логи пишутся в `logs/`.

В production для `DATABASE_PATH` и `STORAGE_DIR` используйте persistent volume/disk.

## Безопасность

- Не коммитьте `.env`, базу данных, чеки, отчеты и логи.
- Храните `TELEGRAM_BOT_TOKEN` только в `.env` или переменных окружения платформы.
- `ADMIN_TELEGRAM_ID` не является секретом уровня токена, но его тоже лучше держать в переменных окружения.
- PIN-коды пользователей сохраняются в базе в виде bcrypt-хеша.
- Перед публикацией проверяйте, что `git status` не показывает `.env`, `*.db`, `storage/`, `logs/`, `*.docx`, `*.xlsx`, `*.pem` или `*.key`.

## Разработка и тесты

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest
```

Минимальная проверка синтаксиса deploy-critical файлов:

```powershell
.\.venv\Scripts\python.exe -m py_compile healthcheck.py config.py main.py
```

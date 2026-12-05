# SprintHost: подготовка и публикация МедМаршрута 2.0

Целевой домен: `irbitdp.ru`. Код и `.env` живут в `~/domains/irbitdp.ru/routeguard_app`, вне `public_html`. В публичном каталоге находятся только `site.wsgi`, `.htaccess` и собранная статика. Релиз, скрипты и резервные копии хранятся в закрытых `routeguard_releases` и `routeguard_backups`. Данные только синтетические.

## Что проверено 5 декабря 2026 года

- SSH по отдельному ключу доступен; на хосте Python 3.11.11, Django 5.2.18, psycopg 3.2.13, действующая PostgreSQL 14.15.
- `https://irbitdp.ru/api/health/` отвечает `200`; исходящий HTTPS к `https://foundation-models.api.cloud.ru/v1/models` доступен. Это проверка сети, **не платный запрос к модели**.
- В закрытый серверный `.env` по SSH stdin перенесены настройки Cloud.ru и ключ; права `0600`, `AI_ENABLED=0`, модель `GigaChat/GigaChat-4-708B-A41`, timeout 60 секунд, retries/fallback отключены. Ключ не выводился и отсутствует в архиве. После переноса `/api/health/` отвечает `200`.
- Длительность синхронного запроса ИИ через Apache/uWSGI свыше 50 секунд **не подтверждена**. Публикация с включённым ИИ требует проверки реального лимита запросов SprintHost или отдельного контрольного запроса после переключения. PHP `max_execution_time` к WSGI не относится.
- В существующем crontab есть чужое задание; его нельзя заменять. Скрипт установки мониторинга сохраняет его, но изменение crontab выполняется только после разрешения публикации.
- Подготовительная резервная копия `routeguard_backups/preflight-20261205` создана в приватном каталоге: файловый архив 523 МБ и дамп PostgreSQL 124 КБ, оба прошли SHA256 и проверку структуры. Квота аккаунта 8 ГБ, после копии занято около 1,6 ГБ. При публикации скрипт создаёт **новую** копию непосредственно перед миграциями.
- Устаревший публичный каталог `public_html/FIX` с прежним установщиком и резервными файлами перемещён в эту закрытую подготовительную копию. После перемещения `/api/health/` продолжает отвечать `200`.

Запрос в поддержку SprintHost перед включением ИИ: «Для домена `irbitdp.ru` на Python 3.11/uWSGI (тариф X-4) какой фактический лимит длительности одного HTTPS POST-запроса через nginx → Apache → uWSGI? Может ли ответ приходить через 60–90 секунд? Есть ли настраиваемые `harakiri`, upstream/read timeout и ограничения конкурентных WSGI-процессов?» Без ответа или контрольного измерения нельзя обещать работу анализа длительностью более 50 секунд.

## Сборка и безопасная загрузка

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_release.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\deploy_via_ssh.ps1
```

Вторая команда загружает `release/medmarshrut-production.zip` в `~/domains/irbitdp.ru/routeguard_releases/incoming/<SHA256>.zip`, проверяет SHA256 и структуру ZIP. Двойной щелчок по `DEPLOY-TO-HOSTING.cmd` выполняет эти же **подготовительные** действия. Действующий сайт и база остаются неизменными. Не загружайте старый `FIX/fix.php` в `public_html`: он устарел и мог содержать секреты.

## Закрытые настройки и аккаунт команды

До включения ИИ закрытый серверный `.env` должен содержать `DJANGO_DEBUG=0`, корректные `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS`, `DATABASE_URL`, надёжный `DJANGO_SECRET_KEY`, `AI_PROVIDER=cloudru`, `AI_BASE_URL=https://foundation-models.api.cloud.ru/v1`, модель `GigaChat/GigaChat-4-708B-A41`, `AI_TIMEOUT=60`, `AI_RETRIES=0`, `AI_FALLBACK_ENABLED=0` и `AI_API_KEY`. Эти настройки уже перенесены без включения ИИ. `scripts/configure_cloud_private.py` передаёт только разрешённые AI-поля по SSH stdin, записывает их в закрытый серверный `.env` с правами `0600` и не печатает ключ. По умолчанию оставляет `AI_ENABLED=0`; `--enable` применяется только после проверки лимита WSGI. Финансовые лимиты скрипт не меняет; дневной лимит токенов синхронизирован с проверенным локальным значением 100000.

При одобренном переключении команда `provision_team_demo` создаёт `comanda` и постоянное синтетическое демопространство с ролью администратора. Пароль изначально **непригоден для входа**. Установите его лично в защищённом SSH-терминале:

```bash
cd ~/domains/irbitdp.ru/routeguard_app
.venv/bin/python manage.py changepassword comanda
```

Команда повторного обновления не меняет пароль, пациентов и историю. Сессии Django и данные PostgreSQL позволяют команде входить с разных устройств; кнопка выхода уже есть в приложении. `comanda` получает административный доступ к ИИ, но не получает полномочия медицинского эксперта. Гостевое демо не имеет доступа к реальным запросам ИИ.

## Переключение после разрешения владельца

Архив содержит `private/apply_release.sh`, `db_snapshot.py`, `rollback_release.sh`, `install_monitor_cron.sh` и `monitor_routes.sh`. `apply_release.sh` следует запускать **только после отдельного разрешения** с точным SHA256 архива. Он создаёт приватный дамп PostgreSQL (`pg_dump -Fc`) и файловый архив текущего сайта, проверяет их SHA256, устанавливает зависимости и статику, затем переключает каталоги, применяет миграции и создаёт `comanda` без пароля. Закрытый `.env` копируется только между приватными каталогами. Перед запуском нужен свободный объём диска под копию сайта, БД и новый venv.

```bash
unzip -p ~/domains/irbitdp.ru/routeguard_releases/incoming/<SHA256>.zip private/apply_release.sh > ~/domains/irbitdp.ru/routeguard_releases/apply_release.sh
bash ~/domains/irbitdp.ru/routeguard_releases/apply_release.sh <SHA256>
```

После переключения и установки пароля перенесите настройку Cloud.ru через `configure_cloud_private.py`, проверьте у SprintHost лимит uWSGI/Apache и включите ИИ только после успешной контрольной проверки. Для мониторинга маршрутов на сервере:

```bash
bash ~/domains/irbitdp.ru/routeguard_releases/staged/<SHA256>/private/install_monitor_cron.sh <SHA256>
```

Задание запускает `monitor_routes` каждые 10 минут через `flock`, пишет журнал вне `public_html`. Существующие cron-задания сохраняются. Если панель SprintHost использует иной формат расписания, установите ту же команду в панели вместо `crontab`; не заменяйте чужие задания.

## Проверки после публикации

1. HTTPS открывает `/`, `/app`, `/api/health/`; HTTP перенаправляется на HTTPS; статика грузится без 404.
2. `/.env`, `/routeguard_app/`, `/routeguard_releases/`, `/routeguard_backups/` недоступны через HTTP.
3. Войти `comanda` с двух браузеров, создать синтетическую запись/маршрут, проверить синхронизацию, историю и выход; повторная команда `provision_team_demo` сохраняет эти записи и пароль.
4. Гость открывает изолированное демо и получает отказ при прямом вызове платящих AI API; сотрудник видит AI-инструменты. Выполнить один синтетический контрольный запрос к Cloud.ru только после проверки времени uWSGI и лимитов.
5. Проверить `python manage.py check --deploy`, отсутствие новых миграций, журнал cron и приватный каталог резервных копий.

## Откат

В приватном каталоге `routeguard_backups/<UTC>-<SHA256>` хранятся старые каталоги, `files.tar.gz`, `database.dump` и `SHA256SUMS`. При неудачной миграции прекратите работу с сайтом, затем в SSH запустите:

```bash
bash ~/domains/irbitdp.ru/routeguard_releases/staged/<SHA256>/private/rollback_release.sh ~/domains/irbitdp.ru/routeguard_backups/<UTC>-<SHA256>
```

Скрипт проверит контрольные суммы и потребует явный ввод `ROLLBACK`. Восстановление БД удаляет изменения, сделанные после резервного копирования; его выполняют только в согласованное окно. После отката проверьте `/api/health/`, вход и статические файлы. Сохраните backup до завершения приёмки.

Документация SprintHost: [Python/uWSGI](https://help.sprinthost.ru/howto/python), [Django](https://help.sprinthost.ru/framework/django), [серверные версии](https://help.sprinthost.ru/faq/server-settings), [ограничения выполнения](https://help.sprinthost.ru/how-hosting-work/load).

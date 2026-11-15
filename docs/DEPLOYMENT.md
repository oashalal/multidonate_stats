# Автоматическое обновление на сервере

## Ветки
- `main` — разработка.
- `prod` — только проверенная версия для сервера.
- Сервер проверяет `origin/prod` примерно раз в 5 минут. Изменения `main` не устанавливаются автоматически.
- GitHub Actions **Tests** запускается при push в `main` и при pull request в `main`; проверяет Python, JavaScript и весь pytest-набор с отчётом покрытия.
- Выпуск: откройте GitHub → Actions → **Promote main to prod** → **Run workflow**. Сначала выполняется reusable workflow **Tests** для exact commit запуска. Только после зелёного результата workflow делает fast-forward push этого же commit в `prod`; force-push не используется. Если `prod` содержит отдельные коммиты, продвижение остановится, пока историю не согласуют.

## Первичная установка
### 1. Создание Deploy Key

Updater запускается systemd от `root`, поэтому приватный ключ для GitHub должен находиться в `/root/.ssh` (ключ пользователя `multidonate-stats` updater не увидит).

На сервере:

```bash
sudo install -d -m 700 /root/.ssh
sudo ssh-keygen -t ed25519 -C "multidonate-stats-deploy" -f /root/.ssh/multidonate_stats_deploy -N ""
sudo chmod 600 /root/.ssh/multidonate_stats_deploy
sudo chmod 644 /root/.ssh/multidonate_stats_deploy.pub
sudo cat /root/.ssh/multidonate_stats_deploy.pub
```

Скопируйте всю выведенную публичную строку, начинающуюся с `ssh-ed25519`. В GitHub откройте репозиторий **oashalal/multidonate_stats** → **Settings → Deploy keys → Add deploy key**. Укажите название, например `Production server (read-only)`, вставьте публичный ключ и оставьте **Allow write access выключенным**. Приватный файл `/root/.ssh/multidonate_stats_deploy` никуда не копируйте и никому не отправляйте.

Настройте отдельный SSH-алиас для этого репозитория:

```bash
sudo tee /root/.ssh/config >/dev/null <<'EOF'
Host github-multidonate-stats
    HostName github.com
    User git
    IdentityFile /root/.ssh/multidonate_stats_deploy
    IdentitiesOnly yes
EOF
sudo chmod 600 /root/.ssh/config
```

Проверьте подключение:

```bash
sudo ssh -T git@github-multidonate-stats
sudo git ls-remote git@github-multidonate-stats:oashalal/multidonate_stats.git refs/heads/prod
```

При первом SSH-подключении подтвердите fingerprint GitHub, сверив его с официальной документацией GitHub. Команда `ssh -T` может завершиться кодом 1 — GitHub не предоставляет shell; важен текст об успешной аутентификации. Команда `git ls-remote` должна вывести hash ветки `prod`.

### 2. Установка приложения

```bash
sudo apt install git python3 python3-venv python3-pip curl
sudo useradd --system --home /opt/multidonate-stats --shell /usr/sbin/nologin multidonate-stats
sudo install -d -o multidonate-stats -g multidonate-stats /opt/multidonate-stats
sudo git clone --branch prod --single-branch git@github-multidonate-stats:oashalal/multidonate_stats.git /opt/multidonate-stats
sudo chown -R multidonate-stats:multidonate-stats /opt/multidonate-stats
cd /opt/multidonate-stats
sudo -u multidonate-stats python3 -m venv .venv
sudo -u multidonate-stats .venv/bin/pip install -r requirements.txt
sudo cp .env.example .env
sudo nano .env
sudo chown multidonate-stats:multidonate-stats .env
sudo chmod 600 .env
sudo bash deploy/install.sh
```

Заполните `.env` на сервере: `WEB_HOST=0.0.0.0` и `WEB_PORT=80`. Сервис слушает HTTP на всех интерфейсах; systemd выдаёт непривилегированному пользователю только `CAP_NET_BIND_SERVICE`, необходимую для порта ниже 1024. Не добавляйте cookie или базы в Git.

Разрешите входящие TCP-подключения к порту 80 в firewall сервера и панели хостинг-провайдера. Например, при использовании UFW: `sudo ufw allow 80/tcp`. После установки интерфейс открывается по адресу `http://<публичный-IP-сервера>/` (или `http://<домен>/`). Это обычный HTTP без шифрования; для передачи через публичный Интернет рекомендуется позднее поставить HTTPS reverse proxy (например, Caddy) и закрыть прямой доступ к приложению.

## Закрытая панель диагностики

После обновления задайте пароль в серверном `/opt/multidonate-stats/.env`. Панель выключена, пока `DEBUG_PASSWORD` пустой:

```bash
cd /opt/multidonate-stats
openssl rand -hex 24
sudo nano .env
sudo chmod 600 .env
```

Добавьте в `.env`:

```dotenv
DEBUG_PASSWORD=<сгенерированный-длинный-пароль>
DEBUG_SESSION_TTL_SECONDS=28800
DEBUG_COOKIE_SECURE=false
```

Откройте `http://<домен-или-IP>/debug`. Пароль хранится только в серверном `.env` и не попадает в репозиторий. После входа выдаётся HttpOnly/SameSite=Strict cookie; сервер хранит только хеш случайного токена, сессии сбрасываются при перезапуске и имеют ограниченный срок жизни. После пяти неудачных попыток адрес временно блокируется.

Панель показывает статусы модулей и длительность цикла, размер баз и SQLite WAL/SHM, последние строки файловых логов с маскированием известных секретов, статистику маршрутов/кодов/задержек сайта, Git commit и время старта текущего процесса. HTTP-метрики хранятся в памяти и обнуляются после рестарта; IP, query-параметры и тела запросов не сохраняются.

**Безопасность:** текущая базовая установка слушает обычный HTTP. До ввода пароля через публичную сеть ограничьте доступ к порту firewall-ом или сначала настройте HTTPS reverse proxy. После HTTPS установите `DEBUG_COOKIE_SECURE=true`; на plain HTTP это значение должно оставаться `false`, иначе браузер не отправит cookie.

## Подключение Twitch

Модуль `twitch` (фолловеры в профиле игрока, вкладка с топом стримеров) работает только при заданных ключах приложения Twitch. Зарегистрируйте приложение в [консоли разработчика Twitch](https://dev.twitch.tv/console), затем на сервере:

```bash
cd /opt/multidonate-stats
sudo nano .env
sudo chmod 600 .env
```

Добавьте `TWITCH_CLIENT_ID` и `TWITCH_CLIENT_SECRET`, а если в `.env` задан собственный `ENABLED_MODULES`, добавьте в него `twitch`. Остальные параметры (`TWITCH_INTERVAL_SECONDS`, `TWITCH_FOLLOWERS_BATCH_SIZE`, `TWITCH_FOLLOWERS_TTL_SECONDS`, `TWITCH_REQUEST_GAP_SECONDS`) необязательны. После `sudo systemctl restart multidonate-stats` проверьте `journalctl -u multidonate-stats -n 100 --no-pager`: ошибка `HTTP 401`/`403` означает неверные ключи. Секрет не попадает в логи и в Git; первый полный проход по никам занимает несколько циклов, так как за цикл проверяется ограниченное число каналов.

## Поведение updater
- Fetch только ветки `prod`; если SHA не изменился — ничего не делает.
- Использует блокировку `flock`, чтобы обновления не пересекались.
- Сбрасывает только отслеживаемые Git файлы; `.env`, `data/`, `logs/` остаются на месте.
- Обновляет зависимости, перезапускает сборщик и ждёт, пока сервис станет активным и ответит на HTTP health endpoint. Проверка повторяется каждые `HEALTH_INTERVAL` секунд (по умолчанию 2) до `HEALTH_TIMEOUT` секунд (по умолчанию 60): при старте приложение открывает базы SQLite и может сжимать базу чата, поэтому оно отвечает не мгновенно. Значения можно переопределить через `Environment=` в `deploy/update.service`.
- Если сервис не стал работоспособным за `HEALTH_TIMEOUT` или обновление завершилось ошибкой, возвращает рабочее дерево к предыдущему коммиту и перезапускает предыдущую версию.

Откат кода не отменяет уже применённые миграции SQLite. Перед релизами с миграциями сделайте резервную копию `data/`.

## Управление
```bash
sudo systemctl status multidonate-stats
sudo systemctl status multidonate-stats-update.timer
sudo systemctl start multidonate-stats-update.service
sudo journalctl -u multidonate-stats-update.service -n 100 --no-pager
sudo journalctl -u multidonate-stats -f
```

Отключить автообновление: `sudo systemctl disable --now multidonate-stats-update.timer`.

Сборщик работает от непривилегированного пользователя. Служба обновления запускается от root для изменения кода, установки пакетов и перезапуска сервиса; deploy key имеет только read-доступ.


Важно: этот gate применяется к штатному workflow выпуска. Административная настройка GitHub, запрещающая обычные ручные push в `prod`, отдельно не изменена; владелец репозитория может закрепить это Ruleset-ом/branch protection и разрешить обновление только доверенному GitHub Actions actor. Без такого правила пользователь с прямым правом записи всё ещё может обойти workflow обычным push.

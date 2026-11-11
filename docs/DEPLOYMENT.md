# Автоматическое обновление на сервере

## Ветки
- `main` — разработка.
- `prod` — только проверенная версия для сервера.
- Сервер проверяет `origin/prod` примерно раз в 5 минут. Изменения `main` не устанавливаются автоматически.
- Выпуск: откройте GitHub → Actions → **Promote main to prod** → **Run workflow**. Workflow делает обычный fast-forward push текущего `main` в `prod`; force-push не используется. Если `prod` содержит отдельные коммиты, продвижение остановится, пока историю не согласуют.

## Первичная установка
1. На GitHub добавьте в Settings → Deploy keys отдельный SSH-ключ сервера с read-only доступом.
2. Установите ОС-зависимости: `sudo apt install git python3 python3-venv python3-pip curl`.
3. Клонируйте production-ветку:

```bash
sudo useradd --system --home /opt/multidonate-stats --shell /usr/sbin/nologin multidonate-stats
sudo install -d -o multidonate-stats -g multidonate-stats /opt/multidonate-stats
sudo -u multidonate-stats git clone --branch prod --single-branch git@github.com:oashalal/multidonate_stats.git /opt/multidonate-stats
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

## Поведение updater
- Fetch только ветки `prod`; если SHA не изменился — ничего не делает.
- Использует блокировку `flock`, чтобы обновления не пересекались.
- Сбрасывает только отслеживаемые Git файлы; `.env`, `data/`, `logs/` остаются на месте.
- Обновляет зависимости, перезапускает сборщик и проверяет сервис и HTTP health endpoint.
- При ошибке возвращает рабочее дерево к предыдущему коммиту и перезапускает предыдущую версию.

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

# Установка (этап 1, не production-релиз)

Ubuntu 24.04, root, systemd, Docker Compose. Из проверенного checkout коммита: `sudo env DOMAIN=print.example.org bash scripts/install.sh`. Установщик использует только домен в стандартном режиме, генерирует root-only config/secrets и начальный пароль, не выводит пароль в лог. Пароль: /run/polygraph-bootstrap/initial-admin-password (root-only tmpfs, удаляется через 1 час с очередной уборкой или при reboot; после чтения удалить). На постоянном диске только хеш. Если пароль потерян: остановить polygraph.service, из current выполнить sudo python3 -m infrastructure.host.reset_admin --config /opt/print/config/deployment.env, затем запустить службу. Reset rotates session key and recreates only stopped app containers; не трогает PG/TLS. Отдельный том: STORAGE_ROOT=/mount/path REQUIRE_MOUNT=1 (до запуска смонтировать). Не создаёт дерево при отсутствии обязательного mount. /opt/print/current указывает на неизменяемый архив коммита; повторная установка только того же SHA, переход на другую версию запрещён до updater. Чужой reverse proxy на 80/443 блокирует стандартную установку. Не менять глобальный Docker daemon.

Система управляется через polygraph.service; on-failure restart ограничен, boot проходит host preflight, а не Docker auto-start unless-stopped. Проверка start/install/update измеряет root, storage, Docker и стандартный containerd; суммирует peak по устройству, сохраняет 5 GiB/10% и inode резерв. Не является долгоживущей updater reservation. Не запускать production до приёмки. Незавершённое первичное provisioning/release staging требует ручной диагностики, не уничтожается автоматически.

На файловой системе storage дополнительно сохраняется 3 GiB операционного запаса PostgreSQL. Это не абсолютный предел роста WAL/БД; минимальная ёмкость зависит от объёма данных, файловой системы и инфраструктуры. Установщик откажется до запуска при недостатке места.


## Команды владельца для диагностики (тестовый релиз)

```bash
sudo systemctl status polygraph.service --no-pager
sudo journalctl -u polygraph.service -n 100 --no-pager
sudo systemctl list-timers 'polygraph-*' --all --no-pager
sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml ps
```

Команды не удаляют данные, не меняют лимиты и не запускают обновление. Начальный пароль читается владельцем локально через `sudo cat /run/polygraph-bootstrap/initial-admin-password`; не передавать вывод другим лицам. Для восстановления и обновления см. BACKUP_RESTORE и UPDATE. Установка только из проверенного checkout пока остаётся тестовой процедурой. Публичный bootstrap одной командой с одним доменом не объявляется готовым, пока нет принятого immutable production-релиза.

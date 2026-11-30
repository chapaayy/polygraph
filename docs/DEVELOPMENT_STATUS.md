# Состояние разработки

Дата: 30.11.2026. Только main.

## Принятые этапы
- 0 — принят 30.11.2026. Коммит документации 484bd02996937beae0d9bd47bf1f527eb28f411b.
- Исходный HEAD b0b9ae724d118a0083dfa4dad789f56f170fdcf6: только README. GitHub API подтверждает право push, публичный репозиторий. Опубликованное дерево проверено через fetch_commit: 20 изменённых файлов, только текст/синтетический генератор, без исходного Excel. Проверено чтение 19 документов/ignore-файлов и генератора.
- Git blob полного STORAGE_ARCHITECTURE.md совпадает с оригиналом: 13860b23cce72be5dd00c3a38c5419df7b30e6e3. PROJECT_SPEC содержит приложение A, статус и ветка актуализированы; реальный номер заменён синтетическим. Нумерация 0–10 утверждена, остальные критерии исходного ТЗ сохранены.
- Локальная проверка оригинального Excel (не опубликован): 18 колонок, 21 заявка, 32 позиции, 33 наблюдения, 10 названий операций.
- Проверен точный текст опубликованного генератора (локальный git hash-object = 2c36257bfcbf7ba1d132d3a8eaf2a103d0b6480d). Выполнено python generate_example.py synthetic.xlsx, затем прочитана реальная книга OpenPyXL и проверены 18 колонок, 33 строки, 32 номера, 21 заявка, 10 операций, ведущие нули, 2 разных наблюдения для 000900032, одинаковый план, 24 дробные даты, 6 строк с месяцем, 3 Excel datetime, 20 полуночей, отсутствие точных дублей и реальные значения не использованы. STAGE0_SYNTHETIC_FIXTURE_OK; временный файл удалён.
- Карта writes проектная, а не измеренный runtime. В этапе 0 runtime ещё отсутствует; ни один эксплуатационный тест не объявлен пройденным.

## Текущий этап
1 — фундамент и хранилище; начальная задача: Linux physical accounting / preflight primitives, затем PG transactional reservations и lifecycle, Compose/backend/frontend/auth, установщик, backup/restore и host guard.

## Блокеры и отложенные проверки
- Docker и PostgreSQL CLI отсутствуют в текущем локальном окружении; реальные Docker/PG/Ubuntu VM проверки нужны в CI/VM. Не закрывать этап 1 без них.
- Домен, характеристики VPS, внешний DR и неизвестные правила 1С не утверждены (BUSINESS_RULES). Не ослаблять безопасные defaults.
- Runtime аудит, loopback/inode exhaustion, concurrency, crash, backup/restore, updater и браузерные проверки ещё не пройдены.

## Этап 1 — начальные измерители (не принят)
- Реализован backend/app/storage/host.py: read-only Linux statvfs, mount ID/FS type, доступные и зарезервированные блоки, inode, bounded descriptor-relative tree traversal, st_blocks×512 отдельно от st_size, дедуп hardlinks внутри дерева, symlink no-follow, исключение nested mount ID, ошибки и лимит не выдаются за успешный замер; consistency=unverified.
- Арифметика допуска учитывает оставшийся обещанный рост, защитный резерв байтов/inode, предупреждение; это НЕ атомарная резервация, НЕ работающий storage guard. Запрещено использовать её самостоятельно для допуска записи. Следом единый registry, per-FS serialization, durable intents, leases и fail-closed mount validation. Также нужны объединённый учёт категорий, reconcile и stale handling.
- Локально выполнено `python -m unittest discover -s tests -p 'test_storage_host.py' -v`: 6/6 OK. Реальные файлы, hardlink, sparse, symlink, statvfs, отказ при запросе больше реального available и ошибки лимита сканирования; отдельный арифметический тест границы и inode на синтетических значениях. SHA исходников локально совпали с GitHub blobs: 1c812a14e79548b8e360bb53a8d63494314eb000 и 80b435364beb298e416521efd43e2c08e47bee19. Реальное исчерпание inode/ENOSPC, nested/bind mount, concurrent writers, стабильный multi-category reconcile и open deleted не проверены.
- Production writes не добавлены, измеритель только читает /proc и метаданные; тесты используют автоматически очищаемые временные каталоги. Docker/PG/Ubuntu VM пока недоступны локально; CI ещё не проверен. Не закрывать этап 1.

- Коммит измерителей: 2402cff010d5335cfa56f82ccf4b3f31b97a9034. Добавлен автоматический round-trip synthetic XLSX и начальный Fast CI (Ubuntu runner, реальные FS tests, проверка tracked operational files). Локально `python -m unittest discover -s tests -v`: 7/7 OK (0.025 s), включая cleanup synthetic workbook; Git blob теста 029451046ef7c15ffab0061477b81ad7654622a9. Удалённый CI ещё не подтверждён; runner не заменяет clean Ubuntu VM. Следующий шаг: единый каталог категорий, PostgreSQL registry/reservations и атомарный admission, проверка mounts и lifecycle.

## Продолжение этапа 1
- Fast CI e9549c8: [46426151009](https://github.com/chapaayy/polygraph/actions/runs/46426151009), job 141873504239, Success. Повтор не нужен.
- Добавлены catalog.py, paths.py, schema.sql, manager.py: ограниченное файловое API, durable PG intent, advisory lock, root/category flock, bounded writes/fsync, lease, cleanup. Требуется интеграционная проверка на реальной PG и малом FS. Не подключать к бизнес-функциям до приёмки. Не готово: immediate abort cleanup, startup reconciliation и unknown diagnostics, инфраструктурный PG/WAL peak budget, host guard, Compose/auth/install/backup. Реальные тесты добавляются следующим коммитом. Этап 1 открыт.

- Добавлен workflow Storage integration: реальный PostgreSQL 16 и loopback ext4 96 MiB/1024 inode, процессы spawn, SIGKILL между fsync и registry, внешний ENOSPC, inode exhaustion, active lease, missing mount, отказ при недоступной БД, unknown/replaced object и abort cleanup. Тесты должны быть исполнены GitHub Actions; локально PostgreSQL/Docker недоступны. Результат ещё не подтверждён. Исправлен SQL FILTER и закрытие ресурсов при исключении. Этап не принят.

- Добавлен начальный runtime (не принят): FastAPI bootstrap-admin auth, Vue/TS login/diagnostics, Alembic migration, cleanup worker, Caddy, Compose с explicit binds, read-only rootfs, RAM/pids/tmpfs/log limits и PG temp/WAL settings. Добавлен диагностический reconcile без удаления unknown и startup recovery для abandoned intents. Интеграционный CI 870e723 запущен, результат ещё не подтверждён. Runtime требует installer/provisioning и smoke test, HTTPS test, независимый host guard, backup/restore. Не считать Caddy healthcheck доказательством маршрутизации/TLS, а max_wal_size — жёстким лимитом. npm lock и image digests ещё не зафиксированы; не release.

- Подтверждён реальный Storage integration 870e723: [46427127850](https://github.com/chapaayy/polygraph/actions/runs/46427127850), job 141876866142, 8/8 OK (1.668s), /dev/loop0 ext4, 92M FS, 85M available, 1024 inode; Fast CI 46427127747 Success. Проверены реальные независимые процессы, SIGKILL, ENOSPC, inode exhaustion, active lease, missing mount/DB, unknown/replacement, abort. Это доказательство только указанной ревизии.
- Добавлены начальный installer (Ubuntu 24.04), host-only resource preflight, deployment identity, secret generation, pinned checkout archive, systemd, Caddy listener check, отдельный non-superuser PG role. Начальный install и repeat ещё не проверены. Не закрывать этап. Backup/restore, runtime smoke и реальный boot/reboot остаются. Host preflight отдельно не является длительной резервацией для updater; полноценный updater позже.

- Добавлен начальный bounded pg_dump/isolated pg_restore + checksum, запрет восстановления в live DB, protected last backup, recovery intent. Не весь DR: config/TLS/external/scheduled retention этап 8. Добавлен Runtime integration CI (Ubuntu runner + настоящий systemd, Docker, TLS, auth, repeat install, health, backup and isolated restore, restart). Результат ещё не проверен. В provision исправлено влияние umask на читаемость individual bind secrets и traversal родителей. Реальная чистая VM/reboot и отдельный mount loss при reboot остаются; не закрывать этап 1.

- Подтверждены Fast CI 321f7f9/ e0486e3 и повторный Storage integration 321f7f9 [46427541070](https://github.com/chapaayy/polygraph/actions/runs/46427541070), 8 сценариев Success. Runtime integration e07c50e [46428342954](https://github.com/chapaayy/polygraph/actions/runs/46428342954) выполняется, не зачтён. При статическом просмотре исправлены shell glob root-only secrets и cwd, таймаут чтения pg_dump, durable verification intent. Writer теперь не коммитит после пойманной ошибки, финальный commit сверяет размеры с PG. Дополнительные real tests: startup SIGKILL recovery без искусственного TTL, poisoned writer, missing/unknown reconcile. Новый CI должен подтвердить изменения.

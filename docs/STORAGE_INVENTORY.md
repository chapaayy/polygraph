# Карта записей — проектная, не runtime-аудит

Все строки ниже требуют реального подтверждения. Подробные budgets/TTL/guards из STORAGE_ARCHITECTURE §4–10 обязательны. Категории без определённого владельца/пути/лимита/учёта/recovery/теста запрещены.

| Writer / путь | Категория и учёт | Lifecycle/backup | Проверка |
|---|---|---|---|
| HTTP upload / storage/temporary/uploads | partial, 20 MiB/file и 128 MiB pool, registry physical + reservation | lease, TTL 1h, abort/reconcile, без backup | disconnect, concurrent, low space |
| parser/library / temporary/import | staging 256 MiB/task, expanded 128 MiB, RAM bound | delete after parse/preview/commit or error, staging excluded backup | zip bomb, crash, unknown writes |
| XLSX renderer / temporary/exports | scratch 256 MiB/task, shared temp 512 MiB | lease streaming, immediate cleanup, no backup | disconnect, RAM and scratch |
| app/cache | reproducible 128 MiB, LRU/TTL | evict only eligible, no backup | active leases/TTL |
| app/attachments | reserved, no writes allowed now | future ADR | no files |
| PostgreSQL / infrastructure/postgres/data | PGDATA including WAL, indexes, TOAST, temp; filesystem blocks + diagnostic SQL | durable, native/logical backup; no manual deletion | growth, long tx, WAL, restore, inode |
| Caddy / infrastructure/caddy | TLS/config, proxy buffers bounded | protected; secrets backup | TLS/restart/upload writes |
| backups/scheduled, backups/pre-update | bounded budget, both create and restore peaks reserved | verified retention; last good/rollback protected; external DR | fail, restore, low space |
| config, releases, current | managed outside storage; atomic config/manifests, secret perms | current+previous protected; config backup | repeat install, rollback |
| temporary/updater, system | host journal, bounded scratch/metrics/locks | durable intent, reconcile, bounded rotation | interruption/reboot |
| storage/logs and Docker stdout, journald | bounded rotation, actual host paths measured | no business/secret log payload | log storm |
| Docker/containerd image/build cache/writable layers | exact runtime roots discovered, shared attribution separate | no global prune; only unreferenced own resources | other Compose, pull failure |
| /run, systemd, apt/OS, swap, tmpfs | documented host exceptions; inode/FS/RAM | bounded runtime, no secret logs, no unmanaged persistent writes | clean Ubuntu, runtime audit |
| Python cache/home/TMPDIR, frontend build, CI artifacts | controlled tmpfs/scratch or build-only; no production data | bounded, no live source XLSX | runtime event scan, context audit |

PG writes include raw, projection, local, audit, jobs, registry, metrics, sessions, staging (separate and excluded from logical backup). Admission reserves remaining growth, not already written bytes. Measure all affected mounts separately, physical allocated blocks and logical independently; hardlinks once, sparse, open deleted, reserved blocks, shared/unattributed; stale and unknown explicit. No arbitrary cleanup. Exact runtime paths, measured maxima and tests to be recorded as implementation proceeds.

## Начальные измерители этапа 1

backend/app/storage/host.py не создаёт production файлов: читает /proc/self/fdinfo, /proc/self/mountinfo и statvfs/stat, удерживает ограниченное число дескрипторов и bounded inode set. Python bytecode в production должен быть отключён или направлен в учтённую область. Тесты создают ограниченные временные файлы и удаляют их через TemporaryDirectory. Полноценный Storage Manager/guard, registry, atomic reservations, reconcile и runtime аудит ещё не реализованы. Не использовать отдельно арифметику admission как разрешение записи.

### Storage Manager (первый инкремент этапа 1)
Единый каталог backend/app/storage/catalog.py. Root identity marker .polygraph-storage создаётся только установщиком; runtime открывает canonical root no-follow, проверяет UUID, mount и права управляемых каталогов. flock на существующих каталогах (без lock-файлов), PG advisory xact lock. Управляемые файлы — UUID, mode 0600, не пользовательские пути, запись <=1 MiB за вызов, fsync файла/каталога. Durable storage_objects содержит intent до O_EXCL, размеры, оставшийся рост и inode, lease/TTL; delete intent перед unlink, ошибка остаётся cleanup_pending; успешное удаление удаляет техническую строку. Лимит 4096 активных объектов, max sizes и pool, 64 KiB overhead на объект. Временные объекты и registry исключаются из будущих backup; PG SQL writes увеличивают PGDATA/WAL и требуют отдельного бюджета до production. Root/category lock защищает только сотрудничающие процессы; внешние writers могут вызвать ENOSPC. Пока не приняты реальная конкуренция, mount/reboot/crash, PG outage, cleanup recovery, accounting; не объявлять production-ready.

- Интеграционный тестовый том 96 MiB в RUNNER_TEMP монтируется в /mnt/polygraph-test и размонтируется в always-step; PostgreSQL service disposable, никакие production данные не используются. Реальные записи тестов ограничены томом, inode count и cleanup. Отдельный job при изменении storage.

### Начальный runtime
Compose app/worker root read-only, /storage read-only root + четыре явных writable managed category binds (same device, expected final mount IDs); root marker и directory flocks. Остальные каталоги закрываются правами установщика. Runtime tmpfs /tmp 32 MiB, /run/polygraph 1 MiB (worker atomic heartbeat), Python bytecode off, logs local 10m×3. PG explicit PGDATA, /tmp 32 MiB, socket tmpfs 8 MiB, shared memory 64 MiB, bounded connections/temp/query, WAL soft limit. Caddy explicit TLS/config binds, tmpfs 16 MiB, body 1MB на текущем этапе; позже согласовать streaming upload 20MiB+overhead. Build cache/image pulls и npm/pip writes вне runtime требуют host preflight и отдельного измерения. Реальный аудит не выполнен. Bootstrap session stateless signed cookie, no session table yet; admin password stored as hash file. No production data in build context.

### Host provisioning и preflight
/opt/print/config/deployment.env (только параметры), config/secrets (директория root 0700, отдельные файлы 0444 для bind в нужный контейнер), initial-admin-password 0400. .polygraph-storage UUID, releases/<commit> из git archive, current symlink, /etc/systemd/system/polygraph.service. Установщик не трогает существующие secrets, TLS, PGDATA, чужие proxy/Docker. Crash staging не удаляется автоматически; диагностика обязательна. Host preflight read-only statvfs, /proc, docker info; storage paths проверены на same mount. OS/Docker/containerd growth assessed per FS; фактическое измерение build cache, WAL, logs и deployment peaks ещё не выполнено. PG app role NOSUPERUSER, init file reads secret mounted in postgres. Caddy health probe traverses proxy to API. Требуются clean Ubuntu, repeat install, runtime write audit and real reboot.

### Начальный backup/restore
scheduled/.pending (root 0700) durable intent UUID, bounded dump 512 MiB, checksum + verified manifest, atomic rename, максимум 3/1536 MiB, fail closed; PG verify DB UUID, temporary DB growth/WAL резервируется консервативно 3×PG size +128MiB, удаляется через dropdb. Root exclusive flock, не копирует PGDATA или XLSX, исключает строки storage registry. Ошибка/авария сохраняет intent при невозможности DB recovery. Restore только в изолированную БД; внешний backup и конфиги/TLS ещё не реализованы. CI disposable stage1_probe и isolated stage1_restore_test проверяют данные, без production payload.

- Verification backup получает durable UUID intent до isolated DB; bounded selector read/180s для pg_dump, при сбое известный pending остаётся. Writer poisoned after any failed chunk, final fsync + recorded-size check before publication. No new persistent paths.

### Host guard
systemd polygraph-storage-guard.service/.timer, /run/polygraph-host/guard.json (+ .new atomic replace, max 64 KiB, tmpfs), root service bounded MemoryMax=128M/TasksMax=32, read-only bind to API/worker. Каждые ~30s statvfs, раз в ~5 min bounded PGDATA/WAL/Caddy/log directory scans и SQL diagnostics; детали имеют отдельный timestamp. Ошибка/устаревание не превращаются в нули, unsafe/stale blocks new writes. PGDATA total включает WAL; SQL sizes and WAL non-additive. Docker shared layer attribution остаётся этапу 7. Host service не удаляет файлы и не зависит от API/PG; PG query unavailable is explicit. Caddy skip_install_trust prevents attempt to write system trust store. Real CI and host runtime audit pending.

- Расширенные тестовые writes: disposable PG growth table/index, actual WAL, container /tmp scratch, forbidden path attempts, 96MiB loopback only in CI. VM test uses disposable qcow2 root 32GiB and data 20GiB, verified downloaded cloud image and temporary seed/SSH key; no production data, cleanup on exit. Runtime telemetry manual force-details for test/diagnosis; stage7 adds UI/history. No persistent host metrics beyond /run.

- Уточнение bootstrap: /run/polygraph-bootstrap/initial-admin-password — только tmpfs, 0400/root, TTL 1h + guard interval/reboot, один объект. Persistent config содержит password hash, не plaintext admin password. Reset использует root-only atomic replacement of admin_hash/session_key, stopped app containers recreated, PG/TLS untouched. Проверка reset отдельно требуется.

### Операционный запас PostgreSQL и дополнительные проверки
PG_OPERATIONAL_HEADROOM=3GiB на FS storage сверх protective reserve, не дополнительное занятое место. Основание: 30 connections × 64MiB temp + 512MiB WAL + 256MiB index/catalog/checkpoint, округлено вверх. Ограничены parallel query/maintenance workers; temp_file_limit не ограничивает явные TEMP TABLE и WAL не имеет hard cap. Будущие массивные business writes обязаны иметь собственный peak budget, этот запас не заменяет их. Guard и preflight используют ту же границу, manager проверяет её свежим statvfs при каждом chunk. Ошибка уборки освобождает future growth только после exclusive category lock, сохраняет ошибку и неизвестный/подменённый объект; периодический recovery обрабатывает abandoned intents независимо от TTL. Тестовые PG spill использует disposable PGDATA/pgsql_tmp и проверяет реальный отказ temp_file_limit; offline reset меняет hash/session key, тестирует реальные HTTPS cookies, не пишет plaintext. Состояние проверок см. DEVELOPMENT_STATUS.

- VM acceptance now explicitly fails if ANY required mount/health/empty fallback directory assertion fails; asserts guard denied without disk, actual successful new write and zero remaining reservations after reboot. No new production paths.

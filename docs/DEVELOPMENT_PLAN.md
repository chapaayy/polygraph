# Утверждённый план 0–10

Нумерация заменяет старую нумерацию PROJECT_SPEC; ни один критерий не отменяется. ACCEPTANCE и оба исходных контракта обязательны. Закрытие этапа только после реальных проверок либо явно согласованного исключения. По уточнению владельца от 30.11.2026 разрешено начать независимый следующий этап, пока длительная обязательная проверка предыдущего выполняется; предыдущий остаётся ожидающим приёмки. Необязательные комплексные тесты можно перенести в этап 10, обязательные фиксируются до подтверждения.

0. Документация, проверка main, полный контракт, ADR, модель, неизвестные правила, карта writes, synthetic fixture, критерии, статус.
1. Фундамент: FastAPI/Vue/PostgreSQL/Caddy/Compose, auth, идемпотентная установка Ubuntu; storage categories, registry/reservations, physical measurements, guard, cleanup/crash recovery, минимальный реально проверяемый backup/restore и host updater preflight.
2. БД и raw snapshots: миграции, source/scope/schema, immutable versions/membership, логическая реконструкция и дедуп, stable identity, PG growth.
3. Import/sync: ограниченный XLSX parser, normalization, preview, locks/idempotency, полный/частичный/старый снимок, локальные планы, очистка.
4. Производство/планирование/история: компактный desktop/mobile, фильтры, серверная пагинация, bulk, auth/RBAC, конфликт revision, аудит.
5. XLSX экспорт: единый query, presets, выбор/порядок/rename колонок, multi-sort/group/filter, единицы строк, union, safe generation/cleanup.
6. Версионирование: typed rules, dry-run, reprocessing, merge/split conflicts, atomic projection switch, rollback rules.
7. Админка и полный disk audit: breakdown, history, manual reconcile, retention/cleanup, физическая атрибуция, watcher, реальные FS tests.
8. Backup/DR: согласованные копии, bounded retention, внешний destination при согласовании, verified isolated restore, RPO/RTO measured.
9. Updater: pinned release, UI/CLI, host journal/systemd, two real releases, migration, preflight, reboot, rollback, other Compose unaffected.
10. Финальная приёмка: real end-to-end, disk/RAM constrained, runtime writes audit, security, clean Ubuntu/restore/update/reboot, regression, known issues.

Обычный CI быстрый: unit/backend/frontend, small real import/export, PG integration, Docker smoke, Chromium/WebKit. Тяжёлый storage/VM/load/restore/update только по изменению соответствующей подсистемы и перед релизом. Не повторять успешную проверку той же ревизии без причины. Состояние в DEVELOPMENT_STATUS.

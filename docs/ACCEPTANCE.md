# Приёмка этапов

Все требования PROJECT_SPEC §7 и STORAGE_ARCHITECTURE §10–11 применяются дополнительно. Отсутствующий тест не считается успешным. Для каждого этапа записывать SHA, команды, вывод/ссылки, непроверенное.

| Этап | Обязательные фактические критерии |
|---|---|
| 0 | main проверен, AGENTS и полный storage contract совпадает с исходником, ТЗ и модель/ADR/карта/план/статус, synthetic fixture воспроизводит 21/32/33, разные операции, leading zero, даты и месяц; реальных строк и секретов нет |
| 1 | чистая и повторная Ubuntu install, настоящие health checks, explicit mounts/read-only/bounded tmpfs, no anonymous volumes, отсутствующий mount fail closed, real FS low space/inode, concurrent reservations, минимальный verified backup/restore, host preflight отказывает до остановки, cleanup/intent crash, RAM limits |
| 2 | reconstruction all accepted rows/types/order/multiplicity/unknown fields, leading zeros, equality beyond hash, no BLOB/base64/ZIP/XML, migrations empty/filled, measured PG/WAL/index growth |
| 3 | synthetic 21 orders/32 products/33 observations, repeated product two ops, decimal/date/month parsing, byte-different same content and reordered rows no false events, old/same-version conflict, partial/empty/broken, missing/return, concurrent imports, manual plan preserved including cleared, crash before/after commit and cancellation cleanup |
| 4 | Chromium + WebKit desktop/mobile actual scenarios, independent dates, compact table/pagination/search/filter/group, mass edit, conflicts, history, unknown statuses, backend RBAC/CSRF/XSS/rate limits |
| 5 | equal ID sets UI/preview/export same revision, union no overlap dupes, 3 row units, all columns/rename/order/width/format/multi-sort/group/filter/presets, leading zeros, incomplete dates, formula injection, generation on request, no persisted XLSX, RAM/scratch/disconnect cleanup |
| 6 | dry-run, conflicts visible and blocked, stale revision rejected, raw and past audit unchanged, local plans/comments retained, atomic switch and revert rules, reprocessing not stale latest, peak reservation |
| 7 | physical vs logical, hardlink/sparse/dirs/mount/symlink/open deleted/shared Docker, WAL/index/temp, unknown/missing not deleted, watcher overflow, stale nonzero, real independent refresh, bounded history, leases under concurrent cleanup, stable FS zero unexplained bytes, external writer and ENOSPC |
| 8 | consistent PG backup plus config/secrets/TLS/manifests, staging/temp excluded, insufficient space refusal, last verified protected, checksum and isolated clean restore, compare counts/hashes/local plans/history, RTO measured |
| 9 | two real releases, systemd clean Ubuntu, reboot/resume phases, pinned manifests, low space no downtime, migration failure and pre-write rollback, post-write destructive rollback prohibited, health API/worker/PG/Caddy and smoke, preservation secrets/TLS/other Compose |
| 10 | full real browser import→plan→reimport→export→rules, runtime host events direct/transitive writes install/idle/error/export/reboot/restore/update, resource limits including log storm/zip bomb/WAL, security audit, backup/restore/reboot, all storage tests, no persistent XLSX, no unknown writes or critical defects |

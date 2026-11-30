# Безопасность

Backend RBAC и защищённые сессии, CSRF, XSS, SQL injection, rate limits, safe paths and no-follow, formula injection, ZIP-bomb bounds; никаких секретов/реальных строк в Git/логах/CI. PostgreSQL закрыт от интернета, app не получает Docker socket, host updater только типизированные запросы. TLS, bounded RAM/disk, backup шифрование/права. Фактические проверки на каждом этапе; не считать этот документ реализацией.

## Реализация этапа 4 (приёмка открыта)
Именные пользователи, scrypt, ограничение 500 аккаунтов, роли admin/planner/importer/viewer; права проверяются сервером, изменение роли/пароля/активности увеличивает auth_revision и отзывает прежнюю сессию. Bootstrap admin сохранён. CSRF exact Origin и Secure/HttpOnly/SameSite cookie. Импортёр управляет только собственными заданиями, общая история доступна авторизованным импортёрам, создание источника — admin. Локальные планы требуют plan permission, batch <=100, проверка всех revisions перед атомарной записью. Настройки привязаны к actor. Реальный браузерный тест XSS/CSRF/RBAC/отзыва/лимита входа и параллельного импорта двух пользователей [46445670045](https://github.com/chapaayy/polygraph/actions/runs/46445670045) пока не принят; отдельные Data/Import runtime проверки пройдены. Ограничения не ослаблены.

- Stage4 actual RBAC/CSRF/XSS/revocation/rate-limit browser acceptance 46453277638 Success. Stage5 export permission granted to admin/planner/importer; viewer read only. Shared presets writable by admin only, personal owned by actor, config only. Export token checked against recomputed content and source revision; no formulas generated. Actual export security and filesystem tests pending.

- Rules inventory and read-only dry-run restricted to admin, POST checks exact origin, shared bounded heavy-operation lock. No arbitrary rule code or SQL, no mutation endpoint until actual atomic apply/rollback tests. Stage6 acceptance remains open.

- Export actual verification: 46456057608 Success, stale preview token rejected, viewer denied, foreign Origin denied, formula-like strings inert in independent OpenPyXL checks, no persistent XLSX. Personal/shared preset ownership tested in actual PG. Slow-client TCP disconnect releases stream lock, concurrent export returns 409. Stage6 RulesPanel read-only and admin permission; write/rollback endpoints not yet enabled.

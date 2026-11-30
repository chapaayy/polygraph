# Backup / restore

Этап 1: минимальный bounded PostgreSQL logical backup с проверкой реальным pg_restore в отдельную временную БД. Из /opt/print/current: `sudo python3 -m infrastructure.host.backup --config /opt/print/config/deployment.env create`; `verify --id UUID` повторно проверяет checksum и изолированное восстановление. `recover` удаляет только идентифицированный незавершённый backup и его UUID-derived verification DB. Root exclusive flock, проверка FS/headroom, 512 MiB/копия и максимум 3 копии/1536 MiB; при лимите отказ, не удалять последнюю копию. Дамп исключает строки temporary storage_objects, не содержит файлов XLSX. Текущая БД никогда не является целью restore. Не считать это полным DR: stage 8 включает protected config/secrets/TLS/manifests, encryption/external backup, retention/schedule, recovery whole installation. Не запускать до проверки CI.

Дополнительный запас PostgreSQL 3 GiB сохраняется при create/verify и потоковой записи dump сверх защитного резерва. Манифест содержит исходный database_bytes для расчёта пика восстановления; старые манифесты без поля используют консервативный предел 512 MiB. Проверяется реальная копия с непустым temporary registry. Результат см. DEVELOPMENT_STATUS.

## Stage8 (implementation in progress)
Full encrypted bundle: `sudo python3 -m infrastructure.host.full_backup --config /opt/print/config/deployment.env create`. `verify --id UUID` decrypts and actually restores to a UUID-derived isolated database, compares row-count/hash fingerprints. Requires GnuPG. Keep root-only `config/backup-recovery.key` separately/off VPS; without it encrypted backups cannot be recovered. Do not copy key into Git, CI artifacts or downloads. Root-only transient plaintext, encrypted published payload; current live DB never overwritten by verify. Local retention 1–3 verified full copies, protected pre-update separate. Full clean restore and scheduler/API still pending.

Daily systemd `polygraph-backup.timer` polls fixed requests every 30 seconds; default daily 02:00 UTC, first automatic day after fresh initialization. Admin «Резервные копии» lists encrypted files, sets schedule/keep 1–3, requests creation or isolated verification, downloads ciphertext. Keep `/opt/print/config/backup-recovery.key` in separate secure off-host storage, never send via chat or place beside public archive. No external connector yet. Recovery CLI still pending.

### Restore on a clean server
On Ubuntu 24.04, copy the encrypted archive and separately held root-owned 0400 key into a protected location, check out the **exact** trusted commit shown in backup metadata, then run from that checkout: `sudo env PYTHONDONTWRITEBYTECODE=1 python3 -m infrastructure.host.restore_clean --archive /protected/backup.tar.gpg --key /protected/backup-recovery.key --domain your.domain`. Optional `--install`, `--storage`, `--require-mount`. Domain must match original. Existing deployments, occupied ports and existing Polygraph containers refused. Only a verified empty bootstrap DB may be replaced; original secrets/TLS restored before app starts. Interrupted restore leaves `config/restore-in-progress`; do not remove it or start service blindly. Inspect protected staging and isolated DB, retain original archive, retry only on a fresh target. Full acceptance pending. RTO measured by CLEAN_RESTORE_OK, not promised.

Acceptance workflow `Full backup runtime` uses synthetic data and a fresh deployment path on a disposable Ubuntu runner, with the original fixture preserved. No backup/keys are published as artifacts. Full fresh physical server VM recovery remains final combined acceptance.

Actual Full backup runtime 46468389943 (841852c) Success, clean installation recovery 52.538 seconds for synthetic data. Original accepted snapshots, local plan/comment, account auth, rule and policy, TLS verified; temporary rows excluded. Physical separate-machine restore and final combined reboot acceptance remain stage10.


## Экспорт копии и ключа владельцем VPS

После первой успешно созданной полной копии ключ находится в `/opt/print/config/backup-recovery.key`. Он необходим для расшифровки всех соответствующих архивов. Скачивание архива через браузер ключ не передаёт.

1. В «Резервные копии» создайте копию, дождитесь результата «Изолированное восстановление успешно», скачайте файл `polygraph-<UUID>.tar.gpg`. Запишите отдельно полный SHA релиза из метаданных копии, её UUID, SHA-256, домен и дату. Сверьте SHA-256 файла на своём компьютере (`sha256sum FILE` на Linux или `Get-FileHash -Algorithm SHA256 FILE` в PowerShell).
2. Скопируйте ключ на отдельный доверенный носитель или в защищённое хранилище владельца. Если root SSH уже разрешён, пример команды **на своём компьютере**, в закрытой директории на Linux/macOS:
   ```bash
   umask 077
   test ! -e backup-recovery.key && scp root@YOUR_VPS:/opt/print/config/backup-recovery.key ./backup-recovery.key
   chmod 400 backup-recovery.key
   test "$(wc -c < backup-recovery.key)" -eq 65
   ```
   Не включайте root SSH специально. Для существующего SSH-пользователя с уже настроенным беспарольным sudo на чтение этого файла вместо scp допустимо `(umask 077; set -C; ssh -T USER@YOUR_VPS 'sudo -n cat /opt/print/config/backup-recovery.key' > backup-recovery.key)`; при ошибке не считать полученный файл ключом. Не выводите ключ в терминал, историю, чат, логи или CI. Не перезаписывайте ранее сохранённый ключ.
3. Храните зашифрованные архивы вне VPS и отдельно от ключа. Потеря ключа означает невозможность расшифровки; не удаляйте серверный ключ, не генерируйте замену вручную. Проверка размера ключа не доказывает соответствие архиву: это подтверждает только реальное изолированное восстановление.
4. На новом сервере используйте проверенный checkout **именно полного SHA** из метаданных, прежний домен, зашифрованный архив и соответствующий ключ с правами root-only 0400. Команда `restore_clean` выше не предназначена для восстановления поверх рабочего развёртывания. После проверки перенаправляйте трафик только осознанно; автоматический перенос DNS не выполняется.

Без внешнего хранения копии и ключа полный disaster recovery не обеспечен. Отдельная чистая VM ещё не принята; результаты восстановления на одном disposable Ubuntu runner не заменяют эту проверку.

# Bezpečná komprese a migrace záloh WordPressu

## Co systém dělá

- Při aktualizaci zachovává dosavadní adresář `YYYYMMDD-HHMMSS-PID/files/` a `wordpress.sql`. Obnova po chybě aktualizace používá tento původní adresář.
- **Až po dokončení aktualizace a případného rollbacku** komprimuje snapshot do `YYYYMMDD-HHMMSS-PID.tar.gz`.
- K vytvoření archivu používá GNU tar `--format=posix --acls --xattrs --xattrs-include='*' --selinux --numeric-owner` pod `ionice -c 3 nice -n 15`. Zachovává režimy souborů, UID/GID, symbolické/pevné odkazy, POSIX ACL, xattrs a SELinux metadata.
- Před odstraněním zdroje ověřuje celý gzip, strukturu a úplnost souborů a porovnává data a metadata s originálem pomocí `tar --compare`.
- Archiv se vytváří pod skrytým dočasným názvem, následuje atomické přejmenování a `fsync`. Při chybě zůstává původní záloha a e-mail informuje o **varování**. Úspěšná aktualizace WordPressu se kvůli kompresi nevrací zpět.
- Konzervativní kontrola volného místa požaduje alespoň velikost původní zálohy plus 64 MiB. Za nedostatku místa se komprese vůbec nezahájí.
- Migrace, automatická údržba, ruční retence a instalace sdílejí `/run/lock/tc-wp-maintenance.lock`. Migrace se vždy provádí postupně.
- Retence: nejvýše **10 unikátních snapshotů** a maximálně **šest kalendářních měsíců**. Adresář a archiv téhož ID se počítají jako jedna záloha. Cizí soubory/složky, symlinky a nedokončené `.part` se nemažou.
- Stávající rozsah záloh je nezměněný: existující výjimky pro proměnná data WordPressu zůstávají, exportují se jen DB tabulky `tc_wp_`. Nový systém nepřidává celoserverové ani off-site zálohy.

## Aktualizace a nasazení na AlmaLinux 9

**Tyto příkazy spouští správce ručně na `tc-srv.pef.czu.cz`; GitHub server nijak neaktualizuje.**

```bash
# 1. Aktualizace lokálního repozitáře (pod běžným účtem lohr)
cd /home/lohr/tc-wordpress-maintenance
git status --short
git pull --ff-only
git log -1 --oneline

# 2. Kontrola syntaxe a instalace
bash -n tc-wp-maintenance
python3 -m py_compile tc-wp-backup.py tc-wp-prune-backups.py \
    tc-wp-migrate-backups.py tc-wp-mail-report.py
sudo bash update-server.sh

# 3. Kontrola konfigurace; žádná produkční aktualizace
sudo /usr/local/sbin/tc-wp-maintenance --check
sudo systemctl status tc-wp-maintenance.timer --no-pager
sudo df -h /
sudo du -sh /var/backups/tc-wordpress/maintenance
sudo /usr/local/sbin/tc-wp-backup.py stats \
    --root /var/backups/tc-wordpress/maintenance

# 4. Simulace migrace historických záloh
sudo /usr/local/sbin/tc-wp-migrate-backups.py --dry-run

# 5. Skutečná migrace – sekvenčně, se sdíleným zámkem
sudo /usr/local/sbin/tc-wp-migrate-backups.py

# 6. Kontrola integrity všech archivů, retence a velikosti
sudo /usr/local/sbin/tc-wp-backup.py verify-all \
    --root /var/backups/tc-wordpress/maintenance
sudo /usr/local/sbin/tc-wp-prune-backups.py \
    /var/backups/tc-wordpress/maintenance --dry-run
sudo /usr/local/sbin/tc-wp-backup.py stats \
    --root /var/backups/tc-wordpress/maintenance
sudo du -sh /var/backups/tc-wordpress/maintenance
sudo df -h /
```

Instalátor ponechává stávající konfiguraci a stav timeru. **Historické zálohy nemigruje automaticky.** Samostatná migrace pracuje se zámkem a odmítne souběh s plánovanými aktualizacemi. Lze ji bez rizika znovu spustit po přerušení; nekompletní nebo rozporný stav vyžaduje ruční kontrolu.

Po kontrole simulačního výstupu lze retenci vykonat ručně (pokud nemá dojít k odložení do dalšího `--run`):

```bash
sudo /usr/local/sbin/tc-wp-prune-backups.py \
    /var/backups/tc-wordpress/maintenance
```

## Ruční obnova z komprimovaného snapshotu

Nejprve vyberte existující ID zálohy:

```bash
BACKUPS="/var/backups/tc-wordpress/maintenance"
SNAP_ID="20261208-043500-1234" # dosaďte skutečné ID
ARCHIVE="$BACKUPS/$SNAP_ID.tar.gz"
STAGING="/var/backups/tc-wordpress/restore-$SNAP_ID"

# Úplná kontrola archivu
sudo /usr/local/sbin/tc-wp-backup.py verify --archive "$ARCHIVE"

# Obnova do NOVÉHO cíle (nesmí předem existovat)
sudo /usr/local/sbin/tc-wp-backup.py restore \
    --archive "$ARCHIVE" --destination "$STAGING"
sudo ls -la "$STAGING/$SNAP_ID/files"
sudo ls -lh "$STAGING/$SNAP_ID/wordpress.sql"
```

Tento postup **nemění produkční web**. Následující část provádějte **výhradně v plánovaném servisním okně** po pořízení a kontrole nezávislé zálohy aktuálního WordPressu, jeho DB a živých dat. Před obnovou zastavte automatickou údržbu:

```bash
sudo systemctl stop tc-wp-maintenance.timer
sudo systemctl is-active tc-wp-maintenance.service
```

Po ověření, že služba již neběží, a dokončení nezávislé zálohy obnovte soubory přes `rsync` se **stejnými výjimkami jako funkce `rollback()`**:

```bash
sudo rsync -aHAX --numeric-ids --delete \
  --exclude='/.maintenance' \
  --exclude='/wp-content/uploads/***' \
  --exclude='/wp-content/wflogs/***' \
  --exclude='/wp-content/litespeed/***' \
  --exclude='/wp-content/cache/***' \
  --exclude='/wp-content/upgrade/***' \
  --exclude='/wp-content/upgrade-temp-backup/***' \
  "$STAGING/$SNAP_ID/files/" /var/www/wp/

# Export obsahuje pouze původně vybrané tabulky tc_wp_.
# Zkontrolujte prefix před importem; obsah databáze se přepíše!
sudo install -o wpdeploy -g wpdeploy -m 600 \
  "$STAGING/$SNAP_ID/wordpress.sql" \
  "/var/lib/wpdeploy/backups/restore-$SNAP_ID.sql"
sudo runuser -u wpdeploy -- /usr/local/bin/wp \
  --path=/var/www/wp --skip-plugins --skip-themes \
  db import "/var/lib/wpdeploy/backups/restore-$SNAP_ID.sql"
sudo rm -f -- "/var/lib/wpdeploy/backups/restore-$SNAP_ID.sql"

sudo systemctl reload php-fpm
sudo /usr/local/bin/wp --path=/var/www/wp --allow-root \
  --skip-plugins --skip-themes core verify-checksums
```

Pak ručně ověřte dostupnost webu, REST API, přihlášení s Wordfence 2FA, práva pro zápis do `uploads` a doporučení SoSeRe. Timer zapněte až po validaci:

```bash
sudo systemctl start tc-wp-maintenance.timer
```

**Varování:** Obnova SQL může přepsat změny uskutečněné po datu snapshotu. Záloha zde leží na stejném diskovém svazku jako web, a proto nenahrazuje nezávislou zálohu mimo tento server.

## Co se děje při poruchách

- **Nedostatek volného místa:** archiv se nevytváří, původní snapshot zůstává.
- **Selhání tar/gzip, poškození nebo změna souborů:** neúplný dočasný archiv se vymaže, původní snapshot se ponechá.
- **SIGINT/SIGTERM:** nástroj přeruší kompresi a uklidí dočasný soubor; po `SIGKILL` může zůstat skrytý `.part`. Ten se nemaže automaticky retencí.
- **Pád systému po finálním přejmenování:** archiv již prošel kontrolou a může souběžně existovat adresář; retence je počítá jako jednu zálohu. Pokud se originální adresář již částečně smazal, opakovaná migrace se zastaví a ponechá obě kopie, dokud je správce neprověří.
- **Poškozený komprimovaný archiv při obnově:** `verify` skončí chybou a staging adresář se vůbec nevytvoří.
- **Selhání komprese po úspěšné aktualizaci:** log a e-mail s varováním, původní záloha zachována; **žádný automatický rollback WordPressu**.

## Reporty

E-mail zachovává dosavadní přehled změněných verzí pluginů a šablon,
podrobný přehled aktualizovaných překladů, podpis a kontakty. Nově uvádí
výsledek komprese, velikost zálohy před/po, úsporu v MiB a procentech,
velikost celého úložiště záloh, počet ponechaných a odstraněných záloh,
zaplnění a volné místo na kořenovém svazku a případná varování.

V souladu se stávající politikou se při běhu **bez aktualizací a bez
chyby** neposílá e-mail. Pokud nastane problém se správou záloh, výstražný
e-mail se odešle, ale status úspěšné aktualizace WordPressu se nezmění.

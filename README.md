# TC PEF – automatická správa aktualizací WordPressu

Nástroje pro bezpečně řízené aktualizace produkčního WordPressu Testovacího centra PEF: **jádro, pluginy (včetně Wordfence a SoSeRe), šablony a překlady**.

**Režimy:** `--check` (bez zásahu), `--run` (záloha, aktualizace, smoke testy, případně rollback), `--mail-test` (test odeslání).

E-mail se odesílá **jen při skutečně provedené aktualizaci, při nalezení aktualizací v režimu kontroly nebo při chybě** (a při výslovném testu pošty), nikoliv při každodenním běhu bez změn. Zpráva má přehledný HTML formát a textovou alternativu. Příjemci: **tc@pef.czu.cz** a **lohr@pef.czu.cz**. Výjimka z automatických aktualizací: vlastní `tc-pef-plugin`.

> ⚠️ Produkční nasazení: rollback se spouští pouze při **zjištěné** chybě. Neodhalí všechny aplikační závady, zejména průchod Wordfence 2FA a oprávnění po přihlášení. Obnovení databáze může přepsat změny vzniklé od pořízení zálohy. Doporučujeme servisní okno a předem ověřenou obnovu na testovacím prostředí.

## Soubory

- `tc-wp-maintenance` – hlavní aktualizační nástroj, zálohy, kontroly, rollback a pošta.
- `tc-wp-login-url.py` – dohledá chráněnou přihlašovací adresu z nastavení aktivního pluginu WPS Hide Login nebo z místního souboru, který není v GitHubu.
- `tc-wp-mail-report.py` – lidsky čitelná HTML a textová verze reportu (změněné verze, překlady, výsledek, upozornění 2FA).
- `tc-wp-prune-backups.py` – retence **nejvýše 10 unikátních snapshotů a šest kalendářních měsíců**, podporuje adresáře i `.tar.gz` (dvojice se počítá pouze jednou).
- `tc-wp-backup.py` – ověřená komprese `.tar.gz`, kontrola integrity, obnova do nového stagingu a statistika obsazení disku.
- `tc-wp-migrate-backups.py` – samostatná sekvenční migrace starých záloh, včetně režimu `--dry-run` a sdíleného zámku.
- `tc-wp-maintenance.service` a `.timer` – denní spouštění systemd kolem 04:35 (s náhodným posunem nejvýše 10 minut).
- `install.sh` – instalace souborů a záloha předešlé verze, bez automatické změny stavu timeru.
- `update-server.sh` – nasazení a následný `--check`.
- `update-from-github.sh` – bezpečný `git pull --ff-only` a nasazení ze serveru.

## Nasazení z /home/lohr

Repozitář naklonujte pod účtem `lohr` (použijte HTTPS nebo nastavené SSH):

```bash
cd /home/lohr
git clone https://github.com/vaclavlohr/tc-wordpress-maintenance.git
sudo bash /home/lohr/tc-wordpress-maintenance/update-server.sh
```

Další aktualizace:

```bash
bash /home/lohr/tc-wordpress-maintenance/update-from-github.sh
```

Skript `update-server.sh` provede pouze nasazení souborů a `--check`; historické zálohy automaticky nemigruje. Při aktualizaci jsou zálohovány také dosavadní verze Python pomocných skriptů. **Nespouští ostré aktualizace ani automaticky nepřepíná timery.**

## Ovládání

```bash
sudo /usr/local/sbin/tc-wp-maintenance --mail-test
sudo /usr/local/sbin/tc-wp-maintenance --check
sudo /usr/local/sbin/tc-wp-maintenance --run
systemctl list-timers --all | grep tc-wp
journalctl -u tc-wp-maintenance.service -n 60 --no-pager
```

Pokud není dostupná žádná aktualizace, nevzniká nová záloha a neodesílá se e-mail. Při chybě přijde upozornění vždy. Aktualizace pluginů Wordfence i SoSeRe jsou zahrnuty, zatímco `tc-pef-plugin` zůstává mimo automatické aktualizace.

Denní časovač `tc-wp-maintenance.timer` aktivujte až po otestování zálohy, obnovy a doručování reportů. Před aktivací vypněte staré časovače `tc-wp-updater.timer` a `tc-wp-language-updater.timer`, aby nedocházelo k souběhu aktualizací.

## Předpoklady

AlmaLinux, WordPress v `/var/www/wp`, `wpdeploy`, WP-CLI v `/usr/local/bin/wp`, prefix databázových tabulek `tc_wp_`, externí `/usr/local/sbin/tc-wp-core-updater`; dostupné `rsync`, `curl`, `flock`, `sendmail`. Účet `wpdeploy` musí smět zapisovat do aktualizovaných pluginů, šablon a překladů.

Redis Object Cache musí zůstat vypnutá (`WP_REDIS_DISABLED=true`, žádný aktivní `wp-content/object-cache.php`) do vyřešení dřívějšího problému s přihlášením a 2FA.

## Omezení bezpečnosti

- Zálohy a logy zůstávají **pouze na produkčním serveru**; `wp-config.php`, databázové exporty, přístupové údaje ani interní certifikáty do GitHubu nepatří.
- Rollback obnovuje WordPress soubory a tabulky `tc_wp_`, nikoliv ostatní databáze, externí služby nebo průběžně zapisované složky `uploads`, `wflogs`, `litespeed`, `cache`.
- E-mail doručený programu `sendmail` není automaticky potvrzením doručení do schránky.
- Po aktualizaci Wordfence / SoSeRe ručně ověřte přihlášení s 2FA a personalizaci.

V případě zpřístupnění repozitáře veřejnosti jde o zdrojový kód, **nikoli** o úplnou produkční konfiguraci serveru.


## Podrobný přehled aktualizovaných překladů

Report vypisuje každý úspěšně aktualizovaný jazykový balíček zvlášť, s typem
(jádro/plugin/šablona), názvem součásti, jazykem a verzí součásti, kterou
WP-CLI uvedlo ve výpisu. Například Elementor – English (UK) – 4.4.1.

Pozor: **číslo verze patří překládané součásti** (pluginu, šabloně či
jádru), nikoliv nutně samostatné revizi jazykového souboru. Původní verze
překladu z dostupného logu nevyplývá a není proto uváděna.

Údaje vznikají pouze z hlášení WP-CLI následovaných potvrzením úspěšné
aktualizace. V případě neúplného výpisu se nevymýšlejí chybějící údaje;
report odkáže na kompletní protokol.

Zdrojovým souborem přehledu je dočasný `translations.log`, generovaný
při každém běhu, s oddělenými částmi core/plugin/theme. Tento soubor se
po odeslání reportu odstraní; úplný terminálový protokol zůstává na serveru.

### Verze 1.3.0 – 2. 12. 2026

- Každý úspěšně aktualizovaný překlad je v HTML i textové zprávě vypsán
  samostatně (typ, součást, jazyk a cílová verze součásti).
- Zpráva už nezobrazuje samotný souhrnný počet jazykových balíčků.
- Zachován pracovní podpis, kontakty a `Reply-To` z posledního vydání.
- Zahrnuty předchozí opravy chybových hlášení a proměnné `SENDMAIL`.
- Historická retence záloh i pravidlo „bez aktualizací bez e-mailu“ zůstávají
  beze změny.

## Novinka 1.4.0: komprese, migrace a obnova záloh (prosinec 2026)

Nově se snapshot po dokončení aktualizace **a případného rollbacku** bezpečně komprimuje do `.tar.gz`. Ověřuje se úplnost archivu oproti původnímu adresáři, teprve poté se původní záloha odstraní. GNU tar ukládá vlastníky, souborová oprávnění, hardlinky, symlinky, ACL, xattrs i SELinux kontexty. Komprese běží s nízkou prioritou CPU a I/O. Při chybě zůstává původní záloha a úspěšná aktualizace se nevrací zpět.

Retence pracuje s oběma formáty záloh a se shodně pojmenovanými kopiemi jako s jedním snapshotem. Nový e-mail doplňuje velikosti, úsporu místa, počet uchovaných/odstraněných záloh, kapacitu disku a případná varování.

**Úplný provozní postup** včetně nasazení z Gitu, kontrol, simulace i skutečné migrace, ověření všech archivů a bezpečné obnovy: [BACKUP_OPERATIONS.md](BACKUP_OPERATIONS.md).

**Důležité:** Produkční server se z GitHubu sám nemění. Migraci existujících záloh je nutné spustit ručně; instalátor ani plánovač ji automaticky nespouštějí. Před nasazením zachovejte nezávislou zálohu mimo tento svazek.

## Novinka 1.5.0 – automatické aktualizace nových řad WordPressu

Od této verze denní automatická údržba kontroluje **všechny stabilní aktualizace jádra**, nejen opravy aktuální řady. Při nabídce oficiálního vydání 7.2 a současné instalaci 7.1.5 tedy provede přechod na **7.2**; stejný princip se uplatní pro další řady.

- `wp core check-update --format=count/json` bez přepínače `--minor` zjistí dostupná vydání. Pomocný soubor `tc-wp-core-policy.py` vybere nejvyšší **stabilní verzi vyšší než instalovaná** a požaduje instalační balíček z `https://downloads.wordpress.org`. Beta, RC, nightly, neznámé nebo neoficiální balíčky se ignorují.
- Novou hlavní řadu provede `wp core update --version=<cílová_verze>` a `wp core update-db` v již existující transakci s ověřeným snapshotem souborů a databáze. Pro opravy v rámci stejné řady zůstává zachován stávající externí `tc-wp-core-updater`, jehož implementace není v tomto repozitáři.
- Před zahájením změn se stále kontroluje dostupnost webu, přihlášení, REST API, počet administrátorů a seznam aktivních pluginů. Po aktualizaci se ověřují kontrolní součty jádra, DB a HTTP odpovědi. Při zjištěném selhání se automaticky obnoví dosavadní rozsah souborů a databázových tabulek `tc_wp_`.
- E-mail z režimu `--check` nově zobrazuje i nabídku `WordPress 7.1.5 → 7.2`, nejen aktualizace pluginů a šablon. E-mail po nové hlavní řadě připomene ruční ověření editoru, mediální knihovny, přihlášení s 2FA a hlavních pluginů.
- **Provozní omezení:** automatické smoke testy nevylučují všechny aplikační nekompatibility. Doporučuje se nejprve ověřit novou řadu WordPressu na testovacím prostředí. Tato změna neaktualizuje WordPress ani nenastavuje timer při samotném nasazení skriptů.

Nasazení nové verze pouze ze serveru (po testech v GitHub Actions):

```bash
cd /home/lohr/tc-wordpress-maintenance
git pull --ff-only
sudo bash update-server.sh
sudo /usr/local/sbin/tc-wp-maintenance --check
# Samotné automatické aktualizace spustí dosavadní systemd timer.
# Chceš-li aktualizovat okamžitě v servisním okně:
# sudo /usr/local/sbin/tc-wp-maintenance --run
```

## Odkaz na zabezpečené přihlášení v e-mailovém reportu (1.5.1)

HTML report nově zobrazuje klikatelný odkaz **„Otevřít přihlašovací stránku WordPressu“** a textová verze úplnou adresu. Odkaz se zobrazí ve zprávách o dostupných aktualizacích, provedených aktualizacích, chybách i při `--mail-test`.

**Skrytou URL nikdy neukládáme do veřejného GitHub repozitáře.** Získává se v okamžiku odeslání e-mailu a uchovává se jen ve zvláštním dočasném souboru s oprávněním `0600` pod `/run/tc-wp-maintenance.*`, který skript po odeslání smaže. URL se nevypisuje do provozních logů ani příkazové řádky procesu.

### Automatická detekce (WPS Hide Login)

Je-li aktivní plugin `wps-hide-login`, skript prostřednictvím WP-CLI přečte možnost `whl_page`, webovou adresu `home` a nastavení trvalých odkazů. Ze správného `home_url()` sestaví přihlašovací adresu (se standardními permalinky jako `https://tc.pef.czu.cz/<slug>/`; bez nich ve formě `https://tc.pef.czu.cz/?<slug>`). Skutečný slug se **nikde veřejně neuvádí**.

Tato detekce probíhá pouze pro **aktivní** WPS Hide Login; zbylá data dříve vypnutého pluginu nejsou důvodem k zobrazení odkazu. Není-li nastavení bezpečně dostupné, skript odkaz nevymýšlí. Zejména **nikdy nenabízí nefunkční `/wp-admin` nebo `/wp-login.php`**.

### Jiný plugin / vlastní přihlašovací adresa

Používáš-li jiné řešení, nastav jednorázově URL soukromě na serveru. Tento soubor má před automatickou detekcí přednost:

```bash
sudo install -d -o root -g root -m 700 /etc/tc-wp-maintenance
sudo touch /etc/tc-wp-maintenance/login-url
sudo chown root:root /etc/tc-wp-maintenance/login-url
sudo chmod 600 /etc/tc-wp-maintenance/login-url
sudoedit /etc/tc-wp-maintenance/login-url
```

V editoru uveď **jediný řádek**, úplnou URL ve tvaru `https://tc.pef.czu.cz/<skutečná-tajná-cesta>/`. Nedávej ji do shellové historie, GitHubu, veřejných issues ani do konfigurace systemd timeru. Soubor musí vlastnit `root` a musí být přístupný pouze vlastníkovi (`0600`), jinak skript záměrně žádný odkaz nevygeneruje.

**Otestování a nasazení:**

```bash
cd /home/lohr/tc-wordpress-maintenance
git pull --ff-only
sudo bash update-server.sh
sudo /usr/local/sbin/tc-wp-maintenance --mail-test
```

`--mail-test` pošle testovací report, v němž můžeš funkčnost odkazu ihned ověřit. Pokud se odkaz nezobrazuje, zkontroluj, zda je aktivní WPS Hide Login nebo je správně nastaven soukromý soubor. V případě neznámé nebo nevalidní adresy report zůstává funkční, pouze odkaz vynechá.

**Bezpečnost:** Skrytá URL nenahrazuje autentizaci; nadále je nezbytné zachovat Wordfence, 2FA a další ochranná opatření. Odkaz se předává pouze dosavadním příjemcům reportu (`tc@pef.czu.cz` a `lohr@pef.czu.cz`); případné přeposílání e-mailu může adresu zpřístupnit další osobě.

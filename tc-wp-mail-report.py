#!/usr/bin/env python3
"""Human-friendly HTML/plain-text reports for TC WordPress maintenance."""
import argparse
import html
import json
import re
import subprocess
import sys
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlsplit

TO = ("tc@pef.czu.cz", "lohr@pef.czu.cz")
SENDER = "TC WordPress <tc-wp-updates@tc.pef.czu.cz>"
HOST = "tc.pef.czu.cz"
CONTACT_NAME = "Ing. Václav Lohr, Ph.D."
CONTACT_ROLE = "vedoucí provozu Testovacího centra PEF, SIS PEF"
CONTACT_ORG = "Provozně ekonomická fakulta ČZU v Praze"
CONTACT_EMAIL = "lohr@pef.czu.cz"
CONTACT_OFFICE_PHONE = "+420 224 382 054"
CONTACT_MOBILE_PHONE = "+420 734 170 772"

def file_text(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""

def objects(path):
    try:
        data = json.loads(file_text(path))
        return data if isinstance(data, list) else []
    except (ValueError, TypeError):
        return []

def esc(x):
    return html.escape(str(x), quote=True)


def report_login_url(state):
    """Read only the private runtime URL; never guess /wp-admin."""
    raw = file_text(state / "admin-login-url").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        if (parts.scheme != "https" or parts.hostname != HOST or
                parts.username is not None or parts.password is not None or
                parts.port not in (None, 443) or parts.fragment or
                parts.path.rstrip("/") in ("/wp-admin", "/wp-login.php",
                                            "/wp/wp-login.php") or
                parts.path.startswith("/wp-admin/") or
                (parts.path in ("", "/") and not parts.query)):
            return ""
        if any(ord(c) < 33 or ord(c) == 127 for c in raw):
            return ""
        return raw
    except ValueError:
        return ""


def read_dict(path):
    try:
        value = json.loads(file_text(path))
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def backup_report(state, is_test=False):
    """Human-readable backup and disk usage summary for HTML and plain mail."""
    if is_test:
        return "", ""
    compression = read_dict(state / "backup-report.json")
    retention = read_dict(state / "retention-report.json")
    usage = read_dict(state / "storage-report.json")
    warnings = file_text(state / "backup-warnings.log").strip().splitlines()
    if compression.get("error"):
        warnings.append(compression["error"])
    rows = []
    if compression:
        status = {
            "compressed": "Úspěšně komprimováno",
            "already_archived": "Archiv již existuje a byl ověřen",
            "failed": "Komprese selhala; původní adresář byl zachován",
            "archived_cleanup_failed": "Archiv vznikl, ale následná kontrola nebo odstranění adresáře selhaly",
            "dry_run": "Pouze simulace",
        }.get(compression.get("status"), compression.get("status", "Neznámý"))
        rows.append(("Výsledek komprese", status))
        if compression.get("original_mib") is not None:
            rows.append(("Původní velikost zálohy", "{} MiB".format(compression["original_mib"])))
        if compression.get("archive_mib") is not None:
            rows.append(("Velikost archivu", "{} MiB".format(compression["archive_mib"])))
        if compression.get("saved_mib") is not None:
            rows.append(("Úspora", "{} MiB ({} %)".format(
                compression["saved_mib"], compression.get("saving_percent", 0))))
    if retention:
        rows.append(("Uchovávané zálohy", str(retention.get("retained", "–"))))
        rows.append(("Odstraněné zálohy", str(retention.get("removed", "–"))))
    if usage:
        rows.append(("Velikost všech údržbových záloh", "{} MiB".format(usage.get("total_mib", "–"))))
        rows.append(("Zaplnění kořenového svazku", "{} %".format(usage.get("root_used_percent", "–"))))
        rows.append(("Volné místo na kořenovém svazku", "{} GiB".format(usage.get("root_available_gib", "–"))))
    if not rows and not warnings:
        return "", ""
    rich_rows = "".join(
        "<tr><td style='padding:9px 12px;border-bottom:1px solid #e2e8f0;color:#475569;'>{}</td>"
        "<td style='padding:9px 12px;border-bottom:1px solid #e2e8f0;'>{}</td></tr>".format(
            esc(key), esc(value)
        ) for key, value in rows
    )
    rich = (
        "<h2 style='font-size:17px;margin-top:26px;'>💾 Zálohy a kapacita disku</h2>"
        "<table style='width:100%;border-collapse:collapse;font-size:13px;'>"
        + rich_rows + "</table>"
    )
    if warnings:
        rich += "<div style='padding:12px;background:#fff7ed;border-left:3px solid #d97706;'>"
        rich += "<strong>Varování:</strong><ul>" + "".join(
            "<li>{}</li>".format(esc(msg[:1000])) for msg in dict.fromkeys(warnings)
        ) + "</ul></div>"
    plain = "Zálohy a disk:\n" + "\n".join(
        "{}: {}".format(k, v) for k, v in rows
    ) + "\n"
    if warnings:
        plain += "\nVarování:\n" + "\n".join("- {}".format(msg) for msg in dict.fromkeys(warnings)) + "\n"
    return rich, plain

def entries(state, kind, is_check):
    before = {x.get("name"): x for x in objects(state / (kind + "-before.json"))}
    after = {x.get("name"): x for x in objects(state / (kind + "-after.json"))}
    result = []
    for name in sorted(before):
        item = before[name]
        old = str(item.get("version", ""))
        if is_check:
            if item.get("update") == "available" and name != "tc-pef-plugin":
                result.append((kind, name, old, str(item.get("update_version", ""))))
        elif name in after:
            new = str(after[name].get("version", ""))
            if old and new and old != new:
                result.append((kind, name, old, new))
    return result

# WP-CLI emits one 'Updating Language translation for Name Version'
# followed by 'Translation updated successfully.' for each successful pack.
TRANSLATION_START = re.compile(
    r"^Updating\s+['\u2018\u201c](?P<language>.+?)['\u2019\u201d]\s+translation\s+for\s+"
    r"(?P<component>.+?)\s+(?P<version>[0-9][0-9A-Za-z._+-]*?)\.{3}\s*$",
    re.IGNORECASE,
)
TRANSLATION_SECTION = re.compile(r"^=== Translation updates: (core|plugin|theme) ===$")


def updated_translation_entries(state):
    """Return (kind, component, language, release_version) for confirmed updates."""
    kind = "unknown"
    candidate = None
    output = []
    seen = set()
    for raw in file_text(state / "translations.log").splitlines():
        line = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", raw).strip()
        marker = TRANSLATION_SECTION.match(line)
        if marker:
            kind = marker.group(1)
            candidate = None
            continue
        start = TRANSLATION_START.match(line)
        if start:
            candidate = (
                kind,
                start.group("component"),
                start.group("language"),
                start.group("version"),
            )
            continue
        if line.casefold() == "translation updated successfully.":
            if candidate and candidate not in seen:
                output.append(candidate)
                seen.add(candidate)
            candidate = None
        elif line.startswith(("Error:", "Warning:")):
            candidate = None
    return output


def send(subject, plain, rich):
    msg = EmailMessage()
    msg["To"] = ", ".join(TO)
    msg["From"] = SENDER
    msg["Reply-To"] = CONTACT_EMAIL
    msg["Subject"] = subject
    msg.set_content(plain)
    msg.add_alternative(rich, subtype="html")
    subprocess.run(["/usr/sbin/sendmail", "-t", "-oi"], input=msg.as_bytes(), check=True)

def main():
    p = argparse.ArgumentParser()
    for opt in ("updated", "pending", "translations", "sensitive", "rollback", "rollback-failed", "result", "backup-warning"):
        p.add_argument("--" + opt, type=int, default=0)
    for opt in ("mode", "start", "end", "log", "backup", "state"):
        p.add_argument("--" + opt, default="")
    p.add_argument("--mail-test", action="store_true")
    a = p.parse_args()
    state = Path(a.state or "/nonexistent")
    check = a.mode == "--check"
    if a.mail_test:
        title = "Test e-mailových oznámení"
        introduction = "Toto je zkušební e-mail systému automatické správy webu."
        outcome = "TEST"
        rows = []
    elif a.result != 0:
        title = "Údržba webu vyžaduje pozornost"
        if check:
            introduction = "Při kontrole dostupných aktualizací nastala chyba. Žádné změny WordPressu se nespustily."
        elif not a.backup and not a.rollback and not a.rollback_failed:
            introduction = "Úvodní kontrola před aktualizací skončila chybou. Žádné aktualizace se nespustily."
        else:
            introduction = "Během údržby WordPressu byla zjištěna chyba."
        outcome = "CHYBA"
        rows = entries(state, "plugins", False) + entries(state, "themes", False)
    elif check:
        title = "Byly nalezeny dostupné aktualizace"
        introduction = "Pravidelná kontrola zjistila aktualizace. Zatím se nic neinstalovalo."
        outcome = "KONTROLA"
        rows = entries(state, "plugins", True) + entries(state, "themes", True)
    else:
        title = "Aktualizace webu proběhla úspěšně"
        introduction = "Dostupné aktualizace byly nainstalovány. Kontroly webu proběhly úspěšně."
        outcome = "ÚSPĚCH"
        rows = entries(state, "plugins", False) + entries(state, "themes", False)
    if a.backup_warning and not a.result and not a.mail_test:
        title = ("Aktualizace proběhla, ale zálohování vyžaduje pozornost"
                 if a.updated else "Údržba záloh vyžaduje pozornost")
        introduction = "WordPress zůstává funkční. Při správě záloh nastalo varování; podrobnosti níže."
        outcome = "VAROVÁNÍ"
    if not a.mail_test:
        cb = file_text(state / "core-before").strip()
        ca = file_text(state / "core-after").strip()
        core_target = file_text(state / "core-target").strip()
        if check and cb and core_target and cb != core_target:
            rows.insert(0, ("Jádro WordPressu", "WordPress", cb, core_target))
        elif cb and ca and cb != ca:
            rows.insert(0, ("Jádro WordPressu", "WordPress", cb, ca))
        major_core_upgrade = (not check and a.result == 0 and cb and ca and
                              ".".join(cb.split(".")[:2]) !=
                              ".".join(ca.split(".")[:2]))
        if check and a.pending and not rows:
            introduction += " K dispozici mohou být nové překlady nebo aktualizace jádra."
    pretty = {"plugins": "Plugin", "themes": "Šablona", "Jádro WordPressu": "Jádro"}
    tr = "".join(
        '<tr><td style="padding:12px;border-bottom:1px solid #e2e8f0;">{}</td>'
        '<td style="padding:12px;border-bottom:1px solid #e2e8f0;">{}</td>'
        '<td style="padding:12px;border-bottom:1px solid #e2e8f0;">{} → <b>{}</b></td></tr>'.format(
            esc(pretty.get(k, k)), esc(n), esc(old), esc(new)
        ) for k, n, old, new in rows
    )
    changes = ("<h2 style='font-size:17px;margin-top:26px;'>"
               + ("Dostupné aktualizace" if check else "Provedené změny") + "</h2>"
               + "<table style='width:100%;border-collapse:collapse;font-size:14px;'>"
               + "<tr style='background:#f1f5f9;text-align:left;'>"
               + "<th style='padding:12px;'>Typ</th><th style='padding:12px;'>Součást</th>"
               + "<th style='padding:12px;'>Verze</th></tr>" + tr + "</table>") if rows else ""
    # Each successfully updated translation gets its own item, like plugin updates.
    translations = updated_translation_entries(state) if not check and not a.mail_test else []
    if translations:
        translation_labels = {"core": "WordPress", "plugin": "Plugin", "theme": "Šablona"}
        translation_rows = "".join(
            "<tr><td style='padding:12px;border-bottom:1px solid #e2e8f0;'>{}</td>"
            "<td style='padding:12px;border-bottom:1px solid #e2e8f0;'>{}</td>"
            "<td style='padding:12px;border-bottom:1px solid #e2e8f0;'>{}</td>"
            "<td style='padding:12px;border-bottom:1px solid #e2e8f0;'>{}</td></tr>".format(
                esc(translation_labels.get(kind, "Překlad")), esc(component),
                esc(language), esc(version)
            ) for kind, component, language, version in translations
        )
        changes += (
            "<h2 style='font-size:17px;margin-top:26px;'>🌐 Aktualizované překlady</h2>"
            "<table style='width:100%;border-collapse:collapse;font-size:14px;'>"
            "<tr style='background:#f1f5f9;text-align:left;'>"
            "<th style='padding:12px;'>Typ</th><th style='padding:12px;'>Součást</th>"
            "<th style='padding:12px;'>Jazyk</th><th style='padding:12px;'>Verze součásti</th>"
            "</tr>" + translation_rows + "</table>"
        )
    elif a.translations and not check:
        # Never invent names when WP-CLI has not provided identifying lines.
        changes += (
            "<p>🌐 Překlady byly aktualizovány, ale jejich názvy se nepodařilo "
            "získat z výstupu WP-CLI. Podrobnosti jsou v protokolu.</p>"
        )
    if not changes:
        changes = "<p style='color:#64748b;'>Podrobnosti jsou zaznamenány v protokolu na serveru.</p>"
    backup_html, backup_plain = backup_report(state, is_test=a.mail_test)
    changes += backup_html
    notes = ""
    if not a.mail_test and major_core_upgrade:
        notes += ("<p style='background:#fff7ed;padding:14px;border-left:4px solid #d97706;'>"
                  "<strong>Nová řada WordPressu:</strong> Po automatické aktualizaci "
                  "ověřte také editor článků, nahrávání médií, přihlášení včetně 2FA "
                  "a funkčnost důležitých pluginů.</p>")
    if a.sensitive:
        notes += ("<p style='background:#fff7ed;padding:14px;border-left:4px solid #d97706;'>"
                  "<strong>Po aktualizaci Wordfence nebo SoSeRe:</strong> "
                  "ověřte přihlášení včetně 2FA a správné fungování personalizace.</p>")
    if a.result:
        result = ("Obnova ze zálohy proběhla; funkčnost webu je třeba ověřit." if a.rollback else
                  "Rollback se nezdařil – je nutný ruční zásah." if a.rollback_failed else
                  "Aktualizace se nespustily a rollback nebyl potřeba." if check or not a.backup else
                  "Běh skončil chybou. Ověřte stav podle protokolu.")
        notes += "<p style='background:#fef2f2;padding:14px;'>⚠️ <strong>{}</strong></p>".format(esc(result))
        log_lines = [re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", line).strip()
                     for line in file_text(a.log).splitlines() if line.strip()]
        error_lines = [line for line in log_lines if re.search(
            r"\b(ERROR|CRITICAL|CHYBA|failed|failure)\b|unbound variable|command not found|Traceback",
            line, flags=re.I)]
        if error_lines:
            notes += "<p style='color:#b91c1c;'><strong>Příčina:</strong> {}</p>".format(esc(error_lines[-1][:500]))
        elif log_lines:
            notes += "<p style='color:#b91c1c;'><strong>Poslední výpis:</strong> {}</p>".format(esc(log_lines[-1][:500]))
    login = report_login_url(state)
    stamp = a.end or datetime.now().astimezone().isoformat(timespec="minutes")
    meta = "<strong>Web:</strong> {}<br><strong>Dokončeno:</strong> {}".format(esc(HOST), esc(stamp))
    if login:
        meta += ("<br><strong>Přihlášení do administrace:</strong> "
                 "<a href='{}' style='color:#2563eb;text-decoration:underline;'>"
                 "Otevřít přihlašovací stránku WordPressu</a>").format(esc(login))
    if not a.mail_test:
        meta += "<br><strong>Výsledek:</strong> {}<br><strong>Záloha:</strong> {}<br><strong>Log:</strong> {}".format(
            esc(outcome), esc(a.backup or "nevytvářena"), esc(a.log)
        )
    signature_html = (
        "<div style='border-top:1px solid #e2e8f0;margin-top:26px;padding-top:18px;"
        "font-size:13px;color:#475569;line-height:1.7;'>"
        "<strong style='color:#193452;font-size:14px;'>{}</strong><br>"
        "{}<br>{}<br>"
        "E-mail: <a href='mailto:{}' style='color:#2563eb;'>{}</a><br>"
        "Telefon: {} &nbsp;|&nbsp; Mobil: {}"
        "</div>"
    ).format(
        esc(CONTACT_NAME), esc(CONTACT_ROLE), esc(CONTACT_ORG),
        esc(CONTACT_EMAIL), esc(CONTACT_EMAIL),
        esc(CONTACT_OFFICE_PHONE), esc(CONTACT_MOBILE_PHONE)
    )
    accent = "#b91c1c" if a.result else "#b45309" if a.backup_warning else "#2563eb" if check else "#047857"
    rich = """<!doctype html><html lang="cs"><head><meta charset="utf-8"></head>
<body style="margin:0;background:#f3f6fb;font-family:Arial,Helvetica,sans-serif;color:#243044;">
<div style="max-width:670px;margin:30px auto;background:white;border:1px solid #e2e8f0;border-radius:12px;overflow:hidden;">
<div style="background:#193452;color:#fff;padding:28px 32px;">
<div style="font-size:12px;letter-spacing:1px;color:#c6d6e8;">TESTOVACÍ CENTRUM PEF • WORDPRESS</div>
<h1 style="font-size:24px;line-height:1.3;margin:14px 0 0;">{title}</h1></div>
<div style="padding:28px 32px;">
<div style="color:{accent};font-weight:bold;font-size:13px;">● {outcome}</div>
<p style="font-size:16px;line-height:1.6;">{intro}</p>
{changes}{notes}
<div style="border-top:1px solid #e2e8f0;margin-top:26px;padding-top:18px;color:#64748b;font-size:13px;line-height:1.8;">{meta}</div>
{signature}
</div><div style="padding:16px 32px;background:#f1f5f9;color:#64748b;font-size:12px;">
Automatická zpráva správce webu Testovacího centra PEF.</div></div></body></html>""".format(
        title=esc(title), accent=accent, outcome=esc(outcome), intro=esc(introduction),
        changes=changes, notes=notes, meta=meta, signature=signature_html
    )
    plain_rows = "\n".join("{} {}: {} → {}".format(pretty.get(k,k), n, old, new) for k,n,old,new in rows)
    translation_details = "\n".join(
        "Překlad – {}: {} ({}, verze součásti {})".format(
            {"core": "WordPress", "plugin": "plugin", "theme": "šablona"}.get(kind, "součást"),
            component, language, version
        ) for kind, component, language, version in translations
    )
    if a.translations and not translations and not check:
        translation_details = "Překlady byly aktualizovány; názvy jsou dostupné v protokolu."
    plain = "{}\n\n{}\n\n{}\n{}\n\nWeb: {}\nVýsledek: {}\nČas: {}\nZáloha: {}\nProtokol: {}\n".format(
        title, introduction, plain_rows, translation_details, HOST, outcome, stamp,
        a.backup or "nevytvářena", a.log
    )
    if login:
        plain += "\nPřihlášení do administrace WordPressu: {}\n".format(login)
    plain += "\n" + backup_plain
    if a.sensitive:
        plain += "\nOVĚŘIT: přihlášení s 2FA a personalizaci SoSeRe.\n"
    if a.result:
        plain += "\n" + re.sub(r"<[^>]+>", "", notes).replace("&gt;", ">").replace("&lt;", "<") + "\n"
    plain += (
        "\n---\n"
        "{}\n{}\n{}\nE-mail: {}\nTelefon: {}\nMobil: {}\n"
    ).format(
        CONTACT_NAME, CONTACT_ROLE, CONTACT_ORG, CONTACT_EMAIL,
        CONTACT_OFFICE_PHONE, CONTACT_MOBILE_PHONE
    )
    send("[TC WordPress] {} – {}".format(title, HOST), plain, rich)

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("ERROR: Cannot prepare/send mail report: {}".format(exc), file=sys.stderr)
        sys.exit(1)

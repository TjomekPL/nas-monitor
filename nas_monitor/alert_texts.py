"""
nas_monitor.alert_texts
-------------------------
The one place where Python produces human-readable prose: the text of
alert e-mails. Everything the dashboard shows is translated client-side
(nas_monitor/static/i18n/*.js), but an e-mail is written while nobody
has the panel open, so it has to be composed here. The language comes
from the alerts config ("pl"/"en").

Each alert kind has two sentences: what happened (raised) and what
changed back (resolved). Placeholders are filled from the alert's
params; a missing one renders as "?" instead of raising.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

LANGUAGES = ("pl", "en")

# kind -> (raised, resolved) per language.
_KIND_TEXTS: dict[str, dict[str, tuple[str, str]]] = {
    "pl": {
        "raid_degraded": (
            "Macierz {subject} jest zdegradowana (działa {working} z {expected} dysków). Wymień lub dodaj dysk, zanim padnie kolejny.",
            "Macierz {subject} nie jest już zdegradowana.",
        ),
        "raid_inactive": (
            "Macierz {subject} jest nieaktywna - brakuje zbyt wielu dysków, dane są niedostępne.",
            "Macierz {subject} jest znów aktywna.",
        ),
        "raid_rebuild": (
            "Macierz {subject}: rozpoczęła się odbudowa ({percent}%).",
            "Macierz {subject}: odbudowa zakończona.",
        ),
        "raid_resync": (
            "Macierz {subject}: trwa synchronizacja ({percent}%).",
            "Macierz {subject}: synchronizacja zakończona.",
        ),
        "raid_reshape": (
            "Macierz {subject}: trwa zmiana konfiguracji - reshape ({percent}%).",
            "Macierz {subject}: zmiana konfiguracji zakończona.",
        ),
        "raid_mismatch": (
            "Macierz {subject}: ostatni scrub wykrył niespójne bloki ({count}).",
            "Macierz {subject}: brak niespójnych bloków.",
        ),
        "smart_failed": (
            "Dysk {subject} ({model}): SMART zgłasza awarię - zrób kopię danych i wymień dysk.",
            "Dysk {subject} ({model}): SMART nie zgłasza już awarii.",
        ),
        "smart_pending": (
            "Dysk {subject} ({model}): sektory nieczytelne lub oczekujące na naprawę ({count}).",
            "Dysk {subject} ({model}): brak sektorów oczekujących na naprawę.",
        ),
        "smart_realloc": (
            "Dysk {subject} ({model}): przeniesione sektory: {count}.",
            "Dysk {subject} ({model}): brak przeniesionych sektorów.",
        ),
        "smart_wear": (
            "Dysk {subject} ({model}): zużycie SSD {percent}%.",
            "Dysk {subject} ({model}): zużycie SSD poniżej progu.",
        ),
        "smart_temp": (
            "Dysk {subject} ({model}): temperatura {temp}°C.",
            "Dysk {subject} ({model}): temperatura wróciła do normy.",
        ),
        "smart_selftest": (
            "Dysk {subject} ({model}): ostatni test SMART zakończył się błędem.",
            "Dysk {subject} ({model}): ostatni test SMART przeszedł poprawnie.",
        ),
        "space_full": (
            "Wolumen {subject}: zajęte {percent}%, wolne {free}.",
            "Wolumen {subject}: zajętość spadła poniżej progu.",
        ),
        "quota_full": (
            "Udział {subject}: limit miejsca wykorzystany w {percent}% ({used} z {limit}).",
            "Udział {subject}: wykorzystanie limitu spadło poniżej progu.",
        ),
        "service_down": (
            "Usługa {subject} nie działa.",
            "Usługa {subject} znów działa.",
        ),
        "container_crashed": (
            "Kontener {subject} nie działa poprawnie ({status}).",
            "Kontener {subject} znów działa.",
        ),
        "remote_mount_down": (
            "Zdalne montowanie {subject} ({host}) nie jest zamontowane.",
            "Zdalne montowanie {subject} jest znów zamontowane.",
        ),
        "task_failed": (
            "Zadanie {subject} zakończyło się błędem - szczegóły w zakładce Zadania.",
            "Zadanie {subject} znów kończy się poprawnie.",
        ),
        "container_unhealthy": (
            "Kontener {subject} jest niezdrowy ({status}).",
            "Kontener {subject} jest znów zdrowy.",
        ),
        "reboot_required": (
            "System wymaga ponownego uruchomienia (zainstalowano nowsze jądro).",
            "System został uruchomiony ponownie.",
        ),
        "security_updates": (
            "Dostępne aktualizacje bezpieczeństwa: {count}.",
            "Aktualizacje bezpieczeństwa zostały zainstalowane.",
        ),
    },
    "en": {
        "raid_degraded": (
            "Array {subject} is degraded ({working} of {expected} disks working). Replace or re-add a disk before another one fails.",
            "Array {subject} is no longer degraded.",
        ),
        "raid_inactive": (
            "Array {subject} is inactive - too many members are missing, the data is unavailable.",
            "Array {subject} is active again.",
        ),
        "raid_rebuild": (
            "Array {subject}: a rebuild has started ({percent}%).",
            "Array {subject}: rebuild finished.",
        ),
        "raid_resync": (
            "Array {subject}: synchronization in progress ({percent}%).",
            "Array {subject}: synchronization finished.",
        ),
        "raid_reshape": (
            "Array {subject}: reshape in progress ({percent}%).",
            "Array {subject}: reshape finished.",
        ),
        "raid_mismatch": (
            "Array {subject}: the last scrub found inconsistent blocks ({count}).",
            "Array {subject}: no inconsistent blocks.",
        ),
        "smart_failed": (
            "Disk {subject} ({model}): SMART reports a failure - back up the data and replace the disk.",
            "Disk {subject} ({model}): SMART no longer reports a failure.",
        ),
        "smart_pending": (
            "Disk {subject} ({model}): unreadable or pending sectors ({count}).",
            "Disk {subject} ({model}): no pending sectors.",
        ),
        "smart_realloc": (
            "Disk {subject} ({model}): reallocated sectors: {count}.",
            "Disk {subject} ({model}): no reallocated sectors.",
        ),
        "smart_wear": (
            "Disk {subject} ({model}): SSD wear {percent}%.",
            "Disk {subject} ({model}): SSD wear below the threshold.",
        ),
        "smart_temp": (
            "Disk {subject} ({model}): temperature {temp}°C.",
            "Disk {subject} ({model}): temperature back to normal.",
        ),
        "smart_selftest": (
            "Disk {subject} ({model}): the last SMART self-test failed.",
            "Disk {subject} ({model}): the last SMART self-test passed.",
        ),
        "space_full": (
            "Volume {subject}: {percent}% used, {free} free.",
            "Volume {subject}: usage dropped below the threshold.",
        ),
        "quota_full": (
            "Share {subject}: {percent}% of its space limit used ({used} of {limit}).",
            "Share {subject}: limit usage dropped below the threshold.",
        ),
        "service_down": (
            "Service {subject} is not running.",
            "Service {subject} is running again.",
        ),
        "container_crashed": (
            "Container {subject} is not running properly ({status}).",
            "Container {subject} is running again.",
        ),
        "remote_mount_down": (
            "Remote mount {subject} ({host}) is not mounted.",
            "Remote mount {subject} is mounted again.",
        ),
        "task_failed": (
            "Task {subject} failed - see the Tasks tab for details.",
            "Task {subject} is succeeding again.",
        ),
        "container_unhealthy": (
            "Container {subject} is unhealthy ({status}).",
            "Container {subject} is healthy again.",
        ),
        "reboot_required": (
            "The system needs a restart (a newer kernel is installed).",
            "The system has been restarted.",
        ),
        "security_updates": (
            "Security updates available: {count}.",
            "Security updates have been installed.",
        ),
    },
}

_LABELS = {
    "pl": {
        "critical": "KRYTYCZNY",
        "warning": "OSTRZEŻENIE",
        "info": "INFO",
        "resolved": "OK",
        "reminder": "PRZYPOMNIENIE",
    },
    "en": {
        "critical": "CRITICAL",
        "warning": "WARNING",
        "info": "INFO",
        "resolved": "OK",
        "reminder": "REMINDER",
    },
}

_MISC = {
    "pl": {
        "subject_many": "[{host}] Alerty NAS: {count}",
        "header": "Host: {host}\nCzas: {time}\n",
        "footer": "Szczegóły i wyciszanie: panel nas-monitor, zakładka Alerty.",
        "test_subject": "[{host}] Test powiadomień NAS",
        "test_body": "To jest wiadomość testowa z panelu nas-monitor.\nJeśli ją czytasz, wysyłanie alertów e-mailem działa.\n\nHost: {host}\nCzas: {time}",
        "test_body_push": "To jest wiadomość testowa z panelu nas-monitor.\nJeśli ją widzisz na telefonie, powiadomienia push działają.\n\nHost: {host}\nCzas: {time}",
    },
    "en": {
        "subject_many": "[{host}] NAS alerts: {count}",
        "header": "Host: {host}\nTime: {time}\n",
        "footer": "Details and muting: nas-monitor panel, Alerts tab.",
        "test_subject": "[{host}] NAS notification test",
        "test_body": "This is a test message from the nas-monitor panel.\nIf you can read it, e-mail alerts are working.\n\nHost: {host}\nTime: {time}",
        "test_body_push": "This is a test message from the nas-monitor panel.\nIf you can see it on your phone, push notifications are working.\n\nHost: {host}\nTime: {time}",
    },
}


class _Safe(dict):
    def __missing__(self, key: str) -> str:
        return "?"


def human_size(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if number < 1024 or unit == "PiB":
            return f"{int(number)} B" if unit == "B" else f"{number:.1f} {unit}"
        number /= 1024
    return "?"


def _lang(lang: str) -> str:
    return lang if lang in LANGUAGES else "pl"


def _values(subject: str, params: dict[str, Any]) -> _Safe:
    values = _Safe({"subject": subject or "?"})
    for key, val in (params or {}).items():
        values[key] = "?" if val is None else val
    for src, dst in (("free_bytes", "free"), ("used_bytes", "used"), ("limit_bytes", "limit")):
        if src in (params or {}):
            values[dst] = human_size(params[src])
    return values


def describe(lang: str, kind: str, subject: str, params: dict[str, Any], resolved: bool = False) -> str:
    texts = _KIND_TEXTS[_lang(lang)].get(kind)
    if texts is None:
        return f"{kind} {subject}".strip()
    return texts[1 if resolved else 0].format_map(_values(subject, params))


def label(lang: str, event: str, severity: str) -> str:
    labels = _LABELS[_lang(lang)]
    if event == "resolved":
        return labels["resolved"]
    if event == "reminder":
        return labels["reminder"]
    return labels.get(severity, labels["info"])


def _stamp(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().strftime("%Y-%m-%d %H:%M")


def entry_line(lang: str, entry: dict[str, Any]) -> str:
    resolved = entry.get("event") == "resolved"
    text = describe(lang, entry.get("kind", ""), entry.get("subject", ""), entry.get("params") or {}, resolved)
    tag = label(lang, entry.get("event", "raised"), entry.get("severity", "warning"))
    return f"[{tag}] {text}"


def render_digest(lang: str, host: str, entries: list[dict[str, Any]], now: float) -> tuple[str, str]:
    """(subject, body) for one e-mail covering every pending entry."""
    lang = _lang(lang)
    misc = _MISC[lang]
    lines = [entry_line(lang, e) for e in entries]
    if len(entries) == 1:
        subject = f"[{host}] {lines[0]}"
    else:
        subject = misc["subject_many"].format(host=host, count=len(entries))
    subject = subject.replace("\r", " ").replace("\n", " ")[:200]
    body_lines = [misc["header"].format(host=host, time=_stamp(now))]
    for entry, line in zip(entries, lines):
        body_lines.append(f"{line}\n    ({_stamp(entry.get('at', now))})")
    body_lines.append("")
    body_lines.append(misc["footer"])
    return subject, "\n".join(body_lines)


def render_test(lang: str, host: str, now: float, channel: str = "email") -> tuple[str, str]:
    misc = _MISC[_lang(lang)]
    body_key = "test_body_push" if channel == "push" else "test_body"
    return misc["test_subject"].format(host=host), misc[body_key].format(host=host, time=_stamp(now))

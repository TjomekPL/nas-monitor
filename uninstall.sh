#!/usr/bin/env bash
# Usuwa nas-monitor z tego serwera. Uruchom:
#   sudo /opt/nas-monitor/uninstall.sh          (pyta o każdą decyzję)
#   sudo /opt/nas-monitor/uninstall.sh --yes    (bez pytań: zostawia konfigurację i pakiety)
#
# NIE rusza: macierzy RAID, dysków i ich zawartości, udziałów Samby
# (/etc/samba), kont użytkowników i grup, wpisów w /etc/fstab (także bloku
# zdalnych dysków - ma nofail, więc niczego nie blokuje), plików
# w /srv. Usuwa tylko to, co zainstalował install.sh:
#   - usługę systemd nas-monitor oraz timery zadań (nas-monitor-task-*)
#   - /opt/nas-monitor
#   - konfigurację nginx (strona nas-monitor) i fail2ban (jail + filtr)
#   - logi w /var/log/nas-monitor
# Osobno, na pytanie (domyślnie NIE):
#   - /etc/nas-monitor (konto admina, certyfikat TLS, log operacji, układ kart)
#   - pakiety zainstalowane przez install.sh
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Uruchom jako root: sudo ./uninstall.sh" >&2
  exit 1
fi

APP_DIR="/opt/nas-monitor"
STATE_DIR="/etc/nas-monitor"
LOG_DIR="/var/log/nas-monitor"

# Skrypt zwykle leży w ${APP_DIR}, które za chwilę usuwamy - bash czyta
# skrypt w trakcie wykonywania, więc najpierw przenosimy się do kopii.
SELF="$(readlink -f "$0")"
if [[ -z "${NAS_UNINSTALL_REEXEC:-}" && "$SELF" == "${APP_DIR}/"* ]]; then
  TMP_SELF="$(mktemp /tmp/nas-monitor-uninstall.XXXXXX)"
  cp "$SELF" "$TMP_SELF"
  NAS_UNINSTALL_REEXEC=1 NAS_UNINSTALL_TMP="$TMP_SELF" exec bash "$TMP_SELF" "$@"
fi
if [[ -n "${NAS_UNINSTALL_TMP:-}" ]]; then
  trap 'rm -f "$NAS_UNINSTALL_TMP"' EXIT
fi

ASSUME_YES=0
for arg in "$@"; do
  case "$arg" in
    --yes|-y) ASSUME_YES=1 ;;
    -h|--help) sed -n '2,18p' "$SELF" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Nieznana opcja: $arg (dostępne: --yes, --help)" >&2; exit 1 ;;
  esac
done

# ask "pytanie" -> 0 (tak) / 1 (nie); domyślnie NIE, a z --yes zawsze NIE.
ask() {
  [[ "$ASSUME_YES" -eq 1 ]] && return 1
  local answer
  read -rp "$1 [t/N]: " answer
  [[ "$answer" =~ ^[tTyY]$ ]]
}

echo "==> To usunie panel nas-monitor z tego serwera."
echo "    Macierze, dyski, dane, udziały Samby, konta i /etc/fstab zostają nietknięte."
if [[ "$ASSUME_YES" -eq 0 ]]; then
  read -rp "Kontynuować? [t/N]: " go
  [[ "$go" =~ ^[tTyY]$ ]] || { echo "Przerwano."; exit 0; }
fi

echo "==> Zatrzymywanie i usuwanie usługi systemd..."
systemctl disable --now nas-monitor >/dev/null 2>&1 || true
rm -f /etc/systemd/system/nas-monitor.service
# timery i usługi zaplanowanych zadań (zakładka Zadania)
for unit in /etc/systemd/system/nas-monitor-task-*.timer /etc/systemd/system/nas-monitor-task-*.service; do
  [[ -e "$unit" ]] || continue
  systemctl disable --now "$(basename "$unit")" >/dev/null 2>&1 || true
  rm -f "$unit"
done
rm -f /run/nas-monitor-task-*.lock
systemctl daemon-reload
systemctl reset-failed nas-monitor >/dev/null 2>&1 || true

echo "==> Usuwanie konfiguracji nginx..."
if [[ -e /etc/nginx/sites-available/nas-monitor || -L /etc/nginx/sites-enabled/nas-monitor ]]; then
  rm -f /etc/nginx/sites-enabled/nas-monitor /etc/nginx/sites-available/nas-monitor
  # install.sh usunął domyślną stronę nginx - przywracamy ją, jeśli nic
  # innego nie jest już włączone (inaczej nginx zostałby bez żadnego vhosta).
  if [[ -e /etc/nginx/sites-available/default ]] && [[ -z "$(ls -A /etc/nginx/sites-enabled 2>/dev/null)" ]]; then
    ln -s /etc/nginx/sites-available/default /etc/nginx/sites-enabled/default
  fi
  if command -v nginx >/dev/null 2>&1 && systemctl is-active --quiet nginx; then
    if nginx -t >/dev/null 2>&1; then
      systemctl reload nginx || echo "OSTRZEŻENIE: nie udało się przeładować nginx." >&2
    else
      echo "OSTRZEŻENIE: konfiguracja nginx jest nieprawidłowa po usunięciu strony - sprawdź 'sudo nginx -t'." >&2
    fi
  fi
fi

echo "==> Usuwanie konfiguracji fail2ban (jail + filtr)..."
# Jail wskazuje na plik logu, który za chwilę znika - zostawiony, zepsułby
# start CAŁEGO fail2ban (też jail-a SSH), więc usuwamy go PRZED logami.
JAIL_REMOVED=0
for f in /etc/fail2ban/jail.d/nas-monitor.conf /etc/fail2ban/filter.d/nas-monitor.conf; do
  if [[ -e "$f" ]]; then rm -f "$f"; JAIL_REMOVED=1; fi
done
if [[ "$JAIL_REMOVED" -eq 1 ]] && systemctl is-active --quiet fail2ban; then
  systemctl restart fail2ban || echo "OSTRZEŻENIE: fail2ban nie wystartował - sprawdź 'sudo systemctl status fail2ban'." >&2
fi

echo "==> Usuwanie ${APP_DIR} i logów..."
rm -rf "${APP_DIR}" "${LOG_DIR}" /var/lib/nas-monitor
rm -f /tmp/nas-monitor-nginx-test.log

if [[ -d "$STATE_DIR" ]]; then
  echo ""
  echo "Konfiguracja panelu (${STATE_DIR}): konto administratora, certyfikat TLS, log operacji, układ kart."
  echo "Zostawiona, ponowna instalacja podejmie ją od razu (bez pytania o hasło admina)."
  if ask "Usunąć też ${STATE_DIR}?"; then
    rm -rf "$STATE_DIR"
    echo "    usunięto."
  else
    echo "    zostawiono."
  fi
fi

echo ""
echo "Pakiety zainstalowane przez install.sh. Usunięcie pakietu NIE kasuje danych,"
echo "ale może wyłączyć usługi, na których coś jeszcze polega."
echo ""
echo "  [warstwa WWW]  nginx fail2ban sshpass avahi-daemon"
echo "      (fail2ban może chronić też SSH, nginx/avahi mogą służyć czemuś innemu)"
if ask "Usunąć te pakiety (apt-get purge)?"; then
  apt-get purge -y nginx fail2ban sshpass avahi-daemon || echo "OSTRZEŻENIE: nie wszystkie pakiety dało się usunąć." >&2
fi
echo ""
echo "  [dyski i udziały]  mdadm samba smartmontools parted xfsprogs btrfs-progs exfatprogs"
echo "      UWAGA: bez mdadm macierze RAID nie złożą się same po restarcie,"
echo "      bez samby przestaną działać udziały sieciowe (nawet utworzone ręcznie)."
if ask "Usunąć też te pakiety?"; then
  apt-get purge -y mdadm samba smartmontools parted xfsprogs btrfs-progs exfatprogs || echo "OSTRZEŻENIE: nie wszystkie pakiety dało się usunąć." >&2
fi
echo "  (git, python3-venv, acl, openssl, openssh-client zostają - są powszechnie używane.)"

echo ""
echo "==> Gotowe. nas-monitor został usunięty."
echo "    Zostało nietknięte: macierze i dyski, /srv, udziały Samby, konta i grupy, /etc/fstab."
echo "    Wpisy w /etc/fstab, /etc/mdadm/mdadm.conf i konta utworzone z panelu można usunąć ręcznie."

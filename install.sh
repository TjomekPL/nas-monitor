#!/usr/bin/env bash
# Instaluje nas-monitor jako usługę systemd. Uruchom z katalogu repo:
#   sudo ./install.sh          - instalacja / aktualizacja (pomija kroki bez zmian)
#   sudo ./install.sh --full   - wymusza wszystkie kroki (apt, pip, nginx, fail2ban...)
#
# Skrypt jest idempotentny i przyrostowy: ciężkie kroki (apt, pip, restart
# nginx/fail2ban/accounts-daemon, daemon-reload) wykonują się tylko wtedy, gdy
# zmieniło się ich wejście albo czegoś brakuje. Brak śladu poprzedniego przebiegu
# zawsze oznacza "wykonaj krok" - w najgorszym razie jest tak, jak przed
# wprowadzeniem tego mechanizmu. Restart samej usługi nas-monitor wykonuje się
# ZAWSZE (szablony i kod są cache'owane przez gunicorn).
set -euo pipefail

FULL=0
for arg in "$@"; do
  case "$arg" in
    --full) FULL=1 ;;
    *) echo "Nieznana opcja: $arg (dostępna: --full)" >&2; exit 2 ;;
  esac
done

# NAS_MONITOR_INSTALL_ROOT: wyłącznie dla testów (ścieżki względem atrapy katalogu
# głównego, bez wymogu roota). Na prawdziwym systemie zawsze puste.
R="${NAS_MONITOR_INSTALL_ROOT:-}"

if [[ $EUID -ne 0 && -z "$R" ]]; then
  echo "Uruchom jako root: sudo ./install.sh" >&2
  exit 1
fi

APP_DIR="${R}/opt/nas-monitor"
REPO_URL="https://github.com/TjomekPL/nas-monitor.git"
# Poza ${APP_DIR}: przy ponownym klonowaniu katalog aplikacji jest kasowany.
STAMP_DIR="${R}/var/lib/nas-monitor/install-stamps"

fingerprint() { sha256sum | cut -d' ' -f1; }
stamp_matches() {  # nazwa odcisk
  [[ "$FULL" -eq 0 && -f "${STAMP_DIR}/$1" && "$(cat "${STAMP_DIR}/$1")" == "$2" ]]
}
stamp_write() {  # nazwa odcisk
  mkdir -p "${STAMP_DIR}" && printf '%s\n' "$2" > "${STAMP_DIR}/$1"
}
packages_installed() {
  local pkg
  for pkg in "$@"; do
    dpkg-query -W -f='${db:Status-Abbrev}' "$pkg" 2>/dev/null | grep -q '^ii' || return 1
  done
}
# Plik docelowy identyczny z nowo wygenerowanym (i nie wymuszono --full)?
same_file() {  # nowy_plik istniejacy_plik
  [[ "$FULL" -eq 0 && -f "$2" ]] && cmp -s "$1" "$2"
}
SKIPPED=()

APT_PACKAGES="smartmontools mdadm samba sshpass openssh-client python3-venv acl git parted xfsprogs btrfs-progs exfatprogs quota avahi-daemon nginx fail2ban openssl cifs-utils nfs-common sshfs smbclient"
APT_FINGERPRINT=$(printf '%s' "$APT_PACKAGES" | fingerprint)
# shellcheck disable=SC2086
if stamp_matches apt "$APT_FINGERPRINT" && packages_installed $APT_PACKAGES; then
  echo "==> Pakiety systemowe bez zmian - pomijam apt."
  SKIPPED+=("apt")
else
  echo "==> Instalowanie pakietów systemowych (smartmontools, mdadm, samba, sshpass, python3-venv, git, parted, xfsprogs, btrfs-progs, exfatprogs, avahi, nginx, fail2ban, cifs-utils, nfs-common, sshfs, smbclient)..."
  apt-get update -qq
  apt-get install -y $APT_PACKAGES
  stamp_write apt "$APT_FINGERPRINT"
fi

# avahi-daemon: widoczność w sieci pod nazwą hosta (<hostname>.local) przez mDNS.
# apt zwykle sam go włącza; jawne enable na wypadek zmiany tego domyślnego zachowania.
systemctl enable --now avahi-daemon >/dev/null 2>&1 || true

# ${APP_DIR} is now a real git checkout, not a plain file copy - that's
# what lets the "Zainstaluj aktualizację" button in the dashboard later
# do a plain `git fetch` + `git reset --hard` instead of re-downloading
# the whole project. An install from before this existed left ${APP_DIR}
# as a directory with no .git in it; that one-time case is handled below
# by just re-cloning fresh (nothing under ${APP_DIR} is ever real state -
# credentials/session data live in /etc/nas-monitor, untouched by this).
if [[ -d "${APP_DIR}/.git" ]]; then
  echo "==> ${APP_DIR} już jest repozytorium git - pobieram najnowszą wersję..."
  git -C "${APP_DIR}" fetch --tags --quiet origin
  git -C "${APP_DIR}" reset --hard --quiet origin/main
else
  echo "==> Klonowanie repozytorium do ${APP_DIR}..."
  rm -rf "${APP_DIR}"
  git clone --quiet "${REPO_URL}" "${APP_DIR}"
fi

PIP_FINGERPRINT=$( { cat "${APP_DIR}/requirements.txt"; python3 -V 2>&1; } | fingerprint)
if stamp_matches pip "$PIP_FINGERPRINT" && [[ -x "${APP_DIR}/venv/bin/pip" ]]; then
  echo "==> Zależności Python bez zmian - pomijam pip."
  SKIPPED+=("pip")
else
  echo "==> Tworzenie virtualenv i instalacja zależności Python..."
  [[ -x "${APP_DIR}/venv/bin/python" ]] || python3 -m venv "${APP_DIR}/venv"
  "${APP_DIR}/venv/bin/pip" install -q -r "${APP_DIR}/requirements.txt"
  stamp_write pip "$PIP_FINGERPRINT"
fi

# self-signed TLS cert - generated once, then reused on every future
# install.sh run (regenerating it on each update would mean re-accepting
# the browser warning every single release, for no real benefit).
TLS_DIR="${R}/etc/nas-monitor/tls"
CERT_FILE="${TLS_DIR}/nas-monitor.crt"
KEY_FILE="${TLS_DIR}/nas-monitor.key"
HTTPS_OK=0

mkdir -p "${TLS_DIR}"
chmod 700 "${TLS_DIR}"

if [[ ! -f "$CERT_FILE" || ! -f "$KEY_FILE" ]]; then
  echo "==> Generowanie certyfikatu self-signed..."
  HOST_CN=$(hostname)
  HOST_IP=$(hostname -I | awk '{print $1}')
  openssl req -x509 -nodes -newkey rsa:2048 -days 3650 \
    -keyout "$KEY_FILE" -out "$CERT_FILE" \
    -subj "/CN=${HOST_CN}" \
    -addext "subjectAltName=DNS:${HOST_CN},IP:${HOST_IP}" \
    2>/dev/null || true
fi
chmod 600 "$KEY_FILE" 2>/dev/null || true
chmod 644 "$CERT_FILE" 2>/dev/null || true

# Everything below is deliberately non-fatal (no bare failing command
# outside an `if`) - a broken nginx config or a cert that failed to
# generate must never abort the whole install and leave the dashboard
# itself not installed. Worst case, HTTPS_OK stays 0 and the service
# falls back to plain HTTP on 0.0.0.0:8420, same as before this feature
# existed - see the __BIND_ADDR__ substitution further down.
if [[ -f "$CERT_FILE" && -f "$KEY_FILE" ]]; then
  NGINX_SITE="${R}/etc/nginx/sites-available/nas-monitor"
  NGINX_LINK="${R}/etc/nginx/sites-enabled/nas-monitor"
  NGINX_NEW=$(mktemp)
  sed -e "s#__CERT_PATH__#${CERT_FILE}#" -e "s#__KEY_PATH__#${KEY_FILE}#" \
    "${APP_DIR}/nginx/nas-monitor.conf" > "$NGINX_NEW"
  if same_file "$NGINX_NEW" "$NGINX_SITE" && [[ -L "$NGINX_LINK" && ! -e "${R}/etc/nginx/sites-enabled/default" ]] \
     && systemctl is-active --quiet nginx; then
    echo "==> Konfiguracja nginx bez zmian - pomijam restart."
    SKIPPED+=("nginx")
    HTTPS_OK=1
  else
    echo "==> Konfiguracja nginx (reverse proxy + TLS)..."
    mkdir -p "${R}/etc/nginx/sites-available" "${R}/etc/nginx/sites-enabled"
    cp "$NGINX_NEW" "$NGINX_SITE"
    ln -sf "$NGINX_SITE" "$NGINX_LINK"
    rm -f "${R}/etc/nginx/sites-enabled/default"

    if nginx -t 2>/tmp/nas-monitor-nginx-test.log; then
      systemctl enable nginx >/dev/null 2>&1 || true
      if systemctl restart nginx; then
        HTTPS_OK=1
      else
        echo "OSTRZEŻENIE: nginx nie wystartował - zostaję na zwykłym HTTP na porcie 8420." >&2
      fi
    else
      echo "OSTRZEŻENIE: nieprawidłowa konfiguracja nginx - zostaję na zwykłym HTTP na porcie 8420:" >&2
      cat /tmp/nas-monitor-nginx-test.log >&2
    fi
  fi
  rm -f "$NGINX_NEW"
else
  echo "OSTRZEŻENIE: nie udało się wygenerować certyfikatu TLS - zostaję na zwykłym HTTP na porcie 8420." >&2
fi

echo "==> Konfiguracja fail2ban..."
mkdir -p "${R}/var/log/nas-monitor"
# The jail below points at auth.log, but nothing has necessarily
# written to it yet - nas_monitor.auth only creates the file lazily,
# on the very first failed login attempt (RotatingFileHandler doesn't
# touch it just by being configured). A real report: on a fresh
# install, or after a manual reinstall that wiped /var/log/nas-monitor,
# that file genuinely doesn't exist yet - fail2ban validates logpath
# at its OWN startup and refuses to start the ENTIRE service (not just
# this one jail) with "Have not found any log file for nas-monitor
# jail", taking every other jail (including SSH's) down with it until
# fixed by hand. touch here guarantees the file exists (even empty)
# before fail2ban ever looks for it.
touch "${R}/var/log/nas-monitor/auth.log"
F2B_FILTER="${R}/etc/fail2ban/filter.d/nas-monitor.conf"
F2B_JAIL="${R}/etc/fail2ban/jail.d/nas-monitor.conf"
if same_file "${APP_DIR}/fail2ban/nas-monitor.filter.conf" "$F2B_FILTER" \
   && same_file "${APP_DIR}/fail2ban/nas-monitor.jail.conf" "$F2B_JAIL" \
   && systemctl is-active --quiet fail2ban; then
  echo "    fail2ban: konfiguracja bez zmian - pomijam restart."
  SKIPPED+=("fail2ban")
else
  mkdir -p "${R}/etc/fail2ban/filter.d" "${R}/etc/fail2ban/jail.d"
  cp "${APP_DIR}/fail2ban/nas-monitor.filter.conf" "$F2B_FILTER"
  cp "${APP_DIR}/fail2ban/nas-monitor.jail.conf" "$F2B_JAIL"
  systemctl enable fail2ban >/dev/null 2>&1 || true
  systemctl restart fail2ban || echo "OSTRZEŻENIE: fail2ban nie wystartował - sprawdź 'sudo systemctl status fail2ban'." >&2
fi

if [[ "$HTTPS_OK" -eq 1 ]]; then
  BIND_ADDR="127.0.0.1"
else
  BIND_ADDR="0.0.0.0"
fi

STATE_DIR="${R}/etc/nas-monitor"
CREDENTIALS_FILE="${STATE_DIR}/auth-credentials.json"

if [[ -f "$CREDENTIALS_FILE" ]]; then
  echo "==> Konto administratora już skonfigurowane - pomijam (użyj panelu konta w dashboardzie, żeby zmienić hasło)."
  ADMIN_USERNAME=""
else
  if [[ -t 1 ]] && command -v tput >/dev/null 2>&1; then
    BOLD=$(tput bold); CYAN=$(tput setaf 6); RESET=$(tput sgr0)
  else
    BOLD=""; CYAN=""; RESET=""
  fi
  echo ""
  echo "${BOLD}${CYAN}============================================================${RESET}"
  echo "${BOLD}${CYAN}  KONFIGURACJA KONTA ADMINISTRATORA${RESET}"
  echo "${CYAN}  (logowanie do dashboardu - osobne od kont systemowych/SMB)${RESET}"
  echo "${BOLD}${CYAN}============================================================${RESET}"
  echo ""
  read -rp "Nazwa użytkownika [admin]: " ADMIN_USERNAME
  ADMIN_USERNAME="${ADMIN_USERNAME:-admin}"

  while true; do
    read -rsp "Hasło (min. 10 znaków, litera i cyfra): " ADMIN_PASSWORD
    echo ""
    read -rsp "Powtórz hasło: " ADMIN_PASSWORD_CONFIRM
    echo ""

    if [[ "$ADMIN_PASSWORD" != "$ADMIN_PASSWORD_CONFIRM" ]]; then
      echo "Hasła nie są takie same, spróbuj ponownie."
      continue
    fi
    if [[ ${#ADMIN_PASSWORD} -lt 10 ]]; then
      echo "Hasło musi mieć co najmniej 10 znaków."
      continue
    fi
    if ! [[ "$ADMIN_PASSWORD" =~ [A-Za-z] ]]; then
      echo "Hasło musi zawierać przynajmniej jedną literę."
      continue
    fi
    if ! [[ "$ADMIN_PASSWORD" =~ [0-9] ]]; then
      echo "Hasło musi zawierać przynajmniej jedną cyfrę."
      continue
    fi
    break
  done

  printf '%s\n%s\n' "$ADMIN_USERNAME" "$ADMIN_PASSWORD" | (cd "${APP_DIR}" && "${APP_DIR}/venv/bin/python3" -m nas_monitor.setup_admin)
  unset ADMIN_PASSWORD ADMIN_PASSWORD_CONFIRM
fi

echo "==> Ukrywanie kont SMB-only z graficznego ekranu logowania (AccountsService)..."
# nas_monitor.users.create_user() already does this for every NEW
# account going forward - this is the one-time backfill for accounts
# created by an earlier version of the tool, before this existed. Safe
# to re-run every install.sh - a marker that's already there is just
# overwritten with the same content.
ACCOUNTS_DIR="${R}/var/lib/AccountsService/users"
ACCOUNTS_CHANGED=0
mkdir -p "$ACCOUNTS_DIR"
if getent group smb_users >/dev/null 2>&1; then
  for u in $(getent group smb_users | cut -d: -f4 | tr ',' ' '); do
    if [[ -n "$u" ]]; then
      marker="${ACCOUNTS_DIR}/${u}"
      desired=$(printf '[User]\nSystemAccount=true\n')
      # Zapis i późniejszy restart tylko gdy znacznika brakuje albo się różni.
      if [[ "$FULL" -ne 0 || ! -f "$marker" || "$(cat "$marker")" != "$desired" ]]; then
        printf '[User]\nSystemAccount=true\n' > "$marker"
        ACCOUNTS_CHANGED=1
      fi
    fi
  done
fi
# accounts-daemon caches its user list in memory - writing the marker
# files above does nothing visible on the actual login screen until it
# re-reads them, which only happens on its own restart (not just a
# screen lock, and not automatically on file change). Best-effort:
# a headless install has no display manager and thus no reason for
# this service to even be installed, so a missing/inactive
# accounts-daemon here is fine, not an error.
if [[ "$ACCOUNTS_CHANGED" -eq 1 ]]; then
  systemctl restart accounts-daemon 2>/dev/null || true
else
  SKIPPED+=("accounts-daemon")
fi

echo "==> Instalacja usługi systemd..."
UNIT_PATH="${R}/etc/systemd/system/nas-monitor.service"
UNIT_NEW=$(mktemp)
sed "s#__BIND_ADDR__#${BIND_ADDR}#" "${APP_DIR}/nas-monitor.service" > "$UNIT_NEW"
if same_file "$UNIT_NEW" "$UNIT_PATH"; then
  SKIPPED+=("daemon-reload")
else
  mkdir -p "$(dirname "$UNIT_PATH")"
  cp "$UNIT_NEW" "$UNIT_PATH"
  systemctl daemon-reload
fi
rm -f "$UNIT_NEW"
systemctl enable nas-monitor
# restart (not "enable --now") so re-running this script on an already
# running service actually picks up new code - "--now" is a no-op start
# if the unit is already active, which silently left old code loaded
# after copying new files in place.
systemctl restart nas-monitor

if [[ ${#SKIPPED[@]} -gt 0 ]]; then
  echo "==> Pominięto (bez zmian): ${SKIPPED[*]}. Pełny przebieg: sudo ./install.sh --full"
fi

IP=$(hostname -I | awk '{print $1}')
if [[ "$HTTPS_OK" -eq 1 ]]; then
  echo "==> Gotowe. Dashboard: https://${IP}"
  echo "    Certyfikat jest self-signed - przeglądarka pokaże ostrzeżenie przy"
  echo "    pierwszym wejściu, zaakceptuj je raz (\"Zaawansowane\" -> \"Przejdź dalej\")."
else
  echo "==> Gotowe. Dashboard: http://${IP}:8420"
fi
if [[ -n "$ADMIN_USERNAME" ]]; then
  echo "    Konto administratora: ${ADMIN_USERNAME}"
fi

if ! systemctl is-active --quiet NetworkManager && [[ ! -s /etc/network/interfaces ]]; then
  echo ""
  echo "Uwaga: na tym hoście nie wykryto ani NetworkManagera, ani ifupdown"
  echo "(/etc/network/interfaces)."
  echo "Reszta nas-monitor działa normalnie (dyski, użytkownicy, udziały,"
  echo "klucze SSH, podgląd sieci) - ale EDYCJA ustawień sieciowych"
  echo "(IP/brama/DNS) w zakładce Sieć jest dostępna tylko z jednym z nich."
fi

echo ""
echo "Odinstalowanie: sudo ${APP_DIR}/uninstall.sh"
echo "Kopia zapasowa konfiguracji: panel -> konto administratora -> Pobierz kopię."

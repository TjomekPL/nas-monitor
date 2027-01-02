# nas-monitor

> ⚠️ **Nie jest to gruntownie przetestowana aplikacja produkcyjna.** Projekt
> jest w ciągłej, aktywnej budowie - funkcje bywają dodawane i przerabiane
> z sesji na sesję, część ścieżek (zwłaszcza rzadziej używane poziomy RAID,
> nietypowe konfiguracje dysków) jest sprawdzona tylko testami jednostkowymi
> na przykładowych danych, nie na realnym sprzęcie w każdej możliwej
> kombinacji. Właściciel projektu nie jest programistą - cały kod piszę ja
> (Claude, asystent AI od Anthropicu); on odpowiada za zgłaszanie niedoróbek,
> testowanie na żywym sprzęcie i wymyślanie funkcjonalności. Rób kopie
> zapasowe ważnych danych przed testowaniem operacji dyskowych/RAID i nie
> traktuj tego jako gotowego, w pełni dojrzałego produktu.

Samodzielny web dashboard do zarządzania serwerem plików na Debianie - dyski,
macierze RAID (mdadm), użytkownicy i grupy systemowe, udziały Samby, klucze
SSH, sieć oraz aktualizacje - wszystko z jednego miejsca, bez konieczności
wchodzenia po SSH do codziennych zadań. Pomyślany jako lżejsza, bardziej
przejrzysta alternatywa dla OpenMediaVault: pełne CRUD dla każdego zasobu od
razu (nie tylko podgląd), jawne, świadome decyzje o uprawnieniach (domyślnie
brak dostępu, nie domyślnie otwarte, jak w OMV), i kod, który mówi wprost co
i dlaczego robi zamiast ukrywać logikę za warstwami abstrakcji.

Działa na dowolnym hoście Debian z bezpośrednim dostępem do dysków (bare
metal, VM z passthrough) - mdadm i smartctl nie mają dostępu do surowych
urządzeń blokowych z poziomu unprivileged LXC, więc to narzędzie nie nadaje
się do kontenera bez takiego dostępu.

## Funkcje

**Dyski i macierze RAID**
- Podgląd każdego dysku (S.M.A.R.T., temperatura, stan zdrowia) i każdej
  macierzy mdadm, z paskiem zajętości miejsca.
- Pełne zarządzanie dyskami: formatowanie, czyszczenie (wipe), montowanie,
  odmontowywanie - niezależnie od tego, czy dysk jest aktualnie w użyciu.
- Tworzenie macierzy RAID (0/1/4/5/6/10) z wybranych wolnych dysków -
  **oraz z innych, już istniejących wolnych macierzy** (zagnieżdżony RAID,
  np. RAID1 nad dwoma RAID0 - prawdziwy "RAID 1+0"). Macierz zagnieżdżona
  wewnątrz innej pokazuje się poprawnie wcięta pod swoją macierzą nadrzędną,
  nie jako osobny, mylący wpis.
- Odłączanie pojedynczego dysku od macierzy i naprawa (dodanie zastępczego
  dysku, automatyczny rebuild) - tylko dla poziomów, które faktycznie na to
  pozwalają (RAID1/4/5/6/10). RAID0 i linear nie mają redundancji, więc
  mdadm i tak nigdy by tego nie wykonał - te akcje są tam świadomie
  ukryte zamiast prowadzić donikąd.
- Pełne usuwanie macierzy (`mdadm --stop` + wyczyszczenie superbloków
  wszystkich dysków) - dyski wracają jako czyste, gotowe do ponownego użycia.
- Kolejność sekcji (karty macierzy / tabela zarządzania dyskami) można
  przeciągać względem siebie - zapamiętywane trwale.
- JBOD/linear świadomie nieoferowany do tworzenia (zero redundancji, myląco
  "częściowo bezpieczny" - realnie równie ryzykowny co RAID0). Wykrywanie
  istniejącego JBOD (np. odziedziczonego z innego systemu) działa normalnie.

**Użytkownicy i grupy**
- Pełne CRUD dla kont systemowych + dostępu SMB (osobne hasła, świadomie
  rozdzielone - konto systemowe i dostęp do udziałów sieciowych to dwie
  różne rzeczy). Nowe konta domyślnie `nologin` (bez logowania do systemu).
- Grupy ogólne (pełne CRUD) niezależne od automatycznie zarządzanych grup
  dostępu do udziałów (`<udział>_access`), które nigdy się tu nie pokazują.

**Udziały Samby**
- Pełne CRUD, osobny, w pełni zarządzany plik smb.conf (dołączany, nigdy
  nie nadpisujący istniejącej konfiguracji), walidowany `testparm` przed
  każdym zapisem z automatycznym rollbackiem przy błędzie.
- Dostęp per użytkownik **i** per grupa, trzy poziomy (brak / tylko odczyt /
  odczyt i zapis), wymuszany jednocześnie przez Sambę i ACL na dysku.

**Klucze SSH**
- Generowanie i bezhasłowe wdrażanie kluczy ed25519 z dedykowanego konta
  serwisowego (`nas-sync`) na zdalne maszyny - do automatyzacji/rsync,
  niezależnie od haseł SMB. Śledzenie, na których urządzeniach klucz jest
  aktualny.

**Sieć**
- Wykrywanie: hostname, backend zarządzający siecią, adresy/maski/bramy/DNS/
  MAC per interfejs, typ karty (WiFi/USB/wbudowana).
- Zmiana ustawień IP/bramy/DNS (NetworkManager lub ifupdown) z automatycznym cofnięciem
  po 30s, jeśli zmiana nie zostanie potwierdzona - zabezpieczenie przed
  odcięciem się od własnego dashboardu.

**Formatowanie** - nowe systemy plików ext4 powstają bez rezerwy 5% dla roota
(`mkfs.ext4 -m 0`), bo na woluminie z danymi to tylko stracone miejsce; dotyczy
pojedynczych dysków i macierzy.

**Docker** - zakładka pojawia się tylko, gdy działa gniazdo Dockera
(`/var/run/docker.sock`): lista kontenerów (stan, obraz, projekt compose),
klikalne opublikowane porty (adres bierze się z tego, pod którym otwarto panel;
porty 443/8443/9443 po https), start/stop/restart/pauza/wznowienie oraz podgląd
ostatnich linii logów. Zatrzymanie i restart wymagają potwierdzenia (Portainer
dostaje dodatkowe ostrzeżenie). Tworzenie i usuwanie kontenerów zostaje po
stronie compose/Portainera. Kontenery z siecią `host` nie publikują portów,
więc nie mają linków.

**Limity miejsca (quota)** - limit rozmiaru per udział (project quota), ustawiany
w oknie udziału; pasek zajęte/limit przy udziale. Działa zależnie od systemu
plików: ext4 i xfs tak, btrfs i exfat nie (panel pokazuje powód). Nowe
systemy ext4 powstają od razu z funkcjami `quota,project` i trzema typami
(użytkownik, grupa, projekt), więc limity per użytkownik/grupa dojdą bez
formatowania; xfs dostaje `usrquota,prjquota` w fstab. Na już istniejącym
ext4 trzeba raz włączyć quota (okno udziału pokazuje gotowe polecenia:
`tune2fs -O quota,project -Q usrquota,grpquota,prjquota` na odmontowanym
systemie plików). Limit nie zmienia właściciela plików ani uprawnień; przeniesienie
plików między katalogami z różnymi limitami odbywa się jako kopiowanie.

**Aktualizacje** - osobna zakładka z konsolą na żywo:
- Aplikacja sama się aktualizuje z GitHuba (`git fetch` + `reset --hard`,
  potem `install.sh` jako osobna jednostka systemd, żeby restart usługi go nie
  przerwał); przebieg widać w konsoli razem z końcowym potwierdzeniem
  (kod wyniku), a strona odświeża się po udanej aktualizacji.
- Aktualizacja jest **przyrostowa**: z GitHuba idą tylko zmienione obiekty, a
  `install.sh` pomija kroki, których wejście się nie zmieniło - apt (lista
  pakietów), pip (`requirements.txt`), restart nginx / fail2ban (pliki
  konfiguracyjne), restart accounts-daemon (konta SMB) i `daemon-reload`
  (jednostka systemd). Usługa nas-monitor restartuje się zawsze. Brak śladu
  poprzedniego przebiegu albo brakujący pakiet oznacza wykonanie kroku, więc
  najgorszy przypadek to pełna instalacja jak dawniej. `sudo ./install.sh --full`
  wymusza wszystko. Ślady przebiegu leżą w `/var/lib/nas-monitor/install-stamps`.
- Aktualizacje systemowe (apt) - lista pakietów (stara i nowa wersja, znacznik
  bezpieczeństwa), instalacja zaznaczonych (`apt-get install --only-upgrade`)
  albo wszystkich (`apt-get upgrade`, nigdy `dist-upgrade` - nic nie usuwa).
  Pliki konfiguracyjne pakietów zostają bez zmian (`--force-confold`).
- Jeśli apt nie może zrzucić uprawnień do użytkownika `_apt` (błąd `seteuid
  42 failed`), panel ponawia próbę z `APT::Sandbox::User=root`. Unit nadaje
  też usłudze `CAP_SETUID`/`CAP_SETGID` jako ambient, co usuwa przyczynę.
- Zmiana punktu montowania zdalnego dysku (zakładka Zdalne dyski) przenosi za nim ścieżki
  zadań kopiowania i zestawów (źródło, cel, foldery lokalne w wierszach), a panel
  wypisuje, w których zadaniach to zrobił. Ścieżki wpisane w zadaniach typu „polecenie”
  (wolny tekst) nie są ruszane.
- Status widoczny też w pasku stanu (klik otwiera zakładkę). Sprawdzanie co
  6 godz. oraz po wejściu w zakładkę.
- Restart systemu z panelu: gdy po aktualizacji pojawi się baner „System wymaga
  ponownego uruchomienia”, jest w nim przycisk **Uruchom ponownie teraz** (oraz
  zawsze dostępny przycisk „Restart systemu” w nagłówku zakładki). Po potwierdzeniu
  panel planuje `systemctl reboot` za 3 s przez `systemd-run`, żeby odpowiedź HTTP
  zdążyła dojść. Restart jest odmawiany, gdy apt właśnie pracuje, a gdy trwają
  zadania, panel pyta osobno (ich sprzątanie - odmontowanie i wyłączenie zdalnych
  serwerów - zostałoby przerwane). Zdarzenie trafia do dziennika operacji.

**Alerty** - osobna zakładka (plus licznik na zakładce i pasek pod nagłówkiem,
gdy coś jest aktywne) i silnik, który sprawdza stan **co minutę w tle, także
przy zamkniętej przeglądarce**. Co obserwuje (każdą grupę da się wyłączyć):
- **RAID** - macierz zdegradowana lub nieaktywna, początek i koniec odbudowy /
  synchronizacji / reshape, niespójności wykryte przez scrub (RAID 4/5/6).
- **Dyski (SMART)** - status awarii, sektory nieczytelne lub oczekujące,
  przeniesione sektory, zużycie SSD, temperatura, nieudany test własny.
  Sprawdzane co 30 min.
- **Miejsce** - wolumeny powyżej progu (domyślnie 90%, krytycznie od 97%) i
  limity udziałów (quota) bliskie wyczerpania.
- **Usługi** - obserwowane jednostki systemd (domyślnie smbd, nmbd, nginx,
  fail2ban, docker, smartmontools), jeśli są włączone, a nie działają.
- **Docker** - kontenery w pętli restartów, z niezerowym kodem wyjścia lub
  oznaczone jako niezdrowe (wyjście 0, 137 i 143 - czyli zwykłe zatrzymanie - nie
  alarmuje).
- **System** - wymagany restart, oczekujące aktualizacje bezpieczeństwa
  (sprawdzane co 6 godz. i po każdej instalacji z panelu).

Jak działa alert: stan musi utrzymać się przez dwa kolejne sprawdzenia (krótka
przerwa usługi podczas aktualizacji nikogo nie budzi); nowy alert = jeden
e-mail; nierozwiązany alert przypomina się co 24 godz. (konfigurowalne);
ustąpienie = e-mail "wróciło do normy". Wszystko z jednego sprawdzenia idzie
jako **jeden zbiorczy e-mail**. Alert można **wyciszyć** (zostaje widoczny, ale
nie przypomina się; wraca, gdy sytuacja się pogorszy). Sprawdzenie, które nie
może się wykonać (np. Docker nie odpowiada), nigdy nie jest traktowane jako
"wszystko w porządku" - istniejące alerty zostają.

**Dwa niezależne kanały powiadomień** (każdy osobno włączany, z własnym
przyciskiem testowym; gdy jeden zawiedzie, drugi działa dalej i nie dostaje
duplikatów przy ponawianiu):

- **Push na telefon (ntfy)** - polecany, bo nie wymaga żadnej poczty. Instalujesz
  aplikację ntfy (Android, iPhone), subskrybujesz wybrany temat i gotowe; konto
  nie jest potrzebne. Domyślny serwer to publiczny `https://ntfy.sh`, ale można
  wskazać własny (opcjonalny token dostępu). Na publicznym serwerze nazwa
  tematu jest jedynym "hasłem" - przycisk generuje długą, losową nazwę. Priorytet
  powiadomienia zależy od wagi alertu (krytyczny = pilny), a wiadomości idą
  bezpiecznie przez HTTPS ze zweryfikowanym certyfikatem. Token nie wraca do
  przeglądarki, a nazwa tematu nie trafia do logu operacji.
- **E-mail przez SMTP** (STARTTLS, SSL/TLS albo bez szyfrowania w zaufanej sieci
  lokalnej) z ręcznie wpisanymi ustawieniami serwera; **certyfikat serwera jest
  zawsze weryfikowany**. Gotowych ustawień dla dostawców nie ma celowo - poczta
  darmowa często wymaga dodatkowych przełączników, haseł aplikacji albo (Outlook,
  Microsoft 365) OAuth2, którego panel nie obsługuje. Przy Gmailu użyj hasła
  aplikacji.

Hasło SMTP (i token ntfy) trafia do `/etc/nas-monitor` (tylko root) i nigdy
nie wraca do przeglądarki; jest w kopii zapasowej konfiguracji. Gdy serwer
nie odpowiada, wiadomości czekają w kolejce i są ponawiane co 5 minut (do
72 godz.). Przyciski "Zapisz i wyślij testowy e-mail" / "...testowy push"
sprawdzają całą drogę.
Język wiadomości (PL/EN) ustawia się osobno.

**Regularne kontrole zdrowia** (ta sama zakładka):
- **Scrub macierzy** - pełne przeczytanie i porównanie macierzy wykrywa
  uszkodzone sektory, póki dane jeszcze da się odtworzyć. Debian 13 robi to
  sam (timery `mdcheck_start`/`mdcheck_continue`, pierwsza niedziela miesiąca);
  panel pokazuje, czy harmonogram działa (i włącza go jednym przyciskiem), daje
  ręczne "Uruchom scrub"/"Zatrzymaj" dla każdej macierzy oraz pokazuje czas
  ostatniego scrubu i liczbę niespójności.
- **Testy SMART (smartd)** - domyślna konfiguracja tylko obserwuje dyski. Przycisk
  "Ustaw harmonogram testów" zastępuje `/etc/smartd.conf` jedną linią:
  krótki test codziennie ok. 2:00, długi 15. dnia miesiąca ok. 3:00 (z dala od
  scrubu). Oryginał zostaje zachowany (`/etc/smartd.conf.nas-monitor.bak`) i
  można go przywrócić; jeśli smartd nie wystartuje z nową konfiguracją, panel
  sam przywraca poprzednią.

**Kopia zapasowa konfiguracji** - przycisk w panelu konta pobiera jeden plik
`.tar.gz` z całą konfiguracją, której nie ma na dyskach z danymi: stan panelu
(konto admina, certyfikat TLS, log, układ kart), Samba (udziały i hasła SMB),
konta i grupy, klucze SSH konta synchronizacji. Plik zawiera sekrety - trzymaj
go jak hasło. Odtwarzanie na świeżo zainstalowanym systemie (najpierw
`sudo ./install.sh`, potem):

```bash
sudo /opt/nas-monitor/venv/bin/python -m nas_monitor.config_backup restore plik.tar.gz          # tylko plan
sudo /opt/nas-monitor/venv/bin/python -m nas_monitor.config_backup restore plik.tar.gz --apply  # wykonaj
sudo systemctl reload smbd && sudo systemctl restart nas-monitor
```

Bez `--apply` nic się nie zmienia - komenda tylko wypisuje plan. Macierze nie
są częścią kopii (mdadm składa je sam z metadanych na dyskach), a `/etc/fstab`
dostaje tylko brakujące wpisy `/srv/...`. Tę samą kopię da się zrobić z
wiersza poleceń: `sudo ... -m nas_monitor.config_backup create plik.tar.gz`.

**Log operacji** - każda mutująca operacja (dyski, RAID, użytkownicy,
udziały, klucze SSH, sieć) zapisana z czasem, statusem i szczegółem,
filtrowanie po zakresie czasu, konfigurowalny limit przechowywania.

**Interfejs**
- PL/EN, przełącznik w nagłówku.
- Jasny/ciemny motyw (domyślnie ciemny przy pierwszym użyciu).
- Menedżery haseł (Bitwarden, LastPass, 1Password) nie wyskakują na polach
  dashboardu - każde pole dostaje atrybuty "ignoruj" (`static/no-autofill.js`),
  także pola tworzone dynamicznie. Strona logowania zostaje bez tego. Pełna
  blokada dla całej witryny: w rozszerzeniu Bitwarden dodaj adres NAS-a do
  wykluczonych domen.
- Trzy poziomy powiększenia interfejsu (80% / 100% / 120%), zapisywane
  trwale po stronie serwera.
- Logowanie na poziomie aplikacji (nie systemowe/PAM), konfigurowalny czas
  trwania sesji, blokada po zbyt wielu nieudanych próbach.

### Zdalne dyski (SMB / NFS / SSHFS)

Zakładka **Zdalne dyski** montuje na tym NAS-ie (domyślnie w `/srv/remote/<nazwa>`, żeby wszystko leżało w jednym miejscu - `/srv`) zasoby innych maszyn - np. cel
kopii zapasowej albo źródło dla rsync. Pełne CRUD: dodawanie, edycja (także
zmiana hasła), ręczne montowanie/odmontowanie i usuwanie. Obsługiwane: **SMB/CIFS**
(użytkownik + hasło albo gość, domena, wersja SMB), **NFS**, **SSHFS** (klucz
konta z zakładki Certyfikaty, bez haseł).

- **Przeglądanie zamiast wpisywania ścieżek.** W oknie dodawania podajesz
  protokół, adres serwera i (dla SMB) login z hasłem, a przycisk **Przeglądaj
  udziały** pobiera listę udziałów SMB (`smbclient -L`) albo eksportów NFS
  (`showmount -e`). Wybrany element wypełnia pole ścieżki (można je potem
  dopisać, np. `udzial/podkatalog`). Hasło nie trafia do argumentów polecenia
  ani do logu. Przy SSHFS ścieżkę wpisuje się ręcznie.
- **Start systemu nie zależy od zdalnej maszyny.** Każdy wpis dostaje
  `nofail`, `_netdev` i `x-systemd.mount-timeout=15`. Bez zaznaczenia „Montuj przy
  starcie” wpis ma `noauto` (montujesz przyciskiem). NFS jest montowany jako
  `soft` (zawieszona maszyna nie blokuje poleceń typu `df`; cena: przy awarii sieci
  w trakcie zapisu operacja kończy się błędem zamiast czekać w nieskończoność).
- **Alert**, gdy zdalny dysk ustawiony „Montuj przy starcie” nie jest
  zamontowany (grupa „Usługi”).
- **fstab**: panel zarządza wyłącznie własnym blokiem między liniami
  `# BEGIN nas-monitor remote mounts` i `# END ...`; reszta pliku nie jest ruszana,
  a oryginał zapisuje się raz jako `/etc/fstab.nas-monitor.bak`.
- **Hasła SMB** trafiają tylko do pliku 0600 w katalogu 0700
  (`/etc/nas-monitor/remote-creds/`), na który wskazuje `credentials=`; nie wracają
  do interfejsu, nie są w logu operacji ani w wierszu poleceń. Plik jest w
  kopii zapasowej konfiguracji (jak inne sekrety panelu).
- **Punkt montowania**: tylko w `/mnt` lub `/srv`, musi być pusty (montowanie
  zasłoniłoby zawartość). Nie da się odmontować/usunąć dysku, na którym leży
  udział Samby - najpierw usuń udział. Usunięcie wpisu nie rusza danych na zdalnej maszynie.
- Po odtworzeniu kopii (`config_backup restore --apply`) blok w fstab jest
  generowany na nowo z zapisanych rekordów.

### Zadania (harmonogram)

Zakładka **Zadania** uruchamia rzeczy według harmonogramu: jednorazowo
(wybrana data i godzina, po wykonaniu zadanie samo się wyłącza), co godzinę,
codziennie, co tydzień albo co miesiąc (godzina i minuta do wyboru). Każde
zadanie to osobny timer systemd (`nas-monitor-task-<id>.timer`), więc działa
niezależnie od panelu, a zaległe uruchomienie (NAS był wyłączony o zadanej
porze) odpala się po starcie. Rodzaje zadań:

- **Kopiowanie rsync** - źródło i cel to katalogi (wybierasz je przyciskiem
  **Przeglądaj...**, bez wpisywania ścieżek); opcjonalnie lustro
  (usuwanie w celu tego, czego nie ma w źródle), wykluczenia. Zabezpieczenia:
  odrzucany jest cel w katalogach systemowych, źródło i cel nie mogą na siebie
  zachodzić, pusty katalog źródłowy przy lustrze jest odrzucany, a ścieżka
  na niezamontowanym zdalnym dysku jest odrzucana (żeby nie kopiować do pustego
  punktu montowania na lokalnym dysku).
- **Zdalna lokalizacja tylko na czas zadania** - w zadaniu rsync wybierasz
  „Źródło jest na zdalnej maszynie” albo „Cel jest na zdalnej maszynie”
  (druga strona musi być katalogiem na tym NAS-ie). Protokół, adres,
  poświadczenia i przeglądanie udziałów działają tak samo jak przy dodawaniu
  zdalnego dysku, ale nic nie trafia do zakładki Zdalne dyski ani do fstab:
  zasób jest montowany w katalogu tymczasowym w `/run/nas-monitor` na czas
  zadania i zaraz odmontowywany. Hasło SMB leży w pliku `0600`
  w `/etc/nas-monitor/remote-creds/task-<id>`, nigdy w `tasks.json` ani w logu.
  Adres MAC jest opcjonalny: puste = nie budź (serwer musi już działać).
- **Zadanie systemowe** - scrub macierzy, test SMART dysku, restart systemu.
- **Własne polecenie** - uruchamiane jako root przez `bash -c`.

Błąd, przekroczenie limitu czasu albo przerwanie zadania zgłasza alert
„Zadanie … zakończyło się błędem” (znika po następnym udanym uruchomieniu).
Historia ostatnich 20 uruchomień z wyjściem jest w oknie **Historia**.

#### Budzenie zdalnego serwera (Wake-on-LAN) i wyłączanie po kopii

Zadanie rsync może obsłużyć cały cykl: **obudzić zdalny serwer → zamontować jego
dysk → skopiować → odmontować → wyłączyć serwer**. W zadaniu wybierasz zdalny
dysk z zakładki *Zdalne dyski* i wpisujesz adres MAC serwera. Zasady:

1. Serwer, który już działał, **zostaje włączony**. Wyłączane jest tylko to,
   co obudziło samo zadanie.
2. Jeśli kopiowanie się nie uda, serwer obudzony przez zadanie **i tak zostaje
   wyłączony** (alert o błędzie dojdzie).
3. Jeśli dysku nie da się odmontować (jest zajęty), serwer **nie jest
   wyłączany**, a zadanie kończy się błędem.
4. Po wyłączeniu zadanie sprawdza, że serwer naprawdę przestał odpowiadać.

Wymagania po stronie zdalnego serwera:

- Wake-on-LAN włączone w BIOS/UEFI i na karcie sieciowej (`ethtool -s <interfejs> wol g`).
  Pakiet jest rozgłoszeniem, więc działa tylko w tej samej sieci lokalnej (segmencie) co NAS.
- Klucz SSH konta `nas-sync` z tego NAS-a wgrany na serwer (zakładka
  *Certyfikaty*), żeby wyłączanie działało bez hasła.
- Dla użytkownika innego niż root zezwolenie na wyłączenie bez hasła, np. w
  `/etc/sudoers.d/nas-monitor-poweroff`:

  `username ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff`

Przebieg każdego zadania można śledzić na żywo w karcie **Podgląd operacji**
na górze zakładki Zadania (przycisk Pokaż/Ukryj, wybór zadania z listy,
otwiera się też przyciskiem „Podgląd” i po „Uruchom teraz”). Widać tam kolejne
kroki (budzenie, montowanie, nazwy kopiowanych plików, postęp rsync,
odmontowanie, wyłączenie; rsync najpierw skanuje całe drzewo, więc procent jest liczony od prawdziwej sumy danych, kosztem dłuższego startu przy milionach plików); pełny zapis ostatniego uruchomienia leży w pliku
`/run/nas-monitor-task-<id>.log`, a skrót trafia do Historii.

**Kreator wyłączania** (w zadaniu, przy opcji „Wyłącz serwer po zakończeniu”): wybierasz
system zdalnej maszyny (OpenMediaVault, TrueNAS SCALE, TrueNAS CORE, inny Linux/Unix),
a kreator podpowiada użytkownika i polecenie wyłączenia (`systemctl poweroff`,
na TrueNAS CORE `shutdown -p now`; polecenie można zmienić). Jednorazowo podajesz
hasło zdalnego użytkownika: panel wgrywa klucz publiczny konta `nas-sync`
do `authorized_keys`, a dla użytkownika innego niż root (OMV / zwykły Linux) dopisuje
w `/etc/sudoers.d/nas-monitor-poweroff` regułę tylko dla polecenia wyłączenia
(sprawdzoną `visudo -cf`). Na końcu TESTUJE logowanie kluczem i uprawnienie
(`sudo -n -l`) bez wyłączania serwera. Hasło idzie wyłącznie przez zmienną
środowiskową `sshpass -e` / stdin `sudo -S`, nie trafia do argv, dysku ani logu.
Na TrueNAS klucz i sudo należą do jego GUI, więc kreator tylko testuje i pokazuje,
co kliknąć (z kluczem do skopiowania).

Przycisk **Wyślij pakiet WOL teraz** w oknie zadania pozwala sprawdzić samo
budzenie, zanim ustawisz harmonogram.

**Wiele udziałów z jednego serwera.** W trybie „Wiele udziałów z jednego serwera → ten NAS”
(albo w drugą stronę) jedno zadanie obsługuje cały serwer: adres, hasło, budzenie
i wyłączanie ustawiasz raz, a w tabeli dodajesz udziały (ręcznie albo przyciskiem
„Dodaj wszystkie znalezione” po „Przeglądaj udziały”). Każdy wiersz ma własny folder
na NAS-ie, folder w udziale, „Lustro” i wyjątki oraz przełącznik włączenia. Serwer jest
budzony raz, udziały montują się po kolei (każdy w `/run/nas-monitor/task-<id>-<n>`)
i po każdym są odmontowywane; wyłączenie jest raz, na końcu. Gdy jeden udział zawiedzie
(np. nie da się go zamontować), pozostałe i tak są wykonywane, a całe zadanie kończy się
błędem `items_failed` (czyli alert `task_failed`). Opcja „Przerwij po pierwszym błędzie”
zmienia to zachowanie. Historia pokazuje wynik każdego udziału. Jeśli któregoś udziału
nie da się odmontować (zajęty), serwer NIE jest wyłączany.

**Weryfikacja na żądanie („Sprawdź”).** Przy zadaniu kopiowania (także zestawie)
przycisk „Sprawdź” porównuje pliki po sumach kontrolnych (`rsync --checksum`, czyta
wszystko po obu stronach, więc trwa długo). „Porównaj” niczego nie zmienia i wypisuje
różnice (zadanie kończy się wtedy błędem `verify_differences`). „Porównaj i napraw
z źródła” po potwierdzeniu nadpisuje różniące się pliki w celu wersjami ze źródła
(bez kasowania) i porównuje jeszcze raz. Różnica sum kontrolnych dwóch kopii nie mówi,
która strona jest uszkodzona, dlatego naprawa jest osobnym, świadomym krokiem. Jest to
narzędzie na podejrzenie uszkodzeń (po awarii zasilania, błędach dysku), a nie
wykrywanie cichych uszkodzeń: do tego służy scrub ZFS albo osobna lista sum kontrolnych.

### Integracja z Homarr (API zgodne z Glances)

Panel potrafi udawać **Glances** (tylko odczyt), więc Homarr - i np. widżet
Glances w Homepage - pokażą ten serwer bez doinstalowywania czegokolwiek na NAS.
Domyślnie **wyłączone**; włączasz w zakładce **Sieć** → „Integracja z Homarr”.

W Homarze: *Management → Integrations → Nowa → Glances*, URL
`http://<adres-NAS>:61208` (panel wyświetla gotowy adres), potem w widżetach
„System Health Monitoring” / „System Resources” wybierasz tę integrację.
Jeśli w panelu ustawisz hasło, wpisz je w Homarze razem z użytkownikiem `nas`.

- **Udostępniane** (nazwy pól jak w Glances v4): `cpu`, `percpu`, `core`,
  `quicklook`, `mem`, `memswap`, `load`, `uptime`, `fs` (dyski z zajętym
  miejscem - jeden wiersz na urządzenie, bez partycji rozruchowych i warstw
  Dockera), `network`, `system`, `now`, `version`, `status`, `pluginslist`,
  `all`, oraz `/api/4/<plugin>/<pole>`. Temperatury i SMART: puste listy.
  Dodatkowo `raid` (macierze w formacie wtyczki `raid` Glances + `health`) i
  `alert` (aktywne alerty panelu). Widżety Homarra pokazują tylko pierwszą grupę;
  RAID i alerty są do odczytu dla innych narzędzi (`curl`, Home Assistant...).
- **Bezpieczeństwo** (panel działa jako root, więc to nie jest przypadkowy
  szczegół): osobny nasłuch nginx na porcie 61208 przyjmuje wyłącznie adresy
  prywatne (10/8, 172.16/12, 192.168/16, fc00::/7, loopback); tylko GET; panel
  odpowiada 404 na wszystko, co nie przeszło tym nasłuchem (nagłówek-znacznik
  dodaje wyłącznie nginx, a na zwykłym HTTPS jest zerowany, do tego panel
  ufa mu tylko z adresu pętli zwrotnej); bez logowania do panelu, ale z
  opcjonalnym hasłem (HTTP Basic, w konfiguracji tylko hash). Port jest
  zwykłym HTTP - dane dostępne w sieci lokalnej mogą podsłuchać inne
  urządzenia w niej, więc hasło chroni przed przypadkowym odczytem, nie przed
  kimś, kto już siedzi w sieci. Nie wystawiaj portu 61208 do internetu.
- API v5 nie jest udawane (`/api/5/...` → 404) - Homarr sam wraca wtedy do v4.

## Wymagania systemowe

```bash
sudo apt install smartmontools mdadm samba python3-venv acl avahi-daemon
```

(`mdadm` jest potrzebny tylko do sekcji RAID - jeśli hosta nie ma żadnej
macierzy, ta sekcja po prostu pokaże "brak wykrytych macierzy". `samba`
daje `smbpasswd`/`pdbedit`, potrzebne do zarządzania użytkownikami SMB.
`acl` daje `setfacl`, potrzebne do udziałów z dostępem grupowym.
`avahi-daemon` sprawia, że host jest widoczny w sieci lokalnej pod nazwą
`<hostname>.local`, bez wpisywania adresu IP ręcznie.)

## Instalacja (jedna komenda)

```bash
git clone https://github.com/TjomekPL/nas-monitor.git
cd nas-monitor
sudo ./install.sh
```

`install.sh` instaluje pakiety systemowe (w tym nginx + fail2ban), tworzy
virtualenv, klonuje repo do `/opt/nas-monitor`, generuje self-signed
certyfikat TLS, pyta o dane konta administratora i uruchamia usługę systemd
za reverse proxy nginx. Dashboard będzie dostępny pod `https://<adres-hosta>`
(przeglądarka pokaże ostrzeżenie o niezaufanym certyfikacie przy pierwszym
wejściu - to oczekiwane, certyfikat jest self-signed). Jeśli konfiguracja
HTTPS się nie powiedzie z jakiegoś powodu, instalator automatycznie zostaje
przy zwykłym `http://<adres-hosta>:8420` zamiast przerywać całą instalację.

Ponowne uruchomienie `install.sh` (albo aktualizacja z panelu) pomija to, co się
nie zmieniło; `sudo ./install.sh --full` wykonuje wszystkie kroki od nowa.

## Odinstalowanie

```bash
sudo /opt/nas-monitor/uninstall.sh
```

Usuwa usługę, `/opt/nas-monitor`, konfigurację nginx i fail2ban oraz logi.
Pyta osobno (domyślnie **nie**) o `/etc/nas-monitor` (konto admina,
certyfikat, log operacji) i, osobno dla warstwy WWW oraz dla dysków/udziałów,
o pakiety. **Nie rusza** macierzy, dysków, danych, udziałów Samby, kont,
grup ani `/etc/fstab`. `--yes` = bez pytań, z zachowaniem konfiguracji i
pakietów.

## Instalacja ręczna (bez install.sh)

```bash
sudo mkdir -p /opt/nas-monitor
sudo cp -r nas_monitor requirements.txt nas-monitor.service /opt/nas-monitor/
cd /opt/nas-monitor
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
sudo cp nas-monitor.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now nas-monitor
```

## Uruchomienie ręczne (bez systemd, do szybkiego testu)

```bash
cd /opt/nas-monitor
./venv/bin/python -m nas_monitor.app
```

## Bezpieczeństwo

- Usługa działa jako **root** - to konieczne, żeby `smartctl`/`mdadm`,
  `mount`, `useradd`, `smbpasswd` czy `nmcli` mogły zmieniać stan systemu.
  Jednostka systemd ma włączone ograniczenia, które niczego nie psują
  (`NoNewPrivileges`, `RestrictSUIDSGID`, odebrane uprawnienia typu zmiana
  zegara/reboot, ograniczone rodziny gniazd). To utwardzenie, nie sandbox;
  celowo bez `ProtectSystem`/`PrivateTmp` itp. - zepsułyby zapis do `/etc`,
  mdadm i montowanie (powody w komentarzu w `nas-monitor.service`). Wynik:
  `systemd-analyze security nas-monitor`.
- Ochrona przed CSRF: żądania zmieniające stan są odrzucane, gdy `Origin`/
  `Referer`/`Sec-Fetch-Site` wskazują inną witrynę.
- Logowanie na poziomie aplikacji (`nas_monitor/auth.py`) - osobne konto
  administratora, niezależne od kont systemowych/SSH. Hasło hashowane
  (PBKDF2), blokada po zbyt wielu nieudanych próbach, konfigurowalny czas
  trwania sesji. Wyłącznik awaryjny (`AUTH_ENABLED=0` w
  `nas-monitor.service`) wymaga dostępu SSH/roota - celowo, żeby web UI nie
  mógł sam siebie ominąć.
- Reset hasła administratora tylko przez SSH (`reset-admin-password.sh`),
  świadomie bez mechanizmu przez e-mail.
- HTTPS przez self-signed certyfikat + nginx, fail2ban na logowaniu (obok
  wbudowanej blokady na poziomie aplikacji).

## Testy

Logika parsowania i mutacji (dyski, RAID, użytkownicy, udziały, klucze SSH,
sieć, autoryzacja) ma pełne testy jednostkowe działające na przykładowych
danych - nie wymagają prawdziwego sprzętu ani zainstalowanego
`smartctl`/`mdadm`:

```bash
python3 -m pytest tests/ -v
```

## Wygląd

Wyśrodkowany układ (max 1080px), jasny/ciemny motyw z przełącznikiem w
nagłówku (domyślnie ciemny przy pierwszym użyciu, zapamiętywany w
`localStorage`). Trzy poziomy powiększenia interfejsu (80/100/120%,
konfigurowalne w panelu konta, zapisywane po stronie serwera). Żaden z
motywów nie jest czystą bielą/czernią - tokeny kolorów (tło, tekst, akcent,
kolory statusu) są w `static/style.css` na górze pliku. Kolor akcentu
(stalowy niebieski) celowo różni się od zielonego "ok", żeby przycisk akcji
nigdy nie mylił się ze statusem "wszystko dobrze".

## Struktura projektu

Kod jest podzielony na warstwę rdzenia (protokół-agnostyczną) i warstwy
protokołów/zasobów, żeby dodanie kolejnego (np. NFS) było "dopisz nowy
plik", a nie przepisywanie wszystkiego:

```
nas_monitor/
  system_tools.py    - wspólne: bezpieczne odpalanie poleceń, szukanie binarek
  errors.py           - wspólne: wyniki błędów jako kod+kontekst (nigdy gotowy tekst) - patrz i18n niżej
  state_store.py        - lokalny magazyn JSON na stan nie do wyczytania z systemu
  monitor.py         - rdzeń, czysty odczyt: dyski, SMART, RAID (w tym zdrowie, zagnieżdżenie macierzy)
  disk_mutate.py       - mutacje dysków: format/wipe/mount/unmount, lista zarządzalnych dysków i macierzy
  raid_mutate.py         - mutacje RAID: tworzenie (w tym zagnieżdżone), detach/repair, usuwanie macierzy
  disk_labels.py           - kosmetyczne etykiety dysków/macierzy, kluczowane po serialu
  layout.py                  - zapamiętana kolejność kart/sekcji w UI
  users.py           - rdzeń: użytkownicy i grupy systemowe
  smb.py             - backend SMB: hasła Samby, dowiązanie do kont systemowych
  smb_shares.py       - backend SMB: udziały (CRUD pod /srv, testparm+rollback, ACL grupowe)
  ssh_keys.py          - klucze SSH: generowanie + wysyłanie na zdalne urządzenie
  network.py             - wykrywanie sieci (odczyt)
  network_mutate.py        - mutacja sieci: walidacja, snapshot+auto-cofnięcie 30s (NetworkManager lub ifupdown)
  ifupdown.py                - odczyt i przepisywanie stanzy interfejsu w /etc/network/interfaces
  config_backup.py            - kopia zapasowa konfiguracji + odtwarzanie (CLI)
  system_stats.py            - bieżące obciążenie CPU/RAM/dysk/sieć (pasek stanu)
  glances_api.py             - API zgodne z Glances (tylko odczyt) dla Homarr
  remote_mounts.py           - zdalne dyski SMB/NFS/SSHFS (fstab, poświadczenia, alert)
  scheduler.py               - zadania: walidacja, timery/usługi systemd, historia, alert
  task_runner.py             - wykonawca zadania (rsync, system, polecenie, cykl WOL)
  fs_browse.py               - lista podkatalogów dla okna „Przeglądaj...”
  remote_power.py            - Wake-on-LAN, sprawdzanie hosta, wyłączanie przez SSH
  oplog.py                - log operacji
  auth.py                   - konto administratora (poziom aplikacji): hasło, sesje
  setup_admin.py              - skrypt CLI wywoływany przez install.sh, ustawia konto admina
  update_manager.py             - self-update aplikacji przez git
  system_update.py               - aktualizacje systemowe przez apt
  quota.py                       - limity miejsca per udział (project quota)
  docker_manage.py               - kontenery Docker przez gniazdo (lista, akcje, logi)
  alerts.py                      - silnik alertów (wątek w tle, reguły, SMTP, historia)
  alert_texts.py                 - treść e-maili z alertami (jedyne miejsce z tekstem w Pythonie)
  health_schedule.py             - scrub RAID (harmonogram + ręcznie) i konfiguracja smartd
  app.py              - Flask app, wszystkie trasy
  templates/
    dashboard.html
    login.html
  static/
    style.css
    dashboard.js       - odpytuje /api/status, /api/users, /api/shares co 20s, bez frameworków
    login.js
    i18n/
      index.js           - funkcja t(), wykrywanie/przełączanie języka
      pl.js, en.js         - słowniki tłumaczeń
tests/                  - pełne testy jednostkowe dla każdego modułu powyżej
nas-monitor.service     - jednostka systemd (uruchamia przez gunicorn)
install.sh / uninstall.sh / reset-admin-password.sh
```

**Ważne rozróżnienie w `users.py`/`smb.py`**: konto systemowe (Linux, z
własnym shellem) i dostęp SMB (osobne hasło przez `smbpasswd`) to dwie
różne rzeczy, nawet dla tego samego użytkownika. Nowe konta domyślnie
dostają `nologin` - dostęp SMB jest całkowicie niezależny od tego.

**Backend nie generuje tekstu dla użytkownika** (i18n; jedyny wyjątek to treść
e-maili z alertów w `alert_texts.py`, bo powstają bez otwartego panelu): każda
mutująca funkcja zwraca `error_code`/`warning_code` + kontekst do
interpolacji zamiast gotowego zdania - cały tekst mieszka w
`nas_monitor/static/i18n/{pl,en}.js`. Dodanie kolejnego języka to jeden
nowy plik na wzór `pl.js`/`en.js`.


## Bezpieczeństwo - co panel robi, a czego nie

- **Logowanie jest domyślnie zamknięte.** Uszkodzony plik z danymi logowania nie wyłącza logowania
  (odpowiedź 503 zamiast otwartego panelu). Przed pierwszą konfiguracją panel działa tylko z samego NAS-a;
  hasło ustawia `sudo /opt/nas-monitor/reset-admin-password.sh`.
- **Zmiana lub reset hasła kończy wszystkie inne sesje** (ukradzione ciasteczko przestaje działać).
- **Blokada prób logowania** ma ograniczony rozmiar pliku i nie da się jej zdjąć zalewem losowych nazw.
- **Nagłówki:** CSP (skrypty tylko z `nonce`, `frame-ancestors 'none'`), `X-Frame-Options: DENY`,
  `nosniff`, `Referrer-Policy`, `Cache-Control: no-store` dla API i stron. Ciasteczko sesji ma `HttpOnly`,
  `SameSite=Lax` i `Secure` przy połączeniu HTTPS.
- **Dane z systemu (etykiety i modele dysków, punkty montowania, nazwy macierzy i interfejsów) są escapowane**
  przed wstawieniem do strony, więc spreparowany pendrive nie wykona skryptu w panelu. Pilnuje tego test.
- **Komentarz udziału Samby** nie może zawierać nowej linii (nie da się przemycić opcji do `smb.conf`).
- Hasła zdalnych serwerów (SMB, kreator wyłączania) trafiają tylko do plików `0600`, zmiennej środowiskowej
  albo stdin - nigdy do argumentów poleceń, logu operacji ani odpowiedzi API.

Świadome ograniczenia: panel działa jako root, więc osoba z ważną sesją może wszystko (także uruchamiać własne
polecenia w zadaniach) - dlatego sesja, hasło i certyfikat TLS są najważniejsze. Certyfikat jest samopodpisany
(bez HSTS, żeby nie zablokować dostępu po jego wymianie). Port 61208 (Glances/Homarr) jest plain HTTP, tylko dla
adresów prywatnych i wyłączony, dopóki go nie włączysz. Aktualizacja z GitHuba uruchamia `install.sh` jako root,
więc konto GitHub z repozytorium trzeba chronić (2FA).

# SAP2IPTV

SAP2IPTV počúva SAP oznámenia na pracovnom Linux serveri a z ich SDP zostavuje priebežne aktualizovaný M3U playlist. Keď Jellyfin požiada o kanál, udpxy sa prihlási do príslušnej multicast skupiny a SAP2IPTV odošle MPEG-TS cez HTTP.

```text
IPTV sieť v práci
  SAP/SDP ──► katalóg a M3U ─────┐
  UDP/RTP ──► udpxy (loopback) ──┴──► SAP2IPTV HTTP ──► Jellyfin na Synology
```

Jeden nový kontajner používa sieť Linux hostiteľa. Jellyfin používa svoj existujúci režim Docker bridge a na playlist aj streamy mu stačí HTTP spojenie. Compose obsahuje iba SAP2IPTV a jeho dátový zväzok. Fáza 1 nevyžaduje úpravu firewallu, RPi, MikroTiku ani prepojenie domácich a pracovných LAN.

## Nasadenie na Linuxe

1. Over, že Linux host vidí IPTV VLAN alebo rozhranie so SAP a multicastom. Zisti IPv4 adresu tohto rozhrania a samostatne adresu Linux hosta, ktorú vie dosiahnuť Jellyfin. Adresy môžu byť rovnaké.

   ```bash
   ip -br -4 addr
   ss -ltn '( sport = :8080 or sport = :4022 )'
   ```

2. Skopíruj konfiguráciu a uprav `.env`. Príklad používa ilustračné adresy. `192.168.10.50` je pracovný Linux host, `192.168.10.60` je viditeľná zdrojová adresa spojení Jellyfinu a `10.20.30.40` je adresa rozhrania Linux hosta na IPTV sieti.

   ```bash
   cp .env.example .env
   ```

   ```dotenv
   MULTICAST_IP=10.20.30.40
   HTTP_BIND=192.168.10.50
   HTTP_PORT=8080
   PUBLIC_BASE_URL=http://192.168.10.50:8080
   HTTP_ALLOWED_CIDRS=127.0.0.0/8,192.168.10.60/32
   ```

   Pre prístup k webu pridaj IP pracovnej stanice ako ďalší `/32`. Loopback rozsah ponechaj pre kontrolu stavu. Pri bežnom odchádzajúcom Docker NAT bude zdrojom spojenia adresa NAS, presnú adresu over podľa skutočnej trasy. Odporúča sa zúžiť aj `SAP_SENDER_CIDRS` a `MEDIA_ALLOWED_CIDRS` na rozsahy IPTV poskytovateľa.

3. Na pracovnom Linuxe zostav a spusti kontajner. Prvé zostavenie potrebuje prístup k Docker Hubu, Debian repozitárom a zdrojom udpxy na GitHube.

   ```bash
   docker compose config --quiet
   docker compose build
   docker compose up -d
   docker compose ps
   docker compose logs --tail=80 sap2iptv
   docker compose exec sap2iptv python -m sap2iptv --healthcheck
   ```

   Docker aj udpxy používajú porty priamo na Linux hoste. Ak je niektorý obsadený, zvoľ voľný port v `.env`. Pri zmene `HTTP_PORT` uprav aj `PUBLIC_BASE_URL` a URL tunera.

4. Z povoleného klienta načítaj `http://192.168.10.50:8080/api/stats` a `http://192.168.10.50:8080/playlist.m3u`. Prvé SAP oznámenie môže prísť po niekoľkých minútach. Otvor jeden z odkazov z playlistu vo VLC alebo pomocou `ffprobe`.

5. Na Synology v Jellyfine otvor **Dashboard → Live TV → Tuner Devices → M3U Tuner**. Do poľa URL vlož napríklad `http://192.168.10.50:8080/playlist.m3u`. Over, že cesta funguje zo samotného kontajnera Jellyfin. Pri ostatných klientoch počítaj so spoločným limitom `MAX_STREAMS`. Keď sa katalóg zmení, server vráti aktuálnu verziu pri každom HTTP načítaní. Kedy sa zmeny objavia v Jellyfine, závisí od jeho obnovy kanálov. [Návod Jellyfin Live TV](https://jellyfin.org/docs/general/server/live-tv/setup-guide/)

Pri zastavení projektu použi `docker compose down`. Pomenovaný zväzok `sap2iptv_catalog` obsahuje cache. Parameter `-v` ho vymaže.

## Konfigurácia

| Premenná | Predvolené | Použitie |
|---|---|---|
| `MULTICAST_IP` | `0.0.0.0` | IPv4 vybraného lokálneho rozhrania pre SAP aj udpxy. Nula prenechá výber Linuxu. Pri viacerých rozhraniach použi konkrétnu IP. |
| `SAP_GROUPS`, `SAP_PORT` | `224.2.127.254`, `9875` | Najviac 16 IPv4 ASM skupín oddelených čiarkou a jeden spoločný UDP port. Zadaj aj skupiny lokálneho rozsahu, ak ich IPTV používa. |
| `SAP_SENDER_CIDRS` | `0.0.0.0/0` | Povolené IPv4 rozsahy odosielateľov oznámení z pohľadu UDP socketu. |
| `MEDIA_ALLOWED_CIDRS` | `239.0.0.0/8,232.0.0.0/8` | Povolené cieľové rozsahy IPTV streamov. Link-local riadiaci rozsah `224.0.0.0/24` sa vždy vynechá. |
| `SAP_TTL_SECONDS` | `3600` | Maximálny vek od posledného platného oznámenia. Nastav podľa skutočnej obnovy v pracovnej sieti. |
| `MAX_SESSIONS` | `512` | Horný limit počtu SAP relácií v pamäti a cache. Každé oznámenie podporuje najviac 16 sekcií médií. |
| `HTTP_BIND`, `HTTP_PORT` | `127.0.0.1`, `8080` | Lokálna IPv4 adresa a TCP port pre web, playlist, API aj streamy. |
| `HTTP_ALLOWED_CIDRS` | `127.0.0.0/8` | Povolené zdrojové adresy klientov ako IPv4 CIDR oddelené čiarkou. Povolenie celého IPv4 rozsahu konfigurácia odmietne. |
| `PUBLIC_BASE_URL` | `http://127.0.0.1:8080` v príklade | URL dostupná z Jellyfinu, napríklad `http://192.168.10.50:8080`. Zadáva sa bez cesty a parametrov. Pri HTTPS musí TLS zabezpečiť existujúci schválený prístupový bod. |
| `UDPXY_BIND`, `UDPXY_PORT` | `127.0.0.1`, `4022` | Interný TCP listener, viazaný výhradne na `127.0.0.0/8`. Pri štandardnom host networkingu k nemu majú prístup procesy na Linux hoste. |
| `MAX_STREAMS` | `4` | Limit súbežných relácií pre relay aj udpxy. |
| `STREAM_TIMEOUT_SECONDS` | `8` | Limit čakania udpxy na dáta z multicastu v sekundách. HTTP spojenie k udpxy má o sekundu dlhší časový limit. |
| `CACHE_FILE`, `CACHE_INTERVAL_SECONDS` | `/data/catalog.json`, `5` | Umiestnenie súboru a interval zápisu zmenenej cache. Pri riadnom ukončení sa zapíšu čakajúce zmeny. |

Cache sa zapisuje atómovou výmenou súboru. Po reštarte sa z nej načítajú neexpirované relácie od aktuálne povolených odosielateľov. Pre playlist ďalej platí filter mediálnych skupín. Pri zmene multicast rozhrania, SAP skupín alebo SAP portu sa stará cache nepoužije. Po prerušení procesu môže chýbať zmena od posledného zápisu. Obsah cache je vhodné chrániť ako interné údaje o IPTV ponuke.

## Web a API

| GET | Výstup |
|---|---|
| `/` | Web so zoznamom kanálov, vyhľadávaním a odkazom na playlist |
| `/playlist.m3u` | UTF-8 Extended M3U. Pri prázdnom katalógu obsahuje hlavičku `#EXTM3U`. |
| `/api/channels` | JSON s názvom, ID, cieľovou skupinou, portom, protokolom, voliteľnou SSM adresou a HTTP URL |
| `/api/stats` | Čas posledného SAP paketu a oznámenia ako Unix timestamp, počty prijatia a odmietnutia, relácie, kanály a aktívne streamy |
| `/healthz` | JSON so stavom SAP socketov, procesu udpxy a zápisu cache. HTTP 200 pri dostupnej službe, 503 pri chybe. |
| `/stream/<id>` | Živý MPEG-TS cez HTTP. 404 pri neznámom alebo expirovanom kanáli, 502 pri chybe udpxy alebo pri chýbajúcich dátach, 503 pri vyčerpaní limitu. |

ID vychádza z protokolu, multicast skupiny, portu a prípadnej adresy zdroja. Rovnaký cieľ z viacerých oznámení sa v playliste zobrazí raz. Kontrola stavu overuje dostupnosť služieb. Prázdny katalóg alebo výpadok konkrétneho kanála sa prejaví v štatistikách či pri prehrávaní.

## Podpora SAP/SDP a limity udpxy

- SAPv1 prenáša obyčajné SDP aj zlib komprimované oznámenia. Prijíma SDP s MIME typom `application/sdp` aj starší formát bez MIME. Podpísané a šifrované SAP správy sa odmietajú. Zdrojové rozsahy odosielateľov obmedzujú príjem podľa siete. [RFC 2974](https://www.rfc-editor.org/rfc/rfc2974.html)
- Kanál nahradí novšia verzia SDP od toho istého odosielateľa. Správa o zmazaní potrebuje zodpovedajúce pole `o=` vrátane verzie, rovnakú SAP zdrojovú adresu a rovnakú zdrojovú IP UDP paketu. Samotný 16-bitový SAP hash nie je identita kanála. Expirácia kombinuje nastavený vek oznámenia a časové okná SDP `t=`. Opakovacie rozvrhy `r=` sa nespracúvajú. [RFC 2974](https://www.rfc-editor.org/rfc/rfc2974.html), [RFC 8866](https://www.rfc-editor.org/rfc/rfc8866.html)
- Relé používa IPv4 multicast. Podporované sú MPEG-TS cez UDP a RTP prenášajúce MPEG-TS, rozpoznané cez statický RTP payload 33 alebo mapovanie `MP2T/90000`. SDP k UDP popisuje transport a skutočný obsah overí až prehrávač. Udpxy vie odstrániť RTP hlavičky, nemá transkódovanie, DRM ani EPG a neskladá samostatné RTP audio a video. [Dokumentácia udpxy](https://github.com/pcherenkov/udpxy/blob/31d4bcfabaade59d3efdee015df7979febf76bae/chipmunk/doc/en/udpxy.1)
- Pre `232.0.0.0/8` je povinný jednozdrojový `a=source-filter: incl IN IP4` zodpovedajúci skupine alebo `*`. Filter na úrovni média má prednosť pred filtrom relácie. Platný filter sa odovzdá ako `/udp/zdroj@skupina:port/` alebo `/rtp/zdroj@skupina:port/` aj mimo rozsahu 232/8. Chýbajúci, vylučovací či viaczdrojový filter sa pri SSM nevydáva ako ASM. Sieťová cesta pre SSM potrebuje podporu IGMPv3. [RFC 4570](https://www.rfc-editor.org/rfc/rfc4570.html), [zdrojový kód udpxy](https://github.com/pcherenkov/udpxy/blob/31d4bcfabaade59d3efdee015df7979febf76bae/chipmunk/netop.c)
- Každý HTTP divák drží samostatnú relay reláciu aj pri rovnakom kanáli. Pri štyroch divákoch po 8 Mb/s počítaj približne s 32 Mb/s odchádzajúceho HTTP plus réžia. SAP oznámenie môže existovať aj pri vypadnutom video streame. Udpxy sa do mediálnej skupiny prihlasuje pri požiadavke na stream.

## Prístup a vzdialené sledovanie

Predvolené nastavenie sprístupní všetky aplikačné endpointy iba z loopbacku. Kontrola používa skutočnú zdrojovú IP TCP spojenia a ignoruje `X-Forwarded-For`. Ide o sieťové obmedzenie prístupu bez účtov používateľov. Každý klient za rovnakým povoleným NAT alebo proxy má z pohľadu služby rovnakú zdrojovú IP. Použi konkrétnu bind adresu a povolené `/32`, najmä pri prístupe z viacerých sietí. Službu nevystavuj do verejného internetu.

Pre vzdialené sledovanie si vopred over súhlas správcu pracovnej siete a oprávnenie na vzdialený prenos či ďalšiu distribúciu podľa podmienok poskytovateľa a práv k obsahu. Schválený existujúci Tailscale alebo iný privátny prístup môže prenášať už hotový HTTP unicast, ak je zdrojová IP a trasa dostupná a povolená. Ak sa doma používa iba Jellyfin, stačí schválený prístup k Jellyfinu. SAP2IPTV potom potrebuje prístup len zo Synology a správcovských adries.

## Diagnostika

| Pozorovanie | Overenie |
|---|---|
| Kontajner reštartuje | `docker compose logs --tail=100 sap2iptv`. Skontroluj lokálnu IP pre bind, obsadené TCP porty, multicast IP rozhrania a dostupnosť Docker hostu. |
| `healthz` hlási chybu | Vo výstupe pozri `sap_listener`, `udpxy`, `cache`. Ak interná kontrola vracia 403, skontroluj loopback CIDR. Pri chybe cache over, či používateľ 10001 môže zapisovať do dátového zväzku. |
| Katalóg je prázdny | Pozri `sap_packets`, `announcements` a `last_sap_packet_at`. Pri nule over IPTV VLAN, adresu rozhrania, SAP skupinu a UDP port. Na Linux hoste použi `ip maddr show dev IPTV_IF` a so schváleným prístupom `sudo tcpdump -ni IPTV_IF 'igmp or udp port 9875'`. Nahraď `IPTV_IF` skutočným názvom rozhrania. |
| SAP pakety pribúdajú, kanály chýbajú | V `/api/stats` pozri `sender_denied`, `media_denied`, `unsupported_media`, `ssm_needs_single_source`, `unsupported_source_filter` a `invalid_ssm_source`. Oznámenie môže byť mimo časového okna alebo obsahovať nepodporované SDP. |
| Playlist funguje, stream vracia 502 alebo vypadáva | Počas požiadavky over video na IPTV rozhraní príkazom `sudo tcpdump -ni IPTV_IF 'igmp or (udp and dst host 239.10.0.1 and dst port 5000)'` s reálnou skupinou a portom. Pri SSM porovnaj zdrojový IPv4 s SDP a over IGMPv3 v IPTV sieti. Na pracovnom Linux hoste môže správca porovnať lokálny udpxy stream cez `http://127.0.0.1:4022/udp/239.10.0.1:5000/`. |
| Funguje z Linuxu, Jellyfin má 403 alebo timeout | Porovnaj zdrojovú IP spojenia z NAS s `HTTP_ALLOWED_CIDRS`, over existujúcu trasu, bind adresu a dostupnosť portu z bridge kontajnera. V playliste musia byť URL s adresou dostupnou z Jellyfinu. |
| Stream vráti 503 | Pozri `active_streams`, `max_streams` a `stream_limit_reached`. Uvoľni otvorené prehrávania a skontroluj súbežné nahrávanie a sledovanie v Jellyfine. |

## Testy a stav overenia

```bash
python -B -m unittest discover -s tests -v
docker build --target test -t sap2iptv:test .
```

Testy pokrývajú SAP, cache a HTTP rozhranie. Pre relay používajú lokálnu náhradu udpxy. Pri odovzdaní prešlo 15 testov na Windows s Python 3.14 a kontrola konfigurácie Compose so vzorovou konfiguráciou. Docker CLI bolo dostupné, lokálny Docker Engine však neodpovedal. Zostavenie image, skutočné IPv4 multicast prihlásenia, filtrovanie SSM v jadre a prehrávanie v Jellyfine sa preto musia overiť na Linuxe. Pred pridaním tunera skontroluj aspoň jeden ASM kanál a, ak ho zdroj ponúka, jeden SSM kanál.

## Docker image z GitHub Actions

Workflow [Docker image](https://github.com/Unlink/SAP2IPTV/actions/workflows/docker.yml) beží pri pushi do `main` a dá sa spustiť aj ručne. Overí Compose, spustí testy v Docker builde a skontroluje štart kontajnera s reálnym udpxy na Linuxe. Po úspechu na `main` publikuje obraz pre `linux/amd64` do GitHub Container Registry s tagmi `latest` a `sha-<celé SHA commitu>`. Workflow iba zostavuje a publikuje obraz.

```bash
docker pull ghcr.io/unlink/sap2iptv:latest
```

Pri privátnom balíku sa treba pred stiahnutím prihlásiť do `ghcr.io` s oprávnením čítať balík. Viditeľnosť sa spravuje v GitHub Packages. Na prehrávanie a multicast zo skutočnej IPTV siete stále treba overenie z pracovného Linux hosta. [GitHub Container Registry](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry)

## Budúca fáza doma

Po schválení práv a prístupu môže samostatný domáci server čítať autorizovaný HTTP stream z tejto brány alebo Jellyfinu a lokálne ho prebaľovať cez FFmpeg do MPEG-TS multicastu. TTL 1 obmedzí dosah na lokálny segment. Pridelenie domácich multicastových adries, domáce SAP oznámenia a správa počtu streamov budú súčasťou samostatnej fázy.

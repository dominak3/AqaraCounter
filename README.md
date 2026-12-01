# Aqara FP2 People Counter

Lehká vlastní integrace pro **Home Assistant** (HACS-ready), která poskytuje **živý senzor počtu lidí v celé místnosti** ze senzoru **Aqara Presence Sensor FP2** (`PS-S02D`, `PS-S02E`, `PS-T02E`).

> **Neoficiální projekt:** Integrace není spojena se společností Aqara/Lumi a využívá privátní cloudové WebSocket API aplikace Aqara Home (stejně jako `sfortis/fp2-companion`).

## Jak to funguje

Lokální integrace **HomeKit Device** u Aqara FP2 umí pouze binární přítomnost (`obsazeno / volno`), ale neposílá počet sledovaných osob. Samotný senzor FP2 však sleduje živé cíle a přes Aqara Cloud WebSocket (`4.22.700`) každých ~0,75 s posílá seznam aktivních osob a zdrojů rušení (pokud dostává 60s heartbeat `4.22.85 = 1`).

Tato integrace:
1. Automaticky najde všechny tvé **Aqara FP2** spárované přes **HomeKit Device** (případně lze přidat sériové číslo ručně v nastavení).
2. Při startu načte z cloudu mapu zón (včetně okrajové **Edge / Boundary** zóny).
3. Filtruje zdroje rušení (`targetType == 1`) i osoby stojící mimo místnost v **Edge / Boundary** zóně.
4. Používá časové **vyhlazování (debounce)** proti 1-paketovým výpadkům či odrazům radaru a **stale timeout** pro prázdnou místnost (FP2 při prázdné místnosti neposílá žádné pakety).
5. Nabízí dva provozní režimy:
   - **Hybridní (výchozí, doporučeno):** Sleduje lokální HomeKit senzory přítomnosti daného FP2. Když je místnost prázdná, senzor okamžitě drží `0` a cloudový stream/heartbeat se vůbec neposílá (nulový cloud traffic). Jakmile někdo vstoupí, okamžitě se připojí k živému streamu a počítá přesný počet osob (`1, 2, 3...`).
   - **Nepřetržitý 24/7:** Drží WebSocket a 60s heartbeat otevřený neustále (vhodné, pokud FP2 nemáš v HomeKitu nebo chceš nulovou náběhovou prodlevu).

## Vytvořené entity (pro každé FP2)

| Entita | Popis |
|---|---|
| `sensor.<fp2>_counter_people_count` | Celkový počet lidí v místnosti (`state_class: measurement`, celé číslo). Neukládané atributy obsahují i rozpad podle zón (`zones`), počet interferencí, počet odfiltrovaných Edge cílů a stav streamu (`stream_state`). |
| `switch.<fp2>_counter_live_tracking` | Zapíná/vypíná živé počítání pro dané FP2 (pamatuje si stav přes restart HA; lze ovládat z automatizací, např. vypnout v noci nebo když nikdo není doma). |

## Instalace

### Ruční instalace
1. Zkopíruj složku `custom_components/aqara_fp2_counter` do `/config/custom_components/aqara_fp2_counter` ve tvém Home Assistantu.
2. Restartuj Home Assistant.
3. Přejdi do **Nastavení → Zařízení a služby → Přidat integraci → Aqara FP2 People Counter**.
4. Přihlas se svým Aqara účtem (stejný region/země jako v aplikaci Aqara Home). Heslo se nikdy neukládá — používá se jen jednorázově k získání tokenu (uložen v `.storage/aqara_fp2_counter/session.json` s právy `0600`).

### HACS (vlastní repozitář)
1. V HACS přidej tento repozitář jako vlastní repozitář typu **Integration**.
2. Nainstaluj **Aqara FP2 People Counter** a restartuj Home Assistant.
3. Přidej integraci přes UI stejně jako výše.

## Nastavení (Možnosti integrace)

| Volba | Výchozí | Význam |
|---|---|---|
| **Režim cloudového streamu** | `Hybridní` | `Hybridní` (aktivní při HomeKit přítomnosti) nebo `Nepřetržitý 24/7`. |
| **Vyhlazení počtu (debounce)** | `2.0 s` | Jak dlouho musí nový počet zůstat stabilní před aktualizací entity (`0` = okamžitě). |
| **Timeout prázdné místnosti** | `5.0 s` | Po kolika sekundách ticha bez paketů z FP2 se počet vynuluje na `0`. |
| **Ignorovat Edge / Boundary zónu** | `Zapnuto` | Odfiltruje cíle mimo hranice místnosti. |
| **Filtrovat Edge i podle mřížky** | `Zapnuto` | Používá mapování 16×20 pro montáž na zeď; vypni při stropní montáži nebo obrácených souřadnicích. |
| **Doběh v hybridním režimu** | `15 s` | Po vyprázdnění místnosti spadne počet hned na `0`, ale stream zůstane ještě 15 s připravený proti rychlému opětovnému vstupu. |
| **Další sériová čísla FP2** | prázdné | 12znaková hex sériová čísla (např. `54EF44A1B2C3`) pro FP2 bez HomeKitu. |
| **Vyloučená sériová čísla FP2** | prázdné | FP2 senzory, které se mají ignorovat. |

## Služba pro obnovení zón

Pokud upravíš zóny nebo hranici místnosti (Boundary/Edge) v aplikaci Aqara Home, zóny se automaticky aktualizují každých 6 hodin, nebo je můžeš načíst hned akcí:

```yaml
action: aqara_fp2_counter.refresh_zones
```

## Příklad automatizace

Rozsvítit silnější světlo, když jsou v obýváku 2 a více lidí:

```yaml
automation:
  - alias: "Obývák - více lidí"
    triggers:
      - trigger: numeric_state
        entity_id: sensor.presence_sensor_fp2_counter_people_count
        above: 1
    actions:
      - action: light.turn_on
        target:
          entity_id: light.obyvak
        data:
          brightness_pct: 90
```

## Logy a ladění

Integrace zapisuje přehledné logy pod loggerem `custom_components.aqara_fp2_counter` (nikdy neloguje heslo, token ani přihlašovací údaje):

- **`INFO`:** nalezená zařízení FP2 a napojené HomeKit senzory, načtené zóny, připojení/odpojení WebSocketu, přepnutí přítomnosti HomeKitu, změny počtu lidí a změny stavu streamu.
- **`DEBUG`:** každý příchozí paket `4.22.700` včetně souřadnic a filtrování jednotlivých cílů (Edge/interference), 60s heartbeaty (`4.22.85`) a časovače debounce/stale.

### Zapnutí logů v Home Assistantu

**Nejjednodušší cesta (přímo v UI):**  
Přejdi na **Nastavení → Zařízení a služby → Aqara FP2 People Counter → Povolit protokolování ladění** (*Enable debug logging*). Po vypnutí ti Home Assistant rovnou nabídne stažení kompletního logu.

**Trvale přes `configuration.yaml`:**

```yaml
logger:
  default: warning
  logs:
    custom_components.aqara_fp2_counter: info # nebo debug pro detail každého paketu
```

## Spuštění testů

```bash
python -m unittest discover -s tests -v
```

## Poděkování

Protokol Aqara Cloud API a živého streamování poloh FP2 vychází z dokumentace a open-source práce v projektech [sfortis/fp2-companion](https://github.com/sfortis/fp2-companion) (MIT) a [absent42/Aqara-LANLink](https://github.com/absent42/Aqara-LANLink) (MIT).

# 0007 — DSC alarm panel into Home Assistant over the Keybus (ESPHome)

- **Status:** **Proposed** 2026-10-24; control panel found 2026-12-11, see [Control panel](#control-panel);
  node moved from a C6 on Thread to a Waveshare ESP32-S3-POE-ETH on Ethernet, powered by PoE, 2026-12-11
- **Scope:** Read the house's existing wired DSC PowerSeries alarm into Home Assistant: every detector
  as a sensor, plus panel status and troubles. Arming/disarming from HA is out of scope for now.
  ESPHome config: `src/smart-home/esphome/devices/alarm-dsc.yaml` — not duplicated here.
- **Related:** [ADR 0006](0006-thread-presence-light-sensor-bundle.md) (the entrance-hall node takes its PIR
  signal through this node), [Matter-over-Thread setup](../../matter-thread-setup.md)

## Context

- The house has a wired **DSC PowerSeries** alarm with a PK5500-style LCD keypad ("Message Display
  Security Station"; the RFK5500 has the same face). The control panel, found 2026-12-11, is a
  **PC1616**; see [Control panel](#control-panel).
- Found 2026-10-24 while preparing the ADR 0006 hall node: the planned spot holds a **Crow Swan Quad**
  pet-immune PIR wired to the panel: 12 V (red +, white −), a relay zone and a tamper loop, both with
  end-of-line resistors. There is no mains there; the 12 V is the panel's AUX output.
- The Swan Quad kept its 12 V through a deliberate mains cut, so the panel's battery works. After mains
  came back, `*2` showed only **loss of time** and **zone tamper** (the opened Swan Quad). There were no
  communication troubles, so the panel either is not set up to report anywhere or reports fine; which one
  is unknown.
- Every room with an alarm detector already has a pet-immune PIR that Home Assistant cannot see.

### Control panel

Read from a photo of the open cabinet, 2026-12-11:

| Part | What is there |
|---|---|
| Panel | DSC PowerSeries **PC1616**, firmware **V4.50 EU**, PCB `UA503` rev 05. 6 zones on the board, up to 16 with PC5108 expanders or keypad zones; 2 PGM outputs |
| Terminal strip | `AC AC` · `AUX+ AUX−` · `BELL+ BELL−` · `RED BLK YEL GRN` (Keybus) · `PGM1 PGM2` · `Z1 COM Z2 Z3 COM Z4 Z5 COM Z6` · `EGND RING TIP R-1 T-1` |
| Wiring seen | Keybus cores: RED red, BLK **white**, YEL **orange**, GRN green. Z1–Z5 wired, Z6 free. PGM2 has one wire, apparently to the relay board; PGM1 is free |
| Transformer | Makrai `ME.TRE-30.60116/BSV`: 230 V → 16.5 V AC, **30 VA** (1.81 A), IP00, primary fuse 250 mA T. Wired to mains inside the cabinet, not a plug-in |
| Battery | WBDP `GS1270`, 12 V 7 Ah sealed lead-acid. Age unknown |
| Also inside | A 1-channel 12 V relay board (Songle `SRD-12VDC-SL-C`) lying loose on the battery. Its coil side seems to hang off PGM2; its contact side carries a yellow/green pair with an in-line resistor, like a zone loop |
| Cabinet | Steel |

- DSC specifies a **16.5 V AC / 40 VA** transformer for the PC1616; this one is 30 VA. It runs the board,
  charges the battery and feeds AUX, so do not plan on the full AUX rating ([open question 6](#open-questions)).
- **Mains is inside the cabinet** and the transformer's primary terminals are open (IP00). Switch off the
  breaker before working in there.
- The photo is kept out of this public repo; it is attached to the panel's Homebox item.

## Decision

| Part | Pick | Why |
|---|---|---|
| Interface | ESPHome external component **`dsc_alarm_panel`** ([Dilbert66/esphome-components](https://github.com/Dilbert66/esphome-components), built on [taligentx/dscKeybusInterface](https://github.com/taligentx/dscKeybusInterface)) | Reads the Keybus directly: zone open/closed, partition state, troubles, events. Native ESPHome API, so it fits the rest of `src/smart-home/esphome/` |
| MCU / network | **Waveshare ESP32-S3-POE-ETH on Ethernet** (dual-core ESP32-S3 + W5500), patch cable to the PoE switch next to the router | See [Ethernet](#ethernet) |
| Mode | **Read-only**: no write transistor, `dscwritepin` unset | Zone and status reads need no writes, and a node that cannot write cannot disarm the alarm |
| Tap point | The **panel's Keybus terminals** (`RED BLK YEL GRN` on the PC1616 strip) | All keypads share the same 4-wire bus (RED, BLK, YEL, GRN); the panel is where the router is |
| Power | **PoE** from the PoE+ (802.3at) switch beside the router, through the board's 802.3af PoE module. Keybus RED stays unconnected | Takes nothing from the panel's AUX output or its undersized transformer, and needs no 12 V tap. Panel power is the [fallback](#implementation-notes) |
| Bus inputs | YEL (clock) to **GPIO17**, GRN (data) to **GPIO18**, each through a **68 kΩ / 20 kΩ divider** | Upstream uses 33 kΩ / 10 kΩ; 68k/20k is the same ratio within 2 % and comes from the owned kit, which has no 33k. The lines swing to the bus voltage; the divider brings ~13.8 V down to ~3.1 V. Pin choice in [Implementation notes](#implementation-notes) |

### Ethernet

The router sits within patch-cable reach of the panel, so the node goes on a cable:

- It takes no airtime on the house WiFi, and the steel cabinet stops mattering for radio.
- The switch beside the router is PoE+ (802.3at), so one cable carries network and power.
- Keybus decoding is interrupt-driven: a clock-edge interrupt, then a timer that samples the data line
  shortly after (upstream notes keypad data arriving up to 160 µs after the clock falls). On a dual-core chip
  that work gets a core of its own, away from the network stack.
- **Waveshare ESP32-S3-POE-ETH**: ESP32-S3R8 (dual-core, 16 MB flash, 8 MB PSRAM) + W5500 SPI Ethernet,
  USB-C wired to the S3's native USB (flash with a cable, no adapter), Pico-style headers and a 5 V `VSYS`
  input. The **-M** bundle (about €26 from Waveshare's AliExpress store) has the headers soldered and the
  802.3af PoE module in the box; it plugs onto the board, no soldering.
- **The risk:** upstream reports cover the classic ESP32 and the maintainer's single-core C3, but nobody
  reports the component on an S3, working or failing (searched 2026-12-11). The S3 is dual-core like the
  classic ESP32 and the config builds; decoding is proven only by the acceptance test. If it fails, the
  Olimex ESP32-POE-ISO (classic ESP32 + LAN8720, settings in ESPHome's Ethernet docs) is the fallback.

**Earlier plan, C6 on Thread.** Until 2026-12-11 this ADR picked an ESP32-C6 SuperMini on Thread, to keep one
board and one network package for every DIY node (ADR 0006). A minimal C6 + `openthread` +
`dsc_alarm_panel` config compiled on 2026-10-24 (ESPHome 2026.7.3, component at `33911af`), and the
maintainer runs the component on a single-core C3 (esphome-dsckeybus #180). But nobody reports it on a C6
(searched again 2026-12-11), the C6's one core is shared with the 802.15.4 radio, `packages/thread.yaml`
does not exist yet, and a board had to be bought anyway. Ethernet removes the radio question entirely.

**Acceptance test:** walk the house and check that every zone flips in HA when the keypad's open-zone list
does; no decode errors in the ESPHome log over a week; PIR-to-HA latency measured (see
[Open questions](#open-questions)). On failure, check the ground and the dividers first, the maintainer's
usual causes.

## Why not the alternatives

- **Envisalink EVL-4 + HA's `envisalink` integration.** Works, and Ethernet is at the panel, but it is a
  commercial module that costs many times an ESP32, for the same data.
- **DSC IT-100 serial module + an ESP.** Extra DSC hardware for the same result.
- **One ESP per detector reading its relay.** One node per room instead of one per house, and the alarm
  loses each zone that is taken over.
- **Removing the alarm and reusing its cables.** Loses the security function and the battery-backed 12 V
  the ADR 0006 hall node now runs on.
- **Classic ESP32 on WiFi.** Decodes the same, but adds a WiFi client inside a steel cabinet when the
  router is a patch cable away.
- **ESP32-C6 on Thread or WiFi.** The earlier plan; see [Ethernet](#ethernet).
- **Olimex ESP32-POE-ISO.** Picked first on 2026-12-11: the proven classic ESP32 with Ethernet, isolated
  PoE and USB. But it costs about €40 delivered from the shops used here, against about €26 for the
  Waveshare with its PoE module. It stays the fallback if the S3 does not decode.
- **WT32-ETH01** (about €10). A classic ESP32 with Ethernet that ESPHome supports, but it has no USB (first
  flash needs a USB-serial adapter and a jumper on IO0), its Ethernet clock sits on the GPIO0 strapping
  pin, and pin assignments differ between board revisions.
- **LilyGO T-Internet-POE.** Its USB port only charges, so flashing needs LilyGO's separate downloader board.
- **LilyGO T-ETH-Lite.** Reports of Ethernet stopping after an ESPHome upgrade with no fix, and of flaky
  links on new boards.
- **ESP32-P4 Ethernet boards.** A new chip with no reports from this component, and far more board than
  two input pins need.

## Consequences

- Every wired detector becomes an HA `binary_sensor`. The PIRs are pet-immune by lens geometry, so in
  rooms that have one it can be the PIR half of the ADR 0006 bundle instead of a masked EKMC.
- Detector settings now serve the alarm and the lights at once. Changing a Swan Quad's PET or PULSE
  jumper for the lights also changes the alarm.
- On PoE this node takes nothing from the panel's AUX output; the ADR 0006 hall node does. DSC's manuals
  give 700 mA or 500 mA depending on the revision, and none found covers V4.50 EU, so plan on **500 mA**,
  shared with the keypads and PGMs. Budget it, see [Open questions](#open-questions).
- On PoE the node goes down with the switch in a mains cut, as do the router and HA unless they are on a
  UPS. It misses nothing HA could have used and reconnects by itself afterwards.
- The node's ground is joined to the panel's. PoE power and the Ethernet data pairs are isolated from the
  switch by design, so this makes no ground loop through the network.
- Opening detectors or keypads logs tamper troubles. If the panel reports to a monitoring company, they see them.
- Write mode (arm/disarm from HA), if ever enabled, makes this node and HA a way to disarm the house. That
  needs API encryption, the access code only in `secrets.yaml`, and a separate decision.

## Open questions

1. **Where is the panel, and which model?** Answered 2026-12-11: a PC1616, see [Control panel](#control-panel).
2. **Is the panel monitored?** Decides whether tamper events from this work reach anyone.
3. **Codes.** The master code is needed to set the clock (`*6`, master code, `1`) and for any arming;
   the installer code for programming (zone bypass, zone types). Is either known?
4. **Does `dsc_alarm_panel` decode reliably on an S3?** It builds for the Waveshare; nobody reports it on
   an S3, so decoding needs the acceptance test above on the real bus. If it fails, the Olimex is the
   fallback. (Until 2026-12-11 this asked about a C6 on Thread.)
5. **PIR-to-HA latency.** ADR 0006's ON rule wants the PIR edge within ~2 s of a radar moving target.
   Measure detector trip → HA state change on the hall zone; widen that window if needed.
6. **AUX budget and battery.** Sum the keypads, detectors, the relay board and the hall node against
   500 mA (see [Consequences](#consequences); a reseller rule of thumb is to stay 10 % under). This node
   adds nothing on PoE; on the panel-power fallback, an ESP32 with Ethernet behind a buck converter is
   roughly 60–100 mA at 12 V, an estimate to measure on the bench. Check the GS1270's date code; sealed
   lead-acid alarm batteries last a few years.
7. **Which zone is the hall PIR?** From the keypad's open-zone list while the detector is tripped, or
   from the node's log.
8. **Antenna vs a steel cabinet.** Answered 2026-12-11 by going wired: the cable does not care about the
   cabinet. The plan is inside it, on standoffs in the free space beside the PC1616 board, clear of the
   transformer's open mains terminals.
9. **What does the relay board switch?** PGM2 seems to drive it. Trace the yellow/green pair on its
   contact side to a zone or a device, then mount the board instead of leaving it on the battery.

## Implementation notes

- Files: `boards/waveshare-esp32-s3-poe-eth.yaml` (chip, flash and the board's W5500 `ethernet:` block,
  whose pins the board fixes), `features/dsc-keybus.yaml` (external component, `dsc_alarm_panel` block,
  panel-wide sensors) and `devices/alarm-dsc.yaml` (pins, zones), plus `packages/core.yaml`. No
  `packages/wifi.yaml`: its `wifi_signal` sensor moved there from `core.yaml` so core works on Ethernet.
- Parts: the board (ESP32-S3-POE-ETH-M, PoE module included), 2 × 68 kΩ and 2 × 20 kΩ metal-film 1 %
  resistors, a 5 mm 3-pin screw terminal (KF301-3P) for BLK/YEL/GRN, a 4 × 6 cm perfboard, 2.54 mm pin
  header, female–female jumpers (owned), self-adhesive nylon standoffs, a short patch cable, three short
  wires from the panel terminals. No box: the closed steel cabinet is the enclosure; the standoffs keep
  solder joints off the steel.
- Pin the external component to a commit; `main` moves often. `3362555` (2026-12-08) builds on ESPHome
  before and after 2026.12:

  ```yaml
  external_components:
    - source: github://Dilbert66/esphome-components@33625559a1b4bd5752c9a639d7f7ae7ff722f439
      components: [dsc_alarm_panel]
  ```

- Component keys: `dscclockpin`, `dscreadpin`, `maxzones`; leave `dscwritepin` and `accesscode` unset
  while read-only, and set `trouble_fetch: false` (it defaults to true and sends `*21`/`*27` to the panel,
  which needs write). Zones are `binary_sensor` entries on the `dsc_alarm_panel` platform with
  `id_code: z<N>` (see upstream's `DscAlarm.yaml`); give PIR zones `device_class: motion`.
- `use_esp_idf_timer` defaults to false in the schema, but on ESP-IDF builds `dscKeybus.h` forces the
  `gptimer` path anyway, so it needs no setting here.
- Build requirements found in the 2026-10-24 test build: `api: custom_services: true` (the component
  `#error`s without it), at least one `text_sensor` on the `dsc_alarm_panel` platform (e.g. `id_code: ss`,
  system status), and a component `id` other than `dsc`, which clashes with a global in the library, or
  `alarm_panel`, which clashes with the component's C++ namespace (found 2026-12-11). `dsc_panel` works.
  `custom_services` registers arm/disarm/keypress services in HA; with no write pin they reach nothing.
- GPIOs: Keybus on **GPIO17** (clock) and **GPIO18** (data), on the same header with a GND pin between
  them. Per Waveshare's schematic they have no pull-ups and reach only the header; GPIO18 also goes to the
  empty camera socket. Avoid the W5500 set (9–14), the TF card (4–7), the RGB LED (21), native USB (19/20),
  the octal PSRAM (33–37) and the strapping pins (0, 3, 45, 46). Reported failures elsewhere: an S2 on its
  USB pins got no data (esphome-dsckeybus #157); a C3 on flash-related GPIO6/7 upset the bus
  (discussion #206).
- When keypads show bus trouble after the ESP is attached, the maintainer's usual causes are a bad
  ground or a misconfigured write line. Read-only wiring has no write line.
- Build from PowerShell or cmd: ESP-IDF refuses to install under Git Bash ("MSys/Mingw is not supported").
  **Build verified 2026-12-11:** `devices/alarm-dsc.yaml` compiles natively on ESPHome 2026.7.3 (ESP-IDF
  5.5.5) for the Waveshare board to a 559 KB firmware (RAM 19 %, flash 7 % of the 8 MB app partition).
- Wiring, read-only, on PoE:

  ```
  Keybus BLK (−) ─────────────────┬── Waveshare GND
  Keybus YEL ── 68k ──┬── Waveshare GPIO17 (dscclockpin)
                      └── 20k ── GND
  Keybus GRN ── 68k ──┬── Waveshare GPIO18 (dscreadpin)
                      └── 20k ── GND
  Keybus RED (+)      not connected
  Waveshare LAN ── patch cable ── PoE+ switch port (powers the board)
  ```

  At 13.8 V the pins see 3.1 V, at 12 V 2.7 V; with 1 % parts the worst case at 14.4 V is about 3.3 V,
  under the S3's 3.6 V limit. The pair draws 0.16 mA from each line.

- At the panel the Keybus cores are red (RED), **white (BLK)**, **orange (YEL)** and green (GRN), not the
  terminal names' colours. Go by the terminal, not the core colour.

- **Never plug USB in while the PoE cable is in:** the PoE module's 5 V is the same net as USB VBUS. Flash
  on the bench with the network cable out, then update OTA.
- Panel-power fallback (no PoE): Keybus RED → **1N5819** (banded end towards the converter) → Mini560 PRO
  5 V (owned) → `VSYS`, BLK → converter IN− and OUT− → GND. `VSYS` sits behind a diode from VBUS. Use one
  source at a time, and measure RED/BLK polarity first: neither the Mini560 nor the board is
  reverse-polarity protected.
- Write mode later (upstream circuit): NPN (2N3904, BC547) collector to GRN, emitter to GND, base through
  1 kΩ to `dscwritepin`.
- Upstream suggests powering the ESP from its own supply, which PoE is; the ground must be shared with the
  panel either way.

## Sources

- [Dilbert66/esphome-components](https://github.com/Dilbert66/esphome-components) (component source read at `33911af` and `3362555`)
- [Dilbert66/esphome-dsckeybus](https://github.com/Dilbert66/esphome-dsckeybus) (project docs: ESP32 only, write circuit)
- [taligentx/dscKeybusInterface](https://github.com/taligentx/dscKeybusInterface) (wiring, resistor values, power notes)
- [esphome-dsckeybus #180: S2 timing, maintainer on C3](https://github.com/Dilbert66/esphome-dsckeybus/issues/180)
- [esphome-dsckeybus #157: S2 USB pin conflict](https://github.com/Dilbert66/esphome-dsckeybus/issues/157)
- [esphome-dsckeybus discussion #206: C3 on GPIO6/7](https://github.com/Dilbert66/esphome-dsckeybus/discussions/206)
- [esphome-components PR #43: ESP32 variant timing](https://github.com/Dilbert66/esphome-components/pull/43)
- [esphome-components #64: S2 on Arduino framework](https://github.com/Dilbert66/esphome-components/issues/64)
- [esphome-components #58: maintainer uses a C3](https://github.com/Dilbert66/esphome-components/issues/58)
- [HA forum: ESP8266 into existing alarm DSC System](https://community.home-assistant.io/t/esp8266-into-existing-alarm-dsc-system/225224?page=41)
- [DSC PowerSeries PC1616/PC1832/PC1864 manual (manualsdir)](https://www.manualsdir.com/manuals/72556/dsc-powerseries-pc1616-powerseries-pc1864-powerseries-pc1832.html) (AUX 700 mA)
- [DSC PC1616 installation manual (ManualsLib)](https://www.manualslib.com/manual/1112495/Dsc-Pc1616.html) (16.5 V AC / 40 VA transformer, 6–16 zones)
- [Alarm System Store: AUX budget for PowerSeries](https://www.alarmsystemstore.com/pages/will-i-need-an-additional-power-supply-to-use-the-ptk5507)
- [Waveshare ESP32-S3-ETH wiki](https://waveshare.com/wiki/ESP32-S3-ETH) (variants, PoE module)
- [Waveshare ESP32-S3-ETH schematic](https://files.waveshare.com/wiki/ESP32-S3-ETH/ESP32-S3-ETH-Schematic.pdf) (W5500 pins, header, `VSYS`, PoE 5 V on VBUS)
- [Ethernet component — ESPHome](https://esphome.io/components/ethernet/) (W5500 options, Olimex settings)
- [Olimex ESP32-POE-ISO](https://www.olimex.com/Products/IoT/ESP32/ESP32-POE-ISO/) (fallback board)
- [HA forum: ESPHome on the WT32-ETH01](https://community.home-assistant.io/t/how-i-installed-esphome-on-the-wt32-eth01/359027)
- [HA forum: T-ETH-Lite not connecting via Ethernet](https://community.home-assistant.io/t/lilygo-t-eth-lite-esp32-not-connecting-via-ethernet/732020)

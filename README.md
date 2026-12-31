<div align="center">

<img src="https://raw.githubusercontent.com/Wheemer/lepro-cloud/main/assets/lepro_logo.png" alt="Lepro" width="300">

# Lepro Cloud for Home Assistant

### Bring your Lepro Wi-Fi lighting and smart plugs into Home Assistant

[![Marketplace Default](https://img.shields.io/badge/MARKETPLACE-DEFAULT-41BDF5?style=for-the-badge&logo=home-assistant&logoColor=white&labelColor=555555)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=Wheemer&repository=lepro-cloud&category=integration)
[![Home Assistant 2026.4+](https://img.shields.io/badge/HOME%20ASSISTANT-2026.4%2B-41BDF5?style=for-the-badge&logo=home-assistant&logoColor=white&labelColor=555555)](https://www.home-assistant.io/)
[![Latest release](https://img.shields.io/github/v/release/Wheemer/lepro-cloud?style=for-the-badge&logo=github&logoColor=white&label=RELEASE&labelColor=555555&color=22C55E)](https://github.com/Wheemer/lepro-cloud/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/Wheemer/lepro-cloud/total?style=for-the-badge&logo=github&logoColor=white&label=DOWNLOADS&labelColor=555555&color=8A2BE2)](https://github.com/Wheemer/lepro-cloud/releases)
[![MIT License](https://img.shields.io/badge/LICENSE-MIT-22C55E?style=for-the-badge&labelColor=555555)](LICENSE)

**Available in the default Home Assistant Marketplace catalog.**

</div>

Control your Lepro devices alongside the rest of your home: adjust lighting, select saved effects, switch plugs, and use device state in dashboards and automations. Devices are discovered from your Lepro account, with state updates delivered through Lepro's cloud connection.

> **App compatibility:** This integration supports devices used with the newer **Lepro app**, not **Lepro LampUX**. LampUX devices use a separate Tuya-based platform and cannot be added to the newer Lepro app. For those devices, Lepro recommends [Smart Life](https://community.lepro.com/t/passaggio-da-lampux-a-lepro/147305), which can connect through Home Assistant's [Tuya integration](https://www.home-assistant.io/integrations/tuya/).

## Features

- 💡 **Lighting controls** — On/off, brightness, colour and colour temperature, according to the device's capabilities.
- 🎨 **Effects and favourites** — Select compatible app-provided scenes and saved favourite patterns from the light's Effect selector, including multipart table-lamp patterns.
- ✏️ **Custom patterns** — Play or save your own patterns on E1 and EE1 eaves lights and TB1 table lamps; saved patterns join the Effect selector.
- 🌈 **Effect brightness** — Adjust brightness while retaining the active supported pattern.
- 🔌 **Smart plugs** — Outlet control, with Button Lock, Power Memory and Indicator Light settings for P1 plugs.
- 📺 **TV backlights** — Lighting and saved effects, plus a **Start screen sync** button and Status LED and Auto-Toggle Lights settings.
- 📡 **Cloud connection status** — A diagnostic connectivity entity for each supported device, based on Lepro's reported online state.
- 🔄 **Account recovery** — Automatic session maintenance and Home Assistant reauthentication when authorization is rejected or revoked.

## Supported Products

Coverage spans the following Lepro Wi-Fi product families. The examples below identify series in the integration's product catalog; available controls depend on the device and the state it reports.

### Bulbs, floor lights and ceiling lights

Standard and decorative bulbs, floor lamps, ceiling fixtures and other cloud-controlled lights. Catalog examples include **B1/B2/B3, BC1, BR1/BR2, R2, BG1, BP1, SE1, F1, F2, O1, T1 and T2**.

Lights expose brightness, colour and white-temperature controls where available, with compatible scenes shown in the Effect selector.

### LED strips, neon and decorative lighting

RGBIC strips, rope/neon-style lights, string lights and outdoor/eaves lighting. Catalog examples include **S1, S1-PRO, S2, S2-PRO, SW1, SD1, N1, N1-PRO, WL1, ZB1, PG1, OE1, OE1-PRO, E1 and EE1**, including their catalogued length variants.

Compatible saved effects retain their complete pattern payload. Controls follow the product's colour and brightness capabilities.

### Table lamps and TV backlights

**TB1, TB1-PRO and TB2** have product-specific scene handling. TB1-family saved multipart patterns are retained when selected from Home Assistant. When a TB1 or TB1-PRO reports a compatible multicolour palette, the Effect selector also offers Steady, Breathe, Gradient, Leftward, Rightward and Circle motions. These keep the current colours and segment lengths.

**STV1** TV backlights expose lighting controls and compatible saved effects, with a **Start screen sync** button and additional Status LED and Auto-Toggle Lights switches. Use the button in automations with the **Button: Press** action.

### Smart plugs

Cloud-controlled plugs appear as switch entities. **P1** also exposes Button Lock, Power Memory and Indicator Light configuration switches.

The bundled catalog contains 70 product entries and is supplemented by Lepro's online product metadata. A catalog entry identifies product handling; it does not mean every model and firmware has been physically tested.

## Installation

[![Open Lepro Cloud in Marketplace](assets/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=Wheemer&repository=lepro-cloud&category=integration)

### Marketplace

1. Open **Settings → Marketplace** and search for **Lepro Cloud**.
2. Download the integration.
3. Restart Home Assistant.
4. Follow the account setup below.

Requires **Home Assistant 2026.4.0 or newer**. On versions before 2026.11, install through HACS.

### Manual installation

1. Download `lepro_cloud.zip` from the [latest release](https://github.com/Wheemer/lepro-cloud/releases/latest).
2. Extract its contents into `config/custom_components/lepro_cloud/`. The `manifest.json` file should be directly inside that directory.
3. Restart Home Assistant.

## Account Setup

1. Add your devices to your account in the newer **Lepro app**.
2. In Home Assistant, open **Settings → Devices & services → Add integration**.
3. Search for **Lepro Cloud**.
4. Enter your Lepro account email address and password.

### Email address and password

Use your **Lepro account email address and password**. Direct Apple/app sign-in is not available in this integration. Leave **Server region** on **Automatic**, or select North America, Europe or Far East if you need to override account-region detection. You can change this later through **Configure**.

Lepro allows one active email/password session per account. Signing in to Home Assistant ends the app session, and signing back in to the app can disconnect Home Assistant. To keep both connected, share your devices with a second Lepro account and use that account in Home Assistant while keeping your primary account signed in on your phone.

### Use a separate account for Home Assistant

Lepro documents device sharing between two email-registered accounts in the same region. Sign in with Apple and other third-party sign-in methods are excluded in Lepro’s sharing instructions. [Lepro’s device sharing guide](https://community.lepro.com/t/add-users/282932)

1. In the newer **Lepro** app, register a second account using a different email address and a password. Use the same region as the account that owns your devices. Sign in to the second account at least once.
2. Sign in to the account that owns your devices. Open **Me → Share → +**, enter the second account’s email address, select the devices, and tap **Share**.
3. Sign in to the second account. Open **Me**, tap the inbox in the upper right, and tap **Accept** on the invitation. Check that the shared devices appear.
4. Sign back in to your primary account in the Lepro app. In Home Assistant, go to **Settings → Devices & services → Add integration → Lepro Cloud** and enter the second account’s email address and password. For an existing entry, use **Configure** to switch accounts.

Sharing a light can leave its saved favourites with the account that created them. If a favourite is missing in Home Assistant, open the shared light in the Lepro app while signed in to the second account and save a copy of the effect to **Favorites** under that account. Then sign back in to your primary account in the app.

## Using Your Devices

Devices appear under **Settings → Devices & services → Lepro Cloud** and can be added to dashboards or used in automations.

### Scenes and favourite patterns

Open a light's controls and choose from its **Effect** selector. Compatible scenes and favourites saved in Lepro are loaded for that product family; the list can differ between devices.

Create and edit patterns in the Lepro app, then select the saved patterns in Home Assistant. Brightness changes preserve supported running effects, including multipart patterns.

### Automating favourite patterns

Favourites are available through the light entity's **Effect** option in automations and scripts. In the automation editor, add a **Light: Turn on** action, select your light, then choose a favourite under **Effect**.

For example, this action selects a favourite:

```yaml
action: light.turn_on
target:
  entity_id: light.table_lamp
data:
  effect: "Reading"
```

Replace `light.table_lamp` with your light's entity ID and `Reading` with the exact name shown in its Effect selector. Use **Choose** branches to select different favourites based on your automation's conditions.

### Custom patterns on E1 and EE1 eaves lights and TB1 table lamps

E1 and EE1 eaves lights, and TB1 table lamps, can play patterns defined in Home Assistant, and keep named patterns that appear in the **Effect** selector next to your Lepro favourites. This is useful when Home Assistant uses a second Lepro account: favourites belong to the account that saved them, but patterns saved in Home Assistant work whichever account is signed in.

The Lepro app uses this format for single-section patterns:

```
N01:P1{runs}{colours}F21{runs}{lengths}U3V3{motion};
```

- `P1` uses RGB colours (`RRGGBB`). `P4` uses white colours of two bytes each: brightness, then temperature (`ff` is coolest).
- `{runs}` is the number of colour runs as four hex digits, written twice.
- `{lengths}` gives the LEDs each run covers, four hex digits each, in strip order. The lengths must add up to the light's `led_count` attribute.
- `{motion}` is one of the app's modes. `{s}` is the speed, from `0040` (fastest) to `1000` (slowest):

| Mode | Motion |
|---|---|
| Steady | `000640000E1` |
| Breathe | `000640000E4{s}0000{s}1664` |
| Gradient | `100640000E3{s}C2O6{s}` |
| Leftward | `00164{s}E1` |
| Rightward | `00264{s}E1` |
| Circle | `100640000E1C2O6{s}` |

For example, on a 60-LED E1-60 this is red on the first 30 LEDs and green on the last 30, steady:

```
N01:P10002FF000000FF00F210002001E001EU3V3000640000E1;
```

EE1 supports RGB patterns. Use the same single-section RGB format above, or use
`build_ee1_pattern(first_runs, second_runs, motion="centre_out")` from
`patterns.py` to build the app's two-section format. Use `motion="side_in"` to
move in the opposite direction. Both sections together must cover the LED count
reported by the light in multiples of 15. Wait for `led_count` to appear before
playing or saving an EE1 pattern.

Play a pattern once:

```yaml
action: lepro_cloud.play_pattern
target:
  entity_id: light.roof_lights
data:
  pattern: "N01:P10002FF000000FF00F210002001E001EU3V3000640000E1;"
  brightness_pct: 60
```

Save it as an effect. It appears in the Effect selector as **Red Green (HA)**, so you can tell it apart from your Lepro favourites. Select it there, or with `light.turn_on` and `effect: "Red Green (HA)"`:

```yaml
action: lepro_cloud.save_effect
target:
  entity_id: light.roof_lights
data:
  name: "Red Green"
  pattern: "N01:P10002FF000000FF00F210002001E001EU3V3000640000E1;"
  brightness_pct: 60
```

Remove it with `lepro_cloud.delete_effect` and the same `name`, with or without `(HA)`. Or, from the light's device page, pick it in **Saved effect** and press **Play saved effect** to apply it or **Delete saved effect** to remove it; all three are under Configuration. The light's `custom_effects` attribute lists every pattern saved in Home Assistant. Saved patterns are stored in Home Assistant, not in your Lepro account, so they don't appear in the Lepro app. A pattern that doesn't match the light is refused and nothing is sent.

#### Community effects

Use the **Lepro Cloud: Apply shared effect** action to play an effect from a Lepro community share code. Select the target light and enter the code from the Lepro app. This plays the effect once.

#### Save an S1 effect in Home Assistant

To save an app effect, keep Home Assistant connected and the strip online. In the Lepro app, select another effect, then return to the effect you want to save. On the strip's device page, **Effect ready to save** under **Diagnostic** turns **On** when Home Assistant has a complete current pattern and brightness. Its **instructions** attribute explains the next step.

An effect already playing before Home Assistant restarts is not guaranteed to be saveable. If **Effect ready to save** is **Off**, switch away and back in the app; if it is unavailable, wait for the integration to reconnect. Saving will refuse incomplete data rather than combine a new pattern with old brightness. This manual workflow does not automatically import the app's favourites.

Once **Effect ready to save** is **On**, under **Configuration** on the light's device page, enter an **Effect name** and press **Save current effect**. Automations can also use the **Lepro Cloud: Save current effect** action. Home Assistant stores the pattern and brightness reported by the strip. Choose **Name (HA)** in the light's **Effect** dropdown to replay it, or select it under **Saved effect** on the device page and press **Play saved effect**. To remove it, select it there and press **Delete saved effect**.

#### Pattern designer

When an E1 or EE1 eaves light is set up, administrators get a **Lepro patterns** page in the sidebar for designing patterns without writing them by hand:

- The strip is drawn as it runs, like the Lepro app: rows of ten (15 on EE1) that snake back and forth, joined by a loop of wire, each labelled with its first LED.
- Paint the LEDs with **Draw**, **Fill** (a paint bucket for a block of one colour) and **Erase**, using colours from the palette, the colour picker or a hex code (for example `#FFA000`), and step back with **Undo** (or Ctrl+Z).
- Pick a named white (Warm, Soft, Natural, Daylight or Cool). In colour mode these are mixed from RGB, so they can sit next to colours; in white mode they use the light's own white temperature.
- Clear, reverse and shift the strip, or repeat its first few LEDs to the end.
- Choose a motion, speed and brightness, with the sliders or by typing a value (speed 0 slowest to 100 fastest, brightness 1 to 100%). **Simulate** animates the design on the page as a guide (the light's exact timing may differ); **Play on light** sends it to the light.
- **Save as effect** to add it to the Effect selector, and edit, play or delete saved effects.
- Play a Lepro app favourite, or edit a copy of it and save that as an effect. Favourites themselves can't be changed from Home Assistant.
- Copy the pattern text for an automation, or paste one in to edit it.
- **Describe a design** in words (for example "Christmas: red, gold, white and green, chasing slowly") and **Generate** puts a design on the strip to tweak, simulate and save. This needs an AI Task integration in Home Assistant, such as OpenAI, Google Gemini, Anthropic or Ollama; if the AI miscounts the LEDs, the design is stretched to fit and the page says so.

White patterns are available on E1 lights. The designer edits single-section patterns; EE1 two-section patterns can be played and deleted there but not edited.

### Connectivity and device settings

Each supported device has a **Cloud connection** diagnostic entity. It shows the device's reported connection to Lepro; if Home Assistant loses its own cloud connection, the entity becomes unavailable. Before a device has supplied its online state, it can show unknown.

P1 plug settings and STV1 backlight settings appear as additional configuration entities on their devices.

## Automations

Use the light's **Effect** selector in automations to choose a favourite, then adjust brightness independently. See the [automation examples](docs/AUTOMATIONS.md) for cycling favourites with a button and scheduling an exact pattern.

## Updating

Open the Lepro Cloud repository in Marketplace to install an available update, then restart Home Assistant.

If a published release has not appeared yet, choose **Update information** from the repository's menu in Marketplace. The update should then appear.

## Troubleshooting

### A device is missing or unavailable

Confirm the device is accessible in the Lepro app using the same account. Check Home Assistant's Lepro Cloud integration for connection or reauthentication messages. When reporting a discovery problem, include the product series and firmware version.

### Home Assistant asks you to sign in again

Complete the reauthentication prompt using the same Lepro account email address and password.

### Reporting a problem

[Open an issue](https://github.com/Wheemer/lepro-cloud/issues) with your Home Assistant version, integration version, device model and firmware, what you tried, and what happened.

For debug logs, add this to your Home Assistant logger configuration:

```yaml
logger:
  logs:
    custom_components.lepro_cloud: debug
```

Remove account credentials, tokens and other personal information before sharing logs. Integration diagnostics are available from the integration's menu in Home Assistant.

## Documentation

- [Release notes](https://github.com/Wheemer/lepro-cloud/releases)
- [Protocol reference](docs/PROTOCOL.md)
- [Development guide](DEVELOPMENT.md)

## License

Released under the [MIT License](LICENSE). Lepro names, logos and product artwork belong to their respective owners.

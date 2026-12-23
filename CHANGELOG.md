# Changelog

Release notes are maintained in [docs/releases](docs/releases) and on
[GitHub Releases](https://github.com/Wheemer/lepro-cloud/releases).
The entries below are historical; use the README for current setup instructions.

## v0.2.13-13 prerelease

See the [full release notes](docs/releases/v0.2.13-13.md) for the original S1 query baseline and public configuration request restoration.

## v0.2.13-12 prerelease

See the [full release notes](docs/releases/v0.2.13-12.md) for restored MQTT TLS negotiation with certificate verification.

## v0.2.13-11 prerelease

See the [full release notes](docs/releases/v0.2.13-11.md) for restored connection setup and S1 callback execution.

## v0.2.13-10 prerelease

See the [full release notes](docs/releases/v0.2.13-10.md) for restoration of the working S1 communication sequence.

## v0.2.13-9 prerelease

See the [full release notes](docs/releases/v0.2.13-9.md) for subscription-ready MQTT startup reads and diagnostic failure handling.

## v0.2.13-8 prerelease

See the [full release notes](docs/releases/v0.2.13-8.md) for the full APK request audit corrections across product families.

## v0.2.13-7 prerelease

See the [full release notes](docs/releases/v0.2.13-7.md) for APK-aligned S1 startup and recovery requests.

## v0.2.13-6 prerelease

See the [full release notes](docs/releases/v0.2.13-6.md) for restored S1 length GETs and separate power GETs during recovery.

## v0.2.13-5 prerelease

See the [full release notes](docs/releases/v0.2.13-5.md) for startup context and MQTT routing identity diagnostics.

## v0.2.13-4 prerelease

See the [full release notes](docs/releases/v0.2.13-4.md) for diagnostic wildcard MQTT subscriptions.

## v0.2.13-3 prerelease

See the [full release notes](docs/releases/v0.2.13-3.md) for per-device MQTT startup diagnostics.

## v0.2.13-2 prerelease

See the [full release notes](docs/releases/v0.2.13-2.md) for the corrected S1 power-and-length request and recovery coverage.

## v0.2.13-1 prerelease

See the [full release notes](docs/releases/v0.2.13-1.md) for S1 startup timing, length-query routing, endpoint compatibility and integration categories.

## v0.2.12

See the [full release notes](docs/releases/v0.2.12.md) for restored S1 startup reads, effect-save readiness and the supported manual save workflow.

## v0.2.11

See the [full release notes](docs/releases/v0.2.11.md) for saved-effect playback, startup token recovery, S1 capture changes, endpoint validation and known limitations.

## v0.2.11-5 prerelease

- Fix startup rejection of AWS IoT brokers returned by Lepro profiles. Keep port 8883, TLS verification and certificate-download restrictions.
- Preserve endpoint-validation reasons in sanitized logging and distinguish MQTT setup failure stages.

## v0.2.11-4 prerelease

- Restrict MQTT certificate downloads and every redirect to HTTPS on Lepro subdomains, using port 443. Send account authentication only to the active API origin.
- Reject MQTT broker endpoints outside Lepro subdomains or TLS port 8883 before creating a connection.
- Add bounded individual S1 state reads and ordinary split-reply capture, retaining fresh-brightness confirmation. These changes are covered by simulated regressions; first-save recovery on the affected physical strip is not yet confirmed.

## Release history

- [v0.2.11-5 prerelease](docs/releases/v0.2.11-5.md): corrects AWS IoT startup rejection and preserves safe diagnostic reasons.

- [v0.2.11-4 prerelease](docs/releases/v0.2.11-4.md): S1 capture reads, MQTT endpoint validation and documentation updates.
- [v0.2.11-3 prerelease](docs/releases/v0.2.11-3.md): includes the device-page Play saved effect control. E1-Plus-60 confirmation remains outstanding.
- [v0.2.10 stable](docs/releases/v0.2.10.md): see the full release notes for product controls, saved effects and connection recovery.
- [All intervening release notes](docs/releases).

### Current account setup

Setup uses a Lepro email address and password. The experimental app/Apple authorization flow advertised in v0.2.0 was subsequently removed from new setup. See [account setup and sharing](README.md#use-a-separate-account-for-home-assistant) and [legacy app-linked entries](docs/app-authorization.md). Historical release entries do not describe currently available setup methods.

## v0.2.0

This release improves device controls, account recovery and connection reliability, and adds authorization through the Lepro app.

### Highlights

- 🔐 Adds setup through the Lepro app for accounts using Apple sign-in, with automatic session renewal and account identity checks. Email and password setup remains available.
- 💡 Preserves active effects when adjusting brightness, including saved multipart patterns, and corrects product-specific brightness ranges and colour controls.
- 🎨 Improves favourite-effect updates, product-family effect selection and capability detection, with a bundled 70-product fallback catalog and complete bulb presets.
- 🔌 Corrects P1 memory, lock and indicator controls.
- 👥 Improves shared-account discovery and keeps devices, favourites and capabilities updated when they change.
- 🔄 Improves expired-session recovery, regional migration and MQTT certificate and secret renewal.
- 📡 Fixes MQTT state handling and connectivity reporting, retries unanswered startup state queries, and prevents stale connections from restoring incorrect availability.
- 🏷️ Preserves friendly names, entity IDs and supported controls during upgrades and reloads.
- 🛠️ Improves setup, unload and reload cleanup, reauthentication, and privacy-safe diagnostics.
- 📦 Strengthens release ZIP validation for translations, branding and required authentication assets, with expanded Home Assistant regression checks.

### Compatibility

Requires Home Assistant 2026.4.0 or newer.

Apple-linked iPhone approval and return still needs confirmation on a physical device. The authorization exchange and password-free renewal have been tested on server.

Existing email and password accounts do not need to be configured again.

## v0.1.3

### Fixed

- Device names now omit Lepro's opaque four-character suffix in Home Assistant.
- Initial setup reuses the successful sign-in session instead of immediately logging in again.

## v0.1.1

### Changed

- Initial setup now asks Lepro which regional server belongs to the account before logging in.
- The region is no longer shown during initial setup.
- Configure keeps the selected region available as a manual override.

## v0.1.0

First public release of the Lepro Cloud custom integration for Home Assistant.

### Added

- Account setup using Lepro Home credentials and region selection.
- Cloud discovery and control for supported Lepro Wi-Fi lights and plugs.
- Brightness, colour, colour-temperature, and effect controls where supported by the product.
- App-provided scenes and saved favourite effects in the light Effect selector.
- RGBIC-strip, TV-backlight, and multi-part table-lamp effect handling.

### Reliability

- Effect brightness preserves the supplied colour payload.
- Saved effects load across every page returned by Lepro.
- Strip-light and legacy-scene selection follow the Lepro Home app fallback behavior.

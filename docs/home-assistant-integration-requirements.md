# Home Assistant Integration Requirements

Reference checklist of official Home Assistant, Hassfest, and HACS requirements for developing and maintaining **ha-movistar-askey**.

Sources:
- [Home Assistant Integration Quality Scale](https://developers.home-assistant.io/docs/core/integration-quality-scale/checklist/)
- [Home Assistant Hassfest](https://developers.home-assistant.io/docs/development_validation/#hassfest)
- [HACS Integration Publishing](https://hacs.xyz/docs/publish/integration/)

---

## 1. Repository & HACS Requirements

* **Single integration per repository**: All integration code lives in `custom_components/<domain>/`.
* **`hacs.json` in repository root**:
  * Required: `name`.
  * Recommended: `hacs`, `homeassistant` (minimum version), `render_readme`.
* **`README.md` in repository root**: Must document what the integration does, supported hardware, installation, configuration parameters, entities, events, and removal.
* **Releases**: GitHub release tags must match `version` in `custom_components/<domain>/manifest.json`.
* **Brand assets**: Provide `icon.png` / `logo.png` in `custom_components/<domain>/brand/` (or Home Assistant Brands).

---

## 2. `manifest.json` & Hassfest Rules

Hassfest (`home-assistant/actions/hassfest`) validates metadata and file structure on every push/PR:

* **Key ordering**: `domain` and `name` MUST be first; all remaining keys MUST be sorted alphabetically.
* **Required keys for custom integrations**:
  * `domain` (matches folder name, lowercase + underscores)
  * `name`
  * `codeowners` (GitHub handles prefixed with `@`)
  * `config_flow` (`true`)
  * `documentation` (URL)
  * `integration_type` (`hub`, `device`, `service`, etc.)
  * `iot_class` (`local_polling`, `local_push`, `cloud_polling`, etc.)
  * `issue_tracker` (URL)
  * `requirements` (list of PyPI packages with version specifiers)
  * `version` (SemVer string matching release tag)

---

## 3. Localization (`strings.json` & `translations/`) & Icons (`icons.json`)

* **No hardcoded English names or icons in Python**:
  * Entities MUST set `_attr_has_entity_name = True` and use `translation_key` (not hardcoded `_attr_name` or `_attr_icon`).
* **`strings.json` & `translations/`**:
  * Translation files MUST live in `translations/` (e.g., `translations/en.json`, `translations/es.json`), never `.translations/`.
  * `strings.json` is the source of truth; `translations/en.json` MUST stay in sync with `strings.json`.
  * All entity keys (`entity.<platform>.<translation_key>`), config/options flow steps, errors, aborts, issues, selectors, and `exceptions.<key>.message` MUST be valid and referenced consistently.
* **`icons.json`**:
  * Map entity icons (and state-specific icons) under `entity.<platform>.<translation_key>` in `icons.json`.

---

## 4. Home Assistant Integration Quality Scale

### Bronze (Baseline)
* **Config Flow (`config-flow`, `test-before-setup`)**: UI setup via `ConfigFlow`, validating connection and credentials before creating the entry; `unique_id` prevents duplicate entries.
* **Runtime Data (`runtime-data`)**: Store coordinator/client on `entry.runtime_data` with a typed `ConfigEntry[...]`, never in `hass.data[DOMAIN]`.
* **Common Modules & Platforms**: Use standard platforms (`sensor`, `binary_sensor`, `device_tracker`, `button`, `switch`, `time`, `select`, `event`, etc.) and `EntityDescription` dataclasses.
* **Non-blocking Async I/O**: Never perform blocking network or file I/O on the event loop.
* **Tests & Docs**: Config flow test coverage and clear user documentation.

### Silver
* **Unloading (`config-entry-unloading`)**: Implement `async_unload_entry` cleanly: unload all platforms, cancel timers/listeners, and close HTTP/SSH clients.
* **Reauthentication (`reauthentication-flow`)**: Raise `ConfigEntryAuthFailed` on invalid credentials and implement `async_step_reauth` / `async_step_reauth_confirm`.
* **Entity Availability (`entity-unavailable`)**: Mark entities unavailable when communication fails (or keep `available=True` only when intentionally reporting offline state, e.g., `router_reachable`).
* **Action Exceptions (`action-exceptions`)**: User-triggered actions (buttons, switches, services) MUST raise `HomeAssistantError` with `translation_domain=DOMAIN` and `translation_key` on failure.
* **Logging**: Log connection loss once at warning/error level; avoid spamming logs on repeated polling failures.

### Gold
* **Reconfiguration (`reconfiguration-flow`)**: Support `async_step_reconfigure` and `OptionsFlow` without forcing users to delete and re-add the integration.
* **Entity & Icon Translations (`entity-translations`, `icon-translations`)**: Full `strings.json` + `translations/*.json` + `icons.json` coverage, including enum states and `select` options.
* **Devices & Hierarchy (`devices`)**: Register parent/child devices in `device_registry` with `identifiers`, `connections`, `via_device`, `sw_version`, `hw_version`.
* **Diagnostics (`diagnostics`)**: Implement `diagnostics.py` (`async_get_config_entry_diagnostics`) and redact all sensitive fields (passwords, keys, tokens, serial numbers, IPs/MACs where appropriate) via `async_redact_data`.
* **Stale Entities & Repairs**: Clean up stale state and raise `issue_registry` repairs for persistent issues.
* **Extensive Tests**: Unit and integration tests covering parsers, coordinator edge cases, entities, config flow, and error paths.

### Platinum
* **Strict Static Typing**: Full type annotations across the codebase (`from __future__ import annotations`, typed `ConfigEntry`, typed `CoordinatorEntity`).
* **Efficient Session & Resource Reuse**: Reuse HTTP sessions with `TCPConnector(force_close=True)` where devices drop keep-alive sockets on reboot, and avoid redundant polling churn.

# Automating Lepro lights

Use the light's existing Effect selector in automations. Replace the example entity IDs and effect names with your own. App favourites and Home Assistant saved effects use the names shown in that selector, including the `(HA)` suffix.

## Play a saved effect

In the automation editor, add a **Light: Turn on** action, choose the light, and select its effect. The equivalent YAML is:

```yaml
action: light.turn_on
target:
  entity_id: light.eaves
data:
  effect: Christmas (HA)
```

## Dim the active effect

Send brightness alone to keep the active supported effect:

```yaml
action: light.turn_on
target:
  entity_id: light.eaves
data:
  brightness_pct: 35
```

Choose an effect first if you want a specific pattern. A brightness action can turn an off light on; add an automation condition if it should run only while the light is already on.

## Cycle through favourites with a button

Create a script in **Settings → Automations & scenes → Scripts**, switch its editor to YAML, and use:

```yaml
alias: Cycle Lepro favourites
mode: queued
max: 10
sequence:
  - variables:
      light_entity: light.eaves
      favourites:
        - Christmas (HA)
        - Warm evening (HA)
        - Rainbow
  - condition: template
    value_template: >-
      {{ states(light_entity) not in ['unknown', 'unavailable'] }}
  - variables:
      available_effects: "{{ state_attr(light_entity, 'effect_list') or [] }}"
      current_effect: "{{ state_attr(light_entity, 'effect') }}"
  - variables:
      choices: "{{ favourites | select('in', available_effects) | list }}"
  - condition: template
    value_template: "{{ choices | length > 0 }}"
  - variables:
      next_effect: >-
        {% if current_effect in choices %}
          {{ choices[(choices.index(current_effect) + 1) % (choices | length)] }}
        {% else %}
          {{ choices[0] }}
        {% endif %}
  - action: light.turn_on
    target:
      entity_id: "{{ light_entity }}"
    data:
      effect: "{{ next_effect }}"
```

Call the script from a physical button's automation. Create a separate copy for each light so its choices and current effect remain independent. Missing effects are skipped and an empty list sends nothing. Wait for the light to report a change before pressing again; cycling uses its reported effect.

## Schedule an exact pattern

```yaml
alias: Evening eaves pattern
triggers:
  - trigger: sun
    event: sunset
actions:
  - action: light.turn_on
    target:
      entity_id: light.eaves
    data:
      effect: Christmas (HA)
      brightness_pct: 40
mode: single
```

This selects the named pattern explicitly rather than depending on which pattern the Lepro app last played. Both accounts and product capabilities still determine which app favourites appear. For S1 strips using **Save current effect**, save the effect in Home Assistant before referring to its `(HA)` name.

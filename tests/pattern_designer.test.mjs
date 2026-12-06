import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

let Designer;
const source = new URL(
  "../custom_components/lepro_cloud/frontend/pattern-designer.js",
  import.meta.url,
);
runInNewContext(readFileSync(source, "utf8"), {
  HTMLElement: class {},
  customElements: {
    get() {},
    define(_name, implementation) {
      Designer = implementation;
    },
  },
});

for (const [handler, service] of [
  ["_play", "play_pattern"],
  ["_save", "save_effect"],
]) {
  test(`${service} keeps the target and brightness from click time`, async () => {
    const panel = Object.create(Designer.prototype);
    const commands = [];
    let completeBuild;
    panel._hass = {
      callWS: () => new Promise((resolve) => { completeBuild = resolve; }),
      callService: (...args) => commands.push(args),
    };
    panel.shadowRoot = {
      querySelector: (selector) => selector === "#name" ? { value: "Roof" } : null,
    };
    panel._lights = [{ entity_id: "light.first", effects: [] }];
    panel._entityId = "light.first";
    panel._brightness = 25;
    panel._leds = ["FF0000"];
    panel._setStatus = () => {};
    panel._refresh = async () => {};

    const action = panel[handler]();
    panel._entityId = "light.second";
    panel._brightness = 75;
    completeBuild({ pattern: "pattern-for-first" });
    await action;

    const data = { pattern: "pattern-for-first", brightness_pct: 25 };
    if (service === "save_effect") data.name = "Roof";
    assert.deepEqual(JSON.parse(JSON.stringify(commands)), [
      ["lepro_cloud", service, data, { entity_id: "light.first" }],
    ]);
  });
}

// Lepro Cloud pattern designer: a sidebar panel for eaves-light patterns.
//
// Holds no pattern grammar. Patterns are built and described by the
// integration's lepro_cloud/designer/* websocket commands, then played and
// saved through the lepro_cloud actions, which check them against the light.

const MOTION_LABELS = {
  steady: "Steady",
  breathe: "Breathe",
  rightward: "Rightward",
  leftward: "Leftward",
  gradient: "Gradient",
  circle: "Circle",
};
const MOVING = new Set(["breathe", "rightward", "leftward", "gradient", "circle"]);
const PALETTES = {
  rgb: ["FF0000", "00FF00", "0000FF", "FFA000", "FF00FF", "00FFFF", "000000"],
  // BBTT: brightness byte, then temperature byte where ff is coolest.
  white: ["4000", "00ff"],
};
// Named shades of white. In colour mode they are mixed from RGB at the usual
// colour-temperature values. In white mode they use the light's temperature
// byte: the app wrote ff for 6500K and 56 for 3996K, which fits a straight
// line from 00 at 2700K.
const WHITES = [
  { name: "Warm white", kelvin: 2700, rgb: "FFA757", white: "ff00" },
  { name: "Soft white", kelvin: 3000, rgb: "FFB16E", white: "ff14" },
  { name: "Natural white", kelvin: 4000, rgb: "FFCEA6", white: "ff57" },
  { name: "Daylight", kelvin: 5000, rgb: "FFE4CE", white: "ff9a" },
  { name: "Cool white", kelvin: 6500, rgb: "FFF9FD", white: "ffff" },
  { name: "Pure white", kelvin: null, rgb: "FFFFFF", white: null },
];
// Accept #RRGGBB, RRGGBB or the short #RGB for colours, and BBTT for whites.
function parseHex(kind, text) {
  let hex = text.trim().replace(/^#/, "");
  if (kind === "rgb" && /^[0-9a-f]{3}$/i.test(hex)) hex = [...hex].map((c) => c + c).join("");
  const width = kind === "rgb" ? 6 : 4;
  if (!new RegExp(`^[0-9a-f]{${width}}$`, "i").test(hex)) return null;
  return kind === "rgb" ? hex.toUpperCase() : hex.toLowerCase();
}

const knownColours = (kind, custom) =>
  PALETTES[kind].concat(WHITES.map((white) => white[kind]).filter(Boolean), custom[kind]);
const OFF = { rgb: "000000", white: "00ff" };
const ROW = 10;
const UNDO_LIMIT = 50;
const MODES = [
  { mode: "draw", icon: "mdi:brush", label: "Draw" },
  { mode: "fill", icon: "mdi:format-color-fill", label: "Fill" },
  { mode: "erase", icon: "mdi:eraser", label: "Erase" },
];

const escapeHtml = (value) =>
  String(value).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// Approximate on-screen colour of one LED as [r, g, b].
function rgbOf(kind, colour) {
  if (kind === "rgb") return [0, 2, 4].map((i) => parseInt(colour.slice(i, i + 2), 16));
  const level = parseInt(colour.slice(0, 2), 16) / 255;
  const cool = parseInt(colour.slice(2, 4), 16) / 255;
  if (level === 0) return [17, 17, 17];
  const mix = (warm, cold) => Math.round((warm + (cold - warm) * cool) * (0.2 + 0.8 * level));
  return [mix(255, 205), mix(170, 222), mix(90, 255)];
}

function cssColour(kind, colour) {
  return kind === "rgb" ? `#${colour}` : `rgb(${rgbOf(kind, colour).join(", ")})`;
}

// The simulation is a guide, not a copy of the firmware: speed is read as
// milliseconds per LED step, Circle steps like Rightward, Gradient blends as
// it steps, and Breathe fades the whole pattern in and out.
function simulatedFrame(kind, leds, motion, speed, brightness, elapsed) {
  const count = leds.length;
  const source = leds.map((colour) => rgbOf(kind, colour));
  const steps = elapsed / speed;
  const whole = Math.floor(steps);
  const at = (index) => source[((index % count) + count) % count];
  let frame;
  if (motion === "rightward" || motion === "circle") frame = source.map((_, i) => at(i - whole));
  else if (motion === "leftward") frame = source.map((_, i) => at(i + whole));
  else if (motion === "gradient") {
    const part = steps - whole;
    frame = source.map((_, i) => {
      const [a, b] = [at(i - whole), at(i - whole - 1)];
      return a.map((value, c) => value + (b[c] - value) * part);
    });
  } else frame = source;
  let level = 0.2 + 0.8 * (brightness / 100);
  if (motion === "breathe") level *= 0.05 + 0.95 * (0.5 - 0.5 * Math.cos((2 * Math.PI * steps) / 40));
  return frame.map((rgb) => `rgb(${rgb.map((value) => Math.round(value * level)).join(", ")})`);
}

class LeproPatternDesigner extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._lights = [];
    this._motions = Object.keys(MOTION_LABELS);
    this._speedRange = { min: 0x40, max: 0x1000, default: 0x7e };
    this._entityId = null;
    this._kind = "rgb";
    this._leds = [];
    this._colour = { rgb: "FF0000", white: "ff00" };
    this._custom = { rgb: [], white: [] };
    this._motion = "steady";
    this._speed = 0x7e;
    this._brightness = 100;
    this._name = "";
    this._pattern = "";
    this._status = { text: "", error: false };
    this._watchKey = "";
    this._painting = false;
    this._armedDelete = null;
    this._history = [];
    this._stroke = null;
    this._mode = "draw";
    this._aiTasks = [];
    this._aiTask = "";
    this._prompt = "";
    this._generating = false;
    this._onKey = (event) => {
      const target = event.composedPath()[0];
      const typing = target && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName);
      if (!typing && (event.ctrlKey || event.metaKey) && !event.shiftKey && event.key.toLowerCase() === "z") {
        event.preventDefault();
        this._undo();
      }
    };
  }

  connectedCallback() {
    window.addEventListener("keydown", this._onKey);
  }

  disconnectedCallback() {
    window.removeEventListener("keydown", this._onKey);
    this._stopSimulation();
  }

  // ---- simulation -------------------------------------------------------------

  _toggleSimulation() {
    if (this._simulating) this._stopSimulation();
    else {
      this._simulating = true;
      this._simulationStart = performance.now();
      const tick = (now) => {
        if (!this._simulating) return;
        this._drawSimulation(now - this._simulationStart);
        this._frame = requestAnimationFrame(tick);
      };
      this._frame = requestAnimationFrame(tick);
    }
    this._showSimulation();
  }

  _stopSimulation() {
    this._simulating = false;
    if (this._frame) cancelAnimationFrame(this._frame);
    this._frame = null;
    this._showSimulation();
  }

  _showSimulation() {
    const preview = this.shadowRoot.querySelector("#preview");
    const button = this.shadowRoot.querySelector("#simulate");
    if (preview) preview.hidden = !this._simulating;
    if (button) button.innerHTML = this._simulating
      ? `<ha-icon icon="mdi:stop"></ha-icon>Stop`
      : `<ha-icon icon="mdi:play-circle-outline"></ha-icon>Simulate`;
  }

  // Reads the live design every frame, so edits show while it runs.
  _drawSimulation(elapsed) {
    const preview = this.shadowRoot.querySelector("#preview");
    if (!preview) return;
    if (preview.querySelectorAll(".cell").length !== this._leds.length) {
      this._layoutStrip(preview, () => "");
    }
    const colours = simulatedFrame(this._kind, this._leds, this._motion, this._speed, this._brightness, elapsed);
    preview.querySelectorAll(".cell").forEach((cell) => (cell.style.background = colours[Number(cell.dataset.i)]));
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    const menu = this.shadowRoot.querySelector("ha-menu-button");
    if (menu) menu.hass = hass;
    if (first) this._refresh();
    else if (this._key() !== this._watchKey) this._refresh();
  }

  set narrow(narrow) {
    this._narrow = narrow;
    const menu = this.shadowRoot.querySelector("ha-menu-button");
    if (menu) menu.narrow = narrow;
  }

  set panel(_panel) {}
  set route(_route) {}

  // Saved effects change when this panel or anything else saves or deletes.
  _key() {
    return this._lights
      .map((light) => {
        const attrs = this._hass?.states[light.entity_id]?.attributes || {};
        return `${light.entity_id}:${attrs.led_count}:${(attrs.custom_effects || []).join("|")}`;
      })
      .join(";");
  }

  get _light() {
    return this._lights.find((light) => light.entity_id === this._entityId) || null;
  }

  async _refresh() {
    try {
      const result = await this._hass.callWS({ type: "lepro_cloud/designer/lights" });
      this._lights = result.lights;
      this._motions = result.motions;
      this._speedRange = result.speed;
      this._aiTasks = result.ai_tasks || [];
      if (this._aiTask && !this._aiTasks.some((task) => task.entity_id === this._aiTask)) this._aiTask = "";
      if (!this._light && this._lights.length) {
        this._entityId = this._lights[0].entity_id;
        this._speed = this._speedRange.default;
      }
      this._fitStrip();
      this._watchKey = this._key();
    } catch (err) {
      this._setStatus(err.message || String(err), true, false);
    }
    this._render();
  }

  // Keep one colour per LED; a new LED count starts a fresh, all-off strip.
  _fitStrip() {
    const light = this._light;
    if (!light) return;
    if (!light.kinds.includes(this._kind)) this._kind = light.kinds[0];
    const count = light.led_count || 0;
    if (this._leds.length !== count) {
      this._leds = Array(count).fill(OFF[this._kind]);
      // Earlier steps were for another LED count.
      this._history = [];
    }
  }

  _runs() {
    const runs = [];
    for (const colour of this._leds) {
      const last = runs[runs.length - 1];
      if (last && last.colour === colour) last.length += 1;
      else runs.push({ colour, length: 1 });
    }
    return runs;
  }

  async _build() {
    const result = await this._hass.callWS({
      type: "lepro_cloud/designer/build",
      kind: this._kind,
      runs: this._runs(),
      motion: this._motion,
      speed: this._speed,
    });
    this._pattern = result.pattern;
    const box = this.shadowRoot.querySelector("#pattern");
    if (box) box.value = this._pattern;
    return this._pattern;
  }

  _setStatus(text, error = false, render = true) {
    this._status = { text, error };
    if (!render) return;
    const status = this.shadowRoot.querySelector("#status");
    if (status) {
      status.textContent = text;
      status.classList.toggle("error", error);
    }
  }

  async _run(action, done) {
    try {
      await action();
      if (done) this._setStatus(done);
    } catch (err) {
      this._setStatus(err.message || String(err), true);
    }
  }

  // ---- editing --------------------------------------------------------------

  // Undo covers the strip, colour mode and motion. Speed is restored only when
  // undoing a load, since the slider itself does not record steps.
  _snapshot() {
    return { kind: this._kind, leds: [...this._leds], motion: this._motion, speed: this._speed };
  }

  _remember(snapshot = this._snapshot()) {
    this._history.push(snapshot);
    if (this._history.length > UNDO_LIMIT) this._history.shift();
    const button = this.shadowRoot.querySelector("#undo");
    if (button) button.disabled = false;
  }

  _undo() {
    const previous = this._history.pop();
    if (!previous) return;
    Object.assign(this, {
      _kind: previous.kind,
      _leds: previous.leds,
      _motion: previous.motion,
    });
    if (previous.loaded) this._speed = previous.speed;
    this._render();
    this._setStatus("Undone");
  }

  // Draw paints the chosen colour, Erase turns LEDs off.
  _paint(index) {
    const colour = this._mode === "erase" ? OFF[this._kind] : this._colour[this._kind];
    if (index < 0 || index >= this._leds.length || this._leds[index] === colour) return;
    // A whole drag is one step, recorded only once it changes an LED.
    if (this._stroke) {
      this._remember(this._stroke);
      this._stroke = null;
    }
    this._leds[index] = colour;
    const cell = this.shadowRoot.querySelector(`.cell[data-i="${index}"]`);
    if (cell) cell.style.background = cssColour(this._kind, colour);
  }

  // Paint bucket: recolour the unbroken block of the tapped LED's colour.
  _fill(index) {
    const colour = this._colour[this._kind];
    const target = this._leds[index];
    if (index < 0 || target === undefined || target === colour) return;
    this._remember();
    let start = index;
    let end = index;
    while (start > 0 && this._leds[start - 1] === target) start -= 1;
    while (end < this._leds.length - 1 && this._leds[end + 1] === target) end += 1;
    for (let i = start; i <= end; i += 1) this._leds[i] = colour;
    this._renderStrip();
  }

  _cellAt(event) {
    const element = this.shadowRoot.elementFromPoint(event.clientX, event.clientY);
    return element && element.classList.contains("cell") ? Number(element.dataset.i) : -1;
  }

  _tool(name) {
    const count = this._leds.length;
    const before = this._snapshot();
    if (name === "clear") this._leds = Array(count).fill(OFF[this._kind]);
    if (name === "reverse") this._leds.reverse();
    if (name === "left") this._leds.push(this._leds.shift());
    if (name === "right") this._leds.unshift(this._leds.pop());
    if (name === "repeat") {
      const size = Number(this.shadowRoot.querySelector("#repeat").value);
      if (!(size >= 1 && size < count)) {
        this._setStatus(`Choose a block of 1 to ${count - 1} LEDs to repeat`, true);
        return;
      }
      this._leds = this._leds.map((_, index) => this._leds[index % size]);
    }
    if (before.leds.join() !== this._leds.join()) this._remember(before);
    this._renderStrip();
  }

  _setKind(kind) {
    if (kind === this._kind) return;
    this._remember();
    this._kind = kind;
    this._leds = this._leds.map(() => OFF[kind]);
    this._render();
  }

  async _generate() {
    const prompt = this._prompt.trim();
    if (this._generating) return;
    if (!prompt) {
      this._setStatus("Describe the design first", true);
      return;
    }
    const light = this._light;
    this._generating = true;
    this._stopSimulation();
    this._status = { text: "Generating a design…", error: false };
    this._render();
    try {
      const request = { type: "lepro_cloud/designer/generate", entity_id: light.entity_id, prompt };
      if (this._aiTask) request.ai_task = this._aiTask;
      const result = await this._hass.callWS(request);
      this._generating = false;
      this._pattern = "";
      this._load(result.design, result.name || undefined);
      const note = result.adjusted
        ? ` The AI gave ${result.covered} LEDs, so it was stretched to fit ${light.led_count}.`
        : "";
      this._setStatus(`Design ready. Simulate it, tweak it, then Play or Save.${note}`);
    } catch (err) {
      this._generating = false;
      this._status = { text: `Could not generate: ${err.message || err}`, error: true };
      this._render();
    }
  }

  _load(design, name, brightness) {
    const light = this._light;
    if (!design) {
      this._setStatus("This pattern has two sections (EE1). The designer can play or delete it, not edit it.", true);
      return;
    }
    if (!light.kinds.includes(design.kind)) {
      this._setStatus(`${light.name} does not take ${design.kind} patterns`, true);
      return;
    }
    const leds = design.runs.flatMap((run) => Array(run.length).fill(run.colour));
    const count = light.led_count || leds.length;
    this._remember({ ...this._snapshot(), loaded: true });
    this._kind = design.kind;
    this._leds = Array.from({ length: count }, (_, index) => leds[index] ?? OFF[design.kind]);
    this._motion = design.motion;
    this._speed = design.speed;
    if (name !== undefined) this._name = name;
    if (brightness !== undefined) this._brightness = brightness;
    for (const colour of new Set(leds)) {
      const known = knownColours(design.kind, this._custom);
      if (!known.some((c) => c.toLowerCase() === colour.toLowerCase())) this._custom[design.kind].push(colour);
    }
    this._render();
    this._setStatus(
      leds.length === count
        ? `Loaded ${name ? `"${name}"` : "pattern"}`
        : `Loaded, but it covers ${leds.length} LEDs and this light has ${count}`,
      leds.length !== count,
    );
  }

  // Speed is a delay: 0x40 fastest, 0x1000 slowest. The slider runs slow to
  // fast on a log scale so the useful fast end is not squeezed.
  _sliderFromSpeed(speed) {
    const { min, max } = this._speedRange;
    return Math.round((Math.log(max / speed) / Math.log(max / min)) * 100);
  }

  _speedFromSlider(value) {
    const { min, max } = this._speedRange;
    return Math.round(max * Math.pow(min / max, value / 100));
  }

  // ---- actions --------------------------------------------------------------

  _play() {
    const entityId = this._entityId;
    const brightness = this._brightness;
    return this._run(async () => {
      const pattern = await this._build();
      await this._hass.callService(
        "lepro_cloud",
        "play_pattern",
        { pattern, brightness_pct: brightness },
        { entity_id: entityId },
      );
    }, "Playing on the light");
  }

  _save() {
    const name = this.shadowRoot.querySelector("#name").value.trim();
    if (!name) {
      this._setStatus("Give the effect a name first", true);
      return;
    }
    this._name = name;
    const entityId = this._entityId;
    const brightness = this._brightness;
    const replacing = this._light.effects.some((effect) => effect.name === name);
    return this._run(async () => {
      const pattern = await this._build();
      await this._hass.callService(
        "lepro_cloud",
        "save_effect",
        { name, pattern, brightness_pct: brightness },
        { entity_id: entityId },
      );
      await this._refresh();
    }, `${replacing ? "Replaced" : "Saved"} "${name} (HA)"`);
  }

  // Plays an entry of the light's Effect list by its exact label.
  _playEffect(label) {
    return this._run(
      () => this._hass.callService("light", "turn_on", { effect: label }, { entity_id: this._entityId }),
      `Playing "${label}"`,
    );
  }

  _delete(name, button) {
    // Two presses, so a stray tap cannot delete an effect.
    if (this._armedDelete !== name) {
      this._armedDelete = name;
      button.textContent = "Confirm";
      button.classList.add("danger");
      setTimeout(() => {
        if (this._armedDelete === name) {
          this._armedDelete = null;
          button.textContent = "Delete";
          button.classList.remove("danger");
        }
      }, 3000);
      return;
    }
    this._armedDelete = null;
    return this._run(async () => {
      await this._hass.callService("lepro_cloud", "delete_effect", { name }, { entity_id: this._entityId });
      await this._refresh();
    }, `Deleted "${name} (HA)"`);
  }

  _importText() {
    const text = this.shadowRoot.querySelector("#pattern").value.trim();
    return this._run(async () => {
      const design = await this._hass.callWS({ type: "lepro_cloud/designer/describe", pattern: text });
      this._load(design);
    });
  }

  _copy() {
    return this._run(async () => {
      await navigator.clipboard.writeText(await this._build());
    }, "Pattern copied");
  }

  // ---- rendering ------------------------------------------------------------

  _renderStrip() {
    const strip = this.shadowRoot.querySelector("#strip");
    if (strip) this._layoutStrip(strip, (colour) => cssColour(this._kind, colour));
  }

  // Rows of ten (EE1: one 15-LED section per row) laid out as the strip
  // runs, like the Lepro app: the first row left to right, the next right to
  // left, joined by a loop of wire. Each row is labelled with its first LED,
  // on the side it starts from.
  _layoutStrip(element, background) {
    const row = this._light?.section || ROW;
    const count = this._leds.length;
    const rows = Math.ceil(count / row);
    // Columns: label, loop, the LEDs, loop, label.
    const columns = `2.5em 14px repeat(${row}, minmax(0, 36px)) 14px 2.5em`;
    const first = 3;
    const last = first + row - 1;
    let html = "";
    for (let r = 0; r < rows; r += 1) {
      const start = r * row;
      const size = Math.min(row, count - start);
      const forward = r % 2 === 0;
      const column = (j) => (forward ? first + j : last - j);
      const cells = Array.from({ length: size }, (_, j) => {
        const index = start + j;
        return `<div class="cell" data-i="${index}" title="LED ${index + 1}" style="grid-column:${column(j)};background:${background(this._leds[index])}"></div>`;
      }).join("");
      // The wire runs under the LEDs and out to any loop at either end.
      const loopFromBefore = r > 0;
      const loopToNext = r < rows - 1;
      const startSide = forward ? "left" : "right";
      const endSide = forward ? "right" : "left";
      const reaches = { left: Math.min(column(0), column(size - 1)), right: Math.max(column(0), column(size - 1)) };
      // The first row's wire leads in from the edge, as on the real strip.
      if (loopFromBefore || r === 0) reaches[startSide] = startSide === "left" ? first - 1 : last + 1;
      if (loopToNext) reaches[endSide] = endSide === "left" ? first - 1 : last + 1;
      const wire = `<div class="wire" style="grid-column:${reaches.left} / ${reaches.right + 1}"></div>`;
      const loop = loopToNext
        ? `<div class="loop ${endSide}" style="grid-column:${endSide === "left" ? first - 1 : last + 1}"></div>`
        : "";
      const label = `<div class="row-label ${startSide}" style="grid-column:${forward ? 1 : last + 2}">${start + 1}</div>`;
      html += `<div class="led-row" style="grid-template-columns:${columns}">${wire}${loop}${label}${cells}</div>`;
    }
    element.innerHTML = html;
  }

  _render() {
    const light = this._light;
    const kind = this._kind;
    const swatches = PALETTES[kind]
      .concat(this._custom[kind])
      .map(
        (colour) =>
          `<button class="swatch ${colour === this._colour[kind] ? "chosen" : ""}" data-colour="${colour}" title="${colour}" style="background:${cssColour(kind, colour)}"></button>`,
      )
      .join("");
    const whites = WHITES.filter((white) => white[kind])
      .map(
        (white) =>
          `<button class="white-chip ${white[kind] === this._colour[kind] ? "chosen" : ""}" data-colour="${white[kind]}" title="${white.kelvin ? `${white.kelvin}K` : "Full RGB white"}"><span class="dot" style="background:${cssColour(kind, white[kind])}"></span>${white.name}</button>`,
      )
      .join("");
    const current = this._colour[kind];
    const hexBox = `<label class="inline">Hex <input id="hex" class="hex" spellcheck="false" maxlength="${kind === "rgb" ? 7 : 5}"
      value="${kind === "rgb" ? `#${current}` : current}" placeholder="${kind === "rgb" ? "#FFA000" : "ff57"}"
      title="${kind === "rgb" ? "Colour code: #RRGGBB or #RGB" : "White code: brightness byte, then temperature byte (00 warm to ff cool)"}"></label>`;
    const picker =
      kind === "rgb"
        ? `<label class="inline">Custom <input id="custom" type="color" value="#${current.toLowerCase()}"></label>${hexBox}`
        : `<label class="inline">Brightness <input id="level" type="range" min="0" max="255" value="${parseInt(current.slice(0, 2), 16)}"></label>
           <label class="inline">Warm to cool <input id="cool" type="range" min="0" max="255" value="${parseInt(current.slice(2, 4), 16)}"></label>${hexBox}`;
    const effects = light
      ? light.effects
          .map(
            (effect, index) => `<li>
              <span class="effect-name">${escapeHtml(effect.name)} (HA)</span>
              <span class="row-actions">
                <button data-load="${index}" ${effect.design ? "" : "disabled"}>Edit</button>
                <button data-play="${index}">Play</button>
                <button data-delete="${index}">Delete</button>
              </span>
            </li>`,
          )
          .join("") || `<li class="muted">No saved effects yet</li>`
      : "";
    const favourites = light
      ? light.favourites
          .map(
            (favourite, index) => `<li>
              <span class="effect-name">${escapeHtml(favourite.name)}</span>
              <span class="row-actions">
                <button data-fav-load="${index}" ${favourite.design ? "" : "disabled"}
                  title="${favourite.design ? "Edit a copy, saved as an (HA) effect" : "Two-section pattern: play only"}">Edit copy</button>
                <button data-fav-play="${index}">Play</button>
              </span>
            </li>`,
          )
          .join("") || `<li class="muted">No Lepro favourites on this account for this light</li>`
      : "";

    this.shadowRoot.innerHTML = `
      <style>${STYLES}</style>
      <div class="toolbar">
        <ha-menu-button></ha-menu-button>
        <div class="title">Lepro patterns</div>
      </div>
      <div class="content">
        ${
          !this._lights.length
            ? `<div class="card"><p>No E1 or EE1 eaves lights found. ${escapeHtml(this._status.text)}</p></div>`
            : `
        <div class="card">
          <div class="row">
            <label>Light
              <select id="light">${this._lights
                .map((l) => `<option value="${l.entity_id}" ${l.entity_id === this._entityId ? "selected" : ""}>${escapeHtml(l.name)}</option>`)
                .join("")}</select>
            </label>
            <label>Colours
              <select id="kind">${light.kinds
                .map((k) => `<option value="${k}" ${k === kind ? "selected" : ""}>${k === "rgb" ? "Colour (RGB)" : "White"}</option>`)
                .join("")}</select>
            </label>
            ${light.model ? `<span class="badge" title="Light type">${escapeHtml(light.model)}</span>` : ""}
            <span class="muted">${light.led_count ? `${light.led_count} LEDs` : "Waiting for the light to report its LED count"}</span>
          </div>
          <div id="strip" class="strip mode-${this._mode}"></div>
          <div class="hint muted">Tap or drag across the LEDs to paint them with the chosen colour.</div>
          <div class="row palette">${swatches}</div>
          <div class="row whites"><span class="muted">Whites</span>${whites}</div>
          <div class="row">${picker}</div>
          <div class="row tools">
            ${MODES.map(
              (m) => `<button class="mode ${m.mode === this._mode ? "chosen" : ""}" data-mode="${m.mode}" title="${m.label}" aria-pressed="${m.mode === this._mode}"><ha-icon icon="${m.icon}"></ha-icon>${m.label}</button>`,
            ).join("")}
            <button id="undo" title="Undo (Ctrl+Z)" ${this._history.length ? "" : "disabled"}><ha-icon icon="mdi:undo"></ha-icon>Undo</button>
          </div>
          <div class="row tools">
            <button data-tool="clear">Clear</button>
            <button data-tool="reverse">Reverse</button>
            <button data-tool="left" title="Shift one LED left">&larr;</button>
            <button data-tool="right" title="Shift one LED right">&rarr;</button>
            <span class="inline">Repeat the first <input id="repeat" type="number" min="1" value="5"> LEDs
              <button data-tool="repeat">Repeat</button></span>
          </div>
        </div>
        <div class="card">
          <h3 class="ai-head">Describe a design <span class="ask-ai" title="Uses your Home Assistant AI Task service"><ha-icon icon="mdi:creation"></ha-icon>Ask AI</span></h3>
          ${
            this._aiTasks.length
              ? `<textarea id="prompt" class="prompt" rows="2" maxlength="1000" placeholder="e.g. Christmas: red, gold, white and green, chasing slowly">${escapeHtml(this._prompt)}</textarea>
          <div class="row">
            ${
              this._aiTasks.length > 1
                ? `<label>AI <select id="ai-task"><option value="">Automatic</option>${this._aiTasks
                    .map((t) => `<option value="${t.entity_id}" ${t.entity_id === this._aiTask ? "selected" : ""}>${escapeHtml(t.name)}</option>`)
                    .join("")}</select></label>`
                : `<span class="muted">Using ${escapeHtml(this._aiTasks[0].name)}</span>`
            }
            <button class="primary" id="generate" ${light.led_count && !this._generating ? "" : "disabled"}><ha-icon icon="mdi:creation"></ha-icon>${this._generating ? "Generating…" : "Generate"}</button>
          </div>
          <div class="hint muted">The design lands on the strip above, ready to tweak. Undo puts back what was there.</div>`
              : `<p class="muted">Needs an AI service in Home Assistant. Add an AI Task integration (OpenAI, Google Gemini, Anthropic or Ollama) under Settings &rarr; Devices &amp; services, then reopen this page.</p>`
          }
        </div>
        <div class="card">
          <div class="row">
            <label>Motion
              <select id="motion">${this._motions
                .map((m) => `<option value="${m}" ${m === this._motion ? "selected" : ""}>${MOTION_LABELS[m] || m}</option>`)
                .join("")}</select>
            </label>
            <label class="grow">Speed <span class="muted" id="speed-label">${MOVING.has(this._motion) ? `slow &larr; &rarr; fast` : "not used by Steady"}</span>
              <span class="slider">
                <input id="speed" type="range" min="0" max="100" value="${this._sliderFromSpeed(this._speed)}" ${MOVING.has(this._motion) ? "" : "disabled"}>
                <input id="speed-value" type="number" min="0" max="100" step="1" value="${this._sliderFromSpeed(this._speed)}" title="Speed, 0 (slowest) to 100 (fastest)" ${MOVING.has(this._motion) ? "" : "disabled"}>
              </span>
            </label>
            <label class="grow">Brightness <span class="muted" id="brightness-label">${this._brightness}%</span>
              <span class="slider">
                <input id="brightness" type="range" min="1" max="100" value="${this._brightness}">
                <input id="brightness-value" type="number" min="1" max="100" step="1" value="${this._brightness}" title="Brightness, 1 to 100%">
              </span>
            </label>
          </div>
          <div id="preview" class="strip preview" hidden></div>
          <div class="row">
            <button id="simulate" ${light.led_count ? "" : "disabled"}></button>
            <button class="primary" id="play" ${light.led_count ? "" : "disabled"}>Play on light</button>
            <input id="name" placeholder="Effect name" value="${escapeHtml(this._name)}">
            <button id="save" ${light.led_count ? "" : "disabled"}>Save as effect</button>
          </div>
          <div id="status" class="status ${this._status.error ? "error" : ""}">${escapeHtml(this._status.text)}</div>
        </div>
        <div class="card">
          <h3>Saved effects on ${escapeHtml(light.name)}</h3>
          <ul class="effects">${effects}</ul>
        </div>
        <div class="card">
          <h3>Lepro favourites</h3>
          <p class="muted">Saved in the Lepro app. Edit a copy here and save it as an (HA) effect; the favourite itself stays as it is.</p>
          <ul class="effects">${favourites}</ul>
        </div>
        <div class="card">
          <h3>Pattern text</h3>
          <textarea id="pattern" rows="3" spellcheck="false" placeholder="N01:P1...;">${escapeHtml(this._pattern)}</textarea>
          <div class="row">
            <button id="show">Show for this design</button>
            <button id="copy">Copy</button>
            <button id="import">Edit pasted pattern</button>
          </div>
        </div>`
        }
      </div>`;

    const menu = this.shadowRoot.querySelector("ha-menu-button");
    menu.hass = this._hass;
    menu.narrow = this._narrow;
    if (!light) return;
    this._renderStrip();
    this._bind();
    this._showSimulation();
  }

  _bind() {
    const $ = (selector) => this.shadowRoot.querySelector(selector);
    const strip = $("#strip");
    strip.addEventListener("pointerdown", (event) => {
      if (this._mode === "fill") {
        this._fill(this._cellAt(event));
        return;
      }
      this._painting = true;
      this._stroke = this._snapshot();
      this._paint(this._cellAt(event));
    });
    strip.addEventListener("pointermove", (event) => {
      if (this._painting) this._paint(this._cellAt(event));
    });
    for (const type of ["pointerup", "pointercancel", "pointerleave"]) {
      strip.addEventListener(type, () => {
        this._painting = false;
        this._stroke = null;
      });
    }

    $("#light").addEventListener("change", (event) => {
      this._entityId = event.target.value;
      this._fitStrip();
      this._render();
    });
    $("#kind").addEventListener("change", (event) => this._setKind(event.target.value));
    this.shadowRoot.querySelectorAll("[data-colour]").forEach((swatch) =>
      swatch.addEventListener("click", () => {
        this._colour[this._kind] = swatch.dataset.colour;
        this._render();
      }),
    );
    if (this._kind === "rgb") {
      $("#custom").addEventListener("change", (event) => {
        const colour = event.target.value.slice(1).toUpperCase();
        if (!knownColours("rgb", this._custom).includes(colour)) this._custom.rgb.push(colour);
        this._colour.rgb = colour;
        this._render();
      });
    } else {
      const white = () => {
        const hex = (id) => Number($(id).value).toString(16).padStart(2, "0");
        this._colour.white = `${hex("#level")}${hex("#cool")}`;
      };
      $("#level").addEventListener("input", white);
      $("#cool").addEventListener("input", white);
      for (const id of ["#level", "#cool"]) {
        $(id).addEventListener("change", () => {
          if (!knownColours("white", this._custom).includes(this._colour.white)) {
            this._custom.white.push(this._colour.white);
          }
          this._render();
        });
      }
    }
    $("#hex").addEventListener("change", (event) => {
      const colour = parseHex(this._kind, event.target.value);
      if (!colour) {
        this._setStatus(
          this._kind === "rgb"
            ? "Enter a colour code like #FFA000 or #F80"
            : "Enter a white code of 4 hex digits, like ff57",
          true,
        );
        return;
      }
      if (!knownColours(this._kind, this._custom).includes(colour)) this._custom[this._kind].push(colour);
      this._colour[this._kind] = colour;
      this._render();
    });
    $("#hex").addEventListener("keydown", (event) => {
      if (event.key === "Enter") event.target.blur();
    });
    this.shadowRoot.querySelectorAll("[data-tool]").forEach((button) =>
      button.addEventListener("click", () => this._tool(button.dataset.tool)),
    );
    $("#motion").addEventListener("change", (event) => {
      this._remember();
      this._motion = event.target.value;
      this._render();
    });
    // Each slider has a box to type the value; the two follow each other.
    const pair = (slider, box, min, max, apply) => {
      const read = (value) => Math.min(max, Math.max(min, Math.round(Number(value))));
      slider.addEventListener("input", () => {
        box.value = slider.value;
        apply(Number(slider.value));
      });
      box.addEventListener("input", () => {
        if (box.value === "" || !Number.isFinite(Number(box.value))) return;
        const value = read(box.value);
        slider.value = value;
        apply(value);
      });
      box.addEventListener("change", () => {
        // Settle an empty or out-of-range entry on the value in use.
        box.value = Number.isFinite(Number(box.value)) && box.value !== "" ? read(box.value) : slider.value;
        slider.value = box.value;
        apply(Number(box.value));
      });
      box.addEventListener("keydown", (event) => {
        if (event.key === "Enter") box.blur();
      });
    };
    pair($("#speed"), $("#speed-value"), 0, 100, (value) => (this._speed = this._speedFromSlider(value)));
    pair($("#brightness"), $("#brightness-value"), 1, 100, (value) => {
      this._brightness = value;
      $("#brightness-label").textContent = `${value}%`;
    });
    $("#name").addEventListener("input", (event) => (this._name = event.target.value));
    $("#pattern").addEventListener("input", (event) => (this._pattern = event.target.value));
    $("#undo").addEventListener("click", () => this._undo());
    $("#simulate").addEventListener("click", () => this._toggleSimulation());
    this.shadowRoot.querySelectorAll("[data-mode]").forEach((button) =>
      button.addEventListener("click", () => {
        this._mode = button.dataset.mode;
        this._render();
      }),
    );
    $("#play").addEventListener("click", () => this._play());
    $("#save").addEventListener("click", () => this._save());
    const prompt = $("#prompt");
    if (prompt) {
      prompt.addEventListener("input", () => (this._prompt = prompt.value));
      prompt.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) this._generate();
      });
      $("#ai-task")?.addEventListener("change", (event) => (this._aiTask = event.target.value));
      $("#generate").addEventListener("click", () => this._generate());
    }
    $("#show").addEventListener("click", () => this._run(() => this._build(), "Pattern shown below"));
    $("#copy").addEventListener("click", () => this._copy());
    $("#import").addEventListener("click", () => this._importText());

    const effects = this._light.effects;
    this.shadowRoot.querySelectorAll("[data-load]").forEach((button) =>
      button.addEventListener("click", () => {
        const effect = effects[Number(button.dataset.load)];
        this._pattern = effect.pattern;
        this._load(effect.design, effect.name, effect.brightness_pct);
      }),
    );
    this.shadowRoot.querySelectorAll("[data-play]").forEach((button) =>
      button.addEventListener("click", () => this._playEffect(`${effects[Number(button.dataset.play)].name} (HA)`)),
    );
    const favourites = this._light.favourites;
    this.shadowRoot.querySelectorAll("[data-fav-load]").forEach((button) =>
      button.addEventListener("click", () => {
        const favourite = favourites[Number(button.dataset.favLoad)];
        this._pattern = favourite.pattern;
        this._load(favourite.design, favourite.name, favourite.brightness_pct);
      }),
    );
    this.shadowRoot.querySelectorAll("[data-fav-play]").forEach((button) =>
      button.addEventListener("click", () => this._playEffect(favourites[Number(button.dataset.favPlay)].name)),
    );
    this.shadowRoot.querySelectorAll("[data-delete]").forEach((button) =>
      button.addEventListener("click", () => this._delete(effects[Number(button.dataset.delete)].name, button)),
    );
  }
}

const STYLES = `
  :host { display: block; min-height: 100vh; background: var(--primary-background-color); color: var(--primary-text-color); font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif); }
  .toolbar { display: flex; align-items: center; height: var(--header-height, 56px); padding: 0 12px; background: var(--app-header-background-color, var(--primary-color)); color: var(--app-header-text-color, #fff); }
  .title { font-size: 20px; margin-left: 8px; }
  .content { max-width: 1000px; margin: 0 auto; padding: 16px; display: grid; gap: 16px; }
  .card { background: var(--card-background-color, #fff); border-radius: var(--ha-card-border-radius, 12px); box-shadow: var(--ha-card-box-shadow, none); border: 1px solid var(--divider-color, #ddd); padding: 16px; }
  h3 { margin: 0 0 12px; font-weight: 500; }
  .row { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin-top: 12px; }
  label { display: flex; flex-direction: column; gap: 4px; font-size: 14px; }
  label.inline, .inline { flex-direction: row; align-items: center; gap: 8px; }
  .grow { flex: 1; min-width: 180px; }
  .muted { color: var(--secondary-text-color); font-size: 14px; }
  .hint { margin-top: 6px; }
  .strip[hidden] { display: none; }
  .preview .cell { cursor: default; transition: none; }
  #simulate { display: inline-flex; align-items: center; gap: 6px; }
  .strip { --row-gap: 10px; display: flex; flex-direction: column; gap: var(--row-gap); margin-top: 12px; padding: 8px; background: #000; border-radius: 8px; touch-action: none; user-select: none; }
  .led-row { display: grid; grid-template-rows: auto; justify-content: start; align-items: center; column-gap: 4px; }
  .led-row > * { grid-row: 1; }
  .row-label { color: #aaa; font-size: 12px; text-align: right; padding-right: 4px; }
  .row-label.right { text-align: left; padding: 0 0 0 4px; }
  .wire { align-self: center; height: 2px; background: rgba(255, 255, 255, 0.75); pointer-events: none; }
  .loop { position: relative; align-self: stretch; top: 50%; height: calc(100% + var(--row-gap)); box-sizing: border-box; border: 2px solid rgba(255, 255, 255, 0.75); pointer-events: none; }
  .loop.right { border-left: none; border-radius: 0 999px 999px 0; margin-left: -4px; }
  .loop.left { border-right: none; border-radius: 999px 0 0 999px; margin-right: -4px; }
  .cell { position: relative; z-index: 1; }
  .mode-fill .cell { cursor: cell; }
  .mode-erase .cell { cursor: not-allowed; }
  button.mode, #undo { display: inline-flex; align-items: center; gap: 6px; }
  button.mode.chosen { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); }
  ha-icon { --mdc-icon-size: 20px; }
  .badge { padding: 2px 10px; border-radius: 12px; font-size: 13px; font-weight: 500; background: var(--primary-color); color: var(--text-primary-color, #fff); }
  .cell { aspect-ratio: 1; border-radius: 50%; cursor: crosshair; box-shadow: inset 0 0 0 1px rgba(255,255,255,0.15); }
  .swatch { width: 32px; height: 32px; border-radius: 50%; padding: 0; border: 2px solid var(--divider-color, #ccc); cursor: pointer; }
  .swatch.chosen { border: 3px solid var(--primary-color); transform: scale(1.1); }
  .white-chip { display: inline-flex; align-items: center; gap: 6px; border-radius: 16px; }
  .white-chip.chosen { border: 2px solid var(--primary-color); }
  .dot { width: 16px; height: 16px; border-radius: 50%; box-shadow: inset 0 0 0 1px rgba(0,0,0,0.25); }
  button { font: inherit; padding: 6px 12px; border-radius: 8px; border: 1px solid var(--divider-color, #ccc); background: var(--secondary-background-color, #eee); color: var(--primary-text-color); cursor: pointer; }
  button.primary { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); }
  button.danger { background: var(--error-color, #db4437); color: #fff; border-color: var(--error-color, #db4437); }
  button:disabled { opacity: 0.5; cursor: default; }
  select, input:not([type]), input[type="number"], textarea { font: inherit; padding: 6px 8px; border-radius: 8px; border: 1px solid var(--divider-color, #ccc); background: var(--card-background-color, #fff); color: var(--primary-text-color); }
  input[type="number"] { width: 64px; }
  input.hex { width: 84px; font-family: var(--code-font-family, monospace); text-transform: uppercase; }
  input[type="range"] { width: 100%; }
  .slider { display: flex; align-items: center; gap: 8px; }
  .slider input[type="range"] { flex: 1; min-width: 0; }
  textarea { width: 100%; box-sizing: border-box; font-family: var(--code-font-family, monospace); font-size: 13px; }
  textarea.prompt { font-family: inherit; font-size: 15px; }
  #generate { display: inline-flex; align-items: center; gap: 6px; }
  .ai-head { display: flex; align-items: center; gap: 10px; }
  .ask-ai { display: inline-flex; align-items: center; gap: 4px; padding: 2px 10px 2px 6px; border-radius: 999px; font-size: 13px; font-weight: 600; color: #fff; background: linear-gradient(135deg, #7c4dff, #e040fb 55%, #ff6e40); }
  .ask-ai ha-icon { --mdc-icon-size: 16px; }
  .status { margin-top: 12px; min-height: 20px; font-size: 14px; color: var(--success-color, #43a047); }
  .status.error { color: var(--error-color, #db4437); }
  .effects { list-style: none; margin: 0; padding: 0; }
  .effects li { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; padding: 8px 0; border-bottom: 1px solid var(--divider-color, #eee); }
  .effects li:last-child { border-bottom: 0; }
  .row-actions { display: flex; gap: 6px; }
`;

// A page left open across a restart can load a newer copy of this module;
// the element is already defined there, so keep the one in use.
if (!customElements.get("lepro-pattern-designer")) {
  customElements.define("lepro-pattern-designer", LeproPatternDesigner);
}

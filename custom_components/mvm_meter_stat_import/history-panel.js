class MvmPowerHistoryPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._meters = [];
    this._points = [];
    this._selectedKey = "";
    this._error = "";
    this._loading = false;
    this._loaded = false;
    this._start = "";
    this._end = "";
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._loaded) {
      this._loaded = true;
      this.loadMeters();
    }
  }

  async loadMeters() {
    this._loading = true;
    this.render();
    try {
      const result = await this._hass.callWS({
        type: "mvm_meter_stat_import/history",
      });
      this._meters = result.meters;
      this._selectedKey = this._meters[0]?.key || "";
      this.setDateDefaults();
      await this.loadHistory();
    } catch (error) {
      this._error = error.message || "Unable to load meter history.";
      this._loading = false;
      this.render();
    }
  }

  setDateDefaults() {
    const meter = this._meters.find((item) => item.key === this._selectedKey);
    this._start = meter?.first?.slice(0, 10) || "";
    this._end = meter?.last?.slice(0, 10) || "";
  }

  async loadHistory() {
    if (!this._selectedKey) {
      this._points = [];
      this._loading = false;
      this.render();
      return;
    }
    this._loading = true;
    this._error = "";
    this.render();
    try {
      const request = {
        type: "mvm_meter_stat_import/history",
        meter_key: this._selectedKey,
      };
      if (this._start) request.start = this._start;
      if (this._end) request.end = this._end;
      const result = await this._hass.callWS(request);
      this._points = result.points;
    } catch (error) {
      this._points = [];
      this._error = error.message || "Unable to load meter history.";
    }
    this._loading = false;
    this.render();
  }

  render() {
    const meterOptions = this._meters
      .map(
        (meter) =>
          `<option value="${escapeHtml(meter.key)}" ${
            meter.key === this._selectedKey ? "selected" : ""
          }>${escapeHtml(meter.meter_id)}</option>`,
      )
      .join("");
    const meter = this._meters.find((item) => item.key === this._selectedKey);
    const content = this._loading
      ? '<p class="message">Loading historical readings…</p>'
      : this._error
        ? `<p class="message error">${escapeHtml(this._error)}</p>`
        : !meter
          ? '<p class="message">No imported meters are available.</p>'
          : !meter.first
            ? '<p class="message">No 15-minute import or export readings are available for this meter.</p>'
            : this._points.length
              ? this.renderChart()
              : '<p class="message">No readings are available in this date range.</p>';

    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block;
          color: var(--primary-text-color);
          font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif);
        }
        main { max-width: 1200px; margin: 0 auto; padding: 24px; }
        h1 { font-size: 1.7rem; margin: 0 0 8px; }
        .intro, .note { color: var(--secondary-text-color); }
        .intro { margin: 0 0 22px; }
        .controls { display: flex; flex-wrap: wrap; align-items: end; gap: 16px; }
        label { display: grid; gap: 6px; font-size: .9rem; }
        select, input, button {
          box-sizing: border-box;
          min-height: 40px;
          padding: 8px 10px;
          border: 1px solid var(--divider-color);
          border-radius: 6px;
          background: var(--card-background-color);
          color: var(--primary-text-color);
          font: inherit;
        }
        select { min-width: 220px; }
        button { cursor: pointer; }
        button:hover { background: var(--secondary-background-color); }
        .card {
          margin-top: 22px;
          padding: 20px;
          background: var(--card-background-color);
          border-radius: 10px;
          box-shadow: var(--ha-card-box-shadow, 0 1px 4px #0002);
        }
        .message { padding: 26px 8px; color: var(--secondary-text-color); }
        .error { color: var(--error-color); }
        .note { font-size: .85rem; margin: 14px 0 0; }
        .legend { display: flex; gap: 22px; margin: 0 0 10px; font-size: .9rem; }
        .legend span::before {
          content: ""; display: inline-block; width: 13px; height: 3px;
          margin: 0 7px 3px 0; background: var(--legend-color);
        }
        .import { --legend-color: #e67e22; }
        .export { --legend-color: #2980b9; }
        svg { display: block; width: 100%; min-height: 260px; overflow: visible; }
        .grid { stroke: var(--divider-color); stroke-width: 1; }
        .axis-label { fill: var(--secondary-text-color); font-size: 12px; }
        .import-line { fill: none; stroke: #e67e22; stroke-width: 2.5; }
        .export-line { fill: none; stroke: #2980b9; stroke-width: 2.5; }
        @media (max-width: 600px) {
          main { padding: 16px; }
          .card { padding: 12px; }
          .controls { align-items: stretch; flex-direction: column; gap: 12px; }
          select, input, button { width: 100%; }
        }
      </style>
      <main>
        <h1>Historical power</h1>
        <p class="intro">Average power derived from reconciled 15-minute meter readings. Import and export are shown separately; chart times and date filters use UTC.</p>
        <div class="controls">
          <label>Meter
            <select id="meter" ${this._meters.length ? "" : "disabled"}>${meterOptions}</select>
          </label>
          <label>From (UTC)
            <input id="start" type="date" value="${escapeHtml(this._start)}">
          </label>
          <label>Through (UTC)
            <input id="end" type="date" value="${escapeHtml(this._end)}">
          </label>
          <button id="refresh" ${this._loading ? "disabled" : ""}>Show history</button>
        </div>
        <section class="card">
          ${content}
          <p class="note">Each 15-minute energy value is multiplied by four to show average kW. Missing intervals remain gaps. History comes from the retained CSV reports.</p>
        </section>
      </main>`;

    this.shadowRoot.querySelector("#meter")?.addEventListener("change", (event) => {
      this._selectedKey = event.target.value;
      this.setDateDefaults();
      this.loadHistory();
    });
    this.shadowRoot.querySelector("#start")?.addEventListener("change", (event) => {
      this._start = event.target.value;
    });
    this.shadowRoot.querySelector("#end")?.addEventListener("change", (event) => {
      this._end = event.target.value;
    });
    this.shadowRoot.querySelector("#refresh")?.addEventListener("click", () => {
      if (this._start && this._end && this._start > this._end) {
        this._error = "The start date must not be after the end date.";
        this.render();
      } else {
        this.loadHistory();
      }
    });
  }

  renderChart() {
    const width = 1000;
    const height = 360;
    const left = 72;
    const right = 20;
    const top = 20;
    const bottom = 48;
    const plotWidth = width - left - right;
    const plotHeight = height - top - bottom;
    const values = this._points.flatMap((point) =>
      [point.import_kw, point.export_kw].filter((value) => value !== null),
    );
    const max = values.reduce((current, value) => Math.max(current, value), 1);
    const bound = max * 1.1;
    const times = this._points.map((point) => new Date(point.timestamp).getTime());
    const first = times[0];
    const last = times[times.length - 1];
    const duration = Math.max(1, last - first);
    const x = (index) => left + ((times[index] - first) / duration) * plotWidth;
    const y = (value) => top + plotHeight - (value / bound) * plotHeight;
    const lines = [0, 1, 2, 3].map((step) => {
      const value = (bound * step) / 3;
      const position = y(value);
      return `<line class="grid" x1="${left}" x2="${width - right}" y1="${position}" y2="${position}"></line>
        <text class="axis-label" x="${left - 10}" y="${position + 4}" text-anchor="end">${value.toFixed(1)}</text>`;
    });
    const labels = [0, Math.floor((times.length - 1) / 2), times.length - 1]
      .filter((index, position, all) => all.indexOf(index) === position)
      .map(
        (index) =>
          `<text class="axis-label" x="${x(index)}" y="${height - 12}" text-anchor="middle">${escapeHtml(new Date(times[index]).toLocaleString(undefined, { timeZone: "UTC" }))}</text>`,
      );
    const seriesPath = (key) => {
      const paths = [];
      let current = [];
      const finishSegment = () => {
        if (current.length === 1) {
          paths.push(
            `<circle class="${key === "import_kw" ? "import-line" : "export-line"}" cx="${current[0].split(",")[0]}" cy="${current[0].split(",")[1]}" r="4" fill="currentColor"></circle>`,
          );
        } else if (current.length > 1) {
          paths.push(
            `<polyline class="${key === "import_kw" ? "import-line" : "export-line"}" points="${current.join(" ")}"></polyline>`,
          );
        }
        current = [];
      };
      this._points.forEach((point, index) => {
        const value = point[key];
        const gap =
          index > 0 && times[index] - times[index - 1] > 15 * 60 * 1000 + 1000;
        if (value === null || gap) {
          finishSegment();
        }
        if (value !== null) current.push(`${x(index)},${y(value)}`);
      });
      finishSegment();
      return paths.join("");
    };
    return `<div class="legend"><span class="import">Import (kW)</span><span class="export">Export (kW)</span></div>
      <svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Historical average power in kilowatts">
        ${lines.join("")}${labels.join("")}
        ${seriesPath("import_kw")}${seriesPath("export_kw")}
      </svg>`;
  }
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (character) => {
    const entities = {
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    };
    return entities[character];
  });
}

if (!customElements.get("mvm-power-history-panel")) {
  customElements.define("mvm-power-history-panel", MvmPowerHistoryPanel);
}

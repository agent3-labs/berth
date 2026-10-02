// Draws the Berth page from the data the extension sends.
//
// What the page says is decided in the extension (src/view.js). This file
// only draws it: tiles, meters, facts, charts and tables. Every name and
// value is put in the page as text, never as markup, because they come from
// files and commit messages this code did not write.

(function () {
  "use strict";

  const SVG = "http://www.w3.org/2000/svg";
  const { formatValue } = /** @type {any} */ (window).BerthFormat;
  // Outside VS Code, as when the page is opened on its own to look at it, there is nobody to tell.
  const acquire = /** @type {any} */ (window).acquireVsCodeApi;
  const vscode = typeof acquire === "function" ? acquire() : { postMessage() {} };

  const PLOT_HEIGHT = 120;
  /** Room under the plot for the time labels. Part of the chart's height, so nothing scrolls. */
  const AXIS_HEIGHT = 20;
  const PLOT_TOP = 10;
  /** Room on the left for the value labels and on the right for the latest value. */
  const PLOT_LEFT = 52;
  const PLOT_RIGHT = 64;
  const DOT_RADIUS = 4;
  const TABLE_ROW_MAX = 120;

  /** Charts the reader switched to their table, kept across redraws. */
  const chartsShownAsTables = new Set();
  /** How the reader sorted and filtered each table, by the table's title, kept across redraws. */
  const tableSorts = new Map();
  const tableFilters = new Map();
  /** A bar chart shows this many rows before it says how many more there are. */
  const BAR_ROW_MAX = 12;
  let currentView = null;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function svg(tag, attributes) {
    const node = document.createElementNS(SVG, tag);
    for (const [name, value] of Object.entries(attributes || {})) node.setAttribute(name, value);
    return node;
  }

  /** A small mark for a state. The word beside it carries the meaning; the colour only helps. */
  function icon(level) {
    const node = svg("svg", { viewBox: "0 0 16 16", class: `icon ${level}`, "aria-hidden": "true" });
    const shapes = {
      ok: "M8 1.500a6.500 6.500 0 1 0 0 13 6.500 6.500 0 0 0 0-13zm3.100 4.900-3.700 4.300a.700.700 0 0 1-1 .050L4.600 9a.700.700 0 0 1 .950-1l1.250 1.150 3.250-3.750a.700.700 0 0 1 1.050.900z",
      warning: "M8.900 2.100a1 1 0 0 0-1.750 0L1.300 12.500A1 1 0 0 0 2.150 14h11.700a1 1 0 0 0 .850-1.500L8.900 2.100zM7.300 6h1.400v4H7.300V6zm0 5h1.400v1.400H7.300V11z",
      problem: "M8 1.500a6.500 6.500 0 1 0 0 13 6.500 6.500 0 0 0 0-13zm2.900 8.400-1 1L8 9l-1.900 1.900-1-1L7 8 5.100 6.100l1-1L8 7l1.900-1.900 1 1L9 8l1.900 1.900z",
      muted: "M8 1.500a6.500 6.500 0 1 0 0 13 6.500 6.500 0 0 0 0-13zM4.500 7.300h7v1.400h-7V7.300z",
    };
    node.append(svg("path", { d: shapes[level] || shapes.muted, fill: "currentColor" }));
    return node;
  }

  function openButton(text, selection, className) {
    const button = el("button", className || "link", text);
    button.type = "button";
    button.addEventListener("click", () => vscode.postMessage({ type: "open", selection }));
    return button;
  }

  function drawHeader(page, view) {
    if (!view.isOverview) {
      const back = el("div", "back");
      back.append(openButton("‹ Overview", { kind: "overview", name: "" }));
      page.append(back);
    }
    if (view.banner) {
      const banner = el("div", "banner");
      banner.setAttribute("role", "alert");
      banner.append(icon("warning"), el("span", null, view.banner));
      page.append(banner);
    }
    const header = el("div", "header");
    header.append(el("h1", null, view.title));
    const state = el("span", "state");
    state.append(icon(view.state.level), el("span", null, view.state.label));
    header.append(state);
    if (view.subtitle) header.append(el("span", "subtitle", view.subtitle));
    if (view.writtenAt) header.append(el("span", "written", `updated ${view.writtenAt}`));
    page.append(header);

    if (view.problems.length) {
      const list = el("ul", "problems");
      for (const problem of view.problems) {
        const item = el("li");
        item.append(icon(problem.level));
        item.append(problem.open ? openButton(problem.message, problem.open) : el("span", null, problem.message));
        list.append(item);
      }
      page.append(list);
    }

    if (view.actions.length) {
      const actions = el("div", "actions");
      for (const action of view.actions) {
        const button = el("button", `action${action.primary ? " primary" : ""}`, action.label);
        button.type = "button";
        button.addEventListener("click", () => vscode.postMessage({ type: "action", command: action.command, target: action.target }));
        actions.append(button);
      }
      page.append(actions);
    }

    if (view.links && view.links.length) {
      const links = el("div", "links");
      links.append(el("span", "links-label", "Views"));
      for (const link of view.links) links.append(openButton(link.label, link.open, "link"));
      page.append(links);
    }
  }

  /** A machine of the network: its name, what it is, and a few lines about it. */
  function drawMachine(machine, className) {
    const box = el("div", `machine ${className || ""}`);
    box.append(machine.open ? openButton(machine.name, machine.open, "link machine-name") : el("div", "machine-name", machine.name));
    box.append(el("div", "machine-role", machine.role));
    for (const line of machine.lines) box.append(el("div", "machine-line", line));
    return box;
  }

  /** The network as a picture: the coordinator, and a line to every machine saying how it is reached. */
  function drawDiagram(page, diagram) {
    if (!diagram) return;
    page.append(el("h2", null, diagram.title));
    const frame = el("div", "diagram");
    frame.append(drawMachine(diagram.hub, "hub"));
    const spokes = el("div", "spokes");
    for (const spoke of diagram.spokes) {
      const row = el("div", "spoke");
      const link = el("div", "spoke-link");
      const label = el("div", "state spoke-label");
      // The words carry the link's state. The icon repeats it; the line itself stays plain.
      label.append(icon(spoke.link.level), el("span", null, spoke.link.label));
      link.append(label, el("div", "spoke-line"));
      row.append(link, drawMachine(spoke));
      spokes.append(row);
    }
    if (!diagram.spokes.length) spokes.append(el("div", "chart-empty", "No other machine has joined yet."));
    frame.append(spokes);
    page.append(frame);
  }

  function drawCardItems(card, items) {
    const list = el("ul", "card-items");
    for (const item of items) {
      const line = el("li");
      line.append(icon(item.level || "muted"));
      line.append(item.open ? openButton(item.label, item.open) : el("span", null, item.label));
      if (item.description) line.append(el("span", "card-note", item.description));
      list.append(line);
    }
    card.append(list);
  }

  /** Things grouped into cards: a node with the projects on it, a project with its environments. */
  function drawCards(page, view) {
    if (!view.cards || !view.cards.length) return;
    if (view.cardsTitle) page.append(el("h2", null, view.cardsTitle));
    const grid = el("div", "cards");
    for (const card of view.cards) {
      const node = el("div", "card");
      const head = el("div", "state");
      if (card.level && card.level !== "ok") head.append(icon(card.level));
      head.append(card.open ? openButton(card.title, card.open, "link group-title") : el("span", "group-title", card.title));
      node.append(head);
      if (card.subtitle) node.append(el("div", "card-note card-subtitle", card.subtitle));
      if (card.items) drawCardItems(node, card.items);
      for (const section of card.sections || []) {
        if (section.title) {
          node.append(section.open ? openButton(section.title, section.open, "link card-section") : el("div", "card-section", section.title));
        }
        drawCardItems(node, section.items);
      }
      grid.append(node);
    }
    page.append(grid);
  }

  /**
   * Amounts side by side as bars: thin, one colour, growing from one baseline,
   * each with its value at its tip. Hovering or focusing a row reads it out.
   */
  function drawBars(page, bars) {
    for (const chart of bars || []) {
      if (!chart.rows.length) continue;
      page.append(el("h2", null, chart.title));
      const largest = Math.max(...chart.rows.map((row) => row.value), 1);
      const list = el("div", "bars");
      for (const row of chart.rows.slice(0, BAR_ROW_MAX)) {
        const value = formatValue(row.value, chart.unit);
        const line = el("div", "bar-row");
        line.title = `${row.label}: ${value}`;
        line.append(row.open ? openButton(row.label, row.open, "link bar-label") : el("span", "bar-label", row.label));
        const track = el("div", "bar-track");
        const bar = el("div", "bar");
        bar.style.width = `${Math.max((row.value / largest) * 100, 0.5)}%`;
        track.append(bar, el("span", "bar-value", value));
        line.append(track);
        list.append(line);
      }
      page.append(list);
      if (chart.rows.length > BAR_ROW_MAX) page.append(el("div", "card-note", `and ${chart.rows.length - BAR_ROW_MAX} smaller`));
    }
  }

  function drawTiles(page, tiles) {
    if (!tiles || !tiles.length) return;
    const grid = el("div", "tiles");
    for (const tile of tiles) {
      const card = el("div", "tile");
      card.append(el("div", "tile-label", tile.label), el("div", "tile-value", tile.value));
      if (tile.note) card.append(el("div", "tile-note", tile.note));
      grid.append(card);
    }
    page.append(grid);
  }

  function drawMeter(meter) {
    const node = el("div", `meter ${meter.level}`);
    const head = el("div", "meter-head");
    const label = el("span", "state");
    // A meter past its warning line says so with an icon, not with colour alone.
    if (meter.level !== "ok") label.append(icon(meter.level));
    label.append(el("span", null, meter.label));
    head.append(label, el("span", "meter-value", meter.valueText));
    const track = el("div", "meter-track");
    const fill = el("div", "meter-fill");
    fill.style.width = `${Math.round(meter.fraction * 1000) / 10}%`;
    track.append(fill);
    track.setAttribute("role", "meter");
    track.setAttribute("aria-valuemin", "0");
    track.setAttribute("aria-valuemax", "100");
    track.setAttribute("aria-valuenow", String(Math.round(meter.fraction * 100)));
    track.setAttribute("aria-label", `${meter.label}: ${meter.valueText}`);
    node.append(head, track);
    return node;
  }

  function drawGroups(page, view) {
    if (view.groups && view.groups.length) {
      page.append(el("h2", null, view.groupsTitle || "Nodes"));
      const grid = el("div", "groups");
      for (const group of view.groups) {
        const card = el("div", "group");
        card.append(openButton(group.title, group.open, "link group-title"));
        for (const meter of group.meters) card.append(drawMeter(meter));
        grid.append(card);
      }
      page.append(grid);
    }
    if (view.meters && view.meters.length) {
      page.append(el("h2", null, "In use now"));
      const card = el("div", "group");
      for (const meter of view.meters) card.append(drawMeter(meter));
      page.append(card);
    }
  }

  function drawFacts(page, facts) {
    if (!facts || !facts.length) return;
    page.append(el("h2", null, "Details"));
    const list = el("dl", "facts");
    for (const fact of facts) {
      const value = el("dd");
      if (fact.open) {
        value.append(openButton(fact.value, fact.open));
      } else if (fact.href) {
        const link = el("button", "link", fact.value);
        link.type = "button";
        link.addEventListener("click", () => vscode.postMessage({ type: "action", command: "openSite", target: fact.href }));
        value.append(link);
      } else {
        value.textContent = fact.value;
      }
      list.append(el("dt", null, fact.label), value);
    }
    page.append(list);
  }

  /** The smallest round number at or above a value, for the top of a chart. */
  function roundUp(value) {
    if (value <= 0) return 1;
    const power = Math.pow(10, Math.floor(Math.log10(value)));
    for (const step of [1, 2, 2.5, 5, 10]) {
      if (step * power >= value) return step * power;
    }
    return 10 * power;
  }

  /** The top of a chart of bytes: a round number of the unit the values are worded in. */
  function roundUpBytes(value) {
    let unit = 1;
    while (value / unit >= 1024) unit *= 1024;
    return roundUp(value / unit) * unit;
  }

  function formatTime(ms, spanMs) {
    const date = new Date(ms);
    const clock = date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    if (spanMs <= 24 * 3600000) return clock;
    return `${date.toLocaleDateString([], { month: "short", day: "numeric" })} ${clock}`;
  }

  function drawChartTable(card, chart, points, spanMs) {
    const wrap = el("div", "table-wrap");
    const table = el("table");
    const head = el("tr");
    head.append(el("th", null, "Time"), el("th", null, chart.title));
    table.append(head);
    // Newest first, and a bounded number of rows: the chart is the overview, this is the lookup.
    for (const point of points.slice(-TABLE_ROW_MAX).reverse()) {
      const row = el("tr");
      row.append(el("td", "number", formatTime(point.t, spanMs)), el("td", "number", formatValue(point.v, chart.unit)));
      table.append(row);
    }
    wrap.append(table);
    card.append(wrap);
  }

  function drawChartPlot(card, chart, points) {
    const width = Math.max(card.clientWidth - 28, 240);
    const height = PLOT_TOP + PLOT_HEIGHT + AXIS_HEIGHT;
    const plotWidth = width - PLOT_LEFT - PLOT_RIGHT;
    const first = chart.points[0].t;
    const last = chart.points[chart.points.length - 1].t;
    const spanMs = Math.max(last - first, 1);
    const largest = Math.max(...points.map((point) => point.v));
    const top = chart.unit === "bytes" || chart.unit === "rate" ? roundUpBytes(largest) : roundUp(largest);
    const x = (t) => PLOT_LEFT + ((t - first) / spanMs) * plotWidth;
    const y = (v) => PLOT_TOP + PLOT_HEIGHT - (v / top) * PLOT_HEIGHT;

    const plot = svg("svg", { viewBox: `0 0 ${width} ${height}`, height, tabindex: "0", role: "img" });
    plot.setAttribute("aria-label", `${chart.title}. Latest ${formatValue(points[points.length - 1].v, chart.unit)}. Use the arrow keys to read values, or switch to the table.`);

    // Three value lines: nothing, half and the top. Solid hairlines that sit behind the data.
    for (const fraction of [0, 0.5, 1]) {
      const lineY = y(top * fraction);
      plot.append(svg("line", { x1: PLOT_LEFT, x2: PLOT_LEFT + plotWidth, y1: lineY, y2: lineY, class: fraction === 0 ? "baseline" : "grid" }));
      const label = svg("text", { x: PLOT_LEFT - 8, y: lineY + 4, "text-anchor": "end", class: "tick" });
      label.textContent = formatValue(top * fraction, chart.unit);
      plot.append(label);
    }
    const timeLabelCount = plotWidth > 420 ? 4 : 2;
    for (let index = 0; index <= timeLabelCount; index += 1) {
      const t = first + (spanMs * index) / timeLabelCount;
      const anchor = index === 0 ? "start" : index === timeLabelCount ? "end" : "middle";
      const label = svg("text", { x: x(t), y: PLOT_TOP + PLOT_HEIGHT + 15, "text-anchor": anchor, class: "tick" });
      label.textContent = formatTime(t, spanMs);
      plot.append(label);
    }

    // A stretch with no data breaks the line. Nothing is drawn across a gap.
    const runs = [];
    let run = [];
    for (const point of chart.points) {
      if (point.v === null) {
        if (run.length) runs.push(run);
        run = [];
      } else {
        run.push(point);
      }
    }
    if (run.length) runs.push(run);
    for (const segment of runs) {
      const path = segment.map((point, index) => `${index === 0 ? "M" : "L"}${x(point.t).toFixed(1)} ${y(point.v).toFixed(1)}`).join(" ");
      const baseY = y(0).toFixed(1);
      plot.append(svg("path", { d: `${path} L${x(segment[segment.length - 1].t).toFixed(1)} ${baseY} L${x(segment[0].t).toFixed(1)} ${baseY} Z`, class: "area" }));
      plot.append(svg("path", { d: path, class: "line" }));
      // One sample on its own has no line to show it, so it gets a dot.
      if (segment.length === 1) plot.append(svg("circle", { cx: x(segment[0].t), cy: y(segment[0].v), r: DOT_RADIUS, class: "dot" }));
    }

    // The latest value is the one label on the line. The rest is in the axis, the hover and the table.
    const latest = points[points.length - 1];
    plot.append(svg("circle", { cx: x(latest.t), cy: y(latest.v), r: DOT_RADIUS, class: "dot" }));
    const endLabel = svg("text", { x: x(latest.t) + 9, y: y(latest.v) + 4, class: "end-label" });
    endLabel.textContent = formatValue(latest.v, chart.unit);
    plot.append(endLabel);

    // Hover and keys: a hairline finds the nearest time, and one small box reads its value.
    const crosshair = svg("line", { y1: PLOT_TOP, y2: PLOT_TOP + PLOT_HEIGHT, class: "crosshair", visibility: "hidden" });
    const marker = svg("circle", { r: DOT_RADIUS, class: "dot", visibility: "hidden" });
    plot.append(crosshair, marker);
    const tooltip = el("div", "tooltip");
    tooltip.hidden = true;
    const tooltipValue = el("div", "tooltip-value");
    const tooltipTime = el("div", "tooltip-time");
    tooltip.append(tooltipValue, tooltipTime);
    let selected = points.length - 1;

    function show(index) {
      selected = Math.min(Math.max(index, 0), points.length - 1);
      const point = points[selected];
      const pointX = x(point.t);
      crosshair.setAttribute("x1", pointX);
      crosshair.setAttribute("x2", pointX);
      crosshair.setAttribute("visibility", "visible");
      marker.setAttribute("cx", pointX);
      marker.setAttribute("cy", y(point.v));
      marker.setAttribute("visibility", "visible");
      tooltipValue.textContent = formatValue(point.v, chart.unit);
      tooltipTime.textContent = formatTime(point.t, spanMs);
      tooltip.hidden = false;
      const scale = plot.getBoundingClientRect().width / width;
      const left = plot.offsetLeft + pointX * scale;
      tooltip.style.left = `${Math.min(Math.max(left - tooltip.offsetWidth / 2, 0), card.clientWidth - tooltip.offsetWidth)}px`;
      tooltip.style.top = `${plot.offsetTop + PLOT_TOP - tooltip.offsetHeight - 2}px`;
    }
    function hide() {
      crosshair.setAttribute("visibility", "hidden");
      marker.setAttribute("visibility", "hidden");
      tooltip.hidden = true;
    }
    function nearest(clientX) {
      const bounds = plot.getBoundingClientRect();
      const t = first + (((clientX - bounds.left) * (width / bounds.width) - PLOT_LEFT) / plotWidth) * spanMs;
      let best = 0;
      for (let index = 1; index < points.length; index += 1) {
        if (Math.abs(points[index].t - t) < Math.abs(points[best].t - t)) best = index;
      }
      return best;
    }
    // The whole plot is the target: the reader aims at a time, never at a two-pixel line.
    plot.addEventListener("pointermove", (event) => show(nearest(event.clientX)));
    plot.addEventListener("pointerleave", () => {
      if (document.activeElement !== plot) hide();
    });
    plot.addEventListener("focus", () => show(selected));
    plot.addEventListener("blur", hide);
    plot.addEventListener("keydown", (event) => {
      if (event.key === "ArrowLeft") show(selected - 1);
      else if (event.key === "ArrowRight") show(selected + 1);
      else if (event.key === "Home") show(0);
      else if (event.key === "End") show(points.length - 1);
      else return;
      event.preventDefault();
    });
    card.append(plot, tooltip);
  }

  function drawChart(grid, chart, redraw) {
    const card = el("figure", "chart");
    card.style.margin = "0";
    const head = el("div", "chart-head");
    head.append(el("figcaption", "chart-title", chart.title));
    const points = chart.points.filter((point) => point.v !== null);
    const showsTable = chartsShownAsTables.has(chart.id);
    if (points.length) {
      const toggle = el("button", "chart-toggle", showsTable ? "Chart" : "Table");
      toggle.type = "button";
      toggle.addEventListener("click", () => {
        if (showsTable) chartsShownAsTables.delete(chart.id);
        else chartsShownAsTables.add(chart.id);
        redraw();
      });
      head.append(toggle);
    }
    card.append(head);
    grid.append(card);
    if (!points.length) {
      card.append(el("div", "chart-empty", "No history for this span yet."));
    } else if (showsTable) {
      drawChartTable(card, chart, points, chart.points[chart.points.length - 1].t - chart.points[0].t);
    } else {
      drawChartPlot(card, chart, points);
    }
  }

  function drawCharts(page, view, redraw) {
    if (!view.charts || !view.charts.length) return;
    const ranges = el("div", "ranges");
    ranges.setAttribute("role", "group");
    ranges.setAttribute("aria-label", "Span of time for the charts");
    for (const range of view.ranges) {
      const isSelected = range.id === view.range;
      const button = el("button", "range", `${isSelected ? "✓ " : ""}${range.label}`);
      button.type = "button";
      button.setAttribute("aria-pressed", String(isSelected));
      button.addEventListener("click", () => vscode.postMessage({ type: "range", id: range.id }));
      ranges.append(button);
    }
    page.append(ranges);
    const grid = el("div", "charts");
    page.append(grid);
    for (const chart of view.charts) drawChart(grid, chart, redraw);
  }

  function cellText(cell) {
    return cell !== null && typeof cell === "object" ? cell.text : cell;
  }

  function cellSortValue(cell) {
    return cell !== null && typeof cell === "object" ? cell.sort : String(cell).toLowerCase();
  }

  function drawTables(page, tables, redraw) {
    for (const table of tables || []) {
      if (!table.rows.length) continue;
      page.append(el("h2", null, table.title));

      // Filters sit in one row above the table they narrow.
      const filter = tableFilters.get(table.title) || null;
      if (table.filters && table.filters.length) {
        const row = el("div", "ranges table-filters");
        row.setAttribute("role", "group");
        row.setAttribute("aria-label", `Which rows of ${table.title} to show`);
        for (const choice of [{ id: null, label: "All" }, ...table.filters]) {
          const isSelected = choice.id === filter;
          const button = el("button", "range", `${isSelected ? "✓ " : ""}${choice.label}`);
          button.type = "button";
          button.setAttribute("aria-pressed", String(isSelected));
          button.addEventListener("click", () => {
            tableFilters.set(table.title, choice.id);
            redraw();
          });
          row.append(button);
        }
        page.append(row);
      }

      const sort = tableSorts.get(table.title) || table.sort || null;
      let rows = filter ? table.rows.filter((row) => (row.tags || []).includes(filter)) : table.rows;
      if (sort) {
        rows = [...rows].sort((a, b) => {
          const left = cellSortValue(a.cells[sort.column]);
          const right = cellSortValue(b.cells[sort.column]);
          const order = left < right ? -1 : left > right ? 1 : 0;
          return sort.descending ? -order : order;
        });
      }

      const wrap = el("div");
      wrap.style.overflowX = "auto";
      const node = el("table");
      const head = el("tr");
      table.columns.forEach((column, index) => {
        const th = el("th");
        if (table.sortable) {
          const isSorted = sort && sort.column === index;
          const button = el("button", "sort", `${column}${isSorted ? (sort.descending ? " ↓" : " ↑") : ""}`);
          button.type = "button";
          button.addEventListener("click", () => {
            // The first click on a column of amounts shows the largest first, which is what is being looked for.
            const isNumeric = table.rows.some((row) => typeof cellSortValue(row.cells[index]) === "number");
            tableSorts.set(table.title, { column: index, descending: isSorted ? !sort.descending : isNumeric });
            redraw();
          });
          if (isSorted) th.setAttribute("aria-sort", sort.descending ? "descending" : "ascending");
          th.append(button);
        } else {
          th.textContent = column;
        }
        head.append(th);
      });
      node.append(head);
      for (const row of rows) {
        const line = el("tr");
        row.cells.forEach((cell, index) => {
          const td = el("td");
          const text = cellText(cell);
          if (index === 0 && row.level) {
            const marked = el("span", "state row-state");
            marked.append(icon(row.level), el("span", null, text));
            td.append(marked);
          } else if (index === (row.openColumn || 0) && row.open) {
            td.append(openButton(text, row.open));
          } else {
            td.textContent = text;
          }
          if (cell !== null && typeof cell === "object") td.className = "number";
          line.append(td);
        });
        node.append(line);
      }
      wrap.append(node);
      page.append(wrap);
      if (!rows.length) page.append(el("div", "card-note", "Nothing matches."));
    }
  }

  function draw() {
    const view = currentView;
    const page = document.getElementById("page");
    // The frame is kept while the numbers change under it: same scroll, same toggles, no flash.
    const scrollTop = document.scrollingElement ? document.scrollingElement.scrollTop : 0;
    page.replaceChildren();
    drawHeader(page, view);
    drawTiles(page, view.tiles);
    drawDiagram(page, view.diagram);
    drawGroups(page, view);
    drawCards(page, view);
    drawFacts(page, view.facts);
    drawBars(page, view.bars);
    drawCharts(page, view, draw);
    drawTables(page, view.tables, draw);
    if (view.raw) {
      page.append(el("h2", null, view.rawTitle || "What it reported"));
      page.append(el("pre", "raw", view.raw));
    }
    if (document.scrollingElement) document.scrollingElement.scrollTop = scrollTop;
  }

  window.addEventListener("message", (event) => {
    if (!event.data || event.data.type !== "view") return;
    const isAnotherPage = !currentView || JSON.stringify(currentView.selection) !== JSON.stringify(event.data.view.selection);
    currentView = event.data.view;
    draw();
    if (isAnotherPage && document.scrollingElement) document.scrollingElement.scrollTop = 0;
  });
  let resizeTimer;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => currentView && draw(), 150);
  });
  vscode.postMessage({ type: "ready" });
})();

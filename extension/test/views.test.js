"use strict";

// The pages that look across everything.

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");
const { readStatus, readEvents } = require("../src/model.js");
const { buildView } = require("../src/view.js");
const { VIEWS } = require("../src/views.js");
const { buildStatusDir, NOW_MS } = require("./fixture.js");

function load(name, options, change) {
  const statusDir = buildStatusDir(options);
  if (change) change(statusDir);
  const status = readStatus(statusDir, NOW_MS);
  return buildView(status, readEvents(statusDir, 500), { kind: "view", name }, "1h", NOW_MS);
}

function text(value) {
  return value !== null && typeof value === "object" ? value.text : value;
}

function rowsOf(table) {
  return table.rows.map((row) => row.cells.map(text));
}

test("every view the side bar lists builds a page", () => {
  for (const entry of VIEWS) {
    const view = load(entry.id);
    assert.ok(view.title, entry.id);
    assert.notEqual(view.state.label, "gone", entry.id);
    assert.ok(Array.isArray(view.tables), entry.id);
  }
  assert.equal(load("no-such-view").state.label, "gone");
});

test("the network page draws the coordinator and a line to each machine", () => {
  const view = load("network");
  assert.equal(view.state.label, "up");
  assert.equal(view.subtitle, "home · 10.0.0.0/24");
  assert.equal(view.diagram.hub.name, "harbour");
  assert.deepEqual(view.diagram.spokes.map((spoke) => spoke.name), ["quay", "laptop"]);
  assert.equal(view.diagram.spokes[0].link.label, "direct · heard 12s ago · 80 ms there and back");
  assert.equal(view.diagram.spokes[0].link.level, "ok");
  // A machine that was invited and has not joined is not a fault.
  assert.equal(view.diagram.spokes[1].link.label, "invited, not joined yet");
  assert.equal(view.diagram.spokes[1].link.level, "muted");
  assert.deepEqual(view.diagram.spokes[0].open, { kind: "node", name: "quay" });
  assert.equal(view.tiles[0].value, "2 of 3");
  // One chart per link, of the node that machine is.
  assert.deepEqual(view.charts.map((chart) => chart.title), ["quay to the manager and back"]);
});

test("a machine that has gone quiet is shown as that, in words", () => {
  const view = load("network", {}, (statusDir) => {
    const file = path.join(statusDir, "network.json");
    const network = JSON.parse(fs.readFileSync(file, "utf8"));
    network.machines[1].heard_seconds_ago = 900;
    network.machines[1].path = "relayed";
    fs.writeFileSync(file, JSON.stringify(network));
  });
  assert.equal(view.diagram.spokes[0].link.level, "warning");
  assert.match(view.diagram.spokes[0].link.label, /^through the coordinator · heard 15m ago/);
});

test("with no network reported, the page says so and the side bar does not list it", () => {
  const view = load("network", {}, (statusDir) => fs.unlinkSync(path.join(statusDir, "network.json")));
  assert.equal(view.state.label, "none reported");
  assert.equal(view.diagram, undefined);
  const { buildTree } = require("../src/tree.js");
  const statusDir = buildStatusDir();
  fs.unlinkSync(path.join(statusDir, "network.json"));
  const tree = buildTree(readStatus(statusDir, NOW_MS), [], NOW_MS);
  assert.ok(!tree.find((node) => node.id === "views").children.some((view) => view.label === "Network"));
});

test("what runs where is a card per node, grouped by project and environment", () => {
  const view = load("placement");
  assert.deepEqual(view.cards.map((card) => card.title), ["harbour", "quay", "Running nowhere"]);
  const quay = view.cards[1];
  assert.deepEqual(quay.sections.map((section) => section.title), ["shop · prod", "Not Berth's"]);
  assert.deepEqual(quay.sections[0].items.map((item) => item.label), ["api", "web"]);
  assert.deepEqual(quay.sections[0].open, { kind: "env", name: "shop/prod" });
  assert.deepEqual(view.cards[0].sections.map((section) => section.title), ["Berth's own"]);
  // A stopped app is on no node, and is listed so it is not forgotten.
  assert.deepEqual(view.cards[2].sections[0].items.map((item) => item.label), ["shop dev web"]);
});

test("the containers page lists every container with its place, largest memory first", () => {
  const view = load("containers");
  const table = view.tables[0];
  assert.equal(table.rows.length, 5);
  assert.deepEqual(table.sort, { column: 6, descending: true });
  assert.deepEqual(table.filters.map((filter) => filter.id), ["harbour", "quay"]);
  const runner = rowsOf(table).find((row) => row[3] === "ci-runner");
  assert.deepEqual(runner.slice(0, 5), ["-", "-", "not Berth's", "ci-runner", "quay"]);
  const traefik = rowsOf(table).find((row) => row[3] === "traefik");
  assert.deepEqual(traefik.slice(0, 3), ["Berth", "core", "traefik"]);
  assert.equal(view.tiles[3].value, "1");
  // Memory by app, largest first; what is not Berth's is one bar of its own.
  assert.deepEqual(view.bars[0].rows.map((row) => row.label), ["shop prod api", "shop prod web", "not Berth's", "traefik"]);
});

test("a memory cell sorts by its number, not by its words", () => {
  const table = load("containers").tables[0];
  const memory = table.rows.map((row) => row.cells[6]);
  assert.ok(memory.every((cell) => typeof cell.sort === "number"));
  assert.equal(memory.find((cell) => cell.text === "379 MB").sort, 379 * 2 ** 20);
});

test("the storage page finds the space: volumes, backups and what nothing uses", () => {
  const view = load("storage");
  assert.equal(view.tiles[0].note, "4 volumes");
  assert.equal(view.tiles[2].note, "left-behind");
  assert.equal(view.tiles[3].value, "1");
  assert.deepEqual(view.groups.map((group) => group.title), ["harbour", "quay"]);
  assert.equal(view.groups[1].meters[0].level, "problem");
  assert.equal(view.bars[0].rows[0].label, "left-behind (quay)");
  const volumes = rowsOf(view.tables[0]);
  assert.deepEqual(volumes.find((row) => row[3] === "shop-api-prod_db-data").slice(0, 3), ["shop", "prod", "api"]);
  assert.deepEqual(volumes.find((row) => row[3] === "left-behind").slice(0, 3), ["-", "-", "not Berth's"]);
});

test("the backups page says what each backup holds and lists every one kept", () => {
  const view = load("backups");
  assert.equal(view.state.label, "2 of 4 backed up");
  assert.equal(view.actions[0].command, "backupAll");
  const latest = rowsOf(view.tables[0]);
  assert.deepEqual(latest.find((row) => row[0] === "shop prod api"), ["shop prod api", "2d ago", "2.0 MB", "1 dump, proven · 1 volume", "3"]);
  assert.deepEqual(latest.find((row) => row[0] === "shop prod web"), ["shop prod web", "never", "-", "-", "0"]);
  assert.equal(view.tables[1].rows.length, 3);
  assert.equal(view.problems.length, 1);
});

test("the deployments page shows each app's commit and the history of deploys", () => {
  const view = load("deployments");
  const apps = rowsOf(view.tables[0]);
  assert.deepEqual(apps.find((row) => row[2] === "api").slice(3, 7), ["a1b2c3d4", "Add <b>refunds</b>", "1h ago", "success"]);
  assert.equal(apps.find((row) => row[1] === "dev")[4], "not from a repository");
  assert.equal(view.tables[1].rows.length, 1);
  assert.equal(view.state.label, "pipelines passing");
});

test("an app whose pipeline passed a newer commit than it runs is pointed out", () => {
  const view = load("deployments", {}, (statusDir) => {
    const file = path.join(statusDir, "targets/shop/prod/api.json");
    const target = JSON.parse(fs.readFileSync(file, "utf8"));
    target.pipeline.commit = "ffffffffffffffff";
    fs.writeFileSync(file, JSON.stringify(target));
  });
  assert.match(view.problems[0].message, /newer commit passed its pipeline/);
});

test("the sites page has a chart for each site on its own axis", () => {
  const view = load("sites");
  assert.equal(view.state.label, "1 of 2 answering");
  assert.equal(view.charts.length, 2);
  assert.equal(view.tiles[2].value, "60 days");
});

test("the events page can be narrowed to problems, deploys or backups", () => {
  const view = load("events");
  const table = view.tables[0];
  assert.deepEqual(table.filters.map((filter) => filter.id), ["problems", "deploys", "backups"]);
  assert.deepEqual(table.rows.map((row) => row.tags), [["problems"], ["deploys"], ["backups"]]);
  assert.equal(table.rows[0].level, "problem");
  assert.equal(table.rows[1].level, undefined);
  assert.equal(view.tiles[0].value, "2", "two of the three events are from the last day");
});

test("the page about Berth itself shows its commit, its last update and what that printed", () => {
  const view = load("berth");
  assert.equal(view.tiles[0].value, "prod");
  assert.equal(view.tiles[1].value, "01234567");
  assert.equal(view.raw, "Berth is set up.");
  assert.deepEqual(view.actions.map((action) => action.command), ["refresh", "update"]);
  assert.equal(view.facts.find((fact) => fact.label === "This extension").value, require("../package.json").version);
});

test("what a collector printed becomes tables, one for each list in it", () => {
  const statusDir = buildStatusDir();
  const status = readStatus(statusDir, NOW_MS);
  const view = buildView(status, [], { kind: "custom", name: "network" }, "1h", NOW_MS);
  assert.equal(view.tables[0].title, "machines");
  assert.deepEqual(view.tables[0].columns, ["name"]);
  assert.equal(view.tables[0].rows.length, 2);
});

test("the overview links to every view", () => {
  const status = readStatus(buildStatusDir(), NOW_MS);
  const view = buildView(status, [], { kind: "overview", name: "" }, "1h", NOW_MS);
  assert.deepEqual(view.links.map((link) => link.open.name), VIEWS.map((entry) => entry.id));
});

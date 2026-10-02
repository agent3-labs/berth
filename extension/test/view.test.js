"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { readStatus, readEvents } = require("../src/model.js");
const { buildView } = require("../src/view.js");
const { buildStatusDir, NOW_MS } = require("./fixture.js");

function load(selection, range, options) {
  const status = readStatus(buildStatusDir(options), NOW_MS);
  return buildView(status, readEvents(status.statusDir, 50), selection, range || "1h", NOW_MS);
}

test("the overview leads with the counts and what is wrong", () => {
  const view = load({ kind: "overview", name: "" });
  assert.equal(view.isOverview, true);
  assert.deepEqual(view.tiles.map((tile) => tile.value), ["3 of 4", "1 of 2", "1", "1"]);
  assert.equal(view.state.level, "problem");
  assert.equal(view.problems.length, 2);
  assert.deepEqual(view.problems[0].open, { kind: "site", name: "shop.example.com" });
  assert.deepEqual(view.groups.map((group) => group.title), ["harbour", "quay"]);
  assert.equal(view.tables[0].rows.length, 3);
  assert.equal(view.banner, null);
});

test("a meter turns to warning and problem at its lines", () => {
  const view = load({ kind: "overview", name: "" });
  const quay = view.groups[1].meters;
  assert.deepEqual(quay.map((meter) => meter.level), ["ok", "ok", "problem"]);
  assert.equal(quay[2].valueText, "920 GB of 1000 GB");
  assert.equal(quay[2].fraction, 0.92);
});

test("a running app offers every command, and the dangerous ones are marked", () => {
  const view = load({ kind: "target", name: "shop prod api" });
  assert.deepEqual(view.actions.map((action) => action.command), ["deploy", "restart", "logs", "backup", "restore", "stop"]);
  assert.deepEqual(view.actions.filter((action) => action.dangerous).map((action) => action.command), ["restore", "stop"]);
  assert.ok(view.actions.every((action) => action.target === "shop prod api"));
  assert.equal(view.state.label, "running");
  assert.equal(view.state.level, "warning");
});

test("a stopped app offers deploy, and neither restart nor stop", () => {
  const view = load({ kind: "target", name: "shop dev web" });
  assert.deepEqual(view.actions.map((action) => action.command), ["deploy", "logs", "backup"]);
  assert.equal(view.actions[0].label, "Deploy");
  assert.equal(view.state.level, "muted");
});

test("an app with no backup cannot be restored, and a core target never is", () => {
  assert.ok(!load({ kind: "target", name: "shop prod web" }).actions.some((action) => action.command === "restore"));
  assert.ok(!load({ kind: "target", name: "traefik" }).actions.some((action) => action.command === "restore"));
});

test("an app's facts say where it came from and when it was backed up", () => {
  const view = load({ kind: "target", name: "shop prod api" });
  const facts = Object.fromEntries(view.facts.map((fact) => [fact.label, fact]));
  assert.deepEqual(facts.Domain.open, { kind: "site", name: "api.shop.example.com" });
  assert.deepEqual(facts.Project.open, { kind: "project", name: "shop" });
  assert.deepEqual(facts.Environment.open, { kind: "env", name: "shop/prod" });
  assert.deepEqual(facts["Runs on"].open, { kind: "node", name: "quay" });
  assert.equal(facts.From.value, "gitlab.example.com/shop/api, branch prod");
  // Kept as the text it is: the page puts it in as text, so the tags stay harmless.
  assert.match(facts.Deployed.value, /^a1b2c3d4 Add <b>refunds<\/b> \(1h ago\)$/);
  assert.equal(facts.Pipeline.href, "https://gitlab.example.com/shop/api/-/pipelines/7");
  assert.equal(facts["Last backup"].value, "2d ago · 2.0 MB · dump proven to load");
  assert.equal(load({ kind: "target", name: "shop prod web" }).facts.find((fact) => fact.label === "Last backup").value, "never");
});

test("an app's charts hold its history for the span asked for", () => {
  const view = load({ kind: "target", name: "shop prod api" });
  assert.deepEqual(view.charts.map((chart) => chart.id), ["cpu", "memory"]);
  assert.equal(view.charts[0].points.length, 61);
  assert.equal(view.charts[0].unit, "percent");
  assert.equal(view.range, "1h");
  assert.deepEqual(view.ranges.map((range) => range.id), ["1h", "6h", "24h", "7d"]);
});

test("a span this version does not know falls back to the first", () => {
  assert.equal(load({ kind: "overview", name: "" }, "forever").range, "1h");
});

test("a site's page says how often it answered", () => {
  const view = load({ kind: "site", name: "shop.example.com" });
  assert.equal(view.state.label, "not answering");
  const answered = view.tiles[3];
  assert.equal(answered.note, "51 of 61 checks");
  assert.equal(answered.value, "84%");
  assert.equal(view.charts[0].points.filter((point) => point.v === null).length, 10);
  assert.equal(view.actions[0].command, "openSite");
});

test("a node's page shows its containers and six charts", () => {
  const view = load({ kind: "node", name: "harbour" });
  assert.equal(view.charts.length, 6);
  assert.equal(view.tables[0].rows.length, 1);
  assert.equal(view.tiles[0].value, "1d 2h");
  assert.equal(view.meters.length, 3);
});

function text(value) {
  return value !== null && typeof value === "object" ? value.text : value;
}

test("a node's containers say which project, environment and app they are part of", () => {
  const view = load({ kind: "node", name: "quay" });
  const table = view.tables[0];
  assert.deepEqual(table.columns.slice(0, 4), ["Project", "Environment", "App", "Container"]);
  const rows = table.rows.map((row) => row.cells.slice(0, 4).map(text));
  assert.deepEqual(rows, [
    ["shop", "prod", "api", "api"],
    ["shop", "prod", "api", "db"],
    ["shop", "prod", "web", "web"],
    ["-", "-", "not Berth's", "ci-runner"],
  ]);
  assert.deepEqual(table.rows[0].open, { kind: "target", name: "shop prod api" });
  assert.equal(table.rows[3].open, undefined);
});

test("a node's page groups what runs on it by project and environment", () => {
  const view = load({ kind: "node", name: "quay" });
  assert.deepEqual(view.cards.map((card) => card.title), ["shop · prod", "Not Berth's"]);
  assert.deepEqual(view.cards[0].open, { kind: "env", name: "shop/prod" });
  assert.deepEqual(view.cards[0].items.map((item) => [item.label, item.description]), [["api", "2 containers · 455 MB"], ["web", "1 container · 110 MB"]]);
  // And how the node's memory divides between the apps, largest first.
  assert.deepEqual(view.bars[0].rows.map((row) => row.label), ["shop prod api", "shop prod web"]);
});

test("a project's page adds up its environments", () => {
  const view = load({ kind: "project", name: "shop" });
  assert.equal(view.title, "shop");
  assert.equal(view.state.label, "2 of 3 running");
  assert.deepEqual(view.cards.map((card) => card.title), ["dev", "prod"]);
  assert.deepEqual(view.cards[1].open, { kind: "env", name: "shop/prod" });
  assert.equal(view.tables[0].rows.length, 3);
  assert.deepEqual(view.tables[0].columns.slice(0, 3), ["Project", "Environment", "App"]);
  assert.equal(view.problems.length, 1, "only problems of this project's apps");
});

test("an environment's page holds only that environment", () => {
  const view = load({ kind: "env", name: "shop/prod" });
  assert.equal(view.title, "shop · prod");
  assert.equal(view.state.label, "2 of 2 running");
  assert.deepEqual(view.tables[0].rows.map((row) => text(row.cells[0])), ["api", "web"]);
  assert.deepEqual(view.tables[1].rows.map((row) => text(row.cells[0])).sort(), ["api.shop.example.com", "shop.example.com"]);
  assert.equal(view.tables[2].rows.length, 3, "its three containers, and not the runner");
  // Memory is known for one of its two apps, so the total says what is known.
  assert.equal(view.tiles[2].value, "455 MB");
  assert.deepEqual(view.facts[0].open, { kind: "project", name: "shop" });
});

test("an environment's chart adds its apps together, and has a gap where one is missing", () => {
  const view = load({ kind: "env", name: "shop/prod" });
  // Only one of the two apps has history, so no moment has every part: the sum is not drawn at all.
  assert.ok(view.charts[1].points.every((point) => point.v === null));
  const one = load({ kind: "project", name: "nothing" });
  assert.equal(one.state.label, "gone");
});

test("something that is no longer there is said to be gone, not shown from memory", () => {
  const view = load({ kind: "target", name: "shop prod removed" });
  assert.equal(view.state.label, "gone");
  assert.match(view.problems[0].message, /no longer in the status folder/);
});

test("a page over stale numbers carries a banner saying so", () => {
  const view = load({ kind: "target", name: "shop prod api" }, "1h", { summaryAgeMs: 30 * 60000 });
  assert.match(view.banner, /30m old/);
});

test("what a collector printed is shown as it is", () => {
  const view = load({ kind: "custom", name: "network" });
  assert.match(view.raw, /"harbour"/);
});

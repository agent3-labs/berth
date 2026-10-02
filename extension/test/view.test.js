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
  assert.equal(facts.Domain.href, "https://api.shop.example.com/");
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

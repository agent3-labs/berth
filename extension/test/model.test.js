"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");
const { readStatus, readEvents, findProblems, worstLevel } = require("../src/model.js");
const { buildStatusDir, NOW_MS } = require("./fixture.js");

test("a folder with no summary is missing, not empty", () => {
  const status = readStatus("/nonexistent/status", NOW_MS);
  assert.equal(status.state, "missing");
  assert.deepEqual(status.targets, []);
});

test("a fresh folder is read whole", () => {
  const status = readStatus(buildStatusDir(), NOW_MS);
  assert.equal(status.state, "fresh");
  assert.deepEqual(status.nodes.map((node) => node.name), ["harbour", "quay"]);
  assert.equal(status.targets.length, 4);
  assert.deepEqual(status.sites.map((site) => site.domain).sort(), ["api.shop.example.com", "shop.example.com"]);
  assert.equal(status.custom[0].name, "network");
  assert.equal(status.problems.length, 2);
});

test("numbers Berth stopped rewriting are stale", () => {
  // Four missed rounds of 30 seconds, and never sooner than 90 seconds.
  assert.equal(readStatus(buildStatusDir({ summaryAgeMs: 100000 }), NOW_MS).state, "fresh");
  const stale = readStatus(buildStatusDir({ summaryAgeMs: 10 * 60000 }), NOW_MS);
  assert.equal(stale.state, "stale");
  assert.equal(stale.ageSeconds, 600);
});

test("a folder from a newer Berth is not half understood", () => {
  const status = readStatus(buildStatusDir({ schema: 2 }), NOW_MS);
  assert.equal(status.state, "unreadable");
  assert.deepEqual(status.targets, []);
});

test("a file caught half written is skipped, and the rest is still shown", () => {
  const statusDir = buildStatusDir();
  fs.writeFileSync(path.join(statusDir, "nodes", "quay.json"), '{"name": "qu');
  fs.writeFileSync(path.join(statusDir, "nodes", ".harbour.json.tmp"), "{}");
  const status = readStatus(statusDir, NOW_MS);
  assert.deepEqual(status.nodes.map((node) => node.name), ["harbour"]);
});

test("events come newest first, and a broken line is skipped", () => {
  const events = readEvents(buildStatusDir(), 10);
  assert.equal(events.length, 3);
  assert.equal(events[0].level, "problem");
  assert.equal(events[1].kind, "deploy");
  assert.equal(readEvents(buildStatusDir(), 1).length, 1);
  assert.deepEqual(readEvents("/nonexistent", 10), []);
});

test("problems are found by what they concern, and ranked", () => {
  const status = readStatus(buildStatusDir(), NOW_MS);
  assert.equal(findProblems(status, "shop.example.com").length, 1);
  assert.equal(findProblems(status, "shop prod web").length, 0);
  assert.equal(worstLevel(status.problems), "problem");
  assert.equal(worstLevel(findProblems(status, "shop prod api")), "warning");
  assert.equal(worstLevel([]), "ok");
});

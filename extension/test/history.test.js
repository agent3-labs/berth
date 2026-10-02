"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { readHistory, buildSeries } = require("../src/history.js");
const { buildStatusDir, NOW_MS } = require("./fixture.js");

const HOUR_MS = 3600000;

test("history is read for one name and one span, oldest first", () => {
  const statusDir = buildStatusDir();
  const samples = readHistory(statusDir, "nodes", "harbour", NOW_MS - HOUR_MS, NOW_MS);
  assert.equal(samples.length, 61);
  assert.ok(samples.every((sample) => sample.name === "harbour"));
  assert.ok(samples[0].t < samples[60].t);
  assert.equal(readHistory(statusDir, "nodes", "harbour", NOW_MS - 10 * 60000, NOW_MS).length, 11);
  assert.deepEqual(readHistory(statusDir, "nodes", "nobody", NOW_MS - HOUR_MS, NOW_MS), []);
});

test("a name that is the start of another name does not pick up its lines", () => {
  const statusDir = buildStatusDir();
  assert.deepEqual(readHistory(statusDir, "nodes", "harb", NOW_MS - HOUR_MS, NOW_MS), []);
});

test("a span with no folder for its day is simply empty", () => {
  assert.deepEqual(readHistory(buildStatusDir(), "nodes", "harbour", NOW_MS - 30 * 86400000, NOW_MS - 29 * 86400000), []);
});

test("a hole in the data is a hole in the series, not a line drawn across it", () => {
  const samples = readHistory(buildStatusDir(), "nodes", "quay", NOW_MS - HOUR_MS, NOW_MS);
  const points = buildSeries(samples, "cpu_percent", NOW_MS - HOUR_MS, NOW_MS, 240);
  assert.equal(points.length, 61);
  assert.equal(points.filter((point) => point.v === null).length, 10);
  assert.equal(points.filter((point) => point.v === 3).length, 51);
});

test("more samples than the chart can show are averaged into spans", () => {
  const samples = readHistory(buildStatusDir(), "nodes", "harbour", NOW_MS - HOUR_MS, NOW_MS);
  const points = buildSeries(samples, "cpu_percent", NOW_MS - HOUR_MS, NOW_MS, 12);
  assert.ok(points.length <= 13, `${points.length} points`);
  // Every five minutes of 10, 11, 12, 13, 14 averages 12.
  assert.equal(points[5].v, 12);
});

test("a value that is missing or null in a sample is no data", () => {
  const samples = readHistory(buildStatusDir(), "sites", "shop.example.com", NOW_MS - HOUR_MS, NOW_MS);
  const points = buildSeries(samples, "response_ms", NOW_MS - HOUR_MS, NOW_MS, 240);
  assert.equal(points.filter((point) => point.v === null).length, 10);
  assert.deepEqual(buildSeries([], "cpu_percent", NOW_MS - HOUR_MS, NOW_MS, 240), []);
});

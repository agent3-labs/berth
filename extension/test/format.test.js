"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { formatBytes, formatRate, formatPercent, formatMilliseconds, formatDuration, formatAge, formatValue } = require("../media/format.js");

test("bytes are worded in the unit that fits", () => {
  assert.equal(formatBytes(0), "0 B");
  assert.equal(formatBytes(1023), "1023 B");
  assert.equal(formatBytes(1536), "1.5 kB");
  assert.equal(formatBytes(8 * 2 ** 30), "8.0 GB");
  assert.equal(formatBytes(455 * 2 ** 20), "455 MB");
  assert.equal(formatBytes(1.9 * 2 ** 40), "1.9 TB");
});

test("a number that is missing is a dash, never NaN or undefined", () => {
  for (const format of [formatBytes, formatRate, formatPercent, formatMilliseconds, formatDuration]) {
    assert.equal(format(null), "-");
    assert.equal(format(undefined), "-");
  }
  assert.equal(formatValue(null, "count"), "-");
});

test("percent keeps a decimal only where it matters", () => {
  assert.equal(formatPercent(0), "0%");
  assert.equal(formatPercent(0.11), "0.1%");
  assert.equal(formatPercent(7.48), "7.5%");
  assert.equal(formatPercent(42.6), "43%");
});

test("a duration is its two largest units", () => {
  assert.equal(formatDuration(42), "42s");
  assert.equal(formatDuration(300), "5m");
  assert.equal(formatDuration(3660), "1h 1m");
  assert.equal(formatDuration(93784), "1d 2h");
  assert.equal(formatDuration(2 * 86400), "2d");
});

test("an age is worded from now", () => {
  const now = Date.parse("2026-10-02T12:00:00Z");
  assert.equal(formatAge("2026-10-02T11:59:57+00:00", now), "just now");
  assert.equal(formatAge("2026-10-02T11:00:00+00:00", now), "1h ago");
  assert.equal(formatAge(null, now), "never");
});

test("a value is worded by its unit", () => {
  assert.equal(formatValue(1500, "ms"), "1.5 s");
  assert.equal(formatValue(420, "ms"), "420 ms");
  assert.equal(formatValue(2048, "rate"), "2.0 kB/s");
  assert.equal(formatValue(12.345, "count"), "12.35");
});

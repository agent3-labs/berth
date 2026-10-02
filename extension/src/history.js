// Reads the minute-by-minute history Berth keeps, for the charts.

"use strict";

const fs = require("fs");
const path = require("path");

const HISTORY_DIR = "history";
const MILLISECONDS_PER_DAY = 86400000;

/** "2026-10-02" for a moment, in UTC, which is how Berth names its day folders. */
function dayName(ms) {
  return new Date(ms).toISOString().slice(0, 10);
}

/**
 * Every sample of one node, target or site between two moments, oldest first.
 *
 * `kind` is "nodes", "targets" or "sites". Each sample is the line Berth wrote,
 * with `t` added: its time in milliseconds.
 */
function readHistory(statusDir, kind, name, sinceMs, untilMs) {
  const samples = [];
  for (let day = Math.floor(sinceMs / MILLISECONDS_PER_DAY) * MILLISECONDS_PER_DAY; day <= untilMs; day += MILLISECONDS_PER_DAY) {
    let text;
    try {
      text = fs.readFileSync(path.join(statusDir, HISTORY_DIR, dayName(day), `${kind}.jsonl`), "utf8");
    } catch {
      continue;
    }
    // Cheap test first: most lines belong to something else.
    const marker = `"name": ${JSON.stringify(name)}`;
    for (const line of text.split("\n")) {
      if (!line.includes(marker)) continue;
      try {
        const sample = JSON.parse(line);
        const t = Date.parse(sample.at);
        if (sample.name === name && t >= sinceMs && t <= untilMs) samples.push({ ...sample, t });
      } catch {
        // A line caught half written.
      }
    }
  }
  return samples.sort((a, b) => a.t - b.t);
}

/**
 * One series for a chart: at most `maxPoints` points of {t, v}.
 *
 * Samples are grouped into equal spans of time and each span becomes its
 * average. A span with no sample becomes a point with v null, so a gap in the
 * data shows as a gap in the line instead of a slope drawn across it.
 */
function buildSeries(samples, key, sinceMs, untilMs, maxPoints) {
  if (samples.length === 0) return [];
  const spanMs = Math.max(60000, Math.ceil((untilMs - sinceMs) / maxPoints / 60000) * 60000);
  const firstSpan = Math.floor(samples[0].t / spanMs);
  const lastSpan = Math.floor(samples[samples.length - 1].t / spanMs);
  const sums = new Map();
  for (const sample of samples) {
    const value = typeof sample[key] === "boolean" ? Number(sample[key]) : sample[key];
    if (value === null || value === undefined) continue;
    const span = Math.floor(sample.t / spanMs);
    const sum = sums.get(span) || { total: 0, count: 0 };
    sum.total += value;
    sum.count += 1;
    sums.set(span, sum);
  }
  const points = [];
  for (let span = firstSpan; span <= lastSpan; span += 1) {
    const sum = sums.get(span);
    points.push({ t: span * spanMs, v: sum ? sum.total / sum.count : null });
  }
  return points;
}

module.exports = { readHistory, buildSeries, dayName };

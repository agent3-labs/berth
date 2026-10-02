// The pieces pages are built from, shared by every page.

"use strict";

const { formatBytes, formatPercent, formatAge } = require("../media/format.js");
const { readHistory, buildSeries } = require("./history.js");

/** The spans of time a chart can cover. The first is the one shown at the start. */
const RANGES = [
  { id: "1h", label: "Last hour", ms: 3600000 },
  { id: "6h", label: "6 hours", ms: 6 * 3600000 },
  { id: "24h", label: "24 hours", ms: 24 * 3600000 },
  { id: "7d", label: "7 days", ms: 7 * 86400000 },
];
/** More points than this and a line stops looking like a line. */
const CHART_POINT_MAX = 240;

const DISK_WARNING_PERCENT = 75;
const DISK_PROBLEM_PERCENT = 90;
const MEMORY_WARNING_PERCENT = 85;
const MEMORY_PROBLEM_PERCENT = 95;

function findRange(rangeId) {
  return RANGES.find((range) => range.id === rangeId) || RANGES[0];
}

function buildState(level, label) {
  return { level, label };
}

function buildChart(id, title, unit, samples, key, range, nowMs) {
  return { id, title, unit, points: buildSeries(samples, key, nowMs - range.ms, nowMs, CHART_POINT_MAX) };
}

/** A chart of one thing's history, read from the status folder. */
function buildHistoryChart(status, kind, name, id, title, unit, key, range, nowMs) {
  return buildChart(id, title, unit, readHistory(status.statusDir, kind, name, nowMs - range.ms, nowMs), key, range, nowMs);
}

/**
 * A chart of several things added together: the memory of every app in an environment, say.
 *
 * A moment counts only when every one of them has a value for it. A sum with a
 * part missing would dip, and read as the total having fallen.
 */
function buildSumChart(status, kind, names, id, title, unit, key, range, nowMs) {
  const series = names.map((name) => buildSeries(readHistory(status.statusDir, kind, name, nowMs - range.ms, nowMs), key, nowMs - range.ms, nowMs, CHART_POINT_MAX));
  const totals = new Map();
  for (const points of series) {
    for (const point of points) {
      const total = totals.get(point.t) || { sum: 0, count: 0 };
      if (point.v !== null) {
        total.sum += point.v;
        total.count += 1;
      }
      totals.set(point.t, total);
    }
  }
  const points = [...totals.entries()].sort((a, b) => a[0] - b[0]).map(([t, total]) => ({ t, v: total.count === series.length ? total.sum : null }));
  return { id, title, unit, points };
}

function buildMeter(label, usedPercent, valueText, warningPercent, problemPercent) {
  let level = "ok";
  if (problemPercent !== undefined && usedPercent >= problemPercent) level = "problem";
  else if (warningPercent !== undefined && usedPercent >= warningPercent) level = "warning";
  return { label, fraction: Math.min(Math.max(usedPercent / 100, 0), 1), valueText, level };
}

function buildDiskMeter(node) {
  const percent = 100 - (node.disk.free_bytes / node.disk.total_bytes) * 100;
  return buildMeter("Disk", percent, `${formatBytes(node.disk.used_bytes)} of ${formatBytes(node.disk.total_bytes)}`, DISK_WARNING_PERCENT, DISK_PROBLEM_PERCENT);
}

function buildNodeMeters(node) {
  const meters = [];
  if (node.cpu) meters.push(buildMeter("Processor", node.cpu.percent, `${formatPercent(node.cpu.percent)} of ${node.cpu.count} cores`));
  if (node.memory) {
    const percent = (node.memory.used_bytes / node.memory.total_bytes) * 100;
    meters.push(buildMeter(
      "Memory", percent, `${formatBytes(node.memory.used_bytes)} of ${formatBytes(node.memory.total_bytes)}`,
      MEMORY_WARNING_PERCENT, MEMORY_PROBLEM_PERCENT,
    ));
  }
  if (node.disk) meters.push(buildDiskMeter(node));
  return meters;
}

function describeBackup(backup, nowMs) {
  if (!backup) return "never";
  const parts = [formatAge(backup.last_at, nowMs), formatBytes(backup.size_bytes)];
  if (backup.dumps.length) parts.push(backup.checked.length === backup.dumps.length ? "dump proven to load" : "dump not checked");
  return parts.join(" · ");
}

/** What a backup holds, in a few words. */
function describeBackupContents(backup) {
  const parts = [];
  if (backup.dumps.length) parts.push(`${backup.dumps.length} dump${backup.dumps.length === 1 ? "" : "s"}${backup.checked.length === backup.dumps.length ? ", proven" : ", not checked"}`);
  if (backup.volumes.length) parts.push(`${backup.volumes.length} volume${backup.volumes.length === 1 ? "" : "s"}`);
  return parts.length ? parts.join(" · ") : "settings only";
}

function shortenService(serviceName, stack) {
  return stack && serviceName && serviceName.startsWith(`${stack}_`) ? serviceName.slice(stack.length + 1) : serviceName;
}

/** What clicking a problem shows: the page of whatever it concerns. */
function openOfProblem(problem) {
  if (problem.kind === "site") return { kind: "site", name: problem.subject };
  if (problem.kind === "node") return { kind: "node", name: problem.subject };
  if (problem.kind === "network") return { kind: "view", name: "network" };
  if (problem.kind === "berth") return { kind: "view", name: "berth" };
  if (problem.kind === "collector") return { kind: "custom", name: problem.subject };
  return { kind: "target", name: problem.subject };
}

function isStopped(target) {
  return target.state === "stopped" || target.state === "inactive";
}

/** A cell that sorts by a number while showing words. */
function cell(text, sort) {
  return { text, sort: sort === undefined || sort === null ? -Infinity : sort };
}

module.exports = {
  RANGES, findRange, buildState, buildChart, buildHistoryChart, buildSumChart, buildMeter, buildDiskMeter, buildNodeMeters,
  describeBackup, describeBackupContents, shortenService, openOfProblem, isStopped, cell,
};

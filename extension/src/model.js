// Reads the status folder Berth writes and turns it into one object.
//
// Nothing here talks to VS Code, so all of it can be tested with plain Node.
// The extension is a view of this folder: it never writes to it.

"use strict";

const fs = require("fs");
const path = require("path");

const SUMMARY_FILE = "summary.json";
const EVENTS_FILE = "events.jsonl";
/** The shape of the status files this version understands. */
const SCHEMA = 1;
/** Missed rounds before the numbers are called stale. */
const STALE_ROUND_COUNT = 4;
/** Never call data stale sooner than this, whatever the interval. */
const STALE_SECONDS_MIN = 90;

function readJson(filePath) {
  try {
    return JSON.parse(fs.readFileSync(filePath, "utf8"));
  } catch {
    // Missing, or caught between two writes. The next round brings it back.
    return null;
  }
}

/** Every .json file under a folder, as parsed objects. */
function readFolder(folder) {
  const found = [];
  let entries;
  try {
    entries = fs.readdirSync(folder, { withFileTypes: true });
  } catch {
    return found;
  }
  for (const entry of entries.sort((a, b) => a.name.localeCompare(b.name))) {
    const entryPath = path.join(folder, entry.name);
    if (entry.isDirectory()) {
      found.push(...readFolder(entryPath));
    } else if (entry.name.endsWith(".json") && !entry.name.startsWith(".")) {
      const content = readJson(entryPath);
      if (content) found.push({ ...content, file: entryPath });
    }
  }
  return found;
}

/**
 * The whole status folder.
 *
 * `state` says whether there is anything to show: "missing" when the folder
 * has no summary, "unreadable" when it was written by a newer Berth than this
 * extension understands, "stale" when Berth has stopped writing, else "fresh".
 */
function readStatus(statusDir, nowMs) {
  const summary = readJson(path.join(statusDir, SUMMARY_FILE));
  if (!summary) {
    return { state: "missing", statusDir, problems: [], nodes: [], targets: [], sites: [], custom: [] };
  }
  if (summary.schema > SCHEMA) {
    return { state: "unreadable", statusDir, schema: summary.schema, problems: [], nodes: [], targets: [], sites: [], custom: [] };
  }
  const ageSeconds = Math.max(0, Math.round((nowMs - Date.parse(summary.written_at)) / 1000));
  const staleAfterSeconds = Math.max(STALE_ROUND_COUNT * (summary.interval_seconds || 30), STALE_SECONDS_MIN);
  return {
    state: ageSeconds > staleAfterSeconds ? "stale" : "fresh",
    statusDir,
    writtenAt: summary.written_at,
    ageSeconds,
    intervalSeconds: summary.interval_seconds || 30,
    counts: summary.counts || {},
    problems: summary.problems || [],
    berth: readJson(path.join(statusDir, "berth.json")),
    // The private network between the machines. Null when Berth reports none.
    network: readJson(path.join(statusDir, "network.json")),
    nodes: readFolder(path.join(statusDir, "nodes")),
    targets: readFolder(path.join(statusDir, "targets")),
    sites: readFolder(path.join(statusDir, "sites")),
    custom: readFolder(path.join(statusDir, "custom")).map((entry) => ({
      ...entry,
      name: path.basename(entry.file, ".json"),
    })),
  };
}

/** The log of what happened, newest first. A line that is not JSON is skipped. */
function readEvents(statusDir, limit) {
  let text;
  try {
    text = fs.readFileSync(path.join(statusDir, EVENTS_FILE), "utf8");
  } catch {
    return [];
  }
  const events = [];
  const lines = text.split("\n");
  for (let index = lines.length - 1; index >= 0 && events.length < limit; index -= 1) {
    if (!lines[index].trim()) continue;
    try {
      events.push(JSON.parse(lines[index]));
    } catch {
      // A line caught half written.
    }
  }
  return events;
}

/**
 * The target a container or a volume belongs to, or undefined when it is not Berth's.
 *
 * Berth writes this on each one. An older status folder does not, and there the
 * stack it was deployed as says the same thing.
 */
function findOwner(status, item) {
  if (item.target) return status.targets.find((target) => target.label === item.target);
  return item.stack ? status.targets.find((target) => target.stack === item.stack) : undefined;
}

/** Every container on every node, each with the node it runs on and the target it belongs to. */
function listContainers(status) {
  return status.nodes.flatMap((node) => (node.containers || []).map((container) => ({
    ...container, node: node.name, owner: findOwner(status, container),
  })));
}

/** Every volume on every node, each with its node and the target it belongs to. */
function listVolumes(status) {
  return status.nodes.flatMap((node) => (node.volumes || []).map((volume) => ({
    ...volume, node: node.name, owner: findOwner(status, volume),
  })));
}

/** The apps as [{project, environments: [{env, targets}]}], in the order Berth lists them. */
function groupApps(status) {
  const projects = [];
  for (const target of status.targets.filter((candidate) => candidate.kind === "app")) {
    let project = projects.find((candidate) => candidate.project === target.project);
    if (!project) projects.push((project = { project: target.project, environments: [] }));
    let environment = project.environments.find((candidate) => candidate.env === target.env);
    if (!environment) project.environments.push((environment = { env: target.env, targets: [] }));
    environment.targets.push(target);
  }
  return projects;
}

/** The problems that concern one node, target or site. */
function findProblems(status, subject) {
  return status.problems.filter((problem) => problem.subject === subject);
}

/** "problem", "warning" or "ok", whichever is worst among the given problems. */
function worstLevel(problems) {
  if (problems.some((problem) => problem.level === "problem")) return "problem";
  if (problems.some((problem) => problem.level === "warning")) return "warning";
  return "ok";
}

module.exports = { readStatus, readEvents, findProblems, worstLevel, findOwner, listContainers, listVolumes, groupApps, SCHEMA };

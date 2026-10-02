// What the side bar shows, worked out from the status folder.
//
// This builds plain objects, not VS Code tree items, so it can be tested with
// plain Node. extension.js turns each into a tree item.
//
// A node: { id, label, description, tooltip, icon, tone, children, expanded,
// context, open }. `icon` is a codicon name. `tone` is "ok", "warning",
// "problem" or "muted" and picks the icon's colour. `context` decides which
// menu items a node gets. `open` says what clicking it shows.

"use strict";

const { formatBytes, formatPercent, formatMilliseconds, formatDuration, formatAge } = require("../media/format.js");
const { findProblems, worstLevel } = require("./model.js");

const EVENT_COUNT_SHOWN = 30;

const LEVEL_ICONS = { ok: "pass", warning: "warning", problem: "error" };

function describeProblems(problems) {
  return problems.map((problem) => `${problem.level}: ${problem.message}`).join("\n");
}

/** The icon and tone for a thing, given the problems that concern it. */
function buildMark(problems, quietIcon) {
  const level = worstLevel(problems);
  return level === "ok" ? { icon: quietIcon || "pass", tone: "ok" } : { icon: LEVEL_ICONS[level], tone: level };
}

function buildNodeItem(status, node) {
  const problems = findProblems(status, node.name);
  const facts = [];
  if (node.cpu) facts.push(`cpu ${formatPercent(node.cpu.percent)}`);
  if (node.memory) facts.push(`mem ${formatPercent((node.memory.used_bytes / node.memory.total_bytes) * 100)}`);
  if (node.disk) facts.push(`disk ${formatPercent(100 - (node.disk.free_bytes / node.disk.total_bytes) * 100)}`);
  return {
    id: `node:${node.name}`,
    label: node.name,
    description: facts.length ? facts.join(" · ") : node.swarm_state,
    tooltip: [`${node.role}${node.is_leader ? ", leader" : ""}, ${node.swarm_state}`, describeProblems(problems)].filter(Boolean).join("\n"),
    ...buildMark(problems, "server"),
    context: "node",
    open: { kind: "node", name: node.name },
  };
}

function buildTargetItem(status, target) {
  const problems = findProblems(status, target.label);
  const isStopped = target.state === "stopped" || target.state === "inactive";
  const facts = [target.state];
  if (target.nodes && target.nodes.length) facts.push(target.nodes.join(", "));
  if (target.memory_bytes !== undefined) facts.push(formatBytes(target.memory_bytes));
  const mark = isStopped && problems.length === 0 ? { icon: "circle-slash", tone: "muted" } : buildMark(problems);
  // The parts after "target" decide which commands the menu offers.
  const context = ["target", target.kind, isStopped ? "stopped" : "started", target.backup ? "backedup" : "nobackup"].join(".");
  return {
    id: `target:${target.label}`,
    label: target.kind === "core" ? target.label : target.app,
    description: facts.join(" · "),
    tooltip: [target.label, (target.domains || []).join(", "), describeProblems(problems)].filter(Boolean).join("\n"),
    ...mark,
    context,
    open: { kind: "target", name: target.label },
  };
}

function buildSiteItem(status, site) {
  const problems = findProblems(status, site.domain);
  const facts = site.up
    ? [String(site.status_code), formatMilliseconds(site.response_ms)]
    : ["not answering"];
  if (site.certificate_days_left !== undefined) facts.push(`cert ${site.certificate_days_left}d`);
  return {
    id: `site:${site.domain}`,
    label: site.domain,
    description: facts.join(" · "),
    tooltip: [site.url, `served by ${site.target}`, describeProblems(problems)].filter(Boolean).join("\n"),
    ...buildMark(problems, "globe"),
    context: "site",
    open: { kind: "site", name: site.domain },
  };
}

/** The apps as project, then environment, then app. */
function buildAppGroups(status) {
  const projects = new Map();
  for (const target of status.targets.filter((candidate) => candidate.kind === "app")) {
    if (!projects.has(target.project)) projects.set(target.project, new Map());
    const environments = projects.get(target.project);
    if (!environments.has(target.env)) environments.set(target.env, []);
    environments.get(target.env).push(target);
  }
  return [...projects.entries()].map(([project, environments]) => {
    const environmentItems = [...environments.entries()].map(([env, targets]) => {
      const problems = targets.flatMap((target) => findProblems(status, target.label));
      return {
        id: `env:${project}/${env}`,
        label: env,
        description: `${targets.filter((target) => target.state === "running").length} of ${targets.length} running`,
        ...buildMark(problems, "layers"),
        expanded: true,
        children: targets.map((target) => buildTargetItem(status, target)),
      };
    });
    return {
      id: `project:${project}`,
      label: project,
      icon: "folder",
      tone: "muted",
      expanded: true,
      children: environmentItems,
    };
  });
}

function buildEventItem(event, index, nowMs) {
  const icons = { problem: "error", resolved: "pass", info: "circle-outline" };
  const tones = { problem: "problem", resolved: "ok", info: "muted" };
  return {
    id: `event:${index}:${event.at}`,
    label: `${event.subject}: ${event.message}`,
    description: formatAge(event.at, nowMs),
    tooltip: `${event.at}\n${event.kind}`,
    icon: icons[event.level] || "circle-outline",
    tone: tones[event.level] || "muted",
  };
}

function buildSection(id, label, icon, children, expanded) {
  return { id, label, icon, tone: "muted", description: String(children.length), expanded, children };
}

/**
 * The whole side bar, top to bottom.
 *
 * When the folder is missing or stale, that comes first and is said plainly:
 * a dashboard that only reads files must never show old numbers as current.
 */
function buildTree(status, events, nowMs) {
  if (status.state === "missing") {
    return [{
      id: "banner", label: "No status folder here", icon: "warning", tone: "warning",
      description: "open the Berth folder",
      tooltip: `Looked for ${status.statusDir}/summary.json. Open the folder Berth lives in, or set berth.statusFolder.`,
    }];
  }
  if (status.state === "unreadable") {
    return [{
      id: "banner", label: "Written by a newer Berth", icon: "warning", tone: "warning",
      description: "update this extension",
      tooltip: `The status folder uses format ${status.schema}, which this version of the extension does not understand.`,
    }];
  }

  const items = [];
  if (status.state === "stale") {
    items.push({
      id: "banner", label: `These numbers are ${formatDuration(status.ageSeconds)} old`, icon: "warning", tone: "warning",
      description: "Berth has stopped writing",
      tooltip: "The status folder has not been rewritten. Check that the hook server is running: berth status",
    });
  }
  if (status.problems.length > 0) {
    items.push(buildSection("problems", "Problems", "bell", status.problems.map((problem, index) => ({
      id: `problem:${index}:${problem.subject}:${problem.code}`,
      label: problem.subject,
      description: problem.message,
      tooltip: `${problem.level}: ${problem.message}`,
      icon: LEVEL_ICONS[problem.level],
      tone: problem.level,
      open: { kind: problem.kind === "site" ? "site" : problem.kind === "node" ? "node" : "target", name: problem.subject },
    })), true));
  }
  items.push(buildSection("nodes", "Nodes", "server-environment", status.nodes.map((node) => buildNodeItem(status, node)), true));
  items.push({ ...buildSection("apps", "Apps", "package", buildAppGroups(status), true), description: String(status.targets.filter((target) => target.kind === "app").length) });
  items.push(buildSection("core", "Core", "gear", status.targets.filter((target) => target.kind === "core").map((target) => buildTargetItem(status, target)), false));
  items.push(buildSection("sites", "Sites", "globe", status.sites.map((site) => buildSiteItem(status, site)), false));
  if (status.custom.length > 0) {
    items.push(buildSection("custom", "More", "extensions", status.custom.map((entry) => ({
      id: `custom:${entry.name}`,
      label: entry.name,
      description: entry.error ? "failed" : "",
      icon: entry.error ? "warning" : "json",
      tone: entry.error ? "warning" : "muted",
      open: { kind: "custom", name: entry.name },
    })), false));
  }
  items.push(buildSection("events", "Recent events", "history", events.slice(0, EVENT_COUNT_SHOWN).map((event, index) => buildEventItem(event, index, nowMs)), false));
  return items;
}

/** One line for the status bar: what to say, and how loudly. */
function buildStatusBar(status) {
  if (status.state === "missing") return { text: "Berth: no status folder", tone: "muted", tooltip: "This folder has no status/summary.json" };
  if (status.state === "unreadable") return { text: "Berth: update the extension", tone: "warning", tooltip: "The status folder was written by a newer Berth" };
  if (status.state === "stale") {
    return { text: `Berth: data is ${formatDuration(status.ageSeconds)} old`, tone: "warning", tooltip: "Berth has stopped rewriting the status folder" };
  }
  const problemCount = status.problems.filter((problem) => problem.level === "problem").length;
  const warningCount = status.problems.length - problemCount;
  const tooltip = status.problems.map((problem) => `${problem.subject}: ${problem.message}`).join("\n") || "Everything Berth watches is as it should be";
  if (problemCount > 0) return { text: `Berth: ${problemCount} problem${problemCount === 1 ? "" : "s"}`, tone: "problem", tooltip };
  if (warningCount > 0) return { text: `Berth: ${warningCount} warning${warningCount === 1 ? "" : "s"}`, tone: "warning", tooltip };
  return { text: "Berth: all good", tone: "ok", tooltip };
}

module.exports = { buildTree, buildStatusBar };

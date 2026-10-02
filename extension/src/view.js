// What a page shows, worked out from the status folder.
//
// buildView returns plain data: tiles, meters, facts, charts, tables and the
// buttons that apply. The page (media/page.js) only draws it. So what a page
// says is decided here, where it can be tested with plain Node.

"use strict";

const { formatBytes, formatPercent, formatMilliseconds, formatDuration, formatAge } = require("../media/format.js");
const { findProblems, worstLevel } = require("./model.js");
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
const EVENT_COUNT_SHOWN = 12;

const DISK_WARNING_PERCENT = 75;
const DISK_PROBLEM_PERCENT = 90;
const MEMORY_WARNING_PERCENT = 85;
const MEMORY_PROBLEM_PERCENT = 95;

function findRange(rangeId) {
  return RANGES.find((range) => range.id === rangeId) || RANGES[0];
}

function buildChart(id, title, unit, samples, key, range, nowMs) {
  return { id, title, unit, points: buildSeries(samples, key, nowMs - range.ms, nowMs, CHART_POINT_MAX) };
}

function buildMeter(label, usedPercent, valueText, warningPercent, problemPercent) {
  let level = "ok";
  if (problemPercent !== undefined && usedPercent >= problemPercent) level = "problem";
  else if (warningPercent !== undefined && usedPercent >= warningPercent) level = "warning";
  return { label, fraction: Math.min(Math.max(usedPercent / 100, 0), 1), valueText, level };
}

function buildNodeMeters(node) {
  const meters = [];
  if (node.cpu) {
    meters.push(buildMeter("Processor", node.cpu.percent, `${formatPercent(node.cpu.percent)} of ${node.cpu.count} cores`));
  }
  if (node.memory) {
    const percent = (node.memory.used_bytes / node.memory.total_bytes) * 100;
    meters.push(buildMeter(
      "Memory", percent, `${formatBytes(node.memory.used_bytes)} of ${formatBytes(node.memory.total_bytes)}`,
      MEMORY_WARNING_PERCENT, MEMORY_PROBLEM_PERCENT,
    ));
  }
  if (node.disk) {
    const percent = 100 - (node.disk.free_bytes / node.disk.total_bytes) * 100;
    meters.push(buildMeter(
      "Disk", percent, `${formatBytes(node.disk.used_bytes)} of ${formatBytes(node.disk.total_bytes)}`,
      DISK_WARNING_PERCENT, DISK_PROBLEM_PERCENT,
    ));
  }
  return meters;
}

function buildState(level, label) {
  return { level, label };
}

function buildTargetActions(target) {
  const isStopped = target.state === "stopped" || target.state === "inactive";
  /** @type {Array<{command: string, label: string, target: string, primary?: boolean, dangerous?: boolean}>} */
  const actions = [{ command: "deploy", label: isStopped ? "Deploy" : "Redeploy", target: target.label, primary: true }];
  if (!isStopped) actions.push({ command: "restart", label: "Restart", target: target.label });
  actions.push({ command: "logs", label: "Show logs", target: target.label });
  actions.push({ command: "backup", label: "Back up now", target: target.label });
  if (target.kind === "app" && target.backup) actions.push({ command: "restore", label: "Restore…", target: target.label, dangerous: true });
  if (!isStopped) actions.push({ command: "stop", label: "Stop…", target: target.label, dangerous: true });
  return actions;
}

function describeBackup(backup, nowMs) {
  if (!backup) return "never";
  const parts = [formatAge(backup.last_at, nowMs), formatBytes(backup.size_bytes)];
  if (backup.dumps.length) {
    parts.push(backup.checked.length === backup.dumps.length ? "dump proven to load" : "dump not checked");
  }
  return parts.join(" · ");
}

function shortenService(serviceName, stack) {
  return stack && serviceName.startsWith(`${stack}_`) ? serviceName.slice(stack.length + 1) : serviceName;
}

function buildOverview(status, events, range, nowMs) {
  const counts = status.counts;
  const view = {
    title: "Berth",
    subtitle: status.berth ? `${status.berth.node} · ${status.berth.branch || "no branch"} at ${(status.berth.commit || "").slice(0, 8)}` : "",
    state: buildState(worstLevel(status.problems), status.problems.length ? `${status.problems.length} to look at` : "all good"),
    problems: status.problems.map((problem) => ({ level: problem.level, message: `${problem.subject}: ${problem.message}`, open: {
      kind: problem.kind === "site" ? "site" : problem.kind === "node" ? "node" : "target", name: problem.subject,
    } })),
    actions: [{ command: "refresh", label: "Refresh now", primary: true }],
    tiles: [
      { label: "Targets running", value: `${counts.targets_running} of ${counts.targets}` },
      { label: "Sites answering", value: `${counts.sites_up} of ${counts.sites}` },
      { label: "Problems", value: String(counts.problems) },
      { label: "Warnings", value: String(counts.warnings) },
    ],
    groups: status.nodes.map((node) => ({ title: node.name, open: { kind: "node", name: node.name }, meters: buildNodeMeters(node) })),
    charts: status.nodes.map((node) => buildChart(
      `cpu-${node.name}`, `Processor in use, ${node.name}`, "percent",
      readHistory(status.statusDir, "nodes", node.name, nowMs - range.ms, nowMs), "cpu_percent", range, nowMs,
    )),
    tables: [
      {
        title: "Apps",
        columns: ["App", "State", "Node", "Processor", "Memory", "Deployed", "Last backup"],
        rows: status.targets.filter((target) => target.kind === "app").map((target) => ({
          open: { kind: "target", name: target.label },
          cells: [
            target.label, target.state, (target.nodes || []).join(", ") || "-",
            formatPercent(target.cpu_percent), formatBytes(target.memory_bytes),
            target.source && target.source.commit ? `${target.source.commit.slice(0, 8)} ${target.source.subject}` : "-",
            target.backup ? formatAge(target.backup.last_at, nowMs) : "never",
          ],
        })),
      },
      {
        title: "Sites",
        columns: ["Domain", "Answer", "Time", "Certificate", "Served by"],
        rows: status.sites.map((site) => ({
          open: { kind: "site", name: site.domain },
          cells: [
            site.domain, site.up ? String(site.status_code) : "not answering", formatMilliseconds(site.response_ms),
            site.certificate_days_left !== undefined ? `${site.certificate_days_left} days left` : "-", site.target,
          ],
        })),
      },
      {
        title: "Recent events",
        columns: ["When", "What", "Event"],
        rows: events.slice(0, EVENT_COUNT_SHOWN).map((event) => ({
          cells: [formatAge(event.at, nowMs), event.subject, event.message],
        })),
      },
    ],
  };
  return view;
}

function buildNodeView(status, node, range, nowMs) {
  const problems = findProblems(status, node.name);
  const samples = readHistory(status.statusDir, "nodes", node.name, nowMs - range.ms, nowMs);
  const containers = node.containers || [];
  return {
    title: node.name,
    subtitle: `${node.role}${node.is_leader ? ", leader" : ""} · ${node.address || ""}`,
    state: buildState(worstLevel(problems) === "ok" ? "ok" : worstLevel(problems), node.swarm_state),
    problems: problems.map((problem) => ({ level: problem.level, message: problem.message })),
    actions: [],
    tiles: [
      { label: "Up for", value: formatDuration(node.uptime_seconds) },
      { label: "Load, 1 minute", value: node.cpu ? String(node.cpu.load_1m) : "-", note: node.cpu ? `${node.cpu.count} cores` : "" },
      { label: "Containers", value: String(containers.length) },
      { label: "To the manager and back", value: formatMilliseconds(node.manager_round_trip_ms) },
    ],
    meters: buildNodeMeters(node),
    facts: [
      { label: "Kernel", value: node.kernel || "-" },
      { label: "Docker", value: node.docker ? node.docker.version : "-" },
      { label: "Availability", value: node.availability },
      { label: "Last report", value: node.reported_at ? formatAge(node.reported_at, nowMs) : "never" },
    ],
    charts: [
      buildChart("cpu", "Processor in use", "percent", samples, "cpu_percent", range, nowMs),
      buildChart("memory", "Memory in use", "bytes", samples, "memory_used_bytes", range, nowMs),
      buildChart("received", "Network received", "rate", samples, "received_bytes_per_second", range, nowMs),
      buildChart("sent", "Network sent", "rate", samples, "sent_bytes_per_second", range, nowMs),
      buildChart("disk", "Disk in use", "bytes", samples, "disk_used_bytes", range, nowMs),
      buildChart("round-trip", "To the manager and back", "ms", samples, "manager_round_trip_ms", range, nowMs),
    ],
    tables: [{
      title: "Containers",
      columns: ["Container", "Processor", "Memory", "Health", "Status"],
      rows: containers.map((container) => ({
        cells: [
          container.service || container.name, formatPercent(container.cpu_percent), formatBytes(container.memory_bytes),
          container.health || "-", container.status,
        ],
      })),
    }],
  };
}

function buildTargetView(status, target, range, nowMs) {
  const problems = findProblems(status, target.label);
  const samples = readHistory(status.statusDir, "targets", target.label, nowMs - range.ms, nowMs);
  const isStopped = target.state === "stopped" || target.state === "inactive";
  const services = target.services || [];
  const facts = [];
  for (const domain of target.domains || []) facts.push({ label: "Domain", value: domain, href: `https://${domain}/` });
  facts.push({ label: "Runs on", value: (target.nodes || []).join(", ") || "-" });
  if (target.source) {
    facts.push({ label: "From", value: `${target.source.repo.replace(/^https:\/\//, "").replace(/\.git$/, "")}, branch ${target.source.branch}` });
    if (target.source.commit) {
      facts.push({ label: "Deployed", value: `${target.source.commit.slice(0, 8)} ${target.source.subject} (${formatAge(target.source.committed_at, nowMs)})` });
    }
  }
  if (target.pipeline) {
    facts.push({ label: "Pipeline", value: `${target.pipeline.status}, ${formatAge(target.pipeline.updated_at, nowMs)}`, href: target.pipeline.url });
  }
  if (target.last_run) facts.push({ label: "Last run", value: `${target.last_run.result || "-"}, ${target.last_run.finished || "not yet"}` });
  facts.push({ label: "Last backup", value: describeBackup(target.backup, nowMs) });
  facts.push({ label: "Runs as", value: target.runs_as });

  const tiles = [];
  if (services.length) {
    const running = services.reduce((sum, service) => sum + service.running_count, 0);
    const desired = services.reduce((sum, service) => sum + service.desired_count, 0);
    tiles.push({ label: "Containers running", value: `${running} of ${desired}` });
    tiles.push({ label: "Processor", value: formatPercent(target.cpu_percent), note: "100% is one core" });
    tiles.push({ label: "Memory", value: formatBytes(target.memory_bytes) });
  }
  return {
    title: target.label,
    subtitle: target.kind === "core" ? "core target" : `${target.project} · ${target.env}`,
    state: buildState(isStopped && problems.length === 0 ? "muted" : worstLevel(problems), target.state),
    problems: problems.map((problem) => ({ level: problem.level, message: problem.message })),
    actions: buildTargetActions(target),
    tiles,
    facts,
    charts: services.length ? [
      buildChart("cpu", "Processor in use", "percent", samples, "cpu_percent", range, nowMs),
      buildChart("memory", "Memory in use", "bytes", samples, "memory_bytes", range, nowMs),
    ] : [],
    tables: services.length ? [{
      title: "Services",
      columns: ["Service", "Running", "Processor", "Memory", "Image", "Backup"],
      rows: services.map((service) => ({
        cells: [
          shortenService(service.name, target.stack), `${service.running_count} of ${service.desired_count}`,
          formatPercent(service.cpu_percent), formatBytes(service.memory_bytes),
          service.image.replace(/^registry\.[^/]+\//, ""), service.backup_mode || (target.kind === "app" ? "no data" : "-"),
        ],
      })),
    }] : [],
  };
}

function buildSiteView(status, site, range, nowMs) {
  const problems = findProblems(status, site.domain);
  const samples = readHistory(status.statusDir, "sites", site.domain, nowMs - range.ms, nowMs);
  const upCount = samples.filter((sample) => sample.up).length;
  return {
    title: site.domain,
    subtitle: `served by ${site.target}`,
    state: buildState(worstLevel(problems), site.up ? "answering" : "not answering"),
    problems: problems.map((problem) => ({ level: problem.level, message: problem.message })),
    actions: [
      { command: "openSite", label: "Open the site", target: site.url, primary: true },
      { command: "openTarget", label: "Show the app", target: site.target },
    ],
    tiles: [
      { label: "Answer", value: site.up ? String(site.status_code) : "none" },
      { label: "Time to answer", value: formatMilliseconds(site.response_ms) },
      { label: "Certificate", value: site.certificate_days_left !== undefined ? `${site.certificate_days_left} days left` : "-" },
      {
        label: `Answered, ${range.label.toLowerCase()}`,
        value: samples.length ? formatPercent((upCount / samples.length) * 100) : "-",
        note: samples.length ? `${upCount} of ${samples.length} checks` : "no checks yet",
      },
    ],
    facts: [
      { label: "Address", value: site.url, href: site.url },
      { label: "Certificate expires", value: site.certificate_expires_at || "-" },
    ],
    charts: [buildChart("response", "Time to answer", "ms", samples, "response_ms", range, nowMs)],
    tables: [],
  };
}

function buildCustomView(entry) {
  return {
    title: entry.name,
    subtitle: "from a program in collectors/",
    state: buildState(entry.error ? "warning" : "ok", entry.error ? "its collector failed" : "collected"),
    problems: entry.error ? [{ level: "warning", message: entry.error }] : [],
    actions: [],
    tiles: [],
    facts: [],
    charts: [],
    tables: [],
    raw: JSON.stringify(entry.data === undefined ? null : entry.data, null, 2),
  };
}

/**
 * Everything one page shows.
 *
 * `selection` is { kind, name }: "overview", or a node, target, site or
 * custom entry by name. When the thing selected no longer exists, the page
 * says so instead of showing the last numbers it had.
 */
function buildView(status, events, selection, rangeId, nowMs) {
  const range = findRange(rangeId);
  let view;
  if (status.state === "missing" || status.state === "unreadable") {
    view = { title: "Berth", subtitle: "", state: buildState("warning", "no data"), problems: [], actions: [], tiles: [], charts: [], tables: [] };
  } else if (selection.kind === "node" && status.nodes.some((node) => node.name === selection.name)) {
    view = buildNodeView(status, status.nodes.find((node) => node.name === selection.name), range, nowMs);
  } else if (selection.kind === "target" && status.targets.some((target) => target.label === selection.name)) {
    view = buildTargetView(status, status.targets.find((target) => target.label === selection.name), range, nowMs);
  } else if (selection.kind === "site" && status.sites.some((site) => site.domain === selection.name)) {
    view = buildSiteView(status, status.sites.find((site) => site.domain === selection.name), range, nowMs);
  } else if (selection.kind === "custom" && status.custom.some((entry) => entry.name === selection.name)) {
    view = buildCustomView(status.custom.find((entry) => entry.name === selection.name));
  } else if (selection.kind === "overview") {
    view = buildOverview(status, events, range, nowMs);
  } else {
    view = {
      title: selection.name, subtitle: "", state: buildState("muted", "gone"),
      problems: [{ level: "warning", message: "This is no longer in the status folder. It was removed or renamed." }],
      actions: [], tiles: [], charts: [], tables: [],
    };
  }

  let banner = null;
  if (status.state === "missing") banner = `No status folder at ${status.statusDir}. Open the folder Berth lives in.`;
  if (status.state === "unreadable") banner = "The status folder was written by a newer Berth than this extension understands. Update the extension.";
  if (status.state === "stale") banner = `These numbers are ${formatDuration(status.ageSeconds)} old. Berth has stopped rewriting the status folder.`;
  return {
    ...view,
    selection,
    banner,
    isOverview: selection.kind === "overview",
    writtenAt: status.writtenAt ? formatAge(status.writtenAt, nowMs) : null,
    range: range.id,
    ranges: RANGES.map((candidate) => ({ id: candidate.id, label: candidate.label })),
  };
}

module.exports = { buildView, RANGES };

// What a page shows, worked out from the status folder.
//
// buildView returns plain data: tiles, meters, facts, charts, tables and the
// buttons that apply. The page (media/page.js) only draws it. So what a page
// says is decided here, where it can be tested with plain Node.
//
// This file holds the pages of one thing: a node, an app, a site, a project,
// an environment. views.js holds the pages that look across everything.

"use strict";

const { formatBytes, formatPercent, formatMilliseconds, formatDuration, formatAge } = require("../media/format.js");
const { findProblems, worstLevel, findOwner, groupApps } = require("./model.js");
const { readHistory } = require("./history.js");
const {
  RANGES, findRange, buildState, buildChart, buildSumChart, buildNodeMeters, describeBackup, shortenService, openOfProblem, isStopped, cell,
} = require("./blocks.js");
const { VIEWS, buildNamedView } = require("./views.js");

const EVENT_COUNT_SHOWN = 12;

function buildTargetActions(target) {
  /** @type {Array<{command: string, label: string, target: string, primary?: boolean, dangerous?: boolean}>} */
  const actions = [{ command: "deploy", label: isStopped(target) ? "Deploy" : "Redeploy", target: target.label, primary: true }];
  if (!isStopped(target)) actions.push({ command: "restart", label: "Restart", target: target.label });
  actions.push({ command: "logs", label: "Show logs", target: target.label });
  actions.push({ command: "backup", label: "Back up now", target: target.label });
  if (target.kind === "app" && target.backup) actions.push({ command: "restore", label: "Restore…", target: target.label, dangerous: true });
  if (!isStopped(target)) actions.push({ command: "stop", label: "Stop…", target: target.label, dangerous: true });
  return actions;
}

/** A table of apps, the same wherever apps are listed. `showsProject` adds where each belongs. */
function buildAppsTable(title, targets, nowMs, showsPlace) {
  return {
    title,
    sortable: true,
    columns: [...(showsPlace ? ["Project", "Environment"] : []), "App", "State", "Node", "Processor", "Memory", "Deployed", "Last backup"],
    rows: targets.map((target) => ({
      open: { kind: "target", name: target.label },
      openColumn: showsPlace ? 2 : 0,
      cells: [
        ...(showsPlace ? [target.project, target.env] : []),
        target.app, target.state, (target.nodes || []).join(", ") || "-",
        cell(formatPercent(target.cpu_percent), target.cpu_percent), cell(formatBytes(target.memory_bytes), target.memory_bytes),
        target.source && target.source.commit ? `${target.source.commit.slice(0, 8)} ${target.source.subject}` : "-",
        cell(target.backup ? formatAge(target.backup.last_at, nowMs) : "never", target.backup ? -target.backup.age_seconds : undefined),
      ],
    })),
  };
}

function buildSitesTable(title, sites) {
  return {
    title,
    sortable: true,
    columns: ["Domain", "Answer", "Time", "Certificate", "Served by"],
    rows: sites.map((site) => ({
      open: { kind: "site", name: site.domain },
      cells: [
        site.domain, site.up ? String(site.status_code) : "not answering", cell(formatMilliseconds(site.response_ms), site.response_ms),
        cell(site.certificate_days_left !== undefined ? `${site.certificate_days_left} days left` : "-", site.certificate_days_left), site.target,
      ],
    })),
  };
}

/** The containers of a node or of a set of apps, each saying which project, environment and app it is part of. */
function buildContainersTable(title, containers, showsNode) {
  return {
    title,
    sortable: true,
    columns: ["Project", "Environment", "App", "Container", ...(showsNode ? ["Node"] : []), "Processor", "Memory", "Health"],
    rows: containers.map((container) => {
      const owner = container.owner;
      const place = owner ? (owner.kind === "app" ? [owner.project, owner.env, owner.app] : ["Berth", "core", owner.label]) : ["-", "-", "not Berth's"];
      return {
        open: owner ? { kind: "target", name: owner.label } : undefined,
        openColumn: 2,
        cells: [
          ...place, shortenService(container.service, container.stack) || container.name, ...(showsNode ? [container.node] : []),
          cell(formatPercent(container.cpu_percent), container.cpu_percent), cell(formatBytes(container.memory_bytes), container.memory_bytes),
          container.health || "-",
        ],
      };
    }),
  };
}

/**
 * How much memory each app uses, largest first, for a bar chart.
 * `nameOf` words each bar: only as much of the app's name as the page does not already say.
 */
function buildMemoryBars(id, title, targets, nameOf) {
  return {
    id, title, unit: "bytes",
    rows: targets
      .filter((target) => target.memory_bytes !== undefined)
      .sort((a, b) => b.memory_bytes - a.memory_bytes)
      .map((target) => ({ label: nameOf(target), value: target.memory_bytes, open: { kind: "target", name: target.label } })),
  };
}

function sumOf(targets, key) {
  const present = targets.filter((target) => target[key] !== undefined);
  return present.length ? present.reduce((sum, target) => sum + target[key], 0) : undefined;
}

function buildOverview(status, events, range, nowMs) {
  const counts = status.counts;
  const apps = status.targets.filter((target) => target.kind === "app");
  return {
    title: "Berth",
    subtitle: status.berth ? `${status.berth.node} · ${status.berth.branch || "no branch"} at ${(status.berth.commit || "").slice(0, 8)}` : "",
    state: buildState(worstLevel(status.problems), status.problems.length ? `${status.problems.length} to look at` : "all good"),
    problems: status.problems.map((problem) => ({ level: problem.level, message: `${problem.subject}: ${problem.message}`, open: openOfProblem(problem) })),
    actions: [{ command: "refresh", label: "Refresh now", primary: true }],
    links: VIEWS.filter((entry) => entry.id !== "network" || status.network).map((entry) => ({ label: entry.label, open: { kind: "view", name: entry.id } })),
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
      buildAppsTable("Apps", apps, nowMs, true),
      buildSitesTable("Sites", status.sites),
      {
        title: "Recent events",
        columns: ["When", "What", "Event"],
        rows: events.slice(0, EVENT_COUNT_SHOWN).map((event) => ({ cells: [formatAge(event.at, nowMs), event.subject, event.message] })),
      },
    ],
  };
}

function buildNodeView(status, node, range, nowMs) {
  const problems = findProblems(status, node.name);
  const samples = readHistory(status.statusDir, "nodes", node.name, nowMs - range.ms, nowMs);
  const containers = (node.containers || []).map((container) => ({ ...container, node: node.name, owner: findOwner(status, container) }));
  const owners = [...new Set(containers.map((container) => container.owner).filter(Boolean))];
  // The same containers, read the way the tree is organised: by project, then environment, then app.
  const cards = groupApps({ targets: owners }).flatMap((project) => project.environments.map((environment) => ({
    title: `${project.project} · ${environment.env}`,
    open: { kind: "env", name: `${project.project}/${environment.env}` },
    subtitle: `${environment.targets.length} app${environment.targets.length === 1 ? "" : "s"} here`,
    items: environment.targets.map((target) => {
      const own = containers.filter((container) => container.owner === target);
      const memory = own.reduce((sum, container) => sum + (container.memory_bytes || 0), 0);
      return {
        label: target.app, open: { kind: "target", name: target.label }, level: worstLevel(findProblems(status, target.label)),
        description: `${own.length} container${own.length === 1 ? "" : "s"} · ${formatBytes(memory)}`,
      };
    }),
  })));
  const coreOwners = owners.filter((owner) => owner.kind === "core");
  if (coreOwners.length) {
    cards.push({
      title: "Berth's own", open: undefined, subtitle: "core targets",
      items: coreOwners.map((target) => ({ label: target.label, open: { kind: "target", name: target.label }, level: worstLevel(findProblems(status, target.label)), description: target.state })),
    });
  }
  const strangers = containers.filter((container) => !container.owner);
  if (strangers.length) {
    cards.push({
      title: "Not Berth's", open: undefined, subtitle: "running on this node, deployed some other way",
      items: strangers.map((container) => ({ label: container.name, level: "muted", description: formatBytes(container.memory_bytes) })),
    });
  }
  return {
    title: node.name,
    subtitle: `${node.role}${node.is_leader ? ", leader" : ""} · ${node.address || ""}`,
    state: buildState(worstLevel(problems), node.swarm_state),
    problems: problems.map((problem) => ({ level: problem.level, message: problem.message })),
    actions: [],
    tiles: [
      { label: "Up for", value: formatDuration(node.uptime_seconds) },
      { label: "Load, 1 minute", value: node.cpu ? String(node.cpu.load_1m) : "-", note: node.cpu ? `${node.cpu.count} cores` : "" },
      { label: "Containers", value: String(containers.length) },
      { label: "To the manager and back", value: formatMilliseconds(node.manager_round_trip_ms) },
    ],
    meters: buildNodeMeters(node),
    cardsTitle: "What runs here",
    cards,
    facts: [
      { label: "Kernel", value: node.kernel || "-" },
      { label: "Docker", value: node.docker ? node.docker.version : "-" },
      { label: "Availability", value: node.availability },
      { label: "Last report", value: node.reported_at ? formatAge(node.reported_at, nowMs) : "never" },
    ],
    bars: [buildMemoryBars("memory-by-app", "Memory by app on this node", owners.map((owner) => ({
      ...owner, memory_bytes: containers.filter((container) => container.owner === owner).reduce((sum, container) => sum + (container.memory_bytes || 0), 0),
    })), (target) => target.label)],
    charts: [
      buildChart("cpu", "Processor in use", "percent", samples, "cpu_percent", range, nowMs),
      buildChart("memory", "Memory in use", "bytes", samples, "memory_used_bytes", range, nowMs),
      buildChart("received", "Network received", "rate", samples, "received_bytes_per_second", range, nowMs),
      buildChart("sent", "Network sent", "rate", samples, "sent_bytes_per_second", range, nowMs),
      buildChart("disk", "Disk in use", "bytes", samples, "disk_used_bytes", range, nowMs),
      buildChart("round-trip", "To the manager and back", "ms", samples, "manager_round_trip_ms", range, nowMs),
    ],
    tables: [buildContainersTable("Containers", containers, false)],
  };
}

function buildTargetView(status, target, range, nowMs) {
  const problems = findProblems(status, target.label);
  const samples = readHistory(status.statusDir, "targets", target.label, nowMs - range.ms, nowMs);
  const services = target.services || [];
  const facts = [];
  if (target.kind === "app") {
    facts.push({ label: "Project", value: target.project, open: { kind: "project", name: target.project } });
    facts.push({ label: "Environment", value: target.env, open: { kind: "env", name: `${target.project}/${target.env}` } });
  }
  for (const domain of target.domains || []) facts.push({ label: "Domain", value: domain, open: { kind: "site", name: domain } });
  for (const node of target.nodes || []) facts.push({ label: "Runs on", value: node, open: { kind: "node", name: node } });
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
  if (target.next_run) facts.push({ label: "Next run", value: target.next_run });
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
  const tables = [];
  if (services.length) {
    tables.push({
      title: "Services",
      sortable: true,
      columns: ["Service", "Running", "Node", "Processor", "Memory", "Image", "Backup"],
      rows: services.map((service) => ({
        cells: [
          shortenService(service.name, target.stack), `${service.running_count} of ${service.desired_count}`, (service.nodes || []).join(", ") || "-",
          cell(formatPercent(service.cpu_percent), service.cpu_percent), cell(formatBytes(service.memory_bytes), service.memory_bytes),
          service.image.replace(/^registry\.[^/]+\//, ""), service.backup_mode || (target.kind === "app" ? "no data" : "-"),
        ],
      })),
    });
  }
  if (target.backup && target.backup.kept) {
    tables.push({
      title: "Backups kept",
      columns: ["When", "Folder", "Size"],
      rows: target.backup.kept.map((backup) => ({ cells: [formatAge(backup.at, nowMs), backup.name, formatBytes(backup.size_bytes)] })),
    });
  }
  return {
    title: target.label,
    subtitle: target.kind === "core" ? "core target" : `${target.project} · ${target.env}`,
    state: buildState(isStopped(target) && problems.length === 0 ? "muted" : worstLevel(problems), target.state),
    problems: problems.map((problem) => ({ level: problem.level, message: problem.message })),
    actions: buildTargetActions(target),
    tiles,
    facts,
    charts: services.length ? [
      buildChart("cpu", "Processor in use", "percent", samples, "cpu_percent", range, nowMs),
      buildChart("memory", "Memory in use", "bytes", samples, "memory_bytes", range, nowMs),
    ] : [],
    tables,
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
      { label: "Served by", value: site.target, open: { kind: "target", name: site.target } },
      { label: "Certificate expires", value: site.certificate_expires_at || "-" },
    ],
    charts: [buildChart("response", "Time to answer", "ms", samples, "response_ms", range, nowMs)],
    tables: [],
  };
}

/** A project, or one environment of it: its apps, what they use together, their sites and containers. */
function buildPlaceView(status, project, env, range, nowMs) {
  const targets = status.targets.filter((target) => target.kind === "app" && target.project === project && (env === undefined || target.env === env));
  const labels = targets.map((target) => target.label);
  const problems = status.problems.filter((problem) => labels.includes(problem.subject));
  const sites = status.sites.filter((site) => labels.includes(site.target));
  const containers = status.nodes.flatMap((node) => (node.containers || [])
    .map((container) => ({ ...container, node: node.name, owner: findOwner(status, container) })))
    .filter((container) => container.owner && labels.includes(container.owner.label));
  const running = targets.filter((target) => target.state === "running").length;
  const title = env === undefined ? project : `${project} · ${env}`;
  const id = env === undefined ? project : `${project}-${env}`;
  const view = {
    title,
    subtitle: env === undefined ? "project" : "environment",
    state: buildState(worstLevel(problems), `${running} of ${targets.length} running`),
    problems: problems.map((problem) => ({ level: problem.level, message: `${problem.subject}: ${problem.message}`, open: openOfProblem(problem) })),
    actions: [],
    tiles: [
      { label: "Apps running", value: `${running} of ${targets.length}` },
      { label: "Processor", value: formatPercent(sumOf(targets, "cpu_percent")), note: "100% is one core" },
      { label: "Memory", value: formatBytes(sumOf(targets, "memory_bytes")) },
      { label: "Sites answering", value: `${sites.filter((site) => site.up).length} of ${sites.length}` },
    ],
    facts: env === undefined ? [] : [{ label: "Project", value: project, open: { kind: "project", name: project } }],
    bars: [buildMemoryBars(`memory-${id}`, "Memory by app", targets, (target) => (env === undefined ? `${target.env} ${target.app}` : target.app))],
    charts: [
      buildSumChart(status, "targets", labels, `cpu-${id}`, "Processor in use, all apps", "percent", "cpu_percent", range, nowMs),
      buildSumChart(status, "targets", labels, `memory-${id}`, "Memory in use, all apps", "bytes", "memory_bytes", range, nowMs),
    ],
    tables: [
      buildAppsTable("Apps", targets, nowMs, env === undefined),
      buildSitesTable("Sites", sites),
      buildContainersTable("Containers", containers, true),
    ],
  };
  if (env === undefined) {
    view.cardsTitle = "Environments";
    view.cards = groupApps({ targets }).flatMap((group) => group.environments.map((environment) => ({
      title: environment.env,
      open: { kind: "env", name: `${project}/${environment.env}` },
      subtitle: `${environment.targets.filter((target) => target.state === "running").length} of ${environment.targets.length} running · ${formatBytes(sumOf(environment.targets, "memory_bytes"))}`,
      items: environment.targets.map((target) => ({
        label: target.app, open: { kind: "target", name: target.label },
        level: isStopped(target) ? "muted" : worstLevel(findProblems(status, target.label)),
        description: [target.state, (target.nodes || []).join(", ")].filter(Boolean).join(" · "),
      })),
    })));
  }
  return view;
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
    tables: buildTablesFromData(entry.data),
    raw: JSON.stringify(entry.data === undefined ? null : entry.data, null, 2),
  };
}

/** A table for every list of objects a collector printed, so its page is readable without code for it. */
function buildTablesFromData(data) {
  if (!data || typeof data !== "object") return [];
  const lists = Array.isArray(data) ? [["Items", data]] : Object.entries(data).filter(([, value]) => Array.isArray(value));
  return lists
    .filter(([, list]) => list.length && list.every((item) => item && typeof item === "object" && !Array.isArray(item)))
    .map(([name, list]) => {
      const columns = [...new Set(list.flatMap((item) => Object.keys(item)))];
      return {
        title: name,
        sortable: true,
        columns,
        rows: list.map((item) => ({
          cells: columns.map((column) => {
            const value = item[column];
            if (typeof value === "number") return cell(String(value), value);
            return value === null || value === undefined ? "-" : typeof value === "object" ? JSON.stringify(value) : String(value);
          }),
        })),
      };
    });
}

const GONE = (name) => ({
  title: name, subtitle: "", state: buildState("muted", "gone"),
  problems: [{ level: "warning", message: "This is no longer in the status folder. It was removed or renamed." }],
  actions: [], tiles: [], charts: [], tables: [],
});

/**
 * Everything one page shows.
 *
 * `selection` is { kind, name }: "overview", a node, target, site, project,
 * environment or custom entry by name, or one of the pages in views.js. When
 * the thing selected no longer exists, the page says so instead of showing
 * the last numbers it had.
 */
function buildView(status, events, selection, rangeId, nowMs) {
  const range = findRange(rangeId);
  let view;
  if (status.state === "missing" || status.state === "unreadable") {
    view = { title: "Berth", subtitle: "", state: buildState("warning", "no data"), problems: [], actions: [], tiles: [], charts: [], tables: [] };
  } else if (selection.kind === "overview") {
    view = buildOverview(status, events, range, nowMs);
  } else if (selection.kind === "view") {
    view = buildNamedView(status, events, selection.name, range, nowMs) || GONE(selection.name);
  } else if (selection.kind === "node" && status.nodes.some((node) => node.name === selection.name)) {
    view = buildNodeView(status, status.nodes.find((node) => node.name === selection.name), range, nowMs);
  } else if (selection.kind === "target" && status.targets.some((target) => target.label === selection.name)) {
    view = buildTargetView(status, status.targets.find((target) => target.label === selection.name), range, nowMs);
  } else if (selection.kind === "site" && status.sites.some((site) => site.domain === selection.name)) {
    view = buildSiteView(status, status.sites.find((site) => site.domain === selection.name), range, nowMs);
  } else if (selection.kind === "project" && status.targets.some((target) => target.project === selection.name)) {
    view = buildPlaceView(status, selection.name, undefined, range, nowMs);
  } else if (selection.kind === "env" && status.targets.some((target) => `${target.project}/${target.env}` === selection.name)) {
    const [project, env] = selection.name.split("/");
    view = buildPlaceView(status, project, env, range, nowMs);
  } else if (selection.kind === "custom" && status.custom.some((entry) => entry.name === selection.name)) {
    view = buildCustomView(status.custom.find((entry) => entry.name === selection.name));
  } else {
    view = GONE(selection.name);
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

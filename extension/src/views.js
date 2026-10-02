// The pages that look across everything: the network, what runs where, every
// container, storage, backups, deployments, sites, events, and Berth itself.
//
// Like view.js, this builds plain data and knows nothing of VS Code.

"use strict";

const { formatBytes, formatPercent, formatMilliseconds, formatDuration, formatAge } = require("../media/format.js");
const { findProblems, worstLevel, listContainers, listVolumes, groupApps } = require("./model.js");
const {
  buildState, buildHistoryChart, buildDiskMeter, describeBackupContents, shortenService, isStopped, cell,
} = require("./blocks.js");

/** Every page here, in the order the side bar lists them. */
const VIEWS = [
  { id: "network", label: "Network", icon: "type-hierarchy" },
  { id: "placement", label: "What runs where", icon: "server-process" },
  { id: "containers", label: "Containers", icon: "package" },
  { id: "storage", label: "Storage", icon: "database" },
  { id: "backups", label: "Backups", icon: "archive" },
  { id: "deployments", label: "Deployments", icon: "rocket" },
  { id: "sites", label: "Sites", icon: "globe" },
  { id: "events", label: "Events", icon: "history" },
  { id: "berth", label: "Berth itself", icon: "info" },
];

const EVENT_COUNT_SHOWN = 300;
/** The event kinds behind each filter of the events page. */
const EVENT_FILTERS = [
  { id: "problems", label: "Problems", kinds: null, levels: ["problem", "resolved"] },
  { id: "deploys", label: "Deploys", kinds: ["deploy", "restart", "stop", "update"], levels: null },
  { id: "backups", label: "Backups", kinds: ["backup", "restore"], levels: null },
];
/** A machine of the private network is quiet when it has said nothing for this long. */
const NETWORK_QUIET_SECONDS = 300;

function describeOwner(owner) {
  if (!owner) return ["-", "-", "not Berth's"];
  return owner.kind === "app" ? [owner.project, owner.env, owner.app] : ["Berth", "core", owner.label];
}

function openOfOwner(owner) {
  return owner ? { kind: "target", name: owner.label } : undefined;
}

function buildNetworkView(status, range, nowMs) {
  const network = status.network;
  if (!network) {
    return {
      title: "Network", subtitle: "", state: buildState("muted", "none reported"),
      problems: [{ level: "warning", message: "Berth reports a private network when hawser is installed on the manager. It found none." }],
      actions: [], tiles: [], charts: [], tables: [],
    };
  }
  const machines = network.machines || [];
  const problems = [...(network.problems || [])];
  if (network.error) problems.push({ level: "warning", message: network.error });
  const hub = machines.find((machine) => machine.is_coordinator);
  const others = machines.filter((machine) => !machine.is_coordinator);
  const describeLink = (machine) => {
    if (machine.state !== "joined") return { label: "invited, not joined yet", level: "muted" };
    const heard = machine.heard_seconds_ago;
    if (heard === null || heard === undefined) return { label: "never heard from", level: "warning" };
    const parts = [machine.path === "relayed" ? "through the coordinator" : "direct", `heard ${formatDuration(heard)} ago`];
    if (machine.manager_round_trip_ms !== null && machine.manager_round_trip_ms !== undefined) {
      parts.push(`${formatMilliseconds(machine.manager_round_trip_ms)} there and back`);
    }
    return { label: parts.join(" · "), level: heard > NETWORK_QUIET_SECONDS ? "warning" : "ok" };
  };
  const describeMachine = (machine) => ({
    name: machine.name,
    lines: [machine.address, machine.node && machine.node !== machine.name ? `swarm node ${machine.node}` : null, machine.endpoint ? `seen at ${machine.endpoint}` : null].filter(Boolean),
    open: machine.node ? { kind: "node", name: machine.node } : undefined,
  });
  const slowest = others.filter((machine) => machine.manager_round_trip_ms).sort((a, b) => b.manager_round_trip_ms - a.manager_round_trip_ms)[0];
  return {
    title: "Network",
    subtitle: `${network.network_name || ""} · ${network.network || ""}`,
    state: buildState(worstLevel(problems), network.up ? "up" : "down"),
    problems: problems.map((problem) => ({ level: problem.level, message: problem.subject ? `${problem.subject}: ${problem.message}` : problem.message })),
    actions: [],
    tiles: [
      { label: "Machines joined", value: `${machines.filter((machine) => machine.state === "joined").length} of ${machines.length}` },
      { label: "Carried by", value: network.kind === "hawser" ? "Hawser" : network.kind, note: "WireGuard in the kernel" },
      { label: "Coordinator", value: hub ? hub.name : "-" },
      { label: "Slowest link", value: slowest ? formatMilliseconds(slowest.manager_round_trip_ms) : "-", note: slowest ? `${slowest.name}, there and back` : "" },
    ],
    diagram: hub ? {
      title: "How the machines reach each other",
      hub: { ...describeMachine(hub), role: "coordinator" },
      spokes: others.map((machine) => ({ ...describeMachine(machine), role: machine.state === "joined" ? "machine" : "invited", link: describeLink(machine) })),
    } : undefined,
    facts: [
      { label: "Range", value: network.network || "-" },
      { label: "Interface", value: network.interface || "-" },
      { label: "This machine", value: `${network.name || "-"}, ${network.role || "-"}` },
    ],
    // One chart per link, since each is its own measure: the time a node's report takes to reach the manager and be answered.
    charts: others.filter((machine) => machine.node).map((machine) => buildHistoryChart(
      status, "nodes", machine.node, `link-${machine.name}`, `${machine.name} to the manager and back`, "ms", "manager_round_trip_ms", range, nowMs,
    )),
    tables: [{
      title: "Machines",
      sortable: true,
      columns: ["Machine", "Address", "Role", "State", "Path", "Last heard", "Seen at", "Swarm node"],
      rows: machines.map((machine) => ({
        open: machine.node ? { kind: "node", name: machine.node } : undefined,
        cells: [
          machine.name, machine.address, machine.is_coordinator ? "coordinator" : "machine", machine.state,
          machine.state !== "joined" ? "-" : machine.path === "self" ? "this machine" : machine.path === "relayed" ? "through the coordinator" : "direct",
          cell(machine.heard_seconds_ago === null || machine.heard_seconds_ago === undefined ? "-" : `${formatDuration(machine.heard_seconds_ago)} ago`, machine.heard_seconds_ago),
          machine.endpoint || "-", machine.node || "-",
        ],
      })),
    }],
  };
}

function buildPlacementView(status) {
  const containers = listContainers(status);
  const cards = status.nodes.map((node) => {
    const own = containers.filter((container) => container.node === node.name);
    const owners = [...new Set(own.map((container) => container.owner).filter(Boolean))];
    const describe = (target) => {
      const mine = own.filter((container) => container.owner === target);
      return `${mine.length} container${mine.length === 1 ? "" : "s"} · ${formatBytes(mine.reduce((sum, container) => sum + (container.memory_bytes || 0), 0))}`;
    };
    /** @type {Array<{title: string, open?: {kind: string, name: string}, items: Array<object>}>} */
    const sections = groupApps({ targets: owners }).flatMap((project) => project.environments.map((environment) => ({
      title: `${project.project} · ${environment.env}`,
      open: { kind: "env", name: `${project.project}/${environment.env}` },
      items: environment.targets.map((target) => ({
        label: target.app, open: { kind: "target", name: target.label }, description: describe(target),
        level: worstLevel(findProblems(status, target.label)),
      })),
    })));
    const core = owners.filter((owner) => owner.kind === "core");
    if (core.length) {
      sections.push({ title: "Berth's own", items: core.map((target) => ({ label: target.label, open: { kind: "target", name: target.label }, description: describe(target), level: worstLevel(findProblems(status, target.label)) })) });
    }
    const strangers = own.filter((container) => !container.owner);
    if (strangers.length) {
      sections.push({ title: "Not Berth's", items: strangers.map((container) => ({ label: container.name, description: formatBytes(container.memory_bytes), level: "muted" })) });
    }
    return {
      title: node.name,
      open: { kind: "node", name: node.name },
      subtitle: `${node.role} · ${own.length} container${own.length === 1 ? "" : "s"} · ${node.memory ? `${formatBytes(node.memory.used_bytes)} of ${formatBytes(node.memory.total_bytes)} memory` : node.swarm_state}`,
      level: worstLevel(findProblems(status, node.name)),
      sections,
    };
  });
  const stopped = status.targets.filter((target) => target.kind === "app" && isStopped(target));
  if (stopped.length) {
    cards.push({
      title: "Running nowhere", subtitle: "stopped apps", level: "muted",
      sections: [{ title: "", items: stopped.map((target) => ({ label: target.label, open: { kind: "target", name: target.label }, description: "stopped", level: "muted" })) }],
    });
  }
  return {
    title: "What runs where",
    subtitle: "every node, and the projects on it",
    state: buildState("ok", `${status.nodes.length} node${status.nodes.length === 1 ? "" : "s"}`),
    problems: [], actions: [], tiles: [],
    cardsTitle: "",
    cards,
    charts: [],
    tables: [{
      title: "Each app's place",
      sortable: true,
      columns: ["Project", "Environment", "App", "State", "Node", "Containers", "Memory"],
      rows: status.targets.filter((target) => target.kind === "app").map((target) => ({
        open: { kind: "target", name: target.label },
        openColumn: 2,
        cells: [
          target.project, target.env, target.app, target.state, (target.nodes || []).join(", ") || "-",
          cell(String((target.services || []).reduce((sum, service) => sum + service.running_count, 0)), (target.services || []).reduce((sum, service) => sum + service.running_count, 0)),
          cell(formatBytes(target.memory_bytes), target.memory_bytes),
        ],
      })),
    }],
  };
}

function buildContainersView(status) {
  const containers = listContainers(status);
  const memory = containers.reduce((sum, container) => sum + (container.memory_bytes || 0), 0);
  const busiest = [...containers].filter((container) => container.cpu_percent !== undefined).sort((a, b) => b.cpu_percent - a.cpu_percent)[0];
  const byOwner = new Map();
  for (const container of containers) {
    const key = container.owner ? container.owner.label : "not Berth's";
    const entry = byOwner.get(key) || { label: key, value: 0, open: openOfOwner(container.owner) };
    entry.value += container.memory_bytes || 0;
    byOwner.set(key, entry);
  }
  return {
    title: "Containers",
    subtitle: "every container on every node",
    state: buildState("ok", `${containers.length} running`),
    problems: [], actions: [],
    tiles: [
      { label: "Containers", value: String(containers.length) },
      { label: "Memory in use by them", value: formatBytes(memory) },
      { label: "Busiest", value: busiest ? formatPercent(busiest.cpu_percent) : "-", note: busiest ? shortenService(busiest.service, busiest.stack) || busiest.name : "" },
      { label: "Not Berth's", value: String(containers.filter((container) => !container.owner).length), note: "deployed some other way" },
    ],
    bars: [{ id: "memory-by-target", title: "Memory by app", unit: "bytes", rows: [...byOwner.values()].sort((a, b) => b.value - a.value) }],
    charts: [],
    tables: [{
      title: "All containers",
      sortable: true,
      sort: { column: 6, descending: true },
      filters: status.nodes.map((node) => ({ id: node.name, label: node.name })),
      columns: ["Project", "Environment", "App", "Container", "Node", "Processor", "Memory", "Health", "Status"],
      rows: containers.map((container) => ({
        tags: [container.node],
        open: openOfOwner(container.owner),
        openColumn: 2,
        cells: [
          ...describeOwner(container.owner), shortenService(container.service, container.stack) || container.name, container.node,
          cell(formatPercent(container.cpu_percent), container.cpu_percent), cell(formatBytes(container.memory_bytes), container.memory_bytes),
          container.health || "-", container.status || "-",
        ],
      })),
    }],
  };
}

function buildStorageView(status, range, nowMs) {
  const volumes = listVolumes(status);
  const measured = volumes.filter((volume) => volume.size_bytes !== null && volume.size_bytes !== undefined);
  const backups = status.targets.filter((target) => target.backup);
  const backupBytes = backups.reduce((sum, target) => sum + (target.backup.kept_size_bytes || target.backup.size_bytes || 0), 0);
  const largest = [...measured].sort((a, b) => b.size_bytes - a.size_bytes)[0];
  const nodesWithDisk = status.nodes.filter((node) => node.disk);
  return {
    title: "Storage",
    subtitle: "disks, volumes and backups",
    state: buildState(worstLevel(status.problems.filter((problem) => problem.code === "disk-full")), `${volumes.length} volume${volumes.length === 1 ? "" : "s"}`),
    problems: status.problems.filter((problem) => problem.code === "disk-full").map((problem) => ({ level: problem.level, message: `${problem.subject}: ${problem.message}` })),
    actions: [],
    tiles: [
      { label: "In volumes", value: formatBytes(measured.reduce((sum, volume) => sum + volume.size_bytes, 0)), note: `${volumes.length} volumes` },
      { label: "In backups", value: formatBytes(backupBytes), note: `${backups.reduce((sum, target) => sum + target.backup.kept_count, 0)} kept, on the manager` },
      { label: "Largest volume", value: largest ? formatBytes(largest.size_bytes) : "-", note: largest ? largest.name : "" },
      { label: "Not in use", value: String(volumes.filter((volume) => !volume.in_use).length), note: "volumes no container mounts" },
    ],
    groups: nodesWithDisk.map((node) => ({ title: node.name, open: { kind: "node", name: node.name }, meters: [buildDiskMeter(node)] })),
    bars: [{
      id: "volume-sizes", title: "Largest volumes", unit: "bytes",
      rows: [...measured].sort((a, b) => b.size_bytes - a.size_bytes).slice(0, 12).map((volume) => ({ label: `${volume.name} (${volume.node})`, value: volume.size_bytes, open: openOfOwner(volume.owner) })),
    }],
    charts: nodesWithDisk.map((node) => buildHistoryChart(status, "nodes", node.name, `disk-${node.name}`, `Disk in use, ${node.name}`, "bytes", "disk_used_bytes", range, nowMs)),
    tables: [{
      title: "Volumes",
      sortable: true,
      sort: { column: 5, descending: true },
      filters: status.nodes.map((node) => ({ id: node.name, label: node.name })),
      columns: ["Project", "Environment", "App", "Volume", "Node", "Size", "In use"],
      rows: volumes.map((volume) => ({
        tags: [volume.node],
        open: openOfOwner(volume.owner),
        openColumn: 2,
        cells: [
          ...describeOwner(volume.owner), volume.name, volume.node,
          cell(volume.size_bytes === null || volume.size_bytes === undefined ? "-" : formatBytes(volume.size_bytes), volume.size_bytes), volume.in_use ? "yes" : "no",
        ],
      })),
    }],
  };
}

function buildBackupsView(status, nowMs) {
  const targets = status.targets;
  const backedUp = targets.filter((target) => target.backup);
  const oldest = [...backedUp].sort((a, b) => b.backup.age_seconds - a.backup.age_seconds)[0];
  const timer = targets.find((target) => target.label === "backups");
  const problems = status.problems.filter((problem) => problem.kind === "backup" || problem.subject === "backups");
  const everyKept = backedUp.flatMap((target) => (target.backup.kept || []).map((backup) => ({ target, backup })))
    .sort((a, b) => b.backup.at.localeCompare(a.backup.at));
  return {
    title: "Backups",
    subtitle: timer ? `daily at ${status.berth ? status.berth.backup_time_utc : "?"} UTC` : "no schedule",
    state: buildState(worstLevel(problems), `${backedUp.length} of ${targets.length} backed up`),
    problems: problems.map((problem) => ({ level: problem.level, message: `${problem.subject}: ${problem.message}`, open: { kind: "target", name: problem.subject } })),
    actions: [{ command: "backupAll", label: "Back up everything now", primary: true }, { command: "logs", label: "Show the last runs", target: "backups" }],
    tiles: [
      { label: "Targets backed up", value: `${backedUp.length} of ${targets.length}` },
      { label: "Oldest latest backup", value: oldest ? formatAge(oldest.backup.last_at, nowMs) : "-", note: oldest ? oldest.label : "" },
      { label: "Kept in all", value: formatBytes(backedUp.reduce((sum, target) => sum + (target.backup.kept_size_bytes || target.backup.size_bytes || 0), 0)), note: `${everyKept.length || backedUp.reduce((sum, target) => sum + target.backup.kept_count, 0)} backups` },
      { label: "Last run", value: timer && timer.last_run ? timer.last_run.result || "-" : "-", note: timer && timer.next_run ? `next ${timer.next_run}` : "" },
    ],
    charts: [],
    tables: [
      {
        title: "Each target's latest backup",
        sortable: true,
        columns: ["Target", "Latest", "Size", "Holds", "Kept"],
        rows: targets.map((target) => ({
          open: { kind: "target", name: target.label },
          cells: [
            target.label,
            cell(target.backup ? formatAge(target.backup.last_at, nowMs) : "never", target.backup ? -target.backup.age_seconds : undefined),
            cell(target.backup ? formatBytes(target.backup.size_bytes) : "-", target.backup ? target.backup.size_bytes : undefined),
            target.backup ? describeBackupContents(target.backup) : "-",
            cell(target.backup ? String(target.backup.kept_count) : "0", target.backup ? target.backup.kept_count : 0),
          ],
        })),
      },
      {
        title: "Every backup kept",
        sortable: true,
        columns: ["When", "Target", "Folder", "Size"],
        rows: everyKept.slice(0, 200).map(({ target, backup }) => ({
          open: { kind: "target", name: target.label },
          openColumn: 1,
          cells: [cell(formatAge(backup.at, nowMs), Date.parse(backup.at)), target.label, backup.name, cell(formatBytes(backup.size_bytes), backup.size_bytes)],
        })),
      },
    ],
  };
}

function buildDeploymentsView(status, events, nowMs) {
  const apps = status.targets.filter((target) => target.kind === "app");
  const failing = apps.filter((target) => target.pipeline && target.pipeline.status === "failed");
  const deployEvents = events.filter((event) => ["deploy", "restart", "stop", "update"].includes(event.kind));
  // An app is behind when the pipeline's commit is not the one checked out for it.
  const behind = apps.filter((target) => target.pipeline && target.source && target.source.commit && target.pipeline.status === "success" && target.pipeline.commit !== target.source.commit);
  return {
    title: "Deployments",
    subtitle: "what each app runs, and how it got there",
    state: buildState(failing.length ? "warning" : "ok", failing.length ? `${failing.length} pipeline${failing.length === 1 ? "" : "s"} failing` : "pipelines passing"),
    problems: [
      ...failing.map((target) => ({ level: "warning", message: `${target.label}: its latest pipeline failed`, open: { kind: "target", name: target.label } })),
      ...behind.map((target) => ({ level: "warning", message: `${target.label}: a newer commit passed its pipeline but is not what is deployed`, open: { kind: "target", name: target.label } })),
    ],
    actions: [],
    tiles: [
      { label: "Apps", value: String(apps.length) },
      { label: "From a repository", value: String(apps.filter((target) => target.source).length) },
      { label: "Pipelines failing", value: String(failing.length) },
      { label: "Last deploy", value: deployEvents.length ? formatAge(deployEvents[0].at, nowMs) : "-", note: deployEvents.length ? deployEvents[0].subject : "" },
    ],
    charts: [],
    tables: [
      {
        title: "What each app runs",
        sortable: true,
        columns: ["Project", "Environment", "App", "Commit", "What it says", "Committed", "Pipeline", "Branch"],
        rows: apps.map((target) => ({
          open: { kind: "target", name: target.label },
          openColumn: 2,
          cells: [
            target.project, target.env, target.app,
            target.source && target.source.commit ? target.source.commit.slice(0, 8) : "-",
            target.source && target.source.subject ? target.source.subject : target.source ? "-" : "not from a repository",
            cell(target.source && target.source.committed_at ? formatAge(target.source.committed_at, nowMs) : "-", target.source && target.source.committed_at ? Date.parse(target.source.committed_at) : undefined),
            target.pipeline ? target.pipeline.status : "-",
            target.source ? target.source.branch : "-",
          ],
        })),
      },
      {
        title: "Deploys, restarts, stops and updates",
        columns: ["When", "What", "Event"],
        rows: deployEvents.slice(0, 100).map((event) => ({ cells: [formatAge(event.at, nowMs), event.subject, event.message] })),
      },
    ],
  };
}

function buildSitesView(status, range, nowMs) {
  const sites = status.sites;
  const up = sites.filter((site) => site.up);
  const slowest = [...up].sort((a, b) => (b.response_ms || 0) - (a.response_ms || 0))[0];
  const soonest = [...sites].filter((site) => site.certificate_days_left !== undefined).sort((a, b) => a.certificate_days_left - b.certificate_days_left)[0];
  const problems = status.problems.filter((problem) => problem.kind === "site");
  return {
    title: "Sites",
    subtitle: "every domain Berth serves",
    state: buildState(worstLevel(problems), `${up.length} of ${sites.length} answering`),
    problems: problems.map((problem) => ({ level: problem.level, message: `${problem.subject}: ${problem.message}`, open: { kind: "site", name: problem.subject } })),
    actions: [],
    tiles: [
      { label: "Answering", value: `${up.length} of ${sites.length}` },
      { label: "Slowest", value: slowest ? formatMilliseconds(slowest.response_ms) : "-", note: slowest ? slowest.domain : "" },
      { label: "Next certificate to expire", value: soonest ? `${soonest.certificate_days_left} days` : "-", note: soonest ? soonest.domain : "" },
    ],
    // Small multiples: each site's time on its own axis, since a fast one would vanish beside a slow one.
    charts: sites.map((site) => buildHistoryChart(status, "sites", site.domain, `site-${site.domain}`, site.domain, "ms", "response_ms", range, nowMs)),
    tables: [{
      title: "All sites",
      sortable: true,
      columns: ["Domain", "Answer", "Time", "Certificate", "Served by"],
      rows: sites.map((site) => ({
        open: { kind: "site", name: site.domain },
        cells: [
          site.domain, site.up ? String(site.status_code) : "not answering", cell(formatMilliseconds(site.response_ms), site.response_ms),
          cell(site.certificate_days_left !== undefined ? `${site.certificate_days_left} days left` : "-", site.certificate_days_left), site.target,
        ],
      })),
    }],
  };
}

function buildEventsView(status, events, nowMs) {
  const shown = events.slice(0, EVENT_COUNT_SHOWN);
  const tagsOf = (event) => EVENT_FILTERS
    .filter((filter) => (filter.kinds === null || filter.kinds.includes(event.kind)) && (filter.levels === null || filter.levels.includes(event.level)))
    .map((filter) => filter.id);
  const dayAgo = nowMs - 86400000;
  const recent = events.filter((event) => Date.parse(event.at) >= dayAgo);
  return {
    title: "Events",
    subtitle: "what happened, newest first",
    state: buildState("ok", `${events.length} on record`),
    problems: [], actions: [],
    tiles: [
      { label: "In the last day", value: String(recent.length) },
      { label: "Problems started", value: String(recent.filter((event) => event.level === "problem").length), note: "last day" },
      { label: "Deploys", value: String(recent.filter((event) => event.kind === "deploy").length), note: "last day" },
      { label: "Backups", value: String(recent.filter((event) => event.kind === "backup").length), note: "last day" },
    ],
    charts: [],
    tables: [{
      title: "Log",
      filters: EVENT_FILTERS.map((filter) => ({ id: filter.id, label: filter.label })),
      columns: ["When", "At", "Kind", "What", "Event"],
      rows: shown.map((event) => ({
        tags: tagsOf(event),
        level: event.level === "info" ? undefined : event.level === "resolved" ? "ok" : "problem",
        cells: [formatAge(event.at, nowMs), event.at.replace("T", " ").replace(/\+00:00$/, " UTC"), event.kind, event.subject, event.message],
      })),
    }],
  };
}

function buildBerthView(status, nowMs, extensionVersion) {
  const berth = status.berth || {};
  const update = berth.update || {};
  const core = status.targets.filter((target) => target.kind === "core");
  const problems = status.problems.filter((problem) => problem.kind === "berth" || core.some((target) => target.label === problem.subject));
  return {
    title: "Berth itself",
    subtitle: berth.node ? `on ${berth.node}` : "",
    state: buildState(worstLevel(problems), update.state === "failed" ? "last update failed" : "running"),
    problems: problems.map((problem) => ({ level: problem.level, message: `${problem.subject}: ${problem.message}` })),
    actions: [{ command: "refresh", label: "Refresh now", primary: true }, { command: "update", label: "Update Berth now…", dangerous: true }],
    tiles: [
      { label: "Branch", value: berth.branch || "-" },
      { label: "Commit", value: (berth.commit || "-").slice(0, 8) },
      { label: "Last update", value: update.at ? formatAge(update.at, nowMs) : "never", note: update.state || "" },
      { label: "Status written", value: status.writtenAt ? formatAge(status.writtenAt, nowMs) : "-", note: `every ${status.intervalSeconds}s` },
    ],
    facts: [
      { label: "Folder", value: berth.root || "-" },
      { label: "Commit", value: berth.commit ? `${berth.commit.slice(0, 8)} ${berth.commit_subject || ""}` : "-" },
      { label: "Backups run at", value: berth.backup_time_utc ? `${berth.backup_time_utc} UTC` : "-" },
      { label: "History kept", value: berth.history_days ? `${berth.history_days} days` : "-" },
      { label: "This extension", value: extensionVersion || "-" },
    ],
    charts: [],
    tables: [{
      title: "Core targets",
      columns: ["Target", "State", "Runs as", "Node", "Last backup"],
      rows: core.map((target) => ({
        open: { kind: "target", name: target.label },
        cells: [target.label, target.state, target.runs_as, (target.nodes || []).join(", ") || "-", target.backup ? formatAge(target.backup.last_at, nowMs) : "never"],
      })),
    }],
    raw: update.detail || undefined,
    rawTitle: "What the last update printed",
  };
}

/** The page with the given name, or undefined when there is no such page. */
function buildNamedView(status, events, name, range, nowMs) {
  if (name === "network") return buildNetworkView(status, range, nowMs);
  if (name === "placement") return buildPlacementView(status);
  if (name === "containers") return buildContainersView(status);
  if (name === "storage") return buildStorageView(status, range, nowMs);
  if (name === "backups") return buildBackupsView(status, nowMs);
  if (name === "deployments") return buildDeploymentsView(status, events, nowMs);
  if (name === "sites") return buildSitesView(status, range, nowMs);
  if (name === "events") return buildEventsView(status, events, nowMs);
  if (name === "berth") return buildBerthView(status, nowMs, require("../package.json").version);
  return undefined;
}

module.exports = { VIEWS, buildNamedView };

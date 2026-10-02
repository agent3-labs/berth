// Builds a status folder like the one Berth writes, in a temporary place.

"use strict";

const fs = require("fs");
const os = require("os");
const path = require("path");

/** A fixed moment, so ages in the tests never depend on when they run. */
const NOW_MS = Date.parse("2026-10-02T12:00:00Z");

function iso(msBeforeNow) {
  return new Date(NOW_MS - msBeforeNow).toISOString().replace(".000Z", "+00:00");
}

function write(statusDir, relativePath, content) {
  const file = path.join(statusDir, relativePath);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, typeof content === "string" ? content : JSON.stringify({ schema: 1, written_at: iso(5000), ...content }, null, 2));
}

/**
 * A manager and a worker, three apps, two sites, one problem.
 * `options.summaryAgeMs` ages the whole folder; `options.schema` changes its format number.
 */
function buildStatusDir(options = {}) {
  const statusDir = fs.mkdtempSync(path.join(os.tmpdir(), "berth-status-"));
  const problems = options.problems || [
    { level: "problem", kind: "site", subject: "shop.example.com", code: "site-down", message: "it is not answering: timed out" },
    { level: "warning", kind: "backup", subject: "shop prod api", code: "backup-stale", message: "its last backup is 2d old" },
  ];
  fs.mkdirSync(statusDir, { recursive: true });
  fs.writeFileSync(path.join(statusDir, "summary.json"), JSON.stringify({
    schema: options.schema || 1,
    written_at: iso(options.summaryAgeMs === undefined ? 5000 : options.summaryAgeMs),
    problems,
    counts: { nodes: 2, targets: 4, sites: 2, targets_running: 3, sites_up: 1, problems: 1, warnings: 1 },
    interval_seconds: 30,
  }));
  write(statusDir, "berth.json", {
    node: "harbour", root: "/berth", branch: "prod", commit: "0123456789abcdef", commit_subject: "Add things",
    update: { state: "done", at: iso(3600000), detail: "Berth is set up." }, backup_time_utc: "03:00", history_days: 30,
  });
  write(statusDir, "nodes/harbour.json", {
    name: "harbour", role: "manager", is_leader: true, swarm_state: "ready", availability: "active", address: "10.0.0.1",
    reported_at: iso(4000), kernel: "6.8.0", uptime_seconds: 93784, manager_round_trip_ms: 2,
    cpu: { count: 4, percent: 12.5, load_1m: 0.4 },
    memory: { total_bytes: 16 * 2 ** 30, used_bytes: 4 * 2 ** 30, available_bytes: 12 * 2 ** 30 },
    disk: { total_bytes: 200 * 2 ** 30, used_bytes: 20 * 2 ** 30, free_bytes: 180 * 2 ** 30 },
    network: { received_bytes_per_second: 2048, sent_bytes_per_second: 1024 },
    docker: { version: "29.0.0" },
    containers: [{ name: "berth-traefik_traefik.1.abc", service: "berth-traefik_traefik", stack: "berth-traefik", target: "traefik", cpu_percent: 0.4, memory_bytes: 60 * 2 ** 20, health: null, status: "Up 2 hours" }],
    volumes: [{ name: "berth-traefik_certificates", stack: "berth-traefik", target: "traefik", size_bytes: 8192, in_use: true }],
    problems: [],
  });
  write(statusDir, "nodes/quay.json", {
    name: "quay", role: "worker", is_leader: false, swarm_state: "ready", availability: "active", address: "10.0.0.2",
    reported_at: iso(6000), kernel: "6.8.0", uptime_seconds: 600, manager_round_trip_ms: 80,
    cpu: { count: 32, percent: 3, load_1m: 0.2 },
    memory: { total_bytes: 64 * 2 ** 30, used_bytes: 8 * 2 ** 30, available_bytes: 56 * 2 ** 30 },
    disk: { total_bytes: 1000 * 2 ** 30, used_bytes: 920 * 2 ** 30, free_bytes: 80 * 2 ** 30 },
    network: { received_bytes_per_second: 0, sent_bytes_per_second: 0 },
    docker: { version: "29.0.0" },
    containers: [
      // Named by Berth with the target it belongs to.
      { name: "shop-api-prod_api.1.aaa", service: "shop-api-prod_api", stack: "shop-api-prod", target: "shop prod api", cpu_percent: 0.1, memory_bytes: 76 * 2 ** 20, health: "healthy", status: "Up 3 hours (healthy)" },
      { name: "shop-api-prod_db.1.bbb", service: "shop-api-prod_db", stack: "shop-api-prod", target: "shop prod api", cpu_percent: 7.4, memory_bytes: 379 * 2 ** 20, health: "healthy", status: "Up 3 hours (healthy)" },
      // From an older Berth that did not: only the stack says whose it is.
      { name: "shop-web-prod_web.1.ccc", service: "shop-web-prod_web", stack: "shop-web-prod", cpu_percent: 0.3, memory_bytes: 110 * 2 ** 20, health: null, status: "Up 3 hours" },
      // Deployed some other way.
      { name: "ci-runner", service: null, stack: null, cpu_percent: 0.2, memory_bytes: 100 * 2 ** 20, health: null, status: "Up 9 hours" },
    ],
    volumes: [
      { name: "shop-api-prod_db-data", stack: "shop-api-prod", target: "shop prod api", size_bytes: 300 * 2 ** 20, in_use: true },
      { name: "shop-api-prod_uploads", stack: "shop-api-prod", target: "shop prod api", size_bytes: 2 * 2 ** 20, in_use: true },
      { name: "left-behind", stack: null, size_bytes: 5 * 2 ** 30, in_use: false },
    ],
    problems: [],
  });
  write(statusDir, "network.json", {
    kind: "hawser", interface: "hawser0", up: true, role: "coordinator", network_name: "home", network: "10.0.0.0/24", name: "harbour", address: "10.0.0.1",
    machines: [
      { name: "harbour", address: "10.0.0.1", is_coordinator: true, state: "joined", path: "self", heard_seconds_ago: null, endpoint: null, node: "harbour", manager_round_trip_ms: 2 },
      { name: "quay", address: "10.0.0.2", is_coordinator: false, state: "joined", path: "direct", heard_seconds_ago: 12, endpoint: "203.0.113.7:51820", node: "quay", manager_round_trip_ms: 80 },
      { name: "laptop", address: "10.0.0.3", is_coordinator: false, state: "invited", path: "direct", heard_seconds_ago: null, endpoint: null },
    ],
    problems: [],
  });
  write(statusDir, "targets/shop/prod/api.json", {
    label: "shop prod api", kind: "app", project: "shop", env: "prod", app: "api", command: "shop prod api",
    state: "running", runs_as: "stack", stack: "shop-api-prod", nodes: ["quay"], domains: ["api.shop.example.com"],
    cpu_percent: 7.5, memory_bytes: 455 * 2 ** 20,
    services: [
      { name: "shop-api-prod_api", image: "registry.example.com/shop/api:prod", desired_count: 1, running_count: 1, nodes: ["quay"], cpu_percent: 0.1, memory_bytes: 76 * 2 ** 20, health: ["healthy"], backup_mode: "live" },
      { name: "shop-api-prod_db", image: "postgres:17", desired_count: 1, running_count: 1, nodes: ["quay"], cpu_percent: 7.4, memory_bytes: 379 * 2 ** 20, health: ["healthy"], backup_mode: "dump" },
    ],
    source: { repo: "https://gitlab.example.com/shop/api.git", branch: "prod", commit: "a1b2c3d4e5f60718", subject: "Add <b>refunds</b>", committed_at: iso(3600000) },
    pipeline: { status: "success", commit: "a1b2c3d4e5f60718", url: "https://gitlab.example.com/shop/api/-/pipelines/7", updated_at: iso(3500000) },
    backup: {
      last_at: iso(2 * 86400000), age_seconds: 172800, size_bytes: 2 * 2 ** 20, dumps: ["db.dump"], checked: ["db.dump"], volumes: ["uploads"], kept_count: 3,
      kept_size_bytes: 6 * 2 ** 20,
      kept: [2, 3, 4].map((days) => ({ name: `2026093${days}-030000`, at: iso(days * 86400000), size_bytes: 2 * 2 ** 20 })),
    },
    problems: [problems[1]].filter(Boolean),
  });
  write(statusDir, "targets/shop/prod/web.json", {
    label: "shop prod web", kind: "app", project: "shop", env: "prod", app: "web", command: "shop prod web",
    state: "running", runs_as: "stack", stack: "shop-web-prod", nodes: ["quay"], domains: ["shop.example.com"],
    services: [{ name: "shop-web-prod_web", image: "registry.example.com/shop/web:prod", desired_count: 1, running_count: 1, nodes: ["quay"], health: [], backup_mode: null }],
    source: null, pipeline: null, backup: null, problems: [],
  });
  write(statusDir, "targets/shop/dev/web.json", {
    label: "shop dev web", kind: "app", project: "shop", env: "dev", app: "web", command: "shop dev web",
    state: "stopped", runs_as: "stack", stack: "shop-web-dev", nodes: [], domains: [], services: [], source: null, pipeline: null, backup: null, problems: [],
  });
  write(statusDir, "targets/core/traefik.json", {
    label: "traefik", kind: "core", command: "traefik", state: "running", runs_as: "stack", stack: "berth-traefik", nodes: ["harbour"], domains: [],
    services: [{ name: "berth-traefik_traefik", image: "traefik:v3", desired_count: 1, running_count: 1, nodes: ["harbour"], health: [], backup_mode: "live" }],
    backup: { last_at: iso(3600000), age_seconds: 3600, size_bytes: 4096, dumps: [], checked: [], volumes: ["certificates"], kept_count: 1 },
    problems: [],
  });
  write(statusDir, "sites/shop.example.com.json", {
    domain: "shop.example.com", url: "https://shop.example.com/", target: "shop prod web", up: false, error: "timed out", problems: [problems[0]].filter(Boolean),
  });
  write(statusDir, "sites/api.shop.example.com.json", {
    domain: "api.shop.example.com", url: "https://api.shop.example.com/", target: "shop prod api", up: true, status_code: 200,
    response_ms: 123, certificate_days_left: 60, certificate_expires_at: iso(-60 * 86400000), problems: [],
  });
  write(statusDir, "custom/network.json", { data: { machines: [{ name: "harbour" }, { name: "quay" }] } });

  const events = [
    { at: iso(3 * 86400000), kind: "backup", level: "info", subject: "shop prod api", message: "backed up" },
    { at: iso(7200000), kind: "deploy", level: "info", subject: "shop prod api", message: "deployed a1b2c3d4: Add refunds" },
    { at: iso(600000), kind: "site", level: "problem", subject: "shop.example.com", message: "it is not answering: timed out" },
  ];
  write(statusDir, "events.jsonl", `${events.map((event) => JSON.stringify(event)).join("\n")}\nnot json\n`);

  // An hour of history at one sample a minute, with a ten minute hole in the worker's.
  const day = new Date(NOW_MS).toISOString().slice(0, 10);
  const nodeLines = [];
  const siteLines = [];
  const targetLines = [];
  for (let minute = 60; minute >= 0; minute -= 1) {
    const at = iso(minute * 60000);
    // Written the way Python's json module writes it, since that is what Berth produces.
    nodeLines.push(`{"at": "${at}", "name": "harbour", "cpu_percent": ${10 + (minute % 5)}, "memory_used_bytes": ${4 * 2 ** 30}}`);
    if (minute < 20 || minute >= 30) nodeLines.push(`{"at": "${at}", "name": "quay", "cpu_percent": 3, "memory_used_bytes": ${8 * 2 ** 30}}`);
    siteLines.push(`{"at": "${at}", "name": "shop.example.com", "up": ${minute >= 10}, "status_code": 200, "response_ms": ${minute >= 10 ? 150 : null}}`);
    targetLines.push(`{"at": "${at}", "name": "shop prod api", "state": "running", "cpu_percent": 7.5, "memory_bytes": ${455 * 2 ** 20}}`);
  }
  write(statusDir, `history/${day}/nodes.jsonl`, `${nodeLines.join("\n")}\n`);
  write(statusDir, `history/${day}/sites.jsonl`, `${siteLines.join("\n")}\n`);
  write(statusDir, `history/${day}/targets.jsonl`, `${targetLines.join("\n")}\n`);
  return statusDir;
}

module.exports = { buildStatusDir, NOW_MS, iso };

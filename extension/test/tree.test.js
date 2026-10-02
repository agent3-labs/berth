"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { readStatus, readEvents } = require("../src/model.js");
const { buildTree, buildStatusBar } = require("../src/tree.js");
const { buildStatusDir, NOW_MS } = require("./fixture.js");

function loadTree(options) {
  const status = readStatus(buildStatusDir(options), NOW_MS);
  return { status, tree: buildTree(status, readEvents(status.statusDir, 50), NOW_MS) };
}

function find(tree, id) {
  for (const node of tree) {
    if (node.id === id) return node;
    const inside = node.children ? find(node.children, id) : undefined;
    if (inside) return inside;
  }
  return undefined;
}

test("the side bar lists problems first, then the views, nodes, apps, core, sites, more and events", () => {
  const { tree } = loadTree();
  assert.deepEqual(tree.map((node) => node.id), ["problems", "views", "nodes", "apps", "core", "sites", "custom", "events"]);
});

test("with nothing wrong there is no problems section", () => {
  const { tree } = loadTree({ problems: [] });
  assert.equal(tree[0].id, "views");
});

test("every view is one click away, and each opens its own page", () => {
  const { tree } = loadTree();
  const views = find(tree, "views").children;
  assert.deepEqual(views.map((view) => view.label), [
    "Overview", "Network", "What runs where", "Containers", "Storage", "Backups", "Deployments", "Sites", "Events", "Berth itself",
  ]);
  assert.deepEqual(views[0].open, { kind: "overview", name: "" });
  assert.deepEqual(views[1].open, { kind: "view", name: "network" });
});

test("a project and an environment each open a page of their own", () => {
  const { tree } = loadTree();
  assert.deepEqual(find(tree, "project:shop").open, { kind: "project", name: "shop" });
  assert.deepEqual(find(tree, "env:shop/prod").open, { kind: "env", name: "shop/prod" });
});

test("a node opens to the projects and apps that run on it", () => {
  const { tree } = loadTree();
  const quay = find(tree, "node:quay");
  assert.deepEqual(quay.children.map((child) => child.label), ["shop · prod", "Not Berth's"]);
  const apps = quay.children[0].children;
  assert.deepEqual(apps.map((app) => app.label), ["api", "web"]);
  // Two containers of one app are one line, with what they use together.
  assert.equal(apps[0].description, "2 containers · 455 MB");
  assert.deepEqual(apps[0].open, { kind: "target", name: "shop prod api" });
  // The one whose container carries no target label is still placed, by its stack.
  assert.equal(apps[1].description, "1 container · 110 MB");
  assert.deepEqual(quay.children[1].children.map((child) => child.label), ["ci-runner"]);
  assert.deepEqual(find(tree, "node:harbour").children.map((child) => child.label), ["Berth's own"]);
});

test("a problem opens the thing it concerns", () => {
  const { tree } = loadTree();
  const problems = find(tree, "problems").children;
  assert.deepEqual(problems[0].open, { kind: "site", name: "shop.example.com" });
  assert.equal(problems[0].tone, "problem");
  assert.deepEqual(problems[1].open, { kind: "target", name: "shop prod api" });
  assert.equal(problems[1].tone, "warning");
});

test("apps are grouped by project, then environment", () => {
  const { tree } = loadTree();
  const project = find(tree, "project:shop");
  assert.deepEqual(project.children.map((env) => env.label), ["dev", "prod"]);
  const prod = find(tree, "env:shop/prod");
  assert.deepEqual(prod.children.map((app) => app.label), ["api", "web"]);
  assert.equal(prod.description, "2 of 2 running");
  // The warning on one app shows on the environment that holds it.
  assert.equal(prod.tone, "warning");
});

test("an app's mark follows its problems, and a stopped app is quiet, not wrong", () => {
  const { tree } = loadTree();
  assert.equal(find(tree, "target:shop prod api").tone, "warning");
  assert.equal(find(tree, "target:shop prod web").tone, "ok");
  const stopped = find(tree, "target:shop dev web");
  assert.equal(stopped.tone, "muted");
  assert.equal(stopped.icon, "circle-slash");
});

test("an item's context says which commands apply to it", () => {
  const { tree } = loadTree();
  assert.equal(find(tree, "target:shop prod api").context, "target.app.started.backedup");
  assert.equal(find(tree, "target:shop prod web").context, "target.app.started.nobackup");
  assert.equal(find(tree, "target:shop dev web").context, "target.app.stopped.nobackup");
  assert.equal(find(tree, "target:traefik").context, "target.core.started.backedup");
  assert.equal(find(tree, "site:shop.example.com").context, "site");
});

test("the manifest's menu rules match those contexts as intended", () => {
  const menus = require("../package.json").contributes.menus["view/item/context"];
  const applies = (command, context) => menus
    .filter((entry) => entry.command === command && !entry.group.startsWith("inline"))
    .some((entry) => {
      const pattern = /viewItem =~ \/(.+)\/$/.exec(entry.when);
      if (pattern) return new RegExp(pattern[1].replace(/\\\\/g, "\\")).test(context);
      return entry.when.endsWith(`viewItem == ${context}`);
    });
  assert.ok(applies("berth.deploy", "target.app.stopped.nobackup"));
  assert.ok(applies("berth.restart", "target.app.started.backedup"));
  assert.ok(!applies("berth.restart", "target.app.stopped.nobackup"), "a stopped app cannot be restarted");
  assert.ok(!applies("berth.stop", "target.app.stopped.nobackup"), "a stopped app cannot be stopped again");
  assert.ok(applies("berth.restore", "target.app.started.backedup"));
  assert.ok(!applies("berth.restore", "target.app.started.nobackup"), "nothing to restore without a backup");
  assert.ok(!applies("berth.restore", "target.core.started.backedup"), "a core target has no data to restore");
  assert.ok(applies("berth.openSite", "site"));
  assert.ok(!applies("berth.deploy", "site"));
});

test("a node says how full it is at a glance", () => {
  const { tree } = loadTree();
  assert.equal(find(tree, "node:quay").description, "cpu 3% · mem 13% · disk 92%");
});

test("a site says whether it answers", () => {
  const { tree } = loadTree();
  assert.equal(find(tree, "site:shop.example.com").description, "not answering");
  assert.equal(find(tree, "site:shop.example.com").tone, "problem");
  assert.equal(find(tree, "site:api.shop.example.com").description, "200 · 123 ms · cert 60d");
});

test("stale numbers are announced before anything else, never shown as current", () => {
  const { tree, status } = loadTree({ summaryAgeMs: 10 * 60000 });
  assert.equal(tree[0].id, "banner");
  assert.match(tree[0].label, /10m old/);
  assert.equal(buildStatusBar(status).tone, "warning");
  assert.match(buildStatusBar(status).text, /data is 10m old/);
});

test("a missing or unreadable folder shows one line saying so", () => {
  const missing = readStatus("/nonexistent/status", NOW_MS);
  assert.equal(buildTree(missing, [], NOW_MS).length, 1);
  assert.equal(buildStatusBar(missing).tone, "muted");
  const { tree, status } = loadTree({ schema: 9 });
  assert.equal(tree.length, 1);
  assert.match(buildStatusBar(status).text, /update the extension/);
});

test("the status bar counts problems before warnings, and says all good when there are none", () => {
  assert.equal(buildStatusBar(loadTree().status).text, "Berth: 1 problem");
  assert.equal(buildStatusBar(loadTree().status).tone, "problem");
  const onlyWarning = loadTree({ problems: [{ level: "warning", kind: "backup", subject: "shop prod api", code: "backup-stale", message: "old" }] });
  assert.equal(buildStatusBar(onlyWarning.status).text, "Berth: 1 warning");
  assert.equal(buildStatusBar(loadTree({ problems: [] }).status).text, "Berth: all good");
  assert.equal(buildStatusBar(loadTree({ problems: [] }).status).tone, "ok");
});

test("recent events are listed newest first with their age", () => {
  const { tree } = loadTree();
  const events = find(tree, "events").children;
  assert.equal(events.length, 3);
  assert.equal(events[0].description, "10m ago");
  assert.equal(events[0].tone, "problem");
});

// The Berth extension: a view of the status folder Berth writes.
//
// It reads and never writes. The side bar, the status bar and the pages are
// all drawn from status/*.json, and redrawn when Berth rewrites them. The
// buttons run the same `berth` commands a person would type, in a terminal
// that stays open, so what ran and what it printed is there to read.
//
// This file is the part that talks to VS Code. What is shown is decided in
// tree.js and view.js, which know nothing of VS Code and are tested without it.

"use strict";

const path = require("path");
const vscode = require("vscode");

const { readStatus, readEvents } = require("./model.js");
const { buildTree, buildStatusBar } = require("./tree.js");
const { buildView, RANGES } = require("./view.js");
const { VIEWS } = require("./views.js");
const { openOfProblem } = require("./blocks.js");

const TREE_VIEW_ID = "berth.tree";
/** Berth writes many files in a round. Wait for the burst to end before redrawing. */
const REDRAW_DELAY_MS = 400;
/** How often ages are reworded and staleness is checked, with no file changing. */
const CLOCK_INTERVAL_MS = 15000;
const EVENT_COUNT_READ = 500;

const TONE_COLORS = {
  ok: "testing.iconPassed",
  warning: "list.warningForeground",
  problem: "list.errorForeground",
  muted: "descriptionForeground",
};
const STATUS_BAR_ICONS = { ok: "$(pass)", warning: "$(warning)", problem: "$(error)", muted: "$(circle-slash)" };
const STATUS_BAR_BACKGROUNDS = { warning: "statusBarItem.warningBackground", problem: "statusBarItem.errorBackground" };

/** Wraps a word so the shell passes it on exactly as it is. */
function quoteForShell(word) {
  return /^[A-Za-z0-9_./:-]+$/.test(word) ? word : `'${word.replace(/'/g, `'\\''`)}'`;
}

class Dashboard {
  /** @param {vscode.ExtensionContext} context */
  constructor(context) {
    this.context = context;
    this.status = readStatus(this.readStatusDir(), Date.now());
    this.events = readEvents(this.status.statusDir, EVENT_COUNT_READ);
    // Events from before the window opened are history, not news.
    this.newestEventAt = this.events.length ? this.events[0].at : "";
    this.treeChanged = new vscode.EventEmitter();
    this.onDidChangeTreeData = this.treeChanged.event;
    this.statusBarItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 100);
    this.statusBarItem.command = "berth.openOverview";
    /** @type {vscode.WebviewPanel | undefined} */
    this.panel = undefined;
    this.selection = { kind: "overview", name: "" };
    this.range = RANGES[0].id;
    /** @type {NodeJS.Timeout | undefined} */
    this.redrawTimer = undefined;
    /** @type {vscode.Disposable[]} */
    this.watchers = [];
  }

  /** The folder to read: the berth.statusFolder setting, taken from the first workspace folder unless it is a full path. */
  readStatusDir() {
    const setting = vscode.workspace.getConfiguration("berth").get("statusFolder", "status");
    if (path.isAbsolute(setting)) return setting;
    const folders = vscode.workspace.workspaceFolders;
    return path.join(folders && folders.length ? folders[0].uri.fsPath : "", setting);
  }

  start() {
    this.context.subscriptions.push(
      this.statusBarItem,
      vscode.window.registerTreeDataProvider(TREE_VIEW_ID, this),
      vscode.workspace.onDidChangeConfiguration((change) => {
        if (change.affectsConfiguration("berth.statusFolder")) this.watch();
      }),
      vscode.workspace.onDidChangeWorkspaceFolders(() => this.watch()),
      { dispose: () => this.stopWatching() },
    );
    const clock = setInterval(() => this.redraw(), CLOCK_INTERVAL_MS);
    this.context.subscriptions.push({ dispose: () => clearInterval(clock) });
    this.watch();
    this.statusBarItem.show();
  }

  stopWatching() {
    for (const watcher of this.watchers) watcher.dispose();
    this.watchers = [];
  }

  /** Redraw whenever Berth finishes a round, or logs an event between rounds. */
  watch() {
    this.stopWatching();
    const statusDir = this.readStatusDir();
    // summary.json is the last file Berth writes in a round, so one watch on it covers the round.
    for (const fileName of ["summary.json", "events.jsonl"]) {
      const watcher = vscode.workspace.createFileSystemWatcher(new vscode.RelativePattern(vscode.Uri.file(statusDir), fileName));
      watcher.onDidChange(() => this.scheduleRedraw());
      watcher.onDidCreate(() => this.scheduleRedraw());
      watcher.onDidDelete(() => this.scheduleRedraw());
      this.watchers.push(watcher);
    }
    this.redraw();
  }

  scheduleRedraw() {
    if (this.redrawTimer) clearTimeout(this.redrawTimer);
    this.redrawTimer = setTimeout(() => this.redraw(), REDRAW_DELAY_MS);
  }

  redraw() {
    this.status = readStatus(this.readStatusDir(), Date.now());
    this.events = readEvents(this.status.statusDir, EVENT_COUNT_READ);
    this.announceNewProblems();
    this.treeChanged.fire(undefined);
    this.drawStatusBar();
    this.drawPage();
  }

  /** A notification for each problem that started since the last look. */
  announceNewProblems() {
    const fresh = this.events.filter((event) => event.at > this.newestEventAt);
    if (this.events.length) this.newestEventAt = this.events[0].at;
    if (!vscode.workspace.getConfiguration("berth").get("notifyOnProblems", true)) return;
    for (const event of fresh.filter((candidate) => candidate.level === "problem").reverse()) {
      vscode.window.showWarningMessage(`${event.subject}: ${event.message}`, "Show").then((choice) => {
        if (choice === "Show") this.openPage(openOfProblem(event));
      });
    }
  }

  drawStatusBar() {
    const bar = buildStatusBar(this.status);
    this.statusBarItem.text = `${STATUS_BAR_ICONS[bar.tone]} ${bar.text}`;
    this.statusBarItem.tooltip = bar.tooltip;
    const background = STATUS_BAR_BACKGROUNDS[bar.tone];
    this.statusBarItem.backgroundColor = background ? new vscode.ThemeColor(background) : undefined;
  }

  // ---- the side bar

  getChildren(element) {
    return element ? element.children || [] : buildTree(this.status, this.events, Date.now());
  }

  getTreeItem(node) {
    let collapsible = vscode.TreeItemCollapsibleState.None;
    if (node.children) {
      collapsible = node.expanded ? vscode.TreeItemCollapsibleState.Expanded : vscode.TreeItemCollapsibleState.Collapsed;
    }
    const item = new vscode.TreeItem(node.label, collapsible);
    item.id = node.id;
    item.description = node.description;
    item.tooltip = node.tooltip;
    item.contextValue = node.context;
    if (node.icon) {
      const color = TONE_COLORS[node.tone];
      item.iconPath = new vscode.ThemeIcon(node.icon, color && node.tone !== "muted" ? new vscode.ThemeColor(color) : undefined);
    }
    if (node.open) item.command = { command: "berth.open", title: "Show", arguments: [node.open] };
    return item;
  }

  // ---- the page

  /** @param {{kind: string, name: string}} selection */
  openPage(selection) {
    this.selection = selection;
    if (!this.panel) {
      this.panel = vscode.window.createWebviewPanel("berth.page", "Berth", vscode.ViewColumn.Active, {
        enableScripts: true,
        localResourceRoots: [vscode.Uri.joinPath(this.context.extensionUri, "media")],
      });
      this.panel.iconPath = vscode.Uri.joinPath(this.context.extensionUri, "media", "berth.svg");
      this.panel.onDidDispose(() => {
        this.panel = undefined;
      });
      this.panel.onDidChangeViewState(() => this.drawPage());
      this.panel.webview.onDidReceiveMessage((message) => this.receive(message));
      this.panel.webview.html = this.buildPageHtml(this.panel.webview);
    } else {
      this.panel.reveal(undefined, true);
    }
    this.drawPage();
  }

  /** The page's frame. What it shows arrives afterwards as a message, and again on every redraw. */
  buildPageHtml(webview) {
    const media = (name) => webview.asWebviewUri(vscode.Uri.joinPath(this.context.extensionUri, "media", name));
    // Only this extension's own files may load, and no inline script at all.
    const policy = `default-src 'none'; style-src ${webview.cspSource}; script-src ${webview.cspSource}; img-src ${webview.cspSource} data:;`;
    return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="${policy}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="${media("page.css")}">
<title>Berth</title>
</head>
<body>
<main id="page" class="viz-root"></main>
<script src="${media("format.js")}"></script>
<script src="${media("page.js")}"></script>
</body>
</html>`;
  }

  drawPage() {
    if (!this.panel || !this.panel.visible) return;
    const view = buildView(this.status, this.events, this.selection, this.range, Date.now());
    this.panel.title = view.isOverview ? "Berth" : `Berth: ${view.title}`;
    this.panel.webview.postMessage({ type: "view", view });
  }

  /** What the page asks for: another page, another span of time, or a button's command. */
  receive(message) {
    if (message.type === "ready") this.drawPage();
    if (message.type === "open") this.openPage(message.selection);
    if (message.type === "range" && RANGES.some((range) => range.id === message.id)) {
      this.range = message.id;
      this.drawPage();
    }
    if (message.type === "action") this.runAction(message.command, message.target);
  }

  // ---- the commands

  /**
   * Run a `berth` command in a terminal of its own and show it.
   * @param {string[]} words
   */
  runBerth(words) {
    const command = vscode.workspace.getConfiguration("berth").get("command", "berth");
    const terminal = vscode.window.createTerminal({ name: `Berth: ${words.join(" ")}` });
    terminal.show(true);
    terminal.sendText([command, ...words.map(quoteForShell)].join(" "));
  }

  /** The target a command is for: given by a menu or a button, or picked from a list. */
  async pickTarget(given, placeholder) {
    if (typeof given === "string") return given;
    if (given && given.open && given.open.kind === "target") return given.open.name;
    /** @type {vscode.QuickPickItem[]} */
    const choices = this.status.targets.map((target) => ({ label: target.label, description: target.state }));
    const picked = await vscode.window.showQuickPick(choices, { placeHolder: placeholder });
    return picked ? picked.label : undefined;
  }

  async runAction(command, given) {
    if (command === "refresh") return this.runBerth(["refresh"]);
    if (command === "backupAll") return this.runBerth(["backup", "--all"]);
    if (command === "update") {
      const choice = await vscode.window.showWarningMessage(
        "Update Berth now?", { modal: true, detail: "It pulls the branch this folder follows and runs setup again. A merge to that branch already does this by itself." }, "Update",
      );
      return choice === "Update" ? this.runBerth(["update"]) : undefined;
    }
    if (command === "openSite") return vscode.env.openExternal(vscode.Uri.parse(given));
    if (command === "openTarget") return this.openPage({ kind: "target", name: given });

    const verbs = { deploy: "Deploy", restart: "Restart", stop: "Stop", backup: "Back up", restore: "Restore", logs: "Show the logs of" };
    if (!verbs[command]) return undefined;
    const label = await this.pickTarget(given, `${verbs[command]} which target?`);
    if (!label) return undefined;
    if (command === "stop") {
      // Restore needs no question here: Berth lists what it will overwrite and asks in the terminal.
      const choice = await vscode.window.showWarningMessage(
        `Stop ${label}?`, { modal: true, detail: "Its containers are removed and its sites go down. Its data is kept. Deploy starts it again." }, "Stop",
      );
      if (choice !== "Stop") return undefined;
    }
    return this.runBerth([command, ...label.split(" ")]);
  }

  /** Open the JSON file behind whatever was clicked, for when the numbers themselves are wanted. */
  async openStatusFile(node) {
    const selection = node && node.open ? node.open : this.selection;
    const lists = { node: this.status.nodes, target: this.status.targets, site: this.status.sites, custom: this.status.custom };
    const keys = { node: "name", target: "label", site: "domain", custom: "name" };
    const found = (lists[selection.kind] || []).find((entry) => entry[keys[selection.kind]] === selection.name);
    const file = found ? found.file : path.join(this.status.statusDir, "summary.json");
    await vscode.window.showTextDocument(vscode.Uri.file(file), { preview: true });
  }
}

/** @param {vscode.ExtensionContext} context */
function activate(context) {
  const dashboard = new Dashboard(context);
  dashboard.start();
  const register = (name, run) => context.subscriptions.push(vscode.commands.registerCommand(name, run));
  register("berth.openOverview", () => dashboard.openPage({ kind: "overview", name: "" }));
  register("berth.openView", async () => {
    const choices = [{ label: "Overview", selection: { kind: "overview", name: "" } }, ...VIEWS.map((entry) => ({ label: entry.label, selection: { kind: "view", name: entry.id } }))];
    const picked = await vscode.window.showQuickPick(choices, { placeHolder: "Show which view?" });
    if (picked) dashboard.openPage(picked.selection);
  });
  register("berth.open", (selection) => dashboard.openPage(selection));
  register("berth.refresh", () => dashboard.runAction("refresh"));
  for (const command of ["deploy", "restart", "stop", "backup", "restore", "logs"]) {
    register(`berth.${command}`, (node) => dashboard.runAction(command, node));
  }
  register("berth.openSite", (node) => {
    const site = dashboard.status.sites.find((candidate) => node && node.open && candidate.domain === node.open.name);
    if (site) vscode.env.openExternal(vscode.Uri.parse(site.url));
  });
  register("berth.openStatusFile", (node) => dashboard.openStatusFile(node));
}

function deactivate() {}

module.exports = { activate, deactivate, quoteForShell };

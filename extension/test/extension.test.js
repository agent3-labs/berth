"use strict";

// The part that talks to VS Code, run against a stand-in for VS Code that
// records what was asked of it.

const test = require("node:test");
const assert = require("node:assert/strict");
const Module = require("module");
const path = require("path");
const { buildStatusDir, NOW_MS } = require("./fixture.js");

// The fixture's numbers were written at a fixed moment. Hold the clock there,
// or every test would see them as hours old.
const realNow = Date.now;
test.before(() => {
  Date.now = () => NOW_MS;
});
test.after(() => {
  Date.now = realNow;
});

function loadExtension(statusDir, settings = {}) {
  const made = { terminals: [], commands: new Map(), warnings: [], opened: [], panels: [], statusBar: null, treeProvider: null, watchers: [] };
  class EventEmitter {
    constructor() { this.listeners = []; this.event = (listener) => this.listeners.push(listener); }
    fire(value) { this.listeners.forEach((listener) => listener(value)); }
  }
  const vscode = {
    EventEmitter,
    TreeItem: class { constructor(label, state) { this.label = label; this.collapsibleState = state; } },
    TreeItemCollapsibleState: { None: 0, Collapsed: 1, Expanded: 2 },
    ThemeIcon: class { constructor(id, color) { this.id = id; this.color = color; } },
    ThemeColor: class { constructor(id) { this.id = id; } },
    RelativePattern: class { constructor(base, pattern) { this.base = base; this.pattern = pattern; } },
    StatusBarAlignment: { Left: 1 },
    ViewColumn: { Active: -1 },
    Uri: { file: (fsPath) => ({ fsPath }), parse: (text) => ({ text }), joinPath: (base, ...parts) => ({ fsPath: path.join(base.fsPath, ...parts) }) },
    env: { openExternal: (uri) => made.opened.push(uri.text) },
    workspace: {
      workspaceFolders: [{ uri: { fsPath: path.dirname(statusDir) } }],
      getConfiguration: () => ({ get: (name, fallback) => (name in settings ? settings[name] : name === "statusFolder" ? statusDir : fallback) }),
      onDidChangeConfiguration: () => ({ dispose() {} }),
      onDidChangeWorkspaceFolders: () => ({ dispose() {} }),
      createFileSystemWatcher: (pattern) => {
        const watcher = { pattern, onDidChange() {}, onDidCreate() {}, onDidDelete() {}, dispose() {} };
        made.watchers.push(watcher);
        return watcher;
      },
    },
    window: {
      createStatusBarItem: () => (made.statusBar = { show() {}, dispose() {} }),
      registerTreeDataProvider: (id, provider) => { made.treeProvider = provider; return { dispose() {} }; },
      createTerminal: (options) => {
        const terminal = { name: options.name, sent: [], show() {}, sendText(text) { this.sent.push(text); } };
        made.terminals.push(terminal);
        return terminal;
      },
      showWarningMessage: (message, ...rest) => {
        made.warnings.push(message);
        return Promise.resolve(made.answer);
      },
      showQuickPick: (items) => Promise.resolve(items[0]),
      createWebviewPanel: () => {
        const panel = {
          visible: true, posted: [], webview: { cspSource: "vscode-resource:", html: "", asWebviewUri: (uri) => uri.fsPath, onDidReceiveMessage: (listener) => { panel.receive = listener; }, postMessage: (message) => panel.posted.push(message) },
          onDidDispose() {}, onDidChangeViewState() {}, reveal() {},
        };
        made.panels.push(panel);
        return panel;
      },
    },
    commands: { registerCommand: (name, run) => { made.commands.set(name, run); return { dispose() {} }; } },
  };
  const originalLoad = Module._load;
  Module._load = function (request, ...rest) {
    return request === "vscode" ? vscode : originalLoad.call(this, request, ...rest);
  };
  delete require.cache[require.resolve("../src/extension.js")];
  const extension = require("../src/extension.js");
  Module._load = originalLoad;
  const context = { subscriptions: [], extensionUri: { fsPath: path.join(__dirname, "..") } };
  extension.activate(context);
  made.dispose = () => context.subscriptions.forEach((subscription) => subscription.dispose());
  return { extension, made };
}

test("every command the manifest lists is registered, and nothing else", (t) => {
  const { made } = loadExtension(buildStatusDir());
  t.after(made.dispose);
  const listed = require("../package.json").contributes.commands.map((entry) => entry.command).sort();
  assert.deepEqual([...made.commands.keys()].sort(), listed);
});

test("the status bar says what is wrong and opens the overview", (t) => {
  const { made } = loadExtension(buildStatusDir());
  t.after(made.dispose);
  assert.equal(made.statusBar.text, "$(error) Berth: 1 problem");
  assert.equal(made.statusBar.command, "berth.openOverview");
  assert.equal(made.statusBar.backgroundColor.id, "statusBarItem.errorBackground");
});

test("only the two files that mark a round and an event are watched", (t) => {
  const { made } = loadExtension(buildStatusDir());
  t.after(made.dispose);
  assert.deepEqual(made.watchers.map((watcher) => watcher.pattern.pattern), ["summary.json", "events.jsonl"]);
});

test("the tree turns into items with icons, contexts and a click that opens the page", (t) => {
  const { made } = loadExtension(buildStatusDir());
  t.after(made.dispose);
  const provider = made.treeProvider;
  const sections = provider.getChildren();
  const problems = provider.getTreeItem(sections[0]);
  assert.equal(problems.label, "Problems");
  assert.equal(problems.collapsibleState, 2);
  const apps = sections.find((section) => section.id === "apps");
  const api = provider.getChildren(provider.getChildren(provider.getChildren(apps)[0])[1])[0];
  const item = provider.getTreeItem(api);
  assert.equal(item.label, "api");
  assert.equal(item.contextValue, "target.app.started.backedup");
  assert.equal(item.iconPath.id, "warning");
  assert.equal(item.iconPath.color.id, "list.warningForeground");
  assert.deepEqual(item.command.arguments, [{ kind: "target", name: "shop prod api" }]);
});

test("a button runs the berth command in a terminal that is shown", async (t) => {
  const { made } = loadExtension(buildStatusDir());
  t.after(made.dispose);
  await made.commands.get("berth.deploy")({ open: { kind: "target", name: "shop prod api" } });
  assert.equal(made.terminals.length, 1);
  assert.deepEqual(made.terminals[0].sent, ["berth deploy shop prod api"]);
  assert.equal(made.terminals[0].name, "Berth: deploy shop prod api");
  await made.commands.get("berth.refresh")();
  assert.deepEqual(made.terminals[1].sent, ["berth refresh"]);
});

test("the command the buttons run can be set", async (t) => {
  const { made } = loadExtension(buildStatusDir(), { command: "/opt/berth/scripts/berth.py" });
  t.after(made.dispose);
  await made.commands.get("berth.logs")("traefik");
  assert.deepEqual(made.terminals[0].sent, ["/opt/berth/scripts/berth.py logs traefik"]);
});

test("stop asks first, and does nothing unless the answer is Stop", async (t) => {
  const { made } = loadExtension(buildStatusDir());
  t.after(made.dispose);
  made.answer = undefined;
  await made.commands.get("berth.stop")({ open: { kind: "target", name: "shop prod api" } });
  assert.equal(made.warnings.length, 1);
  assert.equal(made.terminals.length, 0, "dismissing the question must not stop anything");
  made.answer = "Stop";
  await made.commands.get("berth.stop")({ open: { kind: "target", name: "shop prod api" } });
  assert.deepEqual(made.terminals[0].sent, ["berth stop shop prod api"]);
});

test("backing up everything and updating Berth run their commands, and the update asks first", async (t) => {
  const { made } = loadExtension(buildStatusDir());
  t.after(made.dispose);
  made.commands.get("berth.openOverview")();
  const panel = made.panels[0];
  await panel.receive({ type: "action", command: "backupAll" });
  assert.deepEqual(made.terminals[0].sent, ["berth backup --all"]);
  made.answer = undefined;
  await panel.receive({ type: "action", command: "update" });
  assert.equal(made.terminals.length, 1, "dismissing the question must not update anything");
  made.answer = "Update";
  await panel.receive({ type: "action", command: "update" });
  assert.deepEqual(made.terminals[1].sent, ["berth update"]);
});

test("a view can be opened from the palette, and a project or environment from the tree", async (t) => {
  const { made } = loadExtension(buildStatusDir());
  t.after(made.dispose);
  await made.commands.get("berth.openView")();
  assert.equal(made.panels[0].posted.at(-1).view.isOverview, true, "the first choice is the overview");
  made.commands.get("berth.open")({ kind: "view", name: "network" });
  assert.equal(made.panels[0].posted.at(-1).view.title, "Network");
  made.commands.get("berth.open")({ kind: "env", name: "shop/prod" });
  assert.equal(made.panels[0].posted.at(-1).view.title, "shop · prod");
  made.commands.get("berth.open")({ kind: "project", name: "shop" });
  assert.equal(made.panels[0].posted.at(-1).view.title, "shop");
});

test("a command run from the palette asks which target", async (t) => {
  const { made } = loadExtension(buildStatusDir());
  t.after(made.dispose);
  await made.commands.get("berth.backup")();
  assert.equal(made.terminals[0].sent[0], "berth backup traefik");
});

test("a word that could mean something to the shell is quoted", (t) => {
  const { extension, made } = loadExtension(buildStatusDir());
  t.after(made.dispose);
  assert.equal(extension.quoteForShell("shop"), "shop");
  assert.equal(extension.quoteForShell("a b"), "'a b'");
  assert.equal(extension.quoteForShell("x; rm -rf /"), "'x; rm -rf /'");
  assert.equal(extension.quoteForShell("it's"), "'it'\\''s'");
  assert.equal(extension.quoteForShell("$(whoami)"), "'$(whoami)'");
});

test("the page loads only this extension's own files and no inline script", (t) => {
  const { made } = loadExtension(buildStatusDir());
  t.after(made.dispose);
  made.commands.get("berth.openOverview")();
  const panel = made.panels[0];
  assert.match(panel.webview.html, /default-src 'none'/);
  assert.doesNotMatch(panel.webview.html, /unsafe-inline|unsafe-eval/);
  assert.doesNotMatch(panel.webview.html, /<script>[^<]/);
  assert.equal(panel.posted[0].type, "view");
  assert.equal(panel.posted[0].view.isOverview, true);
});

test("the page can ask for another page, another span, and a command", async (t) => {
  const { made } = loadExtension(buildStatusDir());
  t.after(made.dispose);
  made.commands.get("berth.openOverview")();
  const panel = made.panels[0];
  panel.receive({ type: "open", selection: { kind: "site", name: "shop.example.com" } });
  assert.equal(panel.posted.at(-1).view.title, "shop.example.com");
  panel.receive({ type: "range", id: "24h" });
  assert.equal(panel.posted.at(-1).view.range, "24h");
  panel.receive({ type: "range", id: "not-a-range" });
  assert.equal(panel.posted.at(-1).view.range, "24h", "an unknown span is ignored");
  panel.receive({ type: "action", command: "openSite", target: "https://shop.example.com/" });
  assert.deepEqual(made.opened, ["https://shop.example.com/"]);
  await panel.receive({ type: "action", command: "format-the-disk", target: "shop prod api" });
  assert.equal(made.terminals.length, 0, "a command the extension does not know is ignored");
});

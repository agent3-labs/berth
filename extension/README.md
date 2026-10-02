# Berth for VS Code

A view of the `status/` folder that Berth writes. It shows every node, app and
site, what is wrong right now, and has buttons that run `berth` commands.

It reads that folder and nothing else. It never writes to it and it holds no
credentials. Open the folder Berth lives in and it finds `status/` by itself.

## What you get

- **A Berth icon in the side bar** with a tree: problems first, then the
  views, nodes, apps by project and environment, core targets, sites, and
  recent events. A node opens to the projects and apps that run on it.
- **A status bar item**: "Berth: all good", or how many problems there are.
  Click it for the overview.
- **A page for each thing**: a node, an app, a site, a project, an
  environment. Each has its numbers, charts of the last hour to the last seven
  days, and the buttons that apply to it.
- **A notification** when a new problem starts.

## The views

Pages that look across everything, listed under "Views" in the side bar and
under "Berth: Open a View…" in the command palette.

| View | What it answers |
|---|---|
| Overview | Is anything wrong, and how full are the nodes |
| Network | Which machines are in the private network, how each is reached, when it was last heard, how long a round trip takes. Listed when Berth reports a network |
| What runs where | Each node, and the projects, environments and apps on it |
| Containers | Every container on every node, with its project, environment and app. Sort by any column; narrow to one node |
| Storage | How full each disk is, which volumes take the space, which nothing mounts, and how much the backups hold |
| Backups | Each target's latest backup, what it holds, whether its dump was proven to load, every backup kept, and the next run |
| Deployments | The commit each app runs, its pipeline, and the history of deploys. Points out an app that runs an older commit than its pipeline passed |
| Sites | Every domain: answering or not, time to answer over time, certificate expiry |
| Events | The whole log of what happened; narrow to problems, deploys or backups |
| Berth itself | Berth's branch and commit, its last update and what that printed |

## Projects and environments

Everything Berth deploys belongs to a project and an environment, and the
extension keeps to that everywhere. A project and an environment each have a
page of their own, with their apps, what they use together, their sites and
their containers. A node's page groups what runs on it the same way, and every
list of containers or volumes says which project, environment and app each
belongs to. What Berth did not deploy is marked "not Berth's".

## The buttons

Deploy, Restart, Show Logs, Back Up Now, Restore and Stop run the same `berth`
command you would type, in a terminal that stays open, so you see what ran and
what it printed. Stop asks first. Restore is asked about by Berth itself, in
the terminal, after it lists what it will overwrite.

Right-click an app in the tree for the same commands, or run them from the
command palette under "Berth".

## Stale numbers

Every status file says when it was written. If Berth stops rewriting the
folder, the side bar, the status bar and every page say how old the numbers
are, instead of showing them as current.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `berth.statusFolder` | `status` | The folder to read: a full path, or a path inside the first workspace folder |
| `berth.command` | `berth` | The command the buttons run |
| `berth.notifyOnProblems` | `true` | Show a notification when a new problem starts |

## Installing

Berth's setup installs it into the code-server it runs. For another VS Code
that opens the Berth folder, `berth extension` builds the `.vsix` and prints
the command that installs it.

## Working on it

```sh
npm install        # the type checker and VS Code's types; nothing ships from here
npm test           # the tests, which need no VS Code
npm run check      # the type check
```

It is plain JavaScript with no build step. `src/model.js` reads the folder,
`src/tree.js` decides the side bar, `src/view.js` the page of one thing and
`src/views.js` the pages across everything. None of them knows VS Code, which
is what lets the tests run without it. `src/extension.js` is the part that
talks to VS Code. `media/page.js` draws a page from the data those produced.

A new view is a function in `src/views.js` that returns tiles, tables, charts
and the like, and a line in its `VIEWS` list.

# Berth for VS Code

A view of the `status/` folder that Berth writes. It shows every node, app and
site, what is wrong right now, and has buttons that run `berth` commands.

It reads that folder and nothing else. It never writes to it and it holds no
credentials. Open the folder Berth lives in and it finds `status/` by itself.

## What you get

- **A Berth icon in the side bar** with a tree: problems first, then nodes,
  apps by project and environment, core targets, sites, and recent events.
- **A status bar item**: "Berth: all good", or how many problems there are.
  Click it for the overview.
- **A page for each thing**, with its numbers, charts of the last hour to the
  last seven days, and the buttons that apply to it.
- **A notification** when a new problem starts.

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

It is plain JavaScript with no build step. `src/model.js`, `src/tree.js` and
`src/view.js` decide what is shown and know nothing of VS Code, which is what
lets the tests run without it. `src/extension.js` is the part that talks to VS
Code. `media/page.js` draws the page from the data `view.js` produced.

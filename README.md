# Berth

A deployment system that is a folder tree. Every app is a folder holding a
Compose file and an env file, grouped by project and environment. The `berth`
command ships those folders to a Docker Swarm as stacks, each pinned to the
node you choose. Traefik routes domains to them, code-server is the interface
you work in, and a deploy hook lets a pipeline redeploy an app. A server keeps
itself current the same way: a merge into `prod` updates it.

This repository is generic: it holds no address, domain, password or app.
Everything specific to a machine lives in files that Git ignores.

## Setup

On a machine with Docker Engine and Python 3:

```sh
git clone https://github.com/agent3-labs/berth.git && cd berth
cp berth.env.example berth.env     # then fill in every value
./setup.sh
```

`setup.sh` is safe to run again. Run it after every change to `berth.env` or
to a template.

What it does, in order:

1. Checks that every value in `berth.env` is filled in, and stops if not.
2. Starts a swarm on `BERTH_NODE_ADDRESS`, or keeps the one already there.
3. Creates the `berth-proxy` overlay network.
4. Installs the code-server release named in `berth.env` into `~/.local`.
5. Lets your services start at boot (`loginctl enable-linger`).
6. Writes `core/` from `templates/core/` and `berth.env`.
7. Puts the `berth` command in `~/.local/bin`, or in `/usr/local/bin` when
   run as root, whose PATH has no `~/.local/bin`.
8. Installs the Berth extension into code-server.
9. Starts Traefik, code-server, the hook server, the daily backup timer and
   the status agents, restarting each only if its config changed.

What it does not do: install Docker, set up the private network between your
machines, or set up DNS. Those need root or belong to another system, so do
them first.

Any private network works, as long as every node has an address the others can
reach: Hawser, Tailscale, plain WireGuard, or a provider's private network.
Two helpers cover Docker and, if it is what you use, Tailscale:

- `sudo scripts/install-docker.sh` installs Docker Engine with the Compose
  plugin and starts it at every boot.
- `sudo scripts/install-tailscale.sh` installs Tailscale, starts it at every
  boot, connects the machine to your tailnet, and prints the address to put in
  `berth.env`.

If the machine already manages a swarm on a different address, setup stops and
says so. Docker cannot change a swarm's address in place.

## Configuration

`berth.env` is the one configuration file for a machine. `berth.env.example`
explains each value.

| Name | What it sets |
|---|---|
| `BERTH_NODE_ADDRESS` | Address this machine uses in the swarm, and that code-server listens on |
| `SWARM_LINK_MTU_BYTES` | MTU of the link between nodes: 1500 on a plain network, the tunnel's own MTU over a private network (1280 with Tailscale; with Hawser or WireGuard, the MTU you gave it) |
| `TRAEFIK_ACME_EMAIL` | Set it for HTTPS with Let's Encrypt. Empty means plain HTTP only |
| `BACKUP_TIME_UTC` | When the daily backup runs, as `HH:MM` in UTC. Default `03:00` |
| `BACKUP_KEEP_DAYS`, `BACKUP_KEEP_WEEKS` | How many days and weeks of backups to keep. Default 7 and 4 |
| `STATUS_INTERVAL_SECONDS`, `STATUS_HISTORY_DAYS` | How often the status folder is rewritten, and how many days of history it keeps. Default 30 and 30 |
| `CODE_SERVER_DOMAIN` | Domain that opens code-server through Traefik |
| `CODE_SERVER_ALLOWED_RANGES` | Address ranges allowed to use that domain |
| `CODE_SERVER_PASSWORD` | Login password for code-server |
| `CODE_SERVER_PORT` | Port code-server listens on |
| `CODE_SERVER_VERSION` | code-server release to install |
| `HOOK_DOMAIN` | Domain that receives deploy hooks |
| `HOOK_SECRET` | Secret every app's hook token is made from |
| `HOOK_PORT` | Port the hook server listens on |
| `GITLAB_HOST`, `GITLAB_REGISTRY` | Your GitLab and its container registry |
| `GITLAB_USERNAME`, `GITLAB_TOKEN` | Credential that reads your repositories and registry. Empty means public only |

The GitLab credential is a deploy token or an access token with the
`read_repository` and `read_registry` scopes. Setup logs Docker in to the
registry with it, and `berth deploy` uses it to pull app repositories. It is
given to Git for `GITLAB_HOST` only, and is never written into a repository.

With HTTPS, Let's Encrypt checks each domain over port 80, so every domain must
resolve to the machine's public address. A domain that resolves to an address
inside a private network cannot get a certificate this way.

## Layout

In the repository:

```
setup.sh             the one file to run
berth.env.example    every configuration value, explained
scripts/berth.py     the `berth` command
templates/core/      what setup writes core/ from
templates/apps/      what `berth create` copies to make a new app folder
```

On the machine only, ignored by Git:

```
berth.env            this machine's configuration and secrets
core/traefik/        the reverse proxy, written by setup
core/code-server/    the VS Code interface, written by setup
core/hook-server/    the deploy hook server, written by setup
projects/<project>/<env>/<app>/
                     one app: source.env or docker-compose.yml, plus .env
backups/             archives made by `berth backup`
```

Setup rewrites the files in `core/` that come from a template, so change the
template or `berth.env` instead of those files. Files you add yourself, such as
extra routes in `core/traefik/routes/`, are left alone.

Your `projects/` folders are your own configuration. Keep them in a separate
private repository if you want history for them.

## Targets

Apps are grouped by project, then by environment:

```
projects/
  shop/
    dev/
      api/
      web/
    prod/
      api/
      web/
```

Every app folder and every folder under `core/` is a target, deployed as one
swarm stack. `projects/shop/prod/api` becomes the stack `shop-api-prod`;
`core/traefik` becomes `berth-traefik`.

A core folder that holds `<name>.service` instead of a Compose file is a host
service: systemd runs it on this machine, outside the swarm. code-server and
the hook server are host services, so the interface you fix things from keeps
working when the swarm or Traefik is broken. The same `berth` commands work on
them.

## Commands

| Command | What it does |
|---|---|
| `berth setup` | What `setup.sh` runs |
| `berth update` | Pulls this checkout's branch from `origin`, then runs setup from it |
| `berth create <project> <env> <app> --repo <url> --branch <branch> --stack-file <path>` | Adds an app that comes from a Git repository |
| `berth create <project> <env> <app> --template <name>` | Adds an app from a template in `templates/apps/` |
| `berth deploy <project> <env> <app>` | Ships the app and waits until it is running |
| `berth restart <project> <env> <app>` | Restarts the app so it rereads files mounted into it |
| `berth stop <project> <env> <app>` | Removes the app's stack and keeps its data |
| `berth status` | Shows every target, its state, its node, its last backup and its domains |
| `berth refresh` | Rewrites the status folder now |
| `berth extension` | Builds the VS Code extension's package and says how to install it |
| `berth logs <project> <env> <app>` | Follows the app's logs |
| `berth backup <project> <env> <app>` | Backs up the app's config and data. `--all` does every target |
| `berth restore <project> <env> <app>` | Puts the app's data back from a backup |
| `berth hook <project> <env> <app>` | Shows the URL and token that redeploy the app from outside |
| `berth hook update` | Shows the URL and token that update Berth itself from outside |

A core service takes one name instead of three: `berth deploy traefik`.

`berth` runs on a swarm manager, because only a manager can deploy stacks.

## Adding an app

An app comes from one of two places: a Git repository that holds its stack
file, or a template in this repository.

Either way:

- The app's `.env` holds its secrets. It stays on the server and is never
  committed.
- A deploy fails loudly: if the app is not running within the timeout, or the
  swarm rolls the update back, `berth deploy` prints the task errors and exits
  with an error.

### From a repository

```sh
berth create shop dev api \
  --repo https://gitlab.example.com/shop/api.git \
  --branch dev \
  --stack-file docker-compose.dev.yml
```

`--stack-file` is the path, inside the repository, of the Compose file to
deploy as the swarm stack. `berth create` clones the repository at once, so a
wrong URL, branch or path fails there and leaves nothing behind. The three
values are kept in `projects/shop/dev/api/source.env`, where you can change
them.

Then put the app's secrets in `projects/shop/dev/api/.env` and run
`berth deploy shop dev api`. Every deploy pulls the branch first, so the stack
file that runs is always the one at the tip of the branch.

The stack file is deployed with `docker stack deploy`, so it must be written
for swarm. In it you can use:

- `${NAME}` for any value in the app's `.env`. The `.env` is also placed next
  to the stack file, so `env_file: .env` works.
- `${BERTH_PROJECT}`, `${BERTH_ENV}`, `${BERTH_APP}`, `${BERTH_STACK}` and
  `${BERTH_NETWORK}`, which Berth sets for every app.
- `${BERTH_LINK_MTU_BYTES}`, for an overlay network the stack file defines
  itself: set it as that network's `com.docker.network.driver.mtu`.

A stack file for a web app, with its domain and node in `.env` as `DOMAIN` and
`NODE`:

```yaml
services:
  api:
    image: registry.example.com/shop/api:dev
    env_file: .env
    networks:
      - berth-proxy
      - project
    deploy:
      placement:
        constraints:
          - node.hostname == ${NODE}
      update_config:
        order: start-first
        failure_action: rollback
      labels:
        - traefik.enable=true
        - traefik.swarm.lbswarm=true
        - traefik.http.routers.${BERTH_STACK}.rule=Host(`${DOMAIN}`)
        - traefik.http.services.${BERTH_STACK}.loadbalancer.server.port=8000

networks:
  berth-proxy:
    external: true
  project:
    name: ${BERTH_NETWORK}
    external: true
```

Write the labels as a list, as above: `${NAME}` is filled in values, not in the
keys of a mapping.

### From a template

```sh
berth create shop dev mongodb --template mongodb
berth deploy shop dev mongodb
```

| Template | What it gives | Reached by the project's other apps at |
|---|---|---|
| `mongodb` | MongoDB 7, standalone, login required | `mongodb:27017` |
| `postgres` | PostgreSQL 17 | `postgres:5432` |
| `redis` | Redis 7 with a password, data kept on disk | `redis:6379` |
| `kafka` | Kafka 4, one broker in KRaft mode, no login | `kafka:9092` |
| `zitadel` | ZITADEL 4 with its own PostgreSQL, behind Traefik | `https://<its domain>` |
| `web` | A web app from an image, with a domain | its domain |

Every template is written for swarm: it is pinned to a node, because its data
volume lives there; it has a health check, so a deploy waits until the service
answers; and it joins only its project's private network. `berth create` puts a
freshly generated password in the app's `.env` where the service needs one.

The `web` template takes `--image`, `--domain` and `--port`. Every template
takes `--node`, and is pinned to the manager without it.

The `zitadel` template takes `--domain`, and that domain is permanent: ZITADEL
writes it into its database on first boot. Point the domain at the machine
first, fill in `ZITADEL_ADMIN_EMAIL` in the app's `.env`, then deploy. It needs
Traefik to serve HTTPS. Keep a copy of `ZITADEL_MASTERKEY` from the `.env`:
a database backup cannot be read without it.

A template is a folder under `templates/apps/`. Add your own there. In a
template, `{{password}}` and `{{password_<name>}}` are each replaced by a fresh
random password, and `{{hex32}}` and `{{hex32_<name>}}` by 32 random hex
characters.

### The project network

Every project environment has a private network, named `<project>-<env>`, that
`berth deploy` creates. Apps of `shop` in `dev` reach each other on it by
service name, which is how `api` finds `mongodb`. Apps of another project, or
of `shop` in `prod`, are not on it and cannot reach them.

Only apps that Traefik must route to also join `berth-proxy`.

## Pinning

Every app is pinned to one node by a placement constraint in its Compose file:

```yaml
deploy:
  placement:
    constraints:
      - node.hostname == <node hostname>
```

- For a template app, `berth create --node <node>` sets it. Without `--node`
  the app is pinned to the machine you run the command on.
- For a repository app, the constraint is in the repository's stack file.
- To move an app, change the hostname in its Compose file and run
  `berth deploy`. `berth status` shows where each app runs.
- **Volumes do not move with the app.** A volume lives on the node where it was
  created. Before moving an app that has data, back it up and restore the data
  on the new node.
- `docker node ls` lists the nodes.

## Routing

Traefik runs on the manager and routes a domain to an app on any node, through
the `traefik.*` labels under `deploy.labels` in that app's Compose file. A new
or changed route is live within about five seconds of a deploy.

For anything that is not a swarm service, add a file to
`core/traefik/routes/`. Traefik picks it up without a restart.

App labels are the same with and without HTTPS. When `TRAEFIK_ACME_EMAIL` is
set, Traefik redirects every domain to HTTPS and gets its certificate itself.

## Deploy hooks

Every app has its own hook, so a pipeline can redeploy it after pushing a new
image. On the manager:

```sh
berth hook shop dev api
```

prints the app's URL and token. A `POST` to the URL with the token runs
`berth deploy` for that app, which pulls whatever its image tag now points to:

```sh
curl --fail-with-body -sS -X POST \
  -H "Authorization: Bearer <token>" \
  https://<HOOK_DOMAIN>/deploy/shop/dev/api
```

- For a repository app the deploy pulls the branch first, so the hook picks up
  a new commit and a new image together.
- It answers `200` only once the app is running the new version, and `500`
  with the task errors if the deploy fails or is rolled back. The request
  stays open while the deploy runs, so give the caller a few minutes.
- Each app's token is different, and `shop dev api` and `shop prod api` are
  different apps. A token can redeploy only its own app, and nothing else.
- Tokens are made from `HOOK_SECRET`, so nothing is stored per app. Changing
  `HOOK_SECRET` and running `./setup.sh` replaces every token.
- Two hooks for the same app run one after the other.

`berth logs hook-server` shows every call.

As the last job of a GitLab pipeline, after the image is pushed, with the URL
and token stored as masked CI/CD variables:

```yaml
deploy:
  stage: deploy
  script:
    - >
      curl --fail-with-body -sS --max-time 600 -X POST
      -H "Authorization: Bearer $BERTH_HOOK_TOKEN" "$BERTH_HOOK_URL"
```

## Keeping a server up to date

Berth itself is updated the way its apps are: from a branch, by a hook.

The repository has two branches. `dev` takes pushes. `prod` is the one a
server follows, and it only moves when `dev` is merged into it. So clone a
server from `prod`:

```sh
git clone --branch prod https://github.com/agent3-labs/berth.git
```

On the server:

```sh
berth update
```

pulls the branch its checkout is on from `origin`, then runs setup from the
code it just pulled, so a changed template or a new step in setup takes effect
too. It only ever fast-forwards, and it refuses to run over uncommitted changes
to Berth's own files. `berth.env`, `core/` and `projects/` are this machine's
own and are never touched by a pull.

Fetching uses `GITLAB_USERNAME` and `GITLAB_TOKEN` from `berth.env` when the
repository is on `GITLAB_HOST`, the same way app repositories are pulled.

**What a server's folder leaves out.** A server has no use for the files that
exist to work on Berth itself: the extension's source and tests, the pipeline,
the scripts run from another machine. `.serverignore` lists them, and
`berth update` takes them out of the server's folder and keeps them out as the
branch moves, so what you see on a server is what the server uses. Git on the
server still holds every file, and the extension's package is built from Git,
so nothing is lost: `git sparse-checkout disable` shows them all again. Add a
path to `.serverignore` when you add something a server does not need.

A fresh clone shows everything until its first `berth update`. Do not run
`berth update` in the clone you work on Berth in, or it is trimmed too.

To have a merge do it for you, the hook server has one more hook:

```sh
berth hook update
```

prints its URL and token. A `POST` starts `berth update` and answers `202`
straight away, because the update restarts the hook server and cannot answer
from it afterwards. A `GET` to the same URL reports how the last update went:
a `state:` line (`running`, `done` or `failed`), the commit the server is now
on, and the end of setup's output.

`scripts/request-update.sh` does both: it asks for the update, waits, and
fails unless the server ends up on the commit it was given. The pipeline in
`.gitlab-ci.yml` runs it for every commit that lands on `prod`. It needs two
CI/CD variables on the GitLab project, with the values that
`berth hook update` printed:

| Variable | Value |
|---|---|
| `BERTH_UPDATE_URL` | the hook's URL |
| `BERTH_UPDATE_TOKEN` | its token. Mask it, and protect it along with the `prod` branch |

Without them the job is skipped. The token is made from `HOOK_SECRET`, like
every other hook's, and can start an update and nothing else.

## Zero-downtime deploys

The `web` template starts the new version before stopping the old one and goes
back to the old version if the new one fails to start. For an app with a
volume, remove `order: start-first` from its Compose file, so two copies never
write to the same data.

## Building on the manager

Give a service both `image:` and `build:` and `berth deploy` builds it first.
An image built there exists on the manager only, so the app must be pinned to
the manager. An app on another node needs an image from a registry.

## Backups

Every target is backed up once a day, to `backups/` on the manager, whichever
node holds its data. `berth status` shows how long ago each target's last good
backup was made.

```sh
berth backup shop prod api          # one target, now
berth backup --all                  # every target; what the daily timer runs
berth restore shop prod api         # put the latest backup's data back
berth restore shop prod api --from 20261002-030000
```

A backup is a folder, `backups/projects/shop/prod/api/<time in UTC>/`, holding
a copy of the target's own folder, `.env` included, and its data. A backup
that fails leaves no folder behind, so a folder is always a whole backup.

### What happens to a service's data

A service says it in its stack file, under `deploy.labels`:

| Label | What a backup does |
|---|---|
| `berth.backup.dump: <command>` | Runs the command where it can reach the service and keeps what it writes to standard output. For a database that can be dumped while it runs. The service's volumes are then left out: the dump is the backup |
| `berth.backup: live` | Copies the service's volumes while it runs. For plain files, such as uploads |
| `berth.backup: none` | Leaves the service's volumes out. For data that can be rebuilt |
| no label | Stops the app, copies the volumes, starts it again. The safe choice for data Berth knows nothing about, and the only one that costs downtime |

Two more labels go with a dump:

| Label | What it is for |
|---|---|
| `berth.backup.check: <command>` | Proves the dump loads. It runs after every backup in a throwaway container from the service's image, with the dump at `$BERTH_DUMP_FILE` and no connection to the app. A backup whose dump fails its check is thrown away and reported as failed |
| `berth.backup.restore: <command>` | Loads the dump at `$BERTH_DUMP_FILE` into the running service. `berth restore` runs it |

Each command runs under `sh` with the service's own image, environment and
networks, so it can use the service's passwords and reach it by name. Write a
dollar sign as `$$` in a stack file, or it is filled in when the stack is read.
The `postgres`, `mongodb` and `zitadel` templates carry all three labels; copy
from them.

A service that holds data must be pinned to a node, or the backup refuses to
guess where its data is. A service held to the managers of a swarm with one
manager counts as pinned to that manager.

### Restoring

`berth restore` lists what it will overwrite and asks before it does.
`--yes` skips the question; without a terminal it refuses unless given `--yes`.
Volumes are put back with the app stopped. Dumps are loaded into the running
app, so deploy the app first on a machine that has lost it. The config copy in
the backup is not put back for you: copy what you need from the backup folder.

### The schedule and what is kept

`backups` is a core target, a timer. It runs `berth backup --all` at
`BACKUP_TIME_UTC` every day, and catches up after a time the machine was off.
`berth logs backups` shows what the last runs did, and `berth stop backups`
turns the schedule off. A stopped app is skipped.

After each backup the target's old ones are thinned. Kept: every backup from
the latest `BACKUP_KEEP_DAYS` days that have one, and the newest backup of each
of the latest `BACKUP_KEEP_WEEKS` weeks.

The backups are on the manager's own disk. That protects against losing a
node, a volume or a bad deploy. It does not protect against losing the
manager, so copy `backups/` somewhere else if the manager also holds the data.

## The status folder

`status/` on the manager holds everything Berth knows about the system, as
JSON files. Berth is the only writer. Anything can read them: you, a script,
or the Berth extension for VS Code, which is a view of this folder and nothing
more.

| File | What it holds |
|---|---|
| `summary.json` | What is wrong right now, and the counts. Written last in each round, so it is the one file to watch |
| `nodes/<node>.json` | A node's processor, memory, disk, network, kernel, uptime, its place in the swarm, every container on it with what each uses, and every volume with its size. Each container and volume names the target, project and environment it belongs to |
| `network.json` | The private network between the machines: each machine, how it is reached, when it was last heard, and the swarm node it is. Written when `hawser` is installed on the manager |
| `targets/<project>/<env>/<app>.json` | An app: state, nodes, domains, each service with its image, containers wanted and running, processor and memory, the commit deployed, the latest pipeline, the last backup and every backup kept |
| `targets/core/<name>.json` | The same for a core target |
| `sites/<domain>.json` | Whether the domain answers, how fast, and when its certificate expires |
| `berth.json` | Berth's own branch, commit and last update |
| `custom/<name>.json` | What a program in `collectors/` printed |
| `events.jsonl` | One line per thing that happened: a deploy, a backup, an update, a problem starting, a problem ending |
| `history/<day>/nodes.jsonl`, `targets.jsonl`, `sites.jsonl` | The numbers once a minute, for charts |

Every file carries `written_at`, so stale numbers can be told from fresh ones,
and `schema`, which goes up if the shape ever changes in a way an older reader
would misread. A file is replaced whole, never written in place.

**Where the numbers come from.** The hook server rewrites the folder every
`STATUS_INTERVAL_SECONDS`. What a node can only say about itself, its
processor, its disk, its containers, comes from the `status-agent` core
target: one small container on every node, including nodes that join later,
that posts its node's numbers to the hook server. An agent reads and reports;
it changes nothing.

**What counts as a problem.** A target with fewer containers running than
wanted, a service that keeps failing, a failed health check, a domain that
does not answer, a certificate within 14 days of expiring, a disk 90% full, a
node the swarm has lost or that stopped reporting, a machine gone quiet on
the private network, a backup older than a day and a half, a failed pipeline,
a failed update. Each is in `summary.json`
while it lasts and in `events.jsonl` when it starts and when it ends.

**Asking for a round now.** `berth refresh` rewrites the folder at once.

**Adding your own numbers.** Put an executable in `collectors/` on the
manager. Whatever JSON it prints lands in `status/custom/<its name>.json`
each round. Use it for what Berth cannot know: a queue's depth, a private
network's peers.

History older than `STATUS_HISTORY_DAYS` is deleted.

## The extension

`extension/` is a VS Code extension that shows the status folder: a Berth
icon in the side bar with every node, project, app and site, a status bar item
that says "all good" or how many problems there are, a page with charts for
each thing, views across everything (the network, what runs where, containers,
storage, backups, deployments, sites, events), and buttons that run `berth`
commands in a terminal. It reads the
status folder and never writes to it. Its own README says more.

Setup installs it into the code-server it runs, so a new server has it with no
extra step. Reload an open code-server window after an update to load the new
version.

For another VS Code that opens this folder, for example over SSH:

```sh
berth extension
```

builds `dist/berth.dashboard-<version>.vsix` and prints the command that
installs it. The package is built by Berth itself; the extension is plain
JavaScript with nothing to compile, so the server needs no Node. It needs no
`extension/` folder either: where a server's checkout leaves that out, the
package is built from Git.

## Adding a node

Another machine needs Docker, a network path to the manager, and SSH access to
it. On that machine:

```sh
scripts/join-swarm.sh <manager ssh target> <that machine's address>
```

The script fetches the join token from the manager and joins as a worker,
advertising the address you give it. It refuses to run on a machine that is
already in a swarm.

A worker only runs what the manager sends it. `berth` itself runs on the
manager.

Apps reach each other and Traefik over the `berth-proxy` overlay network. An
app with several services on different nodes gets its own overlay network; give
that network the link MTU as well:

```yaml
networks:
  default:
    driver_opts:
      com.docker.network.driver.mtu: "<SWARM_LINK_MTU_BYTES>"
```

## code-server

code-server is the interface to this tree and a core service: `berth status`
lists it, and `berth deploy`, `restart`, `stop`, `logs` and `backup` work on
it. It runs on the manager under systemd, not in a container, so its terminal
is the machine itself.

It has two addresses:

- `CODE_SERVER_DOMAIN`, through Traefik, limited to
  `CODE_SERVER_ALLOWED_RANGES`.
- `BERTH_NODE_ADDRESS:CODE_SERVER_PORT`, code-server itself with no Traefik in
  between. Use it when Traefik is down.

To change its address, port, password or version, edit `berth.env` and run
`./setup.sh`. Setup restarts code-server last, so a setup started from
code-server's own terminal ends at that step; reload the page afterwards.

## Contributing

Issues and pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md)
says how a change gets in, and [SECURITY.md](SECURITY.md) how to report a
vulnerability privately.

## License

Berth is licensed under the [Apache License 2.0](LICENSE).
Contributions are accepted under the same license.

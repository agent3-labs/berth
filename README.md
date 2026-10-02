# Berth

A deployment system that is a folder tree. Every app is a folder holding a
Compose file and an env file. The `berth` command ships those folders to a
Docker Swarm as stacks, each pinned to the node you choose. Traefik routes
domains to them, and code-server is the interface you work in.

This repository is generic: it holds no address, domain, password or app.
Everything specific to a machine lives in files that Git ignores.

## Setup

On a machine with Docker Engine and Python 3:

```sh
git clone <this repository> berth && cd berth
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
7. Puts the `berth` command in `~/.local/bin`.
8. Starts Traefik and code-server, restarting each only if its config changed.

What it does not do: install Docker, install a VPN such as Tailscale, or set
up DNS. Those need root or belong to another system, so do them first.

Two helpers cover the first two:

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
| `SWARM_LINK_MTU_BYTES` | MTU of the link between nodes: 1280 over Tailscale, 1500 on a plain network |
| `TRAEFIK_ACME_EMAIL` | Set it for HTTPS with Let's Encrypt. Empty means plain HTTP only |
| `CODE_SERVER_DOMAIN` | Domain that opens code-server through Traefik |
| `CODE_SERVER_ALLOWED_RANGES` | Address ranges allowed to use that domain |
| `CODE_SERVER_PASSWORD` | Login password for code-server |
| `CODE_SERVER_PORT` | Port code-server listens on |
| `CODE_SERVER_VERSION` | code-server release to install |

With HTTPS, Let's Encrypt checks each domain over port 80, so every domain must
resolve to the machine's public address. A domain that resolves to a private or
Tailscale address cannot get a certificate this way.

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
apps/<app>/<env>/    one app environment: docker-compose.yml + .env
backups/             archives made by `berth backup`
```

Setup rewrites the files in `core/` that come from a template, so change the
template or `berth.env` instead of those files. Files you add yourself, such as
extra routes in `core/traefik/routes/`, are left alone.

Your `apps/` folders are your own configuration. Keep them in a separate
private repository if you want history for them.

## Targets

Every folder under `core/` and every `apps/<app>/<env>/` folder is a target,
deployed as one swarm stack. `apps/shop-api/prod` becomes the stack
`shop-api-prod`; `core/traefik` becomes `berth-traefik`.

A core folder that holds `<name>.service` instead of a Compose file is a host
service: systemd runs it on this machine, outside the swarm. code-server is
one, so the interface you fix things from keeps working when the swarm or
Traefik is broken. The same `berth` commands work on it.

## Commands

| Command | What it does |
|---|---|
| `berth setup` | What `setup.sh` runs |
| `berth create <app> <env> --image <image> --domain <domain>` | Scaffolds `apps/<app>/<env>/` from `templates/apps/web/` |
| `berth deploy <app> <env>` | Ships the app and waits until it is running |
| `berth restart <app> <env>` | Restarts the app so it rereads files mounted into it |
| `berth stop <app> <env>` | Removes the app's stack and keeps its data |
| `berth status` | Shows every target, its state, its node and its domains |
| `berth logs <app> <env>` | Follows the app's logs |
| `berth backup <app> <env>` | Archives the app's config and volumes |

A core service takes one name instead of two: `berth deploy traefik`.

`berth` runs on a swarm manager, because only a manager can deploy stacks.

## Adding an app

```sh
berth create shop-api dev \
  --image registry.example.com/group/shop-api:dev \
  --domain api.dev.example.com --port 8000 --node <node hostname>
```

Then put the app's secrets in `apps/shop-api/dev/.env` and run
`berth deploy shop-api dev`.

- An image in a private registry needs `docker login <registry>` once on the
  manager. `berth deploy` passes that login on to the node that runs the app.
- `.env` files hold secrets and are never committed.
- A deploy fails loudly: if the app is not running within the timeout, or the
  swarm rolls the update back, `berth deploy` prints the task errors and exits
  with an error.

## Pinning

Every app is pinned to one node by a placement constraint in its Compose file:

```yaml
deploy:
  placement:
    constraints:
      - node.hostname == <node hostname>
```

- `berth create --node <node>` sets it. Without `--node` the app is pinned to
  the machine you run the command on.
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

`berth backup` copies the target's whole folder, `.env` included, and a
`tar.gz` of every volume into `backups/` on the manager, whichever node holds
the volume. The app is scaled to zero while its volumes are copied, then
started again, so a database is never archived mid-write. A service with a
volume must be pinned to a node, or the backup refuses to guess where its data
is.

## Adding a node

Only the manager needs this repository. Another machine needs Docker and a
network path to the manager:

```sh
docker swarm join-token worker        # on the manager: prints the join command
docker swarm join --token <token> --advertise-addr <that machine's address> <BERTH_NODE_ADDRESS>:2377
```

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

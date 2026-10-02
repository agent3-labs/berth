#!/bin/sh
# Joins this machine to a Berth swarm as a worker node.
#
# Usage: scripts/join-swarm.sh <manager ssh target> <this machine's address>
#
#   <manager ssh target>      how you ssh to the manager, for example root@203.0.113.10
#   <this machine's address>  the address other nodes reach this machine on, for
#                             example its Tailscale address (`tailscale ip -4`)
set -eu

if [ $# -ne 2 ]; then
  echo "usage: $0 <manager ssh target> <this machine's address>" >&2
  exit 1
fi

manager="$1"
address="$2"

if [ "$(docker info --format '{{.Swarm.LocalNodeState}}')" != "inactive" ]; then
  echo "join-swarm: this machine is already in a swarm." >&2
  echo "Leave it first with 'docker swarm leave --force', which removes every service it manages." >&2
  exit 1
fi

# The manager hands out the token and the address it listens on.
token="$(ssh "$manager" "docker swarm join-token --quiet worker")"
manager_address="$(ssh "$manager" "docker node inspect self --format '{{.ManagerStatus.Addr}}'")"

docker swarm join --token "$token" --advertise-addr "$address" "$manager_address"

echo "Joined the swarm at $manager_address as node '$(hostname)'."
echo "On the manager, pin an app here with: berth create <app> <env> ... --node $(hostname)"

#!/bin/sh
# Sends this machine's SSH public key to a server, so later logins need no password.
# Usage: scripts/send-ssh-key.sh <user@host>
set -eu

if [ $# -ne 1 ]; then
  echo "usage: $0 <user@host>" >&2
  exit 1
fi

target="$1"
key_file="$HOME/.ssh/id_ed25519"

if [ ! -f "$key_file.pub" ]; then
  echo "No SSH key yet, creating $key_file"
  mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh"
  ssh-keygen -t ed25519 -f "$key_file" -N "" -C "$(whoami)@$(hostname)"
fi

# Asks for the server's password one last time.
ssh-copy-id -i "$key_file.pub" "$target"

if ssh -o BatchMode=yes "$target" true; then
  echo "Done. '$target' now accepts this machine's key: ssh $target"
else
  echo "The key was sent, but logging in with it failed. Check that $target allows key logins." >&2
  exit 1
fi

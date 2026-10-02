#!/bin/sh
# Installs Tailscale, starts it now and at every boot, and connects this machine
# to your tailnet.
#
# Usage: sudo scripts/install-tailscale.sh
#
# By default it prints a login link and waits until you open it and approve the
# machine. Set TAILSCALE_AUTH_KEY to connect without a link.
set -eu

if [ "$(id -u)" -ne 0 ]; then
  echo "install-tailscale: run this as root, for example: sudo $0" >&2
  exit 1
fi

if command -v tailscale >/dev/null 2>&1; then
  echo "Tailscale is already installed ($(tailscale version | head -n 1))"
else
  installer="$(mktemp)"
  trap 'rm -f "$installer"' EXIT
  # Downloaded to a file first, so a failed download stops the script.
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL https://tailscale.com/install.sh -o "$installer"
  elif command -v wget >/dev/null 2>&1; then
    wget -qO "$installer" https://tailscale.com/install.sh
  else
    echo "install-tailscale: curl or wget is required to download Tailscale" >&2
    exit 1
  fi
  sh "$installer"
fi

systemctl enable --now tailscaled

if tailscale status >/dev/null 2>&1; then
  echo "This machine is already connected to a tailnet"
elif [ -n "${TAILSCALE_AUTH_KEY:-}" ]; then
  tailscale up --auth-key "$TAILSCALE_AUTH_KEY"
else
  tailscale up
fi

address="$(tailscale ip -4)"
echo
echo "Connected. This machine's Tailscale address is $address"
echo "For Berth, set these in berth.env:"
echo "  BERTH_NODE_ADDRESS=$address"
echo "  SWARM_LINK_MTU_BYTES=1280"

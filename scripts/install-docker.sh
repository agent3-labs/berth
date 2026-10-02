#!/bin/sh
# Installs Docker Engine with the Compose plugin, and starts it now and at
# every boot.
#
# Usage: sudo scripts/install-docker.sh
set -eu

if [ "$(id -u)" -ne 0 ]; then
  echo "install-docker: run this as root, for example: sudo $0" >&2
  exit 1
fi

if command -v docker >/dev/null 2>&1; then
  echo "Docker is already installed ($(docker --version))"
else
  installer="$(mktemp)"
  trap 'rm -f "$installer"' EXIT
  # Downloaded to a file first, so a failed download stops the script.
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL https://get.docker.com -o "$installer"
  elif command -v wget >/dev/null 2>&1; then
    wget -qO "$installer" https://get.docker.com
  else
    echo "install-docker: curl or wget is required to download Docker" >&2
    exit 1
  fi
  sh "$installer"
fi

systemctl enable --now docker

# When run through sudo, let the calling user use Docker without sudo.
if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
  usermod -aG docker "$SUDO_USER"
  echo "Added $SUDO_USER to the docker group. Log out and back in for it to take effect."
fi

echo
echo "Docker is ready: $(docker --version)"
echo "Compose plugin:  $(docker compose version)"

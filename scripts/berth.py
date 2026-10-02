#!/usr/bin/env python3
"""Berth: deploy apps that are folders of Compose files to a Docker Swarm.

`berth setup` prepares a machine from berth.env. After that, a target is one
folder in the tree, deployed as one swarm stack:

    berth deploy traefik          core/traefik             stack berth-traefik
    berth deploy shop prod api    projects/shop/prod/api   stack shop-api-prod
"""

import argparse
import concurrent.futures
import fcntl
import getpass
import hashlib
import hmac
import http.client
import http.server
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

# Worked out once, at start. `berth` on the PATH is a link to this file, and setup replaces that
# link, so resolving it later, in the moment the link is gone, yields the link's own path.
SCRIPT_FILE = Path(__file__).resolve()
ROOT = SCRIPT_FILE.parent.parent
CORE_DIR = ROOT / "core"
PROJECTS_DIR = ROOT / "projects"
APP_TEMPLATES_DIR = ROOT / "templates" / "apps"
CORE_TEMPLATES_DIR = ROOT / "templates" / "core"
BACKUPS_DIR = ROOT / "backups"
# Everything Berth knows about the system, as JSON files. See "The status folder" in the README.
STATUS_DIR = ROOT / "status"
# Programs of this machine's own whose JSON output joins the status folder.
COLLECTORS_DIR = ROOT / "collectors"
# The editor extension that shows the status folder, and where `berth extension` puts its package.
EXTENSION_DIR = ROOT / "extension"
DIST_DIR = ROOT / "dist"
# What of the extension's folder goes into its package. Tests and tooling stay out.
EXTENSION_PACKAGED_PATHS = ("package.json", "README.md", "src", "media")
# The repository's list of what a server's checkout leaves out.
SERVER_IGNORE_FILE = ".serverignore"
ROUTES_DIR = CORE_DIR / "traefik" / "routes"

# This machine's settings. The example file lists every name; all but these need a value.
CONFIG_FILE = ROOT / "berth.env"
CONFIG_EXAMPLE_FILE = ROOT / "berth.env.example"
OPTIONAL_CONFIG_NAMES = {"TRAEFIK_ACME_EMAIL", "GITLAB_USERNAME", "GITLAB_TOKEN"}

COMPOSE_FILE = "docker-compose.yml"
# An app that comes from a Git repository holds this file instead of a Compose file.
SOURCE_FILE = "source.env"
SOURCE_NAMES = ("REPO_URL", "REPO_BRANCH", "STACK_FILE")
REPO_DIR = "repo"
ENV_FILE = ".env"
PROXY_NETWORK = "berth-proxy"
HELPER_IMAGE = "alpine"
CODE_SERVER_INSTALLER_URL = "https://code-server.dev/install.sh"
# Traefik's static config comes in two variants; setup writes the one berth.env asks for.
TRAEFIK_STATIC_FILE = "traefik.yml"
TRAEFIK_STATIC_VARIANTS = {"http": "traefik.http.yml", "https": "traefik.https.yml"}
DEPLOY_TIMEOUT_SECONDS = 180
BACKUP_PORT = 9000

# How a service says, under deploy.labels in its stack file, what a backup does with its data.
# "live" copies its volumes while it runs, "none" leaves them out. With no label the app is
# stopped while its volumes are copied, which is the only safe choice for data Berth knows nothing about.
BACKUP_MODE_LABEL = "berth.backup"
BACKUP_MODES = ("live", "none")
# A command that writes the service's data to standard output, for a database that can be
# dumped while it runs. Its volumes are then left out: the dump is the backup.
BACKUP_DUMP_LABEL = "berth.backup.dump"
# A command that proves the dump at $BERTH_DUMP_FILE loads, by loading it somewhere scratch.
BACKUP_CHECK_LABEL = "berth.backup.check"
# A command that loads the dump at $BERTH_DUMP_FILE into the running service.
BACKUP_RESTORE_LABEL = "berth.backup.restore"
# Where a dump is mounted inside the containers that write, check and restore it.
DUMP_MOUNT_DIR = "/berth-dump"
# The folder inside a backup that holds its dumps.
DUMPS_DIR = "dumps"
# Written last into a backup's folder. A folder without it is a backup that did not finish.
BACKUP_OK_FILE = "backup.ok"
BACKUP_TIMESTAMP_FORMAT = "%Y%m%d-%H%M%S"
BACKUP_HELPER_TIMEOUT_SECONDS = 3600
BACKUP_CHECK_TIMEOUT_SECONDS = 900
# `berth update` records how it went here, for the hook that started it to report.
UPDATE_STATUS_FILE = ROOT / "status" / "update.json"
# Where that was kept before it moved into the status folder. Read once more, then removed.
EARLIER_UPDATE_STATUS_FILE = ROOT / ".update-status.json"
# The systemd unit a hook-started update runs in. Its own unit, so the update can restart the hook server.
UPDATE_UNIT = "berth-update"
# What the update hook's token is made from. An app's is made from three names, so the two cannot collide.
UPDATE_HOOK_NAMES = ["update"]
UPDATE_DETAIL_LINE_COUNT = 40

# The shape of the status files. It goes up when a reader written for the old shape would misread the new.
STATUS_SCHEMA = 1
SUMMARY_FILE = "summary.json"
NETWORK_FILE = "network.json"
EVENTS_FILE = "events.jsonl"
HISTORY_DIR = "history"
CUSTOM_DIR = "custom"
# The reports the node agents post, kept as they arrive. Readers use nodes/ instead.
AGENT_REPORTS_DIR = ".reports"
DOCKER_SOCKET = "/var/run/docker.sock"
# What the node agents' token is made from, the way each hook's is.
STATUS_HOOK_NAMES = ["status"]
STATUS_REPORT_BYTES_MAX = 2 * 1024 * 1024
# How Berth names itself when it asks a domain for its front page.
STATUS_USER_AGENT = "berth-status"
STATUS_REQUEST_TIMEOUT_SECONDS = 10
STATUS_RETRY_SECONDS = 10
# A node whose agent has missed this many rounds is treated as not reporting.
STATUS_STALE_INTERVAL_COUNT = 4
HISTORY_SAMPLE_SECONDS = 60
PIPELINE_REFRESH_SECONDS = 120
COLLECTOR_TIMEOUT_SECONDS = 15
EVENT_COUNT_MAX = 5000
EVENT_COUNT_KEPT = 4000
# When a number becomes a problem worth showing.
DISK_PROBLEM_PERCENT = 90
MEMORY_PROBLEM_PERCENT = 95
CERTIFICATE_WARNING_DAYS = 14
RECENT_FAILURE_SECONDS = 3600
RECENT_FAILURE_COUNT_PROBLEM = 3
# A machine of the private network that has said nothing for this long is worth a warning.
# A healthy one renews its session about every two minutes.
NETWORK_QUIET_SECONDS = 300
# A day and a half: one missed nightly run is a warning by the next afternoon.
BACKUP_STALE_SECONDS = 36 * 3600
BACKUPS_TARGET_LABEL = "backups"
NODE_NAME_PATTERN_TEXT = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$"
VSIX_CONTENT_TYPES = {
    ".json": "application/json", ".js": "application/javascript", ".css": "text/css", ".svg": "image/svg+xml",
    ".md": "text/markdown", ".vsixmanifest": "text/xml",
}

POLL_INTERVAL_SECONDS = 2
# A deploy counts as converged once every poll in a row agrees, so a crash loop is not a success.
STABLE_POLL_COUNT = 3
TASK_STOP_TIMEOUT_SECONDS = 60
BACKUP_CONNECT_ATTEMPT_COUNT = 60

NAME_PATTERN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
PLACEHOLDER_PATTERN = re.compile(r"\{\{(\w+)\}\}")
CLOCK_TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
NODE_NAME_PATTERN = re.compile(NODE_NAME_PATTERN_TEXT)
HOST_RULE_PATTERN = re.compile(r"Host\(`([^`]+)`\)")
PINNED_NODE_PATTERN = re.compile(r"^node\.hostname\s*==\s*(\S+)$")
MANAGER_ROLE_PATTERN = re.compile(r"^node\.role\s*==\s*manager$")
FAILED_UPDATE_STATES = {"paused", "rollback_started", "rollback_paused", "rollback_completed"}


class BerthError(Exception):
    """A failure the user can act on, printed without a traceback."""


@dataclass(frozen=True)
class Target:
    label: str
    folder: Path
    stack_name: str
    # Set for a host service: a core folder holding <name>.service, run by systemd on this
    # machine instead of the swarm. code-server is one, so it keeps working if the swarm breaks.
    unit_file: Path | None = None
    # Set for an app: the private overlay network shared by every app of its project environment.
    network_name: str | None = None


def run_docker(*args: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    result = subprocess.run(["docker", *args], cwd=cwd, env=env)
    if result.returncode != 0:
        raise BerthError(f"docker {' '.join(args[:2])} failed")


def read_docker(*args: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(["docker", *args], cwd=cwd, env=env, capture_output=True, text=True)
    if result.returncode != 0:
        raise BerthError(result.stderr.strip() or f"docker {' '.join(args[:2])} failed")
    return result.stdout


def read_json_lines(output: str) -> list[dict]:
    return [json.loads(line) for line in output.splitlines() if line.startswith("{")]


def read_env_file(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            name, value = line.split("=", 1)
            values[name.strip()] = value.strip()
    return values


def load_config() -> dict[str, str]:
    """berth.env, with a value for every name the example file lists.

    A name that berth.env leaves out takes the example file's value, which is only set for
    values that suit every machine, such as a port.
    """
    if not CONFIG_FILE.is_file():
        shutil.copy(CONFIG_EXAMPLE_FILE, CONFIG_FILE)
        CONFIG_FILE.chmod(0o600)
        raise BerthError(
            f"created {CONFIG_FILE.name} from {CONFIG_EXAMPLE_FILE.name}. Fill in its values, then run ./setup.sh again"
        )
    config = read_env_file(CONFIG_EXAMPLE_FILE) | read_env_file(CONFIG_FILE)
    empty_names = sorted(name for name, value in config.items() if not value and name not in OPTIONAL_CONFIG_NAMES)
    if empty_names:
        raise BerthError(f"{CONFIG_FILE.name} has no value for: {', '.join(empty_names)}")
    if bool(config["GITLAB_USERNAME"]) != bool(config["GITLAB_TOKEN"]):
        raise BerthError(f"{CONFIG_FILE.name} must set both GITLAB_USERNAME and GITLAB_TOKEN, or neither")
    if not CLOCK_TIME_PATTERN.match(config["BACKUP_TIME_UTC"]):
        raise BerthError(f"{CONFIG_FILE.name}: BACKUP_TIME_UTC must be a time such as 03:00")
    for name in ("BACKUP_KEEP_DAYS", "BACKUP_KEEP_WEEKS", "STATUS_INTERVAL_SECONDS", "STATUS_HISTORY_DAYS"):
        if not config[name].isdigit() or int(config[name]) < 1:
            raise BerthError(f"{CONFIG_FILE.name}: {name} must be a whole number of at least 1")
    return config


class TemplateValues(dict):
    """Values for a template, plus a fresh secret for every placeholder that asks for one.

    {{password}} and {{password_<anything>}} each get their own random password, and
    {{hex32}} and {{hex32_<anything>}} each get 32 random hex characters.
    """

    def get(self, name, default=None):
        if name not in self and (name == "password" or name.startswith("password_")):
            self[name] = secrets.token_urlsafe(24)
        if name not in self and (name == "hex32" or name.startswith("hex32_")):
            self[name] = secrets.token_hex(16)
        return super().get(name, default)


def render_template(template_dir: Path, values: dict[str, str | None]) -> tuple[dict[Path, str], set[str]]:
    """Every file under the template with its {{placeholders}} filled, and the names that had no value."""
    missing: set[str] = set()

    def fill_placeholder(match: re.Match) -> str:
        value = values.get(match.group(1))
        if value is None:
            missing.add(match.group(1))
            return match.group(0)
        return value

    rendered = {
        source.relative_to(template_dir): PLACEHOLDER_PATTERN.sub(fill_placeholder, source.read_text())
        for source in sorted(template_dir.rglob("*"))
        if source.is_file()
    }
    return rendered, missing


def validate_name(name: str) -> None:
    if not NAME_PATTERN.match(name):
        raise BerthError(f"'{name}' is not a valid name: use lowercase words joined by dashes")


def build_target(folder: Path) -> Target:
    parts = folder.relative_to(ROOT).parts
    if parts[0] == CORE_DIR.name:
        # A timer comes first: a folder holding <name>.timer runs <name>.service on a schedule,
        # and it is the timer that is on or off.
        unit_files = [folder / f"{parts[1]}.timer", folder / f"{parts[1]}.service"]
        return Target(
            label=parts[1],
            folder=folder,
            stack_name=f"berth-{parts[1]}",
            unit_file=next((unit_file for unit_file in unit_files if unit_file.is_file()), None),
        )
    # The folder is projects/<project>/<env>/<app>; the stack is named <project>-<app>-<env>.
    project, env, app = parts[1], parts[2], parts[3]
    return Target(
        label=f"{project} {env} {app}",
        folder=folder,
        stack_name=f"{project}-{app}-{env}",
        network_name=f"{project}-{env}",
    )


def is_stack_folder(folder: Path) -> bool:
    return (folder / COMPOSE_FILE).is_file() or (folder / SOURCE_FILE).is_file()


def read_source(target: Target) -> dict[str, str] | None:
    """Where a repository app comes from. None for an app with its own Compose file."""
    source_file = target.folder / SOURCE_FILE
    if not source_file.is_file():
        return None
    source = read_env_file(source_file)
    empty_names = [name for name in SOURCE_NAMES if not source.get(name)]
    if empty_names:
        raise BerthError(f"{source_file.relative_to(ROOT)} has no value for: {', '.join(empty_names)}")
    return source


def find_stack_file(target: Target) -> Path:
    source = read_source(target)
    if source is None:
        return target.folder / COMPOSE_FILE
    repo_dir = (target.folder / REPO_DIR).resolve()
    stack_file = (repo_dir / source["STACK_FILE"]).resolve()
    if repo_dir not in stack_file.parents:
        raise BerthError(f"STACK_FILE must be a path inside the repository, not {source['STACK_FILE']}")
    return stack_file


def build_stack_env(target: Target) -> dict[str, str]:
    """The environment for Docker commands, so a stack file can use ${NAME}.

    It holds every value in the app's .env, plus BERTH_* names that describe the app.
    """
    env_file = target.folder / ENV_FILE
    stack_env = os.environ | (read_env_file(env_file) if env_file.is_file() else {})
    if target.network_name:
        project, env, app = target.label.split()
        stack_env |= {
            "BERTH_PROJECT": project,
            "BERTH_ENV": env,
            "BERTH_APP": app,
            "BERTH_STACK": target.stack_name,
            "BERTH_NETWORK": target.network_name,
            # For overlay networks a stack file defines itself.
            "BERTH_LINK_MTU_BYTES": load_config()["SWARM_LINK_MTU_BYTES"],
        }
    return stack_env


def build_git_command(config: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    """The `git` command and environment that carry the GitLab token."""
    command = ["git"]
    # Fail on a missing credential instead of waiting at a prompt nobody will see.
    env = os.environ | {"GIT_TERMINAL_PROMPT": "0"}
    if config["GITLAB_TOKEN"]:
        # The token is handed to Git through the environment, for the GitLab host only, and is never
        # written to the repository's config or shown in a command line.
        scope = f"credential.https://{config['GITLAB_HOST']}.helper"
        helper = '!f() { echo "username=$BERTH_GIT_USERNAME"; echo "password=$BERTH_GIT_TOKEN"; }; f'
        command += ["-c", f"{scope}=", "-c", f"{scope}={helper}"]
        env |= {"BERTH_GIT_USERNAME": config["GITLAB_USERNAME"], "BERTH_GIT_TOKEN": config["GITLAB_TOKEN"]}
    return command, env


def run_git(config: dict[str, str], *args: str, cwd: Path | None = None) -> str:
    command, env = build_git_command(config)
    result = subprocess.run([*command, *args], cwd=cwd, env=env, capture_output=True, text=True)
    if result.returncode != 0:
        raise BerthError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def sync_repo(target: Target, source: dict[str, str]) -> None:
    """Make the app's checkout match the tip of its branch, discarding anything else in it."""
    config = load_config()
    repo_dir = target.folder / REPO_DIR
    url, branch = source["REPO_URL"], source["REPO_BRANCH"]
    if not (repo_dir / ".git").is_dir():
        run_git(config, "clone", "--depth", "1", "--branch", branch, url, str(repo_dir))
    else:
        run_git(config, "remote", "set-url", "origin", url, cwd=repo_dir)
        run_git(config, "fetch", "--depth", "1", "origin", branch, cwd=repo_dir)
        run_git(config, "checkout", "--force", "-B", branch, "FETCH_HEAD", cwd=repo_dir)
    commit = run_git(config, "log", "-1", "--format=%h %s", cwd=repo_dir)
    print(f"Pulled {branch} at {commit}")

    stack_file = find_stack_file(target)
    if not stack_file.is_file():
        raise BerthError(f"branch {branch} of {url} has no {source['STACK_FILE']}")
    # The app's secrets live outside the repository; a stack file reaches them as `env_file: .env`.
    env_file = target.folder / ENV_FILE
    if env_file.is_file():
        placed_env_file = stack_file.parent / ENV_FILE
        shutil.copy2(env_file, placed_env_file)
        placed_env_file.chmod(0o600)


def resolve_target(names: list[str]) -> Target:
    for name in names:
        validate_name(name)
    if len(names) == 1:
        folder = CORE_DIR / names[0]
    elif len(names) == 3:
        folder = PROJECTS_DIR / names[0] / names[1] / names[2]
    else:
        raise BerthError("a target is '<core-service>' or '<project> <env> <app>'")
    target = build_target(folder)
    if target.unit_file is None and not is_stack_folder(folder):
        raise BerthError(f"nothing to deploy in {folder.relative_to(ROOT)}: no {COMPOSE_FILE}, {SOURCE_FILE} or systemd unit")
    return target


def list_targets() -> list[Target]:
    core_targets = [build_target(folder) for folder in sorted(CORE_DIR.glob("*")) if folder.is_dir()]
    app_folders = sorted(folder for folder in PROJECTS_DIR.glob("*/*/*") if is_stack_folder(folder))
    return [target for target in core_targets if target.unit_file or is_stack_folder(target.folder)] + [
        build_target(folder) for folder in app_folders
    ]


def require_manager() -> None:
    if read_docker("info", "--format", "{{.Swarm.ControlAvailable}}").strip() != "true":
        raise BerthError(
            "this machine is not a swarm manager. Berth runs on a manager node; "
            "start a swarm with: docker swarm init --advertise-addr <this machine's address>"
        )


def read_node_names() -> list[str]:
    return sorted(read_docker("node", "ls", "--format", "{{.Hostname}}").split())


def ensure_overlay_network(network_name: str) -> None:
    inspected = subprocess.run(
        ["docker", "network", "inspect", network_name, "--format", "{{.Scope}}"],
        capture_output=True, text=True,
    )
    if inspected.returncode == 0:
        if inspected.stdout.strip() != "swarm":
            raise BerthError(f"network {network_name} exists but is not a swarm overlay; remove it and retry")
        return
    read_docker(
        "network", "create", "--driver", "overlay", "--attachable",
        # Docker takes the 50-byte overlay header off the link MTU itself.
        "--opt", f"com.docker.network.driver.mtu={load_config()['SWARM_LINK_MTU_BYTES']}", network_name,
    )


def ensure_target_networks(target: Target) -> None:
    ensure_overlay_network(PROXY_NETWORK)
    if target.network_name:
        ensure_overlay_network(target.network_name)


def read_stack_config(target: Target) -> dict:
    """The Compose file as Docker resolves it, with full volume names."""
    stack_file = find_stack_file(target)
    if not stack_file.is_file():
        raise BerthError(f"{target.label} has no stack file yet. Deploy it first: berth deploy {target.label}")
    output = read_docker(
        "compose", "--project-name", target.stack_name, "--file", stack_file.name, "config", "--format", "json",
        cwd=stack_file.parent, env=build_stack_env(target),
    )
    return json.loads(output)


def read_services(stack_name: str) -> list[dict]:
    listed = subprocess.run(
        ["docker", "stack", "services", "--quiet", stack_name], capture_output=True, text=True
    )
    service_ids = listed.stdout.split()
    if listed.returncode != 0 or not service_ids:
        return []
    return json.loads(read_docker("service", "inspect", *service_ids))


def read_tasks(stack_name: str, *filters: str) -> list[dict]:
    filter_args = [arg for task_filter in filters for arg in ("--filter", task_filter)]
    listed = subprocess.run(
        ["docker", "stack", "ps", stack_name, "--no-trunc", "--format", "json", *filter_args],
        capture_output=True, text=True,
    )
    return read_json_lines(listed.stdout)


def read_running_tasks(stack_name: str) -> list[dict]:
    tasks = read_tasks(stack_name, "desired-state=running")
    return [task for task in tasks if task["CurrentState"].startswith("Running")]


def count_running_tasks(tasks: list[dict], service_name: str) -> int:
    # A task is named <service>.<slot>, or <service>.<node id> for a global service.
    return sum(1 for task in tasks if task["Name"].rsplit(".", 1)[0] == service_name)


def read_desired_replica_count(service: dict) -> int | None:
    """None for a global service, which runs one task on every matching node."""
    replicated = service["Spec"]["Mode"].get("Replicated")
    return replicated["Replicas"] if replicated else None


def read_domains(target: Target) -> list[str]:
    # A host service has no Compose file; its domain, if it has one, is a route file named after it.
    rules_file = ROUTES_DIR / f"{target.label}.yml" if target.unit_file else find_stack_file(target)
    if not rules_file.is_file():
        return []
    # A stack file may name its domain as ${NAME}, ${NAME:-default} or ${NAME:?message}, filled from the app's .env.
    values = build_stack_env(target)

    def fill_variable(match: re.Match) -> str:
        name, operator, fallback = match.groups()
        if values.get(name):
            return values[name]
        return fallback if operator in (":-", "-") else match.group(0)

    rules_text = re.sub(r"\$\{(\w+)(?:(:?[-?])([^}]*))?\}", fill_variable, rules_file.read_text())
    return sorted(set(HOST_RULE_PATTERN.findall(rules_text)))


def run_systemctl(*args: str) -> None:
    result = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise BerthError(result.stderr.strip() or f"systemctl {args[0]} failed")


def read_unit_state(target: Target) -> str:
    result = subprocess.run(
        ["systemctl", "--user", "is-active", target.unit_file.name], capture_output=True, text=True
    )
    state = result.stdout.strip()
    return {"active": "running", "inactive": "stopped"}.get(state, state)


def read_unit_start_timestamp(target: Target) -> float | None:
    """When the unit last started, in seconds since the epoch. None if it is not running."""
    shown = subprocess.run(
        [
            "systemctl", "--user", "show", target.unit_file.name,
            "--property", "ActiveEnterTimestamp", "--value", "--timestamp=unix",
        ],
        capture_output=True, text=True,
    ).stdout.strip()
    return float(shown.removeprefix("@")) if shown.startswith("@") else None


def wait_until_unit_running(target: Target, timeout_seconds: int) -> None:
    deadline = time.monotonic() + timeout_seconds
    stable_poll_count = 0
    while time.monotonic() < deadline:
        stable_poll_count = stable_poll_count + 1 if read_unit_state(target) == "running" else 0
        if stable_poll_count >= STABLE_POLL_COUNT:
            return
        time.sleep(POLL_INTERVAL_SECONDS)
    recent_log = subprocess.run(
        ["journalctl", "--user", "--unit", target.unit_file.name, "--lines", "10", "--no-pager"],
        capture_output=True, text=True,
    ).stdout
    raise BerthError(f"{target.label} did not come up within {timeout_seconds}s:\n{recent_log}")


def read_timed_service_file(target: Target) -> Path | None:
    """The service a timer target runs, or None for a target that is itself a service."""
    return target.unit_file.with_suffix(".service") if target.unit_file.suffix == ".timer" else None


def deploy_unit(target: Target, timeout_seconds: int) -> None:
    timed_service_file = read_timed_service_file(target)
    if timed_service_file:
        # systemd has to know the service a timer runs, without starting it at boot itself.
        run_systemctl("link", "--force", str(timed_service_file))
    # Enabling by path links the unit from the tree into systemd and starts it at boot.
    run_systemctl("enable", str(target.unit_file))
    run_systemctl("daemon-reload")
    run_systemctl("restart", target.unit_file.name)
    print(f"Waiting for {target.label} to come up...")
    wait_until_unit_running(target, timeout_seconds)
    print(f"Deployed {target.label} on {os.uname().nodename}")


def restart_unit(target: Target, timeout_seconds: int) -> None:
    if read_unit_state(target) == "stopped":
        raise BerthError(f"{target.label} is stopped. Start it with: berth deploy {target.label}")
    run_systemctl("restart", target.unit_file.name)
    print(f"Waiting for {target.label} to come up...")
    wait_until_unit_running(target, timeout_seconds)
    print(f"Restarted {target.label}")


def stop_unit(target: Target) -> None:
    if read_unit_state(target) == "stopped":
        print(f"{target.label} is already stopped")
        return
    # Disabling as well keeps it stopped across a reboot, like a removed stack.
    run_systemctl("disable", "--now", target.unit_file.name)


def follow_unit_logs(target: Target, tail: int) -> None:
    # A timer says little. What it runs is where the output is.
    logged_unit_file = read_timed_service_file(target) or target.unit_file
    try:
        subprocess.run(
            ["journalctl", "--user", "--unit", logged_unit_file.name, "--follow", "--lines", str(tail)]
        )
    except KeyboardInterrupt:
        pass


def read_backups_dir(target: Target) -> Path:
    return BACKUPS_DIR / target.folder.relative_to(ROOT)


def list_finished_backups(target: Target) -> list[Path]:
    """The target's backups that ran to the end, newest first."""
    folders = [folder for folder in read_backups_dir(target).glob("*") if (folder / BACKUP_OK_FILE).is_file()]
    return sorted(folders, key=lambda folder: folder.name, reverse=True)


def read_backup_time(backup: Path) -> datetime:
    return datetime.strptime(backup.name, BACKUP_TIMESTAMP_FORMAT).replace(tzinfo=timezone.utc)


def create_backup_folder(target: Target) -> Path:
    """A new timestamped folder holding a copy of every file in the target's folder."""
    # In UTC, like the schedule, so a folder's name says when it was made on any machine.
    timestamp = datetime.now(timezone.utc).strftime(BACKUP_TIMESTAMP_FORMAT)
    destination = read_backups_dir(target) / timestamp
    # A repository checkout is not config; Git already has it.
    shutil.copytree(target.folder, destination, ignore=shutil.ignore_patterns(REPO_DIR))
    destination.chmod(0o700)
    return destination


def create_app(project: str, env: str, app: str, template: str, values: dict[str, str | None]) -> None:
    for name in (project, env, app):
        validate_name(name)
    template_dir = APP_TEMPLATES_DIR / template
    if not template_dir.is_dir():
        available = ", ".join(sorted(path.name for path in APP_TEMPLATES_DIR.iterdir() if path.is_dir()))
        raise BerthError(f"no template '{template}'. Available: {available}")
    folder = PROJECTS_DIR / project / env / app
    if folder.exists():
        raise BerthError(f"{folder.relative_to(ROOT)} already exists")
    new_target = build_target(folder)
    stack_name = new_target.stack_name
    if new_target.network_name == PROXY_NETWORK:
        raise BerthError(f"project '{project}' with environment '{env}' would reuse the network name {PROXY_NETWORK}")
    # Names joined by dashes can collide: project "shop-api" with app "v2" and project "shop" with app "api-v2".
    for target in list_targets():
        if target.stack_name == stack_name:
            raise BerthError(f"'{target.label}' already uses the stack name {stack_name}; pick another name")

    require_manager()
    node_names = read_node_names()
    if values["node"] is None:
        values["node"] = read_docker("info", "--format", "{{.Name}}").strip()
    elif values["node"] not in node_names:
        raise BerthError(f"no node '{values['node']}' in the swarm. Nodes: {', '.join(node_names)}")

    # Render everything before writing, so a missing value leaves no half-made folder.
    rendered, missing = render_template(
        template_dir,
        TemplateValues(
            **values, project=project, env=env, app=app, stack=stack_name, network=new_target.network_name
        ),
    )
    if missing:
        flags = ", ".join(f"--{name.replace('_', '-')}" for name in sorted(missing))
        raise BerthError(f"template '{template}' needs {flags}")

    for relative_path, text in rendered.items():
        destination = folder / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text)
        if destination.name == ENV_FILE:
            destination.chmod(0o600)

    target = build_target(folder)
    source = read_source(target)
    if source is None:
        print(
            f"Created {folder.relative_to(ROOT)}, pinned to node {values['node']}. "
            f"Edit it, then run: berth deploy {project} {env} {app}"
        )
        return
    # Clone now, so a wrong URL, branch or stack file path fails here and leaves nothing behind.
    try:
        sync_repo(target, source)
    except BerthError:
        shutil.rmtree(folder)
        # Drop the project and environment folders too if this app was their first.
        for parent in (folder.parent, folder.parent.parent):
            if not any(parent.iterdir()):
                parent.rmdir()
        raise
    print(
        f"Created {folder.relative_to(ROOT)} from {source['REPO_URL']}. "
        f"Put its secrets in {ENV_FILE}, then run: berth deploy {project} {env} {app}"
    )


def describe_task_errors(stack_name: str) -> str:
    errors = [f"  {task['Name']}: {task['Error']}" for task in read_tasks(stack_name) if task.get("Error")]
    distinct_errors = list(dict.fromkeys(errors))
    return "\n".join(distinct_errors[:5]) or "  no task errors reported"


def wait_until_converged(target: Target, earlier_update_starts: dict[str, str], timeout_seconds: int) -> None:
    deadline = time.monotonic() + timeout_seconds
    stable_poll_count = 0
    while time.monotonic() < deadline:
        services = read_services(target.stack_name)
        running_tasks = read_running_tasks(target.stack_name)
        is_converged = bool(services)
        for service in services:
            service_name = service["Spec"]["Name"]
            update_status = service.get("UpdateStatus") or {}
            is_new_update = update_status.get("StartedAt") != earlier_update_starts.get(service_name)
            if is_new_update and update_status.get("State") in FAILED_UPDATE_STATES:
                raise BerthError(
                    f"{service_name} failed to update ({update_status['State']}): "
                    f"{update_status.get('Message', '')}\n{describe_task_errors(target.stack_name)}"
                )
            running_count = count_running_tasks(running_tasks, service_name)
            desired_count = read_desired_replica_count(service)
            has_all_tasks = running_count >= 1 if desired_count is None else running_count == desired_count
            if update_status.get("State") == "updating" or not has_all_tasks:
                is_converged = False
        stable_poll_count = stable_poll_count + 1 if is_converged else 0
        if stable_poll_count >= STABLE_POLL_COUNT:
            return
        time.sleep(POLL_INTERVAL_SECONDS)
    raise BerthError(
        f"{target.label} did not come up within {timeout_seconds}s:\n"
        f"{describe_task_errors(target.stack_name)}\n"
        f"See: berth logs {target.label}"
    )


def read_update_starts(stack_name: str) -> dict[str, str | None]:
    """When each service's last update began, to tell a new failed update from an old one."""
    return {
        service["Spec"]["Name"]: (service.get("UpdateStatus") or {}).get("StartedAt")
        for service in read_services(stack_name)
    }


def deploy_target(target: Target, timeout_seconds: int) -> None:
    if target.unit_file:
        deploy_unit(target, timeout_seconds)
        return
    require_manager()
    ensure_target_networks(target)
    source = read_source(target)
    if source:
        sync_repo(target, source)
    stack_file = find_stack_file(target)
    stack_env = build_stack_env(target)
    config = read_stack_config(target)
    # An image built here exists on this node only; other nodes need a registry image.
    if any("build" in service for service in config["services"].values()):
        run_docker(
            "compose", "--project-name", target.stack_name, "--file", stack_file.name, "build",
            cwd=stack_file.parent, env=stack_env,
        )

    earlier_update_starts = read_update_starts(target.stack_name)
    run_docker(
        "stack", "deploy", "--compose-file", stack_file.name, "--with-registry-auth", "--prune",
        "--detach=true", target.stack_name, cwd=stack_file.parent, env=stack_env,
    )
    print(f"Waiting for {target.label} to come up...")
    wait_until_converged(target, earlier_update_starts, timeout_seconds)
    node_names = sorted({task["Node"] for task in read_running_tasks(target.stack_name)})
    print(f"Deployed {target.label} on {', '.join(node_names)}")


def restart_target(target: Target, timeout_seconds: int) -> None:
    if target.unit_file:
        restart_unit(target, timeout_seconds)
        return
    require_manager()
    earlier_update_starts = read_update_starts(target.stack_name)
    if not earlier_update_starts:
        raise BerthError(f"{target.label} is stopped. Start it with: berth deploy {target.label}")
    for service_name in earlier_update_starts:
        read_docker("service", "update", "--force", "--detach", service_name)
    print(f"Waiting for {target.label} to come up...")
    wait_until_converged(target, earlier_update_starts, timeout_seconds)
    print(f"Restarted {target.label}")


def stop_target(target: Target) -> None:
    if target.unit_file:
        stop_unit(target)
        return
    require_manager()
    if not read_services(target.stack_name):
        print(f"{target.label} is already stopped")
        return
    run_docker("stack", "rm", target.stack_name)


def describe_age(moment: datetime) -> str:
    seconds = int((datetime.now(timezone.utc) - moment).total_seconds())
    if seconds < 3600:
        return f"{max(seconds, 0) // 60}m ago"
    if seconds < 2 * 86400:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


def describe_last_backup(target: Target) -> str:
    finished = list_finished_backups(target)
    return describe_age(read_backup_time(finished[0])) if finished else "never"


def show_status() -> None:
    require_manager()
    rows = [("TARGET", "STATE", "NODE", "BACKUP", "DOMAINS")]
    for target in list_targets():
        if target.unit_file:
            state = read_unit_state(target)
            node_names = os.uname().nodename if state == "running" else "-"
        else:
            services = read_services(target.stack_name)
            running_tasks = read_running_tasks(target.stack_name)
            if not services:
                state = "stopped"
            else:
                desired_count = sum(read_desired_replica_count(service) or 1 for service in services)
                is_complete = len(running_tasks) >= desired_count
                state = "running" if is_complete else f"degraded ({len(running_tasks)}/{desired_count})"
            node_names = ", ".join(sorted({task["Node"] for task in running_tasks})) or "-"
        rows.append((target.label, state, node_names, describe_last_backup(target), ", ".join(read_domains(target)) or "-"))
    if len(rows) == 1:
        print("No targets yet. Create one with: berth create <project> <env> <app> --image <image> --domain <domain>")
        return
    widths = [max(len(row[column]) for row in rows) for column in range(4)]
    for label, state, node_names, last_backup, domains in rows:
        print(f"{label:<{widths[0]}}  {state:<{widths[1]}}  {node_names:<{widths[2]}}  {last_backup:<{widths[3]}}  {domains}")


def follow_logs(target: Target, tail: int) -> None:
    if target.unit_file:
        follow_unit_logs(target, tail)
        return
    require_manager()
    service_names = [service["Spec"]["Name"] for service in read_services(target.stack_name)]
    if not service_names:
        raise BerthError(f"{target.label} is stopped, so it has no logs to follow")
    followers = [
        subprocess.Popen(["docker", "service", "logs", "--follow", "--tail", str(tail), service_name])
        for service_name in service_names
    ]
    try:
        for follower in followers:
            follower.wait()
    except KeyboardInterrupt:
        pass


def read_pinned_node(service_config: dict) -> str | None:
    constraints = service_config.get("deploy", {}).get("placement", {}).get("constraints", [])
    for constraint in constraints:
        match = PINNED_NODE_PATTERN.match(constraint.strip())
        if match:
            return match.group(1)
    return None


@dataclass(frozen=True)
class ServiceBackup:
    """What a backup does with one service of a stack."""

    service_name: str
    # "dump": run its dump command. "live": copy its volumes while it runs.
    # "stopped": stop the app, then copy its volumes. "none": leave its data out.
    mode: str
    node_name: str | None
    image: str
    environment: dict[str, str]
    network_names: tuple[str, ...]
    volume_names: tuple[str, ...]
    dump_command: str | None = None
    check_command: str | None = None
    restore_command: str | None = None

    @property
    def dump_file_name(self) -> str:
        return f"{self.service_name}.dump"


def unescape_dollars(value: str) -> str:
    """`docker compose config` writes a literal dollar sign back as two."""
    return value.replace("$$", "$")


def read_data_node(service_config: dict) -> str | None:
    """The one node a service's data can be on, or None when that cannot be told.

    Pinned by hostname is the plain case. A service held to the managers of a swarm that has
    one manager is on that manager just as surely, which is how Traefik is placed.
    """
    pinned_node = read_pinned_node(service_config)
    if pinned_node:
        return pinned_node
    constraints = service_config.get("deploy", {}).get("placement", {}).get("constraints", [])
    if any(MANAGER_ROLE_PATTERN.match(constraint.strip()) for constraint in constraints):
        manager_names = read_docker("node", "ls", "--filter", "role=manager", "--format", "{{.Hostname}}").split()
        if len(manager_names) == 1:
            return manager_names[0]
    return None


def plan_service_backups(config: dict) -> list[ServiceBackup]:
    """One plan for every service that holds data, read from the labels in its stack file."""
    plans = []
    for service_name, service_config in config["services"].items():
        labels = {
            name: unescape_dollars(str(value))
            for name, value in (service_config.get("deploy", {}).get("labels") or {}).items()
        }
        volume_names = tuple(
            config["volumes"][mount["source"]]["name"]
            for mount in service_config.get("volumes", [])
            if mount["type"] == "volume"
        )
        dump_command = labels.get(BACKUP_DUMP_LABEL)
        mode_label = labels.get(BACKUP_MODE_LABEL)
        if mode_label is not None and mode_label not in BACKUP_MODES:
            raise BerthError(
                f"service {service_name}: {BACKUP_MODE_LABEL} must be one of {', '.join(BACKUP_MODES)}, not '{mode_label}'"
            )
        if dump_command and mode_label:
            raise BerthError(f"service {service_name} sets both {BACKUP_DUMP_LABEL} and {BACKUP_MODE_LABEL}. Keep one")
        if dump_command:
            mode = "dump"
        elif mode_label:
            mode = mode_label
        elif volume_names:
            mode = "stopped"
        else:
            continue

        node_name = None if mode == "none" else read_data_node(service_config)
        if mode != "none" and node_name is None:
            raise BerthError(
                f"service {service_name} holds data but is not pinned to a node, so its data could be anywhere. "
                "Add a 'node.hostname == <node>' placement constraint"
            )
        plans.append(
            ServiceBackup(
                service_name=service_name,
                mode=mode,
                node_name=node_name,
                image=service_config["image"],
                environment={
                    name: unescape_dollars(value)
                    for name, value in (service_config.get("environment") or {}).items()
                    if value is not None
                },
                network_names=tuple(config["networks"][key]["name"] for key in service_config.get("networks") or {}),
                volume_names=volume_names,
                dump_command=dump_command,
                check_command=labels.get(BACKUP_CHECK_LABEL),
                restore_command=labels.get(BACKUP_RESTORE_LABEL),
            )
        )
    return plans


def plan_volume_archives(plans: list[ServiceBackup]) -> list[tuple[str, str]]:
    """Every (volume name, node) pair to copy. A volume lives on the node its service is pinned to."""
    return sorted({
        (volume_name, plan.node_name)
        for plan in plans
        if plan.mode in ("live", "stopped")
        for volume_name in plan.volume_names
    })


def read_dump_volume_name(target: Target, node_name: str) -> str:
    """The volume on a node where the target's dumps are written. It keeps the latest dump of each service."""
    return f"{target.stack_name}_berth-dump-{node_name}"


def scale_services(replica_counts: dict[str, int]) -> None:
    if replica_counts:
        scale_args = [f"{service_name}={count}" for service_name, count in replica_counts.items()]
        run_docker("service", "scale", "--detach", *scale_args)


def wait_until_stopped(stack_name: str) -> None:
    deadline = time.monotonic() + TASK_STOP_TIMEOUT_SECONDS
    while any(task["CurrentState"].startswith("Running") for task in read_tasks(stack_name)):
        if time.monotonic() > deadline:
            raise BerthError(f"tasks of {stack_name} did not stop within {TASK_STOP_TIMEOUT_SECONDS}s")
        time.sleep(POLL_INTERVAL_SECONDS)


def read_running_replica_counts(target: Target) -> dict[str, int]:
    return {
        service["Spec"]["Name"]: read_desired_replica_count(service)
        for service in read_services(target.stack_name)
        if read_desired_replica_count(service)
    }


def run_helper_service(
    helper_name: str,
    image: str,
    shell_command: str,
    node_name: str,
    mounts: list[str],
    network_names: tuple[str, ...] = (),
    environment: dict[str, str] | None = None,
) -> None:
    """Run one shell command to its end in a container on a chosen node, and fail if it fails.

    This is how Berth reaches a node it is not on: the manager cannot run a command on another
    node, but it can ask the swarm to run a one-off service there.
    """
    environment = environment or {}
    create_args = [
        "service", "create", "--detach", "--quiet", "--name", helper_name, "--with-registry-auth",
        "--restart-condition", "none", "--constraint", f"node.hostname=={node_name}",
        "--entrypoint", "sh",
    ]
    for network_name in network_names:
        create_args += ["--network", network_name]
    for mount in mounts:
        create_args += ["--mount", mount]
    # Named without a value, so Docker takes each value from this process's environment and
    # no password appears in a command line.
    for name in environment:
        create_args += ["--env", name]
    read_docker(*create_args, image, "-c", shell_command, env=os.environ | environment)
    try:
        deadline = time.monotonic() + BACKUP_HELPER_TIMEOUT_SECONDS
        while True:
            tasks = read_json_lines(read_docker("service", "ps", helper_name, "--no-trunc", "--format", "json"))
            state = tasks[0]["CurrentState"] if tasks else ""
            if state.startswith("Complete"):
                return
            if state.startswith(("Failed", "Rejected", "Shutdown")):
                log = subprocess.run(
                    ["docker", "service", "logs", "--raw", "--tail", "20", helper_name], capture_output=True, text=True
                )
                detail = (log.stdout + log.stderr).strip() or tasks[0].get("Error", "") or state
                raise BerthError(f"a step on node {node_name} failed:\n{detail}")
            if time.monotonic() > deadline:
                raise BerthError(f"a step on node {node_name} did not finish within {BACKUP_HELPER_TIMEOUT_SECONDS}s")
            time.sleep(POLL_INTERVAL_SECONDS)
    finally:
        subprocess.run(["docker", "service", "rm", helper_name], capture_output=True)


def archive_volume(volume_name: str, node_name: str, destination: Path, helper_name: str) -> Path:
    """Copy a volume from whichever node holds it to this machine, over the proxy network.

    A helper service on that node serves the archive once over HTTP; a container here fetches it.
    """
    archive_name = f"{volume_name}.tar.gz"
    serve_command = (
        f"{{ printf 'HTTP/1.0 200 OK\\r\\n\\r\\n'; tar -cz -C /source .; }} | nc -l -p {BACKUP_PORT}"
    )
    fetch_command = (
        f"attempt=0; "
        f"until wget -q -O /backup/{archive_name} http://{helper_name}:{BACKUP_PORT}/; do "
        f"attempt=$((attempt + 1)); [ $attempt -lt {BACKUP_CONNECT_ATTEMPT_COUNT} ] || exit 1; sleep 1; done; "
        f"gzip -t /backup/{archive_name} && chown {os.getuid()}:{os.getgid()} /backup/{archive_name}"
    )
    read_docker(
        "service", "create", "--detach", "--quiet", "--name", helper_name,
        "--restart-condition", "none", "--endpoint-mode", "dnsrr", "--network", PROXY_NETWORK,
        "--constraint", f"node.hostname=={node_name}",
        "--mount", f"type=volume,source={volume_name},target=/source,readonly",
        HELPER_IMAGE, "sh", "-c", serve_command,
    )
    try:
        fetched = subprocess.run(
            [
                "docker", "run", "--rm", "--network", PROXY_NETWORK,
                "--volume", f"{destination}:/backup", HELPER_IMAGE, "sh", "-c", fetch_command,
            ]
        )
        if fetched.returncode != 0:
            raise BerthError(f"could not archive volume {volume_name} from node {node_name}")
    finally:
        subprocess.run(["docker", "service", "rm", helper_name], capture_output=True)
    return destination / archive_name


def send_to_volume(source: Path, volume_name: str, node_name: str, helper_name: str, empties_volume: bool) -> None:
    """The other direction: put an archive, or a folder, from this machine into a volume on a node.

    A container here serves it once over HTTP; a helper service on the node unpacks it.
    """
    if source.is_dir():
        mounted_path, serve_step = source, "tar -cz -C /backup ."
    else:
        mounted_path, serve_step = source.parent, f"cat /backup/{source.name}"
    serve_command = f"{{ printf 'HTTP/1.0 200 OK\\r\\n\\r\\n'; {serve_step}; }} | nc -l -p {BACKUP_PORT}"
    empty_step = "find /target -mindepth 1 -delete; " if empties_volume else ""
    unpack_command = (
        f"set -e; attempt=0; "
        f"until wget -q -O /tmp/archive.tar.gz http://{helper_name}-source:{BACKUP_PORT}/; do "
        f"attempt=$((attempt + 1)); [ $attempt -lt {BACKUP_CONNECT_ATTEMPT_COUNT} ] || exit 1; sleep 1; done; "
        f"gzip -t /tmp/archive.tar.gz; {empty_step}tar -xz -C /target -f /tmp/archive.tar.gz"
    )
    read_docker(
        "run", "--detach", "--rm", "--name", f"{helper_name}-source", "--network", PROXY_NETWORK,
        "--volume", f"{mounted_path}:/backup:ro", HELPER_IMAGE, "sh", "-c", serve_command,
    )
    try:
        run_helper_service(
            helper_name, HELPER_IMAGE, unpack_command, node_name,
            mounts=[f"type=volume,source={volume_name},target=/target"], network_names=(PROXY_NETWORK,),
        )
    finally:
        subprocess.run(["docker", "rm", "--force", f"{helper_name}-source"], capture_output=True)


def dump_service(target: Target, plan: ServiceBackup, helper_name: str) -> None:
    """Have a database write a dump of itself into the dump volume on its node, while it runs."""
    dump_path = f"{DUMP_MOUNT_DIR}/{plan.dump_file_name}"
    # Written under another name first, so a dump that fails halfway never passes for a whole one.
    shell_command = f"set -e; rm -f {dump_path}; {{ {plan.dump_command}; }} > {dump_path}.partial; mv {dump_path}.partial {dump_path}"
    run_helper_service(
        helper_name, plan.image, shell_command, plan.node_name,
        mounts=[f"type=volume,source={read_dump_volume_name(target, plan.node_name)},target={DUMP_MOUNT_DIR}"],
        network_names=plan.network_names, environment=plan.environment,
    )


def check_dump(plan: ServiceBackup, dumps_dir: Path) -> None:
    """Prove a dump loads, in a throwaway container on this machine with no network of the app's."""
    container_name = f"berth-check-{secrets.token_hex(4)}"
    command = [
        "docker", "run", "--rm", "--name", container_name, "--entrypoint", "sh",
        "--volume", f"{dumps_dir}:{DUMP_MOUNT_DIR}:ro",
    ]
    environment = plan.environment | {"BERTH_DUMP_FILE": f"{DUMP_MOUNT_DIR}/{plan.dump_file_name}"}
    for name in environment:
        command += ["--env", name]
    try:
        checked = subprocess.run(
            [*command, plan.image, "-c", plan.check_command],
            env=os.environ | environment, capture_output=True, text=True, timeout=BACKUP_CHECK_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise BerthError(
            f"checking the dump of {plan.service_name} did not finish within {BACKUP_CHECK_TIMEOUT_SECONDS}s"
        ) from None
    finally:
        # Stopping the docker command does not stop the container it started.
        subprocess.run(["docker", "rm", "--force", container_name], capture_output=True)
    if checked.returncode != 0:
        detail = "\n".join((checked.stdout + checked.stderr).strip().splitlines()[-20:])
        raise BerthError(f"the dump of {plan.service_name} did not load when checked:\n{detail}")


def prune_backups(target: Target, keep_days: int, keep_weeks: int) -> list[Path]:
    """Delete backups past their keep. Returns the folders that were deleted.

    Kept: every backup from the latest `keep_days` days that have one, and the newest backup of
    each of the latest `keep_weeks` weeks that have one. Folders that never finished go too.
    """
    finished = list_finished_backups(target)
    kept_days = sorted({read_backup_time(backup).date() for backup in finished}, reverse=True)[:keep_days]
    kept = {backup for backup in finished if read_backup_time(backup).date() in kept_days}
    newest_of_week: dict[tuple[int, int], Path] = {}
    for backup in finished:
        week = read_backup_time(backup).isocalendar()[:2]
        newest_of_week.setdefault(week, backup)
    kept |= {newest_of_week[week] for week in sorted(newest_of_week, reverse=True)[:keep_weeks]}

    deleted = []
    for folder in sorted(read_backups_dir(target).glob("*")):
        if folder.is_dir() and folder not in kept:
            shutil.rmtree(folder)
            deleted.append(folder)
    return deleted


def backup_target(target: Target) -> Path:
    config = load_config()
    destination = create_backup_folder(target)
    try:
        summary = {"volumes": [], "dumps": [], "checked": []}
        if not target.unit_file:
            require_manager()
            ensure_target_networks(target)
            plans = plan_service_backups(read_stack_config(target))
            archives = plan_volume_archives(plans)
            dumps = [plan for plan in plans if plan.mode == "dump"]
            replica_counts = read_running_replica_counts(target)
            if dumps and not replica_counts:
                raise BerthError(f"{target.label} is stopped, and its data is dumped from the running app. Deploy it first")

            for index, plan in enumerate(dumps):
                print(f"Dumping {plan.service_name} on node {plan.node_name}...")
                dump_service(target, plan, f"berth-dump-{destination.name}-{index}")
            dumps_dir = destination / DUMPS_DIR
            for index, node_name in enumerate(sorted({plan.node_name for plan in dumps})):
                dumps_dir.mkdir(exist_ok=True)
                archive = archive_volume(
                    read_dump_volume_name(target, node_name), node_name, destination, f"berth-fetch-{destination.name}-{index}"
                )
                with tarfile.open(archive) as opened:
                    opened.extractall(dumps_dir, filter="data")
                archive.unlink()
            for plan in dumps:
                if not (dumps_dir / plan.dump_file_name).is_file():
                    raise BerthError(f"the dump of {plan.service_name} did not arrive")
                summary["dumps"].append(plan.dump_file_name)
                if plan.check_command:
                    print(f"Checking that the dump of {plan.service_name} loads...")
                    check_dump(plan, dumps_dir)
                    summary["checked"].append(plan.dump_file_name)

            # Only data that nothing vouches for is copied with the app stopped.
            stops_app = bool(replica_counts) and any(plan.mode == "stopped" and plan.volume_names for plan in plans)
            if stops_app:
                scale_services({service_name: 0 for service_name in replica_counts})
            try:
                if stops_app:
                    wait_until_stopped(target.stack_name)
                for index, (volume_name, node_name) in enumerate(archives):
                    print(f"Archiving volume {volume_name} from node {node_name}...")
                    archive_volume(volume_name, node_name, destination, f"berth-backup-{destination.name}-{index}")
                    summary["volumes"].append(volume_name)
            finally:
                if stops_app:
                    scale_services(replica_counts)

        summary["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        (destination / BACKUP_OK_FILE).write_text(json.dumps(summary, indent=2) + "\n")
    except BaseException:
        # Half a backup is worse than none: it would be taken for the latest one.
        shutil.rmtree(destination, ignore_errors=True)
        raise

    deleted = prune_backups(target, int(config["BACKUP_KEEP_DAYS"]), int(config["BACKUP_KEEP_WEEKS"]))
    parts = ["config"]
    if summary["dumps"]:
        checked_note = ", all checked" if len(summary["checked"]) == len(summary["dumps"]) else f", {len(summary['checked'])} checked"
        parts.append(f"{len(summary['dumps'])} dump(s){checked_note}")
    if summary["volumes"]:
        parts.append(f"{len(summary['volumes'])} volume(s)")
    pruned_note = f" Deleted {len(deleted)} old backup(s)." if deleted else ""
    print(f"Backed up {target.label}: {', '.join(parts)}, in {destination.relative_to(ROOT)}.{pruned_note}")
    return destination


def backup_all_targets() -> None:
    """Back up every target, carrying on past one that fails, and fail at the end if any did."""
    failures = []
    for target in list_targets():
        if not target.unit_file and not read_services(target.stack_name):
            print(f"Skipped {target.label}: it is stopped")
            continue
        try:
            run_recorded("backup", target.label, lambda: backup_target(target), lambda: "backed up")
        except BerthError as error:
            print(f"FAILED {target.label}: {error}", file=sys.stderr)
            failures.append(target.label)
    if failures:
        raise BerthError(f"{len(failures)} backup(s) failed: {', '.join(failures)}")


def find_backup(target: Target, timestamp: str | None) -> Path:
    finished = list_finished_backups(target)
    if not finished:
        raise BerthError(f"{target.label} has no finished backup. Make one with: berth backup {target.label}")
    if timestamp is None:
        return finished[0]
    for backup in finished:
        if backup.name == timestamp:
            return backup
    raise BerthError(f"{target.label} has no backup {timestamp}. It has: {', '.join(backup.name for backup in finished)}")


def restore_target(target: Target, timestamp: str | None, is_confirmed: bool) -> None:
    """Put a backup's data back: its volumes, and its dumps into the running databases."""
    if target.unit_file:
        raise BerthError(f"{target.label} holds no data. Its config is in {read_backups_dir(target).relative_to(ROOT)}")
    require_manager()
    backup = find_backup(target, timestamp)
    plans = plan_service_backups(read_stack_config(target))
    archives = [(name, node) for name, node in plan_volume_archives(plans) if (backup / f"{name}.tar.gz").is_file()]
    dumps = [plan for plan in plans if plan.mode == "dump" and (backup / DUMPS_DIR / plan.dump_file_name).is_file()]
    for plan in dumps:
        if not plan.restore_command:
            raise BerthError(f"service {plan.service_name} has a dump but no {BACKUP_RESTORE_LABEL} label saying how to load it")
    if not archives and not dumps:
        raise BerthError(f"backup {backup.name} of {target.label} holds no data")

    print(f"Restoring {target.label} from the backup of {read_backup_time(backup):%Y-%m-%d %H:%M} UTC ({backup.name}):")
    for volume_name, node_name in archives:
        print(f"  volume {volume_name} on node {node_name}: its contents are replaced")
    for plan in dumps:
        print(f"  database of {plan.service_name} on node {plan.node_name}: loaded from its dump")
    if not is_confirmed:
        if not sys.stdin.isatty():
            raise BerthError("this overwrites data. Run it again with --yes to go ahead")
        if input("This overwrites the data listed above. Type yes to go ahead: ").strip() != "yes":
            raise BerthError("nothing was changed")

    replica_counts = read_running_replica_counts(target)
    if archives:
        if replica_counts:
            scale_services({service_name: 0 for service_name in replica_counts})
        try:
            if replica_counts:
                wait_until_stopped(target.stack_name)
            for index, (volume_name, node_name) in enumerate(archives):
                print(f"Restoring volume {volume_name} on node {node_name}...")
                send_to_volume(
                    backup / f"{volume_name}.tar.gz", volume_name, node_name,
                    f"berth-restore-{backup.name}-{index}", empties_volume=True,
                )
        finally:
            if replica_counts:
                scale_services(replica_counts)
    if dumps:
        if not replica_counts:
            raise BerthError(f"{target.label} is stopped, and a dump is loaded into the running app. Deploy it, then restore again")
        if archives:
            wait_until_converged(target, read_update_starts(target.stack_name), DEPLOY_TIMEOUT_SECONDS)
        for index, node_name in enumerate(sorted({plan.node_name for plan in dumps})):
            send_to_volume(
                backup / DUMPS_DIR, read_dump_volume_name(target, node_name), node_name,
                f"berth-send-{backup.name}-{index}", empties_volume=False,
            )
        for index, plan in enumerate(dumps):
            print(f"Loading the dump of {plan.service_name} on node {plan.node_name}...")
            run_helper_service(
                f"berth-load-{backup.name}-{index}", plan.image, plan.restore_command, plan.node_name,
                mounts=[f"type=volume,source={read_dump_volume_name(target, plan.node_name)},target={DUMP_MOUNT_DIR}"],
                network_names=plan.network_names,
                environment=plan.environment | {"BERTH_DUMP_FILE": f"{DUMP_MOUNT_DIR}/{plan.dump_file_name}"},
            )
    print(f"Restored {target.label} from {backup.relative_to(ROOT)}")


def require_docker() -> None:
    if shutil.which("docker") is None:
        raise BerthError(
            "Docker is not installed. Install Docker Engine (https://docs.docker.com/engine/install/), "
            "then run ./setup.sh again"
        )
    checked = subprocess.run(["docker", "info"], capture_output=True, text=True)
    if checked.returncode != 0:
        raise BerthError(f"this user cannot use Docker: {checked.stderr.strip()}")


def ensure_swarm(node_address: str) -> None:
    if read_docker("info", "--format", "{{.Swarm.LocalNodeState}}").strip() == "inactive":
        read_docker("swarm", "init", "--advertise-addr", node_address)
        print(f"Started a swarm on {node_address}")
        return
    require_manager()
    manager_address = read_docker("node", "inspect", "self", "--format", "{{.ManagerStatus.Addr}}").strip()
    if manager_address.rsplit(":", 1)[0] != node_address:
        raise BerthError(
            f"this machine already manages a swarm on {manager_address}, not on {node_address}. "
            "Docker cannot change that address in place. Either set BERTH_NODE_ADDRESS to match, or run "
            "'docker swarm leave --force' (which removes that swarm's services) and run ./setup.sh again"
        )
    print(f"Swarm already runs on {node_address}")


def install_code_server(version: str) -> None:
    install_dir = Path.home() / ".local" / "lib" / f"code-server-{version}"
    command_link = Path.home() / ".local" / "bin" / "code-server"
    if command_link.exists() and install_dir in command_link.resolve().parents:
        print(f"code-server {version} is already installed")
        return
    print(f"Installing code-server {version}...")
    # The download server refuses Python's default user agent.
    request = urllib.request.Request(CODE_SERVER_INSTALLER_URL, headers={"User-Agent": "berth-setup"})
    try:
        with urllib.request.urlopen(request) as response:
            installer = response.read()
    except OSError as error:
        raise BerthError(f"could not download the code-server installer: {error}") from error
    installed = subprocess.run(
        ["sh", "-s", "--", "--method=standalone", f"--version={version}"],
        input=installer, capture_output=True,
    )
    if installed.returncode != 0 or not command_link.exists():
        raise BerthError(f"could not install code-server {version}:\n{installed.stderr.decode().strip()}")


def read_extension_files() -> dict[str, bytes]:
    """The files that go into the extension's package, by their path inside the extension.

    From the extension folder where there is one. A server's checkout leaves that folder out,
    and there the files are read from Git, as committed.
    """
    if (EXTENSION_DIR / "package.json").is_file():
        return {
            str(file.relative_to(EXTENSION_DIR)): file.read_bytes()
            for packaged_path in EXTENSION_PACKAGED_PATHS
            for file in (
                [EXTENSION_DIR / packaged_path]
                if (EXTENSION_DIR / packaged_path).is_file()
                else sorted((EXTENSION_DIR / packaged_path).rglob("*"))
            )
            if file.is_file()
        }
    folder = EXTENSION_DIR.name
    listed = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", "HEAD", "--", *(f"{folder}/{path}" for path in EXTENSION_PACKAGED_PATHS)],
        cwd=ROOT, capture_output=True, text=True,
    )
    files = {path.removeprefix(f"{folder}/"): read_tracked_file(path) for path in listed.stdout.split()}
    if listed.returncode != 0 or "package.json" not in files or None in files.values():
        raise BerthError("the extension is neither in this folder nor in its Git history, so its package cannot be built")
    return files


def pack_extension(destination_dir: Path) -> Path:
    """Build the editor extension's package, a .vsix, in the given folder, and return where it is.

    A .vsix is a zip with the extension under extension/ and two small files that describe it.
    The extension is plain JavaScript with nothing to compile, so this needs no Node.
    """
    extension_files = read_extension_files()
    manifest = json.loads(extension_files["package.json"])
    extension_id = f"{manifest['publisher']}.{manifest['name']}"
    description = xml_escape(manifest["description"])
    package_manifest = f"""<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">
  <Metadata>
    <Identity Language="en-US" Id="{manifest['name']}" Version="{manifest['version']}" Publisher="{manifest['publisher']}" />
    <DisplayName>{xml_escape(manifest['displayName'])}</DisplayName>
    <Description xml:space="preserve">{description}</Description>
    <Categories>{",".join(manifest.get("categories", []))}</Categories>
    <Properties>
      <Property Id="Microsoft.VisualStudio.Code.Engine" Value="{manifest['engines']['vscode']}" />
      <Property Id="Microsoft.VisualStudio.Code.ExtensionKind" Value="{",".join(manifest.get("extensionKind", []))}" />
    </Properties>
  </Metadata>
  <Installation>
    <InstallationTarget Id="Microsoft.VisualStudio.Code" />
  </Installation>
  <Dependencies />
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true" />
    <Asset Type="Microsoft.VisualStudio.Services.Content.Details" Path="extension/README.md" Addressable="true" />
  </Assets>
</PackageManifest>
"""
    suffixes = sorted({Path(path).suffix for path in extension_files if Path(path).suffix} | {".vsixmanifest"})
    content_types = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        + "".join(
            f'<Default Extension="{suffix}" ContentType="{VSIX_CONTENT_TYPES.get(suffix, "application/octet-stream")}" />'
            for suffix in suffixes
        )
        + "</Types>\n"
    )
    destination_dir.mkdir(exist_ok=True)
    package = destination_dir / f"{extension_id}-{manifest['version']}.vsix"
    with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("extension.vsixmanifest", package_manifest)
        archive.writestr("[Content_Types].xml", content_types)
        for path in sorted(extension_files):
            archive.writestr(f"extension/{path}", extension_files[path])
    return package


def install_extension() -> None:
    """Put the extension into this machine's code-server, replacing whatever version is there."""
    code_server = Path.home() / ".local" / "bin" / "code-server"
    # Built somewhere that is gone afterwards: code-server keeps its own copy, and this folder stays tidy.
    with tempfile.TemporaryDirectory() as build_dir:
        package = pack_extension(Path(build_dir))
        installed = subprocess.run(
            [str(code_server), "--config", str(CORE_DIR / "code-server" / "config.yaml"), "--install-extension", str(package), "--force"],
            capture_output=True, text=True,
        )
    if installed.returncode != 0:
        raise BerthError(f"could not install the Berth extension into code-server:\n{(installed.stdout + installed.stderr).strip()}")
    print(f"Installed the Berth extension ({package.name}) into code-server. Reload an open window to load it")


def show_extension() -> None:
    package = pack_extension(DIST_DIR)
    print(
        f"Built {package.relative_to(ROOT)}\n\n"
        "code-server on this machine gets it from setup. For another VS Code that opens this folder:\n\n"
        f"  code --install-extension {package}"
    )


def ensure_registry_login(config: dict[str, str]) -> None:
    """Log Docker in to the GitLab registry, so every node can pull private images."""
    if not config["GITLAB_TOKEN"]:
        print("No GitLab token in berth.env: only public repositories and images will work")
        return
    logged_in = subprocess.run(
        ["docker", "login", config["GITLAB_REGISTRY"], "--username", config["GITLAB_USERNAME"], "--password-stdin"],
        input=config["GITLAB_TOKEN"], capture_output=True, text=True,
    )
    if logged_in.returncode != 0:
        raise BerthError(f"could not log in to {config['GITLAB_REGISTRY']}: {logged_in.stderr.strip()}")
    print(f"Logged in to {config['GITLAB_REGISTRY']} as {config['GITLAB_USERNAME']}")


def enable_linger() -> None:
    """Let this user's services start at boot, without anyone logging in."""
    user_name = getpass.getuser()
    enabled = subprocess.run(["loginctl", "enable-linger", user_name], capture_output=True, text=True)
    if enabled.returncode != 0:
        raise BerthError(
            f"could not let {user_name}'s services start at boot: {enabled.stderr.strip()}\n"
            f"Run 'sudo loginctl enable-linger {user_name}', then run ./setup.sh again"
        )


def render_core(config: dict[str, str]) -> set[str]:
    """Write core/ from templates/core and berth.env, and return the names of the core folders that changed.

    Files that setup did not write are left alone.
    """
    agent_file = CORE_TEMPLATES_DIR / "status-agent" / "agent.py"
    values = {
        **config,
        "BERTH_ROOT": str(ROOT),
        "STATUS_TOKEN": build_hook_token(config["HOOK_SECRET"], STATUS_HOOK_NAMES),
        "STATUS_AGENT_DIGEST": hashlib.sha256(agent_file.read_bytes()).hexdigest()[:12],
    }
    traefik_variant = "https" if config["TRAEFIK_ACME_EMAIL"] else "http"
    changed_names = set()
    for template_dir in sorted(path for path in CORE_TEMPLATES_DIR.iterdir() if path.is_dir()):
        rendered, missing = render_template(template_dir, values)
        if missing:
            raise BerthError(
                f"templates/core/{template_dir.name} uses names that {CONFIG_FILE.name} does not set: "
                f"{', '.join(sorted(missing))}"
            )
        for relative_path, text in rendered.items():
            if relative_path.name in TRAEFIK_STATIC_VARIANTS.values():
                if relative_path.name != TRAEFIK_STATIC_VARIANTS[traefik_variant]:
                    continue
                relative_path = relative_path.with_name(TRAEFIK_STATIC_FILE)
            destination = CORE_DIR / template_dir.name / relative_path
            if destination.is_file() and destination.read_text() == text:
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(text)
            changed_names.add(template_dir.name)
    print(f"Wrote core/ from {CONFIG_FILE.name} (Traefik serves {traefik_variant.upper()})")
    return changed_names


def link_command() -> None:
    """Put `berth` on this user's PATH."""
    # root's PATH has no ~/.local/bin, and /usr/local/bin is root's own to write to.
    link_dir = Path("/usr/local/bin") if os.geteuid() == 0 else Path.home() / ".local" / "bin"
    command_link = link_dir / "berth"
    command_link.parent.mkdir(parents=True, exist_ok=True)
    if command_link.is_symlink() or not command_link.exists():
        command_link.unlink(missing_ok=True)
        command_link.symlink_to(SCRIPT_FILE)
    if str(command_link.parent) not in os.environ.get("PATH", "").split(os.pathsep):
        print(f"Add {command_link.parent} to your PATH to run `berth` from anywhere")


def set_up_machine() -> None:
    config = load_config()
    CONFIG_FILE.chmod(0o600)
    SCRIPT_FILE.chmod(0o755)
    require_docker()
    ensure_registry_login(config)
    ensure_swarm(config["BERTH_NODE_ADDRESS"])
    ensure_overlay_network(PROXY_NETWORK)
    install_code_server(config["CODE_SERVER_VERSION"])
    enable_linger()
    changed_names = render_core(config)
    link_command()
    install_extension()

    core_targets = [target for target in list_targets() if target.folder.parent == CORE_DIR]
    for target in core_targets:
        if target.unit_file:
            continue
        was_running = bool(read_services(target.stack_name))
        deploy_target(target, DEPLOY_TIMEOUT_SECONDS)
        # A deploy leaves a running stack alone when only a file mounted into it changed.
        if was_running and target.label in changed_names:
            restart_target(target, DEPLOY_TIMEOUT_SECONDS)

    # Host services go last: restarting code-server ends a setup that was started from its terminal.
    for target in core_targets:
        if not target.unit_file:
            continue
        start_timestamp = read_unit_start_timestamp(target)
        is_current = (
            read_unit_state(target) == "running"
            and target.label not in changed_names
            and start_timestamp is not None
            and start_timestamp >= CONFIG_FILE.stat().st_mtime
        )
        if is_current:
            print(f"{target.label} is already running with this configuration")
            continue
        print(f"Starting {target.label}. A setup started from its own terminal ends here, and that is fine.")
        deploy_target(target, DEPLOY_TIMEOUT_SECONDS)

    scheme = "https" if config["TRAEFIK_ACME_EMAIL"] else "http"
    print(
        "\nBerth is set up.\n"
        f"  code-server: {scheme}://{config['CODE_SERVER_DOMAIN']}\n"
        f"  also at:     http://{config['BERTH_NODE_ADDRESS']}:{config['CODE_SERVER_PORT']}\n"
        f"  hooks:       {scheme}://{config['HOOK_DOMAIN']} (berth hook <project> <env> <app> shows an app's hook)\n"
        "  updates:     berth update (berth hook update shows the hook a pipeline calls)\n"
        "  next:        berth status"
    )


# ---------------------------------------------------------------------------- the status folder
#
# status/ is everything Berth knows about the system, as JSON files a person, a script or the
# editor extension can read. Berth is the only writer. Every file says when it was written, so
# a reader can tell fresh numbers from stale ones.


def read_now() -> datetime:
    return datetime.now(timezone.utc)


def format_time(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def write_status_file(relative_path: str, content: dict) -> None:
    """Write one status file whole. A reader never sees half of it."""
    path = STATUS_DIR / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    unfinished_path = path.with_name(f".{path.name}.tmp")
    unfinished_path.write_text(json.dumps({"schema": STATUS_SCHEMA, "written_at": format_time(read_now()), **content}, indent=2) + "\n")
    unfinished_path.replace(path)


def read_json_file(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def record_event(kind: str, level: str, subject: str, message: str) -> None:
    """Add one line to the log of what happened: a deploy, a backup, a site going down or coming back.

    `level` is "info", "problem" or "resolved".
    """
    STATUS_DIR.mkdir(exist_ok=True)
    event = {"at": format_time(read_now()), "kind": kind, "level": level, "subject": subject, "message": message}
    with open(STATUS_DIR / EVENTS_FILE, "a") as events_file:
        fcntl.flock(events_file, fcntl.LOCK_EX)
        events_file.write(json.dumps(event) + "\n")


def trim_events() -> None:
    events_path = STATUS_DIR / EVENTS_FILE
    if not events_path.is_file():
        return
    with open(events_path, "r+") as events_file:
        fcntl.flock(events_file, fcntl.LOCK_EX)
        lines = events_file.readlines()
        if len(lines) > EVENT_COUNT_MAX:
            events_file.seek(0)
            events_file.writelines(lines[-EVENT_COUNT_KEPT:])
            events_file.truncate()


def run_recorded(kind: str, subject: str, action, describe_done) -> None:
    """Run a command's action and log how it went. `describe_done` words the success, once there is one."""
    try:
        action()
    except BerthError as error:
        record_event(kind, "problem", subject, f"failed: {str(error).splitlines()[0]}")
        raise
    record_event(kind, "info", subject, describe_done())


def describe_deployed(target: Target) -> str:
    source = None if target.unit_file else read_source_status(target)
    if source and source.get("commit"):
        return f"deployed {source['commit'][:8]}: {source['subject']}"
    return "deployed"


class DockerSocketConnection(http.client.HTTPConnection):
    """HTTP over Docker's unix socket, which answers many questions in one call each."""

    def __init__(self) -> None:
        super().__init__("localhost", timeout=STATUS_REQUEST_TIMEOUT_SECONDS)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(STATUS_REQUEST_TIMEOUT_SECONDS)
        self.sock.connect(DOCKER_SOCKET)


def read_docker_api(path: str) -> list | dict:
    connection = DockerSocketConnection()
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        body = response.read()
        if response.status != 200:
            raise BerthError(f"Docker answered {response.status} for {path}")
        return json.loads(body)
    except OSError as error:
        raise BerthError(f"could not ask Docker for {path}: {error}") from error
    finally:
        connection.close()


@dataclass
class SwarmState:
    """The swarm as Docker reports it, read once per round."""

    node_names: dict[str, str]
    nodes: list[dict]
    services: list[dict]
    tasks: list[dict]


def read_swarm_state() -> SwarmState:
    nodes = read_docker_api("/nodes")
    return SwarmState(
        node_names={node["ID"]: node["Description"]["Hostname"] for node in nodes},
        nodes=nodes,
        services=read_docker_api("/services"),
        tasks=read_docker_api("/tasks"),
    )


def read_agent_reports() -> dict[str, dict]:
    """The latest report from each node's status agent, by node name."""
    reports = {}
    for report_file in sorted((STATUS_DIR / AGENT_REPORTS_DIR).glob("*.json")):
        report = read_json_file(report_file)
        if report:
            reports[report_file.stem] = report
    return reports


def read_age_seconds(timestamp: str | None, now: datetime) -> int | None:
    if not timestamp:
        return None
    try:
        return int((now - datetime.fromisoformat(timestamp)).total_seconds())
    except ValueError:
        return None


def build_node_status(node: dict, report: dict | None, now: datetime, interval_seconds: int) -> dict:
    name = node["Description"]["Hostname"]
    manager = node.get("ManagerStatus") or {}
    status = {
        "name": name,
        "role": node["Spec"]["Role"],
        "is_leader": bool(manager.get("Leader")),
        "swarm_state": node["Status"]["State"],
        "availability": node["Spec"]["Availability"],
        "address": node["Status"].get("Addr"),
        "problems": [],
    }
    if status["swarm_state"] != "ready":
        status["problems"].append(build_problem("problem", "node", name, "node-down", f"the swarm sees it as {status['swarm_state']}"))

    report_age = read_age_seconds((report or {}).get("reported_at"), now)
    if report is None or report_age is None:
        status["problems"].append(build_problem("warning", "node", name, "no-report", "its status agent has never reported"))
        return status
    status["reported_at"] = report["reported_at"]
    status["report_age_seconds"] = report_age
    if report_age > STATUS_STALE_INTERVAL_COUNT * interval_seconds:
        status["problems"].append(
            build_problem("warning", "node", name, "no-report", f"its status agent last reported {describe_seconds(report_age)} ago")
        )
        return status

    for name_in_report in ("kernel", "uptime_seconds", "cpu", "memory", "disk", "network", "docker", "manager_round_trip_ms"):
        status[name_in_report] = report.get(name_in_report)
    status["containers"] = report.get("containers", [])
    status["volumes"] = report.get("volumes", [])
    disk, memory = report.get("disk") or {}, report.get("memory") or {}
    if disk.get("total_bytes"):
        disk_used_percent = round(100 - disk["free_bytes"] / disk["total_bytes"] * 100)
        if disk_used_percent >= DISK_PROBLEM_PERCENT:
            status["problems"].append(build_problem("problem", "node", name, "disk-full", f"its disk is {disk_used_percent}% full"))
    if memory.get("total_bytes"):
        memory_used_percent = round(memory["used_bytes"] / memory["total_bytes"] * 100)
        if memory_used_percent >= MEMORY_PROBLEM_PERCENT:
            status["problems"].append(build_problem("warning", "node", name, "memory-full", f"its memory is {memory_used_percent}% used"))
    return status


def build_problem(level: str, kind: str, subject: str, code: str, message: str) -> dict:
    """Something wrong right now. `code` stays the same while the wording's numbers change."""
    return {"level": level, "kind": kind, "subject": subject, "code": code, "message": message}


def describe_seconds(seconds: int) -> str:
    if seconds < 120:
        return f"{seconds}s"
    if seconds < 2 * 3600:
        return f"{seconds // 60}m"
    if seconds < 2 * 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def read_folder_size_bytes(folder: Path) -> int:
    return sum(file.stat().st_size for file in folder.rglob("*") if file.is_file())


def build_backup_status(target: Target, now: datetime) -> dict | None:
    finished = list_finished_backups(target)
    if not finished:
        return None
    latest = finished[0]
    summary = read_json_file(latest / BACKUP_OK_FILE) or {}
    kept = [
        {"name": backup.name, "at": format_time(read_backup_time(backup)), "size_bytes": read_folder_size_bytes(backup)}
        for backup in finished
    ]
    return {
        "last_at": format_time(read_backup_time(latest)),
        "age_seconds": int((now - read_backup_time(latest)).total_seconds()),
        "folder": str(latest.relative_to(ROOT)),
        "size_bytes": kept[0]["size_bytes"],
        "dumps": summary.get("dumps", []),
        "checked": summary.get("checked", []),
        "volumes": summary.get("volumes", []),
        "kept_count": len(finished),
        # Every backup still kept, newest first, for a reader that wants to pick one.
        "kept": kept,
        "kept_size_bytes": sum(backup["size_bytes"] for backup in kept),
    }


def read_source_status(target: Target) -> dict | None:
    """Where a repository app comes from and which commit is checked out."""
    source = read_source(target)
    if source is None:
        return None
    status = {"repo": source["REPO_URL"], "branch": source["REPO_BRANCH"], "stack_file": source["STACK_FILE"]}
    repo_dir = target.folder / REPO_DIR
    if (repo_dir / ".git").is_dir():
        shown = subprocess.run(
            ["git", "log", "-1", "--format=%H%x1f%s%x1f%cI"], cwd=repo_dir, capture_output=True, text=True
        )
        if shown.returncode == 0 and shown.stdout.strip():
            commit, subject, committed_at = shown.stdout.strip().split("\x1f")
            status |= {"commit": commit, "subject": subject, "committed_at": committed_at}
    return status


def read_pipeline_status(config: dict[str, str], source: dict | None) -> dict | None:
    """The latest pipeline of an app's branch, when its repository is on the configured GitLab."""
    if source is None or not config["GITLAB_TOKEN"]:
        return None
    prefix = f"https://{config['GITLAB_HOST']}/"
    if not source["repo"].startswith(prefix):
        return None
    project_path = source["repo"].removeprefix(prefix).removesuffix(".git")
    url = (
        f"{prefix}api/v4/projects/{urllib.parse.quote(project_path, safe='')}/pipelines"
        f"?ref={urllib.parse.quote(source['branch'], safe='')}&per_page=1"
    )
    request = urllib.request.Request(url, headers={"PRIVATE-TOKEN": config["GITLAB_TOKEN"]})
    try:
        with urllib.request.urlopen(request, timeout=STATUS_REQUEST_TIMEOUT_SECONDS) as response:
            pipelines = json.loads(response.read())
    except (OSError, ValueError):
        return None
    if not pipelines:
        return None
    pipeline = pipelines[0]
    return {
        "status": pipeline["status"], "commit": pipeline["sha"], "url": pipeline["web_url"],
        "created_at": pipeline["created_at"], "updated_at": pipeline["updated_at"],
    }


def build_service_status(service: dict, swarm: SwarmState, containers: list[dict], now: datetime) -> dict:
    spec = service["Spec"]
    tasks = [task for task in swarm.tasks if task["ServiceID"] == service["ID"]]
    running_tasks = [task for task in tasks if task["DesiredState"] == "running" and task["Status"]["State"] == "running"]
    wanted_tasks = [task for task in tasks if task["DesiredState"] == "running"]
    mode = spec.get("Mode", {})
    desired_count = mode["Replicated"]["Replicas"] if "Replicated" in mode else len(wanted_tasks)
    recent_failures = [
        task for task in tasks
        if task["Status"]["State"] in ("failed", "rejected")
        and (read_age_seconds(task["Status"].get("Timestamp", "")[:19] + "+00:00", now) or 0) <= RECENT_FAILURE_SECONDS
    ]
    own_containers = [container for container in containers if container.get("service") == spec["Name"]]
    image, _, digest = spec["TaskTemplate"]["ContainerSpec"]["Image"].partition("@")
    labels = spec.get("Labels", {})
    status = {
        "name": spec["Name"],
        "image": image,
        "image_digest": digest or None,
        "desired_count": desired_count,
        "running_count": len(running_tasks),
        "nodes": sorted({swarm.node_names.get(task.get("NodeID", ""), "?") for task in running_tasks}),
        "updated_at": service.get("UpdatedAt"),
        "update_state": (service.get("UpdateStatus") or {}).get("State"),
        "recent_failure_count": len(recent_failures),
        "last_error": next((task["Status"].get("Err") for task in reversed(recent_failures) if task["Status"].get("Err")), None),
        "health": sorted({container["health"] for container in own_containers if container.get("health")}),
        "backup_mode": "dump" if BACKUP_DUMP_LABEL in labels else labels.get(BACKUP_MODE_LABEL),
    }
    if any("cpu_percent" in container for container in own_containers):
        status["cpu_percent"] = round(sum(container.get("cpu_percent", 0) for container in own_containers), 2)
    if any("memory_bytes" in container for container in own_containers):
        status["memory_bytes"] = sum(container.get("memory_bytes", 0) for container in own_containers)
    return status


def build_target_status(
    target: Target, swarm: SwarmState, containers: list[dict], config: dict[str, str], now: datetime,
    pipelines: dict[str, dict | None],
) -> dict:
    is_core = target.folder.parent == CORE_DIR
    status = {
        "label": target.label,
        "kind": "core" if is_core else "app",
        "command": target.label,
        "domains": read_domains(target),
        "problems": [],
    }
    if not is_core:
        status["project"], status["env"], status["app"] = target.label.split(" ")

    if target.unit_file:
        status["runs_as"] = "timer" if target.unit_file.suffix == ".timer" else "host service"
        status["state"] = read_unit_state(target)
        status["nodes"] = [os.uname().nodename] if status["state"] == "running" else []
        timed_service_file = read_timed_service_file(target)
        if timed_service_file:
            shown = subprocess.run(
                ["systemctl", "--user", "show", timed_service_file.name, "--property", "Result,ExecMainExitTimestamp"],
                capture_output=True, text=True,
            ).stdout
            properties = dict(line.split("=", 1) for line in shown.splitlines() if "=" in line)
            status["last_run"] = {"result": properties.get("Result"), "finished": properties.get("ExecMainExitTimestamp") or None}
            next_run = subprocess.run(
                ["systemctl", "--user", "show", target.unit_file.name, "--property", "NextElapseUSecRealtime", "--value"],
                capture_output=True, text=True,
            ).stdout.strip()
            status["next_run"] = next_run or None
            if properties.get("Result") not in (None, "", "success"):
                status["problems"].append(
                    build_problem("problem", "target", target.label, "run-failed", f"its last run failed. See: berth logs {target.label}")
                )
        if status["state"] != "running":
            status["problems"].append(build_problem("problem", "target", target.label, "not-running", f"it is {status['state']}"))
    else:
        status["runs_as"] = "stack"
        status["stack"] = target.stack_name
        services = [
            build_service_status(service, swarm, containers, now)
            for service in swarm.services
            if service["Spec"].get("Labels", {}).get("com.docker.stack.namespace") == target.stack_name
        ]
        status["services"] = sorted(services, key=lambda service: service["name"])
        status["nodes"] = sorted({node for service in services for node in service["nodes"]})
        if not services:
            status["state"] = "stopped"
        elif all(service["running_count"] >= service["desired_count"] for service in services):
            status["state"] = "running"
        else:
            running = sum(service["running_count"] for service in services)
            desired = sum(service["desired_count"] for service in services)
            status["state"] = "degraded"
            status["problems"].append(
                build_problem("problem", "target", target.label, "degraded", f"{running} of {desired} containers are running")
            )
        for service in services:
            if service["recent_failure_count"] >= RECENT_FAILURE_COUNT_PROBLEM:
                detail = f": {service['last_error']}" if service["last_error"] else ""
                status["problems"].append(build_problem(
                    "problem", "target", target.label, "restarting",
                    f"{service['name']} failed {service['recent_failure_count']} times in the last hour{detail}",
                ))
            if "unhealthy" in service["health"]:
                status["problems"].append(
                    build_problem("problem", "target", target.label, "unhealthy", f"{service['name']} fails its health check")
                )
        if any("cpu_percent" in service for service in services):
            status["cpu_percent"] = round(sum(service.get("cpu_percent", 0) for service in services), 2)
        if any("memory_bytes" in service for service in services):
            status["memory_bytes"] = sum(service.get("memory_bytes", 0) for service in services)

        status["source"] = read_source_status(target)
        if target.label not in pipelines:
            pipelines[target.label] = read_pipeline_status(config, status["source"])
        status["pipeline"] = pipelines[target.label]
        if status["pipeline"] and status["pipeline"]["status"] == "failed":
            status["problems"].append(
                build_problem("warning", "pipeline", target.label, "pipeline-failed", "its latest pipeline failed")
            )

    status["backup"] = build_backup_status(target, now)
    return status


def check_site(domain: str, uses_https: bool) -> dict:
    """Ask a domain for its front page, the way a visitor would, and time the answer."""
    site = {"domain": domain, "url": f"{'https' if uses_https else 'http'}://{domain}/", "up": False}
    connection_class = http.client.HTTPSConnection if uses_https else http.client.HTTPConnection
    connection = connection_class(domain, timeout=STATUS_REQUEST_TIMEOUT_SECONDS)
    started = time.monotonic()
    try:
        connection.request("GET", "/", headers={"User-Agent": STATUS_USER_AGENT})
        response = connection.getresponse()
        response.read()
        site["status_code"] = response.status
        site["response_ms"] = round((time.monotonic() - started) * 1000)
        # Any answer that is not the server failing counts: a 404 from an API with no front page is still up.
        site["up"] = response.status < 500
        if uses_https:
            expires = ssl.cert_time_to_seconds(connection.sock.getpeercert()["notAfter"])
            site["certificate_expires_at"] = format_time(datetime.fromtimestamp(expires, timezone.utc))
            site["certificate_days_left"] = int((expires - time.time()) // 86400)
    except (OSError, http.client.HTTPException) as error:
        site["error"] = f"{type(error).__name__}: {error}"
    finally:
        connection.close()
    return site


def label_by_target(nodes: list[dict], targets: list[dict]) -> None:
    """Say, on every container and volume of every node, which target it belongs to.

    A node lists what runs on it by container name. Read that way, nothing says which project
    and environment a container is part of. The stack it was deployed as does.
    """
    targets_by_stack = {target["stack"]: target for target in targets if target.get("stack")}
    for node in nodes:
        for item in node.get("containers", []) + node.get("volumes", []):
            target = targets_by_stack.get(item.get("stack"))
            if target is None:
                continue
            item["target"] = target["label"]
            item["kind"] = target["kind"]
            for name in ("project", "env", "app"):
                if name in target:
                    item[name] = target[name]


def read_network_status(nodes: list[dict]) -> tuple[dict | None, list[dict]]:
    """The private network between the machines, when it is one Berth knows how to ask.

    Today that is Hawser, asked with `hawser status --json`. With no such network on this
    machine there is nothing to say, and no file is written.
    """
    if shutil.which("hawser") is None:
        return None, []
    try:
        asked = subprocess.run(["hawser", "status", "--json"], capture_output=True, text=True, timeout=COLLECTOR_TIMEOUT_SECONDS)
        if asked.returncode != 0:
            raise ValueError((asked.stderr or asked.stdout).strip() or "it failed")
        report = json.loads(asked.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        subject = "network"
        return {"kind": "hawser", "error": str(error)}, [
            build_problem("warning", "network", subject, "network-unknown", f"hawser status could not be read: {error}")
        ]

    problems = []
    network = {"kind": "hawser", **report}
    subject = report.get("network_name") or "network"
    if not report.get("up"):
        problems.append(build_problem("problem", "network", subject, "network-down", "the private network is down on the manager"))
    # A machine and a swarm node are the same computer when they hold the same address.
    nodes_by_address = {node.get("address"): node for node in nodes}
    for machine in network.get("machines", []):
        node = nodes_by_address.get(machine["address"])
        if node:
            machine["node"] = node["name"]
            machine["manager_round_trip_ms"] = node.get("manager_round_trip_ms")
        if machine["path"] == "self" or machine["state"] != "joined":
            continue
        heard = machine.get("heard_seconds_ago")
        if heard is None or heard > NETWORK_QUIET_SECONDS:
            heard_note = "has never been heard from" if heard is None else f"was last heard {describe_seconds(heard)} ago"
            problems.append(build_problem("warning", "network", machine["name"], "machine-quiet", f"it {heard_note} on the private network"))
    network["problems"] = problems
    return network, problems


def run_custom_collectors() -> tuple[dict[str, dict], list[dict]]:
    """Run each executable in collectors/ and keep the JSON it prints.

    This is how something Berth knows nothing about, a private network or a queue, gets into
    the status folder: a small program on this machine that prints JSON.
    """
    results, problems = {}, []
    for collector in sorted(path for path in COLLECTORS_DIR.glob("*") if path.is_file() and os.access(path, os.X_OK)):
        try:
            ran = subprocess.run([str(collector)], capture_output=True, text=True, timeout=COLLECTOR_TIMEOUT_SECONDS)
            if ran.returncode != 0:
                raise ValueError((ran.stderr or ran.stdout).strip().splitlines()[-1] if (ran.stderr or ran.stdout).strip() else "it failed")
            results[collector.stem] = {"data": json.loads(ran.stdout)}
        except (OSError, ValueError, subprocess.TimeoutExpired, IndexError) as error:
            results[collector.stem] = {"error": str(error)}
            problems.append(build_problem("warning", "collector", collector.stem, "collector-failed", f"its collector failed: {error}"))
    return results, problems


def append_history(now: datetime, nodes: list[dict], targets: list[dict], sites: list[dict], keep_days: int) -> None:
    """One line per node, target and site, for the charts. Days older than the keep are deleted."""
    day_dir = STATUS_DIR / HISTORY_DIR / now.strftime("%Y-%m-%d")
    day_dir.mkdir(parents=True, exist_ok=True)
    at = format_time(now)
    node_lines = [
        {
            "at": at, "name": node["name"],
            "cpu_percent": (node.get("cpu") or {}).get("percent"), "load_1m": (node.get("cpu") or {}).get("load_1m"),
            "memory_used_bytes": (node.get("memory") or {}).get("used_bytes"),
            "disk_used_bytes": (node.get("disk") or {}).get("used_bytes"),
            "received_bytes_per_second": (node.get("network") or {}).get("received_bytes_per_second"),
            "sent_bytes_per_second": (node.get("network") or {}).get("sent_bytes_per_second"),
            "manager_round_trip_ms": node.get("manager_round_trip_ms"),
        }
        for node in nodes
    ]
    target_lines = [
        {"at": at, "name": target["label"], "state": target["state"],
         "cpu_percent": target.get("cpu_percent"), "memory_bytes": target.get("memory_bytes")}
        for target in targets
    ]
    site_lines = [
        {"at": at, "name": site["domain"], "up": site["up"], "status_code": site.get("status_code"), "response_ms": site.get("response_ms")}
        for site in sites
    ]
    for file_name, lines in (("nodes.jsonl", node_lines), ("targets.jsonl", target_lines), ("sites.jsonl", site_lines)):
        with open(day_dir / file_name, "a") as history_file:
            history_file.writelines(json.dumps(line) + "\n" for line in lines)
    for old_day_dir in sorted((STATUS_DIR / HISTORY_DIR).glob("*"))[:-keep_days]:
        shutil.rmtree(old_day_dir, ignore_errors=True)


def remove_stale_status_files(folder: str, current_paths: set[Path]) -> None:
    """Drop the file of a target, node or site that no longer exists."""
    for path in (STATUS_DIR / folder).rglob("*.json"):
        if path not in current_paths:
            path.unlink()


def write_status(pipelines: dict[str, dict | None] | None = None, writes_history: bool = False) -> dict:
    """One round: read everything, write the status folder, and return the summary."""
    config = load_config()
    now = read_now()
    interval_seconds = int(config["STATUS_INTERVAL_SECONDS"])
    swarm = read_swarm_state()
    reports = read_agent_reports()

    nodes = [build_node_status(node, reports.get(node["Description"]["Hostname"]), now, interval_seconds) for node in swarm.nodes]
    containers = [container for node in nodes for container in node.get("containers", [])]
    targets = [build_target_status(target, swarm, containers, config, now, pipelines if pipelines is not None else {}) for target in list_targets()]

    uses_https = bool(config["TRAEFIK_ACME_EMAIL"])
    site_owners = {domain: target["label"] for target in targets if target["state"] != "stopped" for domain in target["domains"]}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        sites = list(pool.map(lambda domain: check_site(domain, uses_https), sorted(site_owners)))
    for site in sites:
        site["target"] = site_owners[site["domain"]]
        site["problems"] = []
        if not site["up"]:
            reason = site.get("error") or f"it answers {site.get('status_code')}"
            site["problems"].append(build_problem("problem", "site", site["domain"], "site-down", f"it is not answering: {reason}"))
        elif site.get("certificate_days_left") is not None and site["certificate_days_left"] < CERTIFICATE_WARNING_DAYS:
            site["problems"].append(build_problem(
                "warning", "site", site["domain"], "certificate-expiring",
                f"its certificate expires in {site['certificate_days_left']} days",
            ))

    backups_target = next((target for target in targets if target["label"] == BACKUPS_TARGET_LABEL), None)
    if backups_target and backups_target["state"] == "running":
        for target in targets:
            age_seconds = (target["backup"] or {}).get("age_seconds")
            if target["state"] != "stopped" and (age_seconds is None or age_seconds > BACKUP_STALE_SECONDS):
                age_note = "it has never been backed up" if age_seconds is None else f"its last backup is {describe_seconds(age_seconds)} old"
                target["problems"].append(build_problem("warning", "backup", target["label"], "backup-stale", age_note))

    label_by_target(nodes, targets)
    network, network_problems = read_network_status(nodes)
    custom, custom_problems = run_custom_collectors()
    update = read_update_status()
    berth_problems = []
    if update.get("state") == "failed":
        berth_problems.append(build_problem("problem", "berth", "berth", "update-failed", "its last update failed. See: berth hook update"))
    commit = subprocess.run(["git", "log", "-1", "--format=%H%x1f%s%x1f%cI"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    branch = subprocess.run(["git", "symbolic-ref", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    berth = {
        "root": str(ROOT), "node": os.uname().nodename, "branch": branch or None,
        "commit": commit.split("\x1f")[0] if commit else None, "commit_subject": commit.split("\x1f")[1] if commit else None,
        "update": update, "interval_seconds": interval_seconds, "history_days": int(config["STATUS_HISTORY_DAYS"]),
        "backup_time_utc": config["BACKUP_TIME_UTC"],
    }

    problems = (
        [problem for item in nodes + targets + sites for problem in item["problems"]]
        + network_problems + custom_problems + berth_problems
    )
    summary = {
        "problems": problems,
        "counts": {
            "nodes": len(nodes), "targets": len(targets), "sites": len(sites),
            "targets_running": sum(target["state"] == "running" for target in targets),
            "sites_up": sum(site["up"] for site in sites),
            "problems": sum(problem["level"] == "problem" for problem in problems),
            "warnings": sum(problem["level"] == "warning" for problem in problems),
        },
        "nodes": [node["name"] for node in nodes],
        "targets": [target["label"] for target in targets],
        "sites": [site["domain"] for site in sites],
        "custom": sorted(custom),
        "has_network": network is not None,
        "interval_seconds": interval_seconds,
    }

    # What changed since the last round goes in the event log, once, as it starts and as it ends.
    earlier_summary = read_json_file(STATUS_DIR / SUMMARY_FILE) or {}
    earlier_keys = {(problem["kind"], problem["subject"], problem["code"]): problem for problem in earlier_summary.get("problems", [])}
    current_keys = {(problem["kind"], problem["subject"], problem["code"]): problem for problem in problems}
    if earlier_summary:
        for key in current_keys.keys() - earlier_keys.keys():
            record_event(key[0], "problem", key[1], current_keys[key]["message"])
        for key in earlier_keys.keys() - current_keys.keys():
            record_event(key[0], "resolved", key[1], f"no longer: {earlier_keys[key]['message']}")

    written = {"nodes": set(), "targets": set(), "sites": set(), CUSTOM_DIR: set()}
    for node in nodes:
        write_status_file(f"nodes/{node['name']}.json", node)
        written["nodes"].add(STATUS_DIR / f"nodes/{node['name']}.json")
    for target in targets:
        relative_path = f"targets/{target['kind']}/{target['label'].replace(' ', '/')}.json" if target["kind"] == "core" else f"targets/{target['label'].replace(' ', '/')}.json"
        write_status_file(relative_path, target)
        written["targets"].add(STATUS_DIR / relative_path)
    for site in sites:
        write_status_file(f"sites/{site['domain']}.json", site)
        written["sites"].add(STATUS_DIR / f"sites/{site['domain']}.json")
    for name, result in custom.items():
        write_status_file(f"{CUSTOM_DIR}/{name}.json", result)
        written[CUSTOM_DIR].add(STATUS_DIR / f"{CUSTOM_DIR}/{name}.json")
    for folder, paths in written.items():
        remove_stale_status_files(folder, paths)
    write_status_file("berth.json", berth)
    if network is None:
        (STATUS_DIR / NETWORK_FILE).unlink(missing_ok=True)
    else:
        write_status_file(NETWORK_FILE, network)
    if writes_history:
        append_history(now, nodes, targets, sites, int(config["STATUS_HISTORY_DAYS"]))
    trim_events()
    # Last, so a reader that waits for the summary finds every other file already in place.
    write_status_file(SUMMARY_FILE, summary)
    return summary


def run_status_loop() -> None:
    """Keep the status folder fresh for as long as the hook server runs."""
    pipelines: dict[str, dict | None] = {}
    pipelines_read_at = 0.0
    history_written_at = 0.0
    while True:
        started = time.monotonic()
        try:
            interval_seconds = int(load_config()["STATUS_INTERVAL_SECONDS"])
            if started - pipelines_read_at >= PIPELINE_REFRESH_SECONDS:
                pipelines, pipelines_read_at = {}, started
            writes_history = started - history_written_at >= HISTORY_SAMPLE_SECONDS
            write_status(pipelines, writes_history)
            if writes_history:
                history_written_at = started
        except Exception as error:  # The loop must outlive one bad round: a restarting Docker, a full disk.
            interval_seconds = STATUS_RETRY_SECONDS
            print(f"status: {type(error).__name__}: {error}", flush=True)
        time.sleep(max(interval_seconds - (time.monotonic() - started), 1))


def refresh_status() -> None:
    summary = write_status()
    counts = summary["counts"]
    print(
        f"Wrote {STATUS_DIR.relative_to(ROOT)}/: {counts['targets_running']} of {counts['targets']} targets running, "
        f"{counts['sites_up']} of {counts['sites']} sites up, {counts['problems']} problem(s), {counts['warnings']} warning(s)"
    )
    for problem in summary["problems"]:
        print(f"  {problem['level']}: {problem['subject']}: {problem['message']}")


def write_update_status(state: str, **details: str) -> None:
    status = {"state": state, "at": datetime.now().astimezone().isoformat(timespec="seconds"), **details}
    UPDATE_STATUS_FILE.parent.mkdir(exist_ok=True)
    UPDATE_STATUS_FILE.write_text(json.dumps(status, indent=2) + "\n")
    EARLIER_UPDATE_STATUS_FILE.unlink(missing_ok=True)


def read_update_status() -> dict[str, str]:
    # The earlier place is still read, because the update that moves the file is
    # reported by a hook server that has already been restarted onto this code.
    for status_file in (UPDATE_STATUS_FILE, EARLIER_UPDATE_STATUS_FILE):
        if status_file.is_file():
            return json.loads(status_file.read_text())
    return {"state": "never-run"}


def read_tracked_file(relative_path: str) -> bytes | None:
    """A file of the repository as committed, whether or not this checkout holds it."""
    shown = subprocess.run(["git", "show", f"HEAD:{relative_path}"], cwd=ROOT, capture_output=True)
    return shown.stdout if shown.returncode == 0 else None


def read_server_ignore() -> list[str]:
    """The paths a server's checkout leaves out, from the repository's list."""
    listed = read_tracked_file(SERVER_IGNORE_FILE)
    if listed is None:
        return []
    lines = (line.strip() for line in listed.decode().splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def trim_checkout() -> None:
    """Take out of this folder what the repository says a server has no use for.

    Git keeps every file; only the folder stops showing them, and keeps not showing them as the
    branch moves. `git sparse-checkout disable` brings them all back.
    """
    ignored_paths = read_server_ignore()
    if not ignored_paths:
        subprocess.run(["git", "sparse-checkout", "disable"], cwd=ROOT, capture_output=True)
        return
    # Everything, then each listed path taken away. Git reads these like lines of a .gitignore.
    patterns = ["/*"] + [f"!/{path}" for path in ignored_paths]
    trimmed = subprocess.run(
        ["git", "sparse-checkout", "set", "--no-cone", "--stdin"],
        cwd=ROOT, input="\n".join(patterns) + "\n", capture_output=True, text=True,
    )
    if trimmed.returncode != 0:
        raise BerthError(f"could not trim this checkout: {trimmed.stderr.strip()}")
    print(f"Left out of this folder, as {SERVER_IGNORE_FILE} lists: {', '.join(ignored_paths)}")


def update_berth() -> None:
    """Bring this checkout to the tip of its branch on origin, then set the machine up from it."""
    config = load_config()
    write_update_status("running")
    try:
        branch = run_git(config, "symbolic-ref", "--short", "HEAD", cwd=ROOT)
        # Only tracked files count: berth.env, core/ and projects/ are this machine's own and are ignored.
        if run_git(config, "status", "--porcelain", "--untracked-files=no", cwd=ROOT):
            raise BerthError(
                "this checkout has changes to Berth's own files that are not committed. "
                "Commit them or discard them, then update again."
            )
        earlier_commit = run_git(config, "rev-parse", "HEAD", cwd=ROOT)
        run_git(config, "fetch", "origin", branch, cwd=ROOT)
        # Fast-forward only: a server whose branch has left origin's is a problem to look at, not to merge over.
        run_git(config, "merge", "--ff-only", "FETCH_HEAD", cwd=ROOT)
        commit = run_git(config, "rev-parse", "HEAD", cwd=ROOT)
        if commit == earlier_commit:
            print(f"Already at the tip of {branch} ({commit[:8]})")
        else:
            print(f"Updated {branch} from {earlier_commit[:8]} to {commit[:8]}")
        trim_checkout()

        # Setup runs as a new process, so it is the code just pulled and not the code that pulled it.
        setup = subprocess.run(
            [sys.executable, str(SCRIPT_FILE), "setup"], capture_output=True, text=True
        )
        setup_output = (setup.stdout + setup.stderr).strip()
        print(setup_output)
        if setup.returncode != 0:
            raise BerthError(f"setup failed after the update:\n{setup_output}")

        # The hook server holds the old code in memory until it restarts.
        hook_server = resolve_target(["hook-server"])
        if commit != earlier_commit and read_unit_state(hook_server) == "running":
            restart_unit(hook_server, DEPLOY_TIMEOUT_SECONDS)
    except BerthError as error:
        write_update_status("failed", detail=str(error))
        record_event("update", "problem", "berth", f"update failed: {str(error).splitlines()[0]}")
        raise
    detail_lines = setup_output.splitlines()[-UPDATE_DETAIL_LINE_COUNT:]
    write_update_status("done", branch=branch, commit=commit, detail="\n".join(detail_lines))
    if commit != earlier_commit:
        record_event("update", "info", "berth", f"updated from {earlier_commit[:8]} to {commit[:8]}")


def is_update_running() -> bool:
    shown = subprocess.run(
        ["systemctl", "--user", "is-active", f"{UPDATE_UNIT}.service"], capture_output=True, text=True
    )
    return shown.stdout.strip() in ("active", "activating")


def start_update() -> None:
    """Run `berth update` in a systemd unit of its own, so it outlives the hook server it restarts."""
    write_update_status("running")
    started = subprocess.run(
        [
            "systemd-run", "--user", "--unit", UPDATE_UNIT, "--collect", "--quiet",
            sys.executable, str(SCRIPT_FILE), "update",
        ],
        capture_output=True, text=True,
    )
    if started.returncode != 0:
        detail = started.stderr.strip() or "systemd-run failed"
        write_update_status("failed", detail=detail)
        raise BerthError(f"could not start the update: {detail}")


def describe_update() -> str:
    """The last update as text a pipeline can read: a `state:` line, a `commit:` line, then the detail."""
    status = read_update_status()
    state = status["state"]
    if state == "running" and not is_update_running():
        # The update's process is gone and never recorded an end.
        state = "failed"
        status["detail"] = f"the update stopped without finishing. See: journalctl --user --unit {UPDATE_UNIT}"
    lines = [f"state: {state}"]
    lines += [f"{name}: {status[name]}" for name in ("commit", "branch", "at") if name in status]
    return "\n".join(lines) + "\n\n" + status.get("detail", "")


def build_hook_token(secret: str, names: list[str]) -> str:
    """Each app gets its own token, so a leaked one can redeploy only that app."""
    return hmac.new(secret.encode(), "/".join(names).encode(), hashlib.sha256).hexdigest()


def show_hook(names: list[str]) -> None:
    config = load_config()
    scheme = "https" if config["TRAEFIK_ACME_EMAIL"] else "http"
    if names == UPDATE_HOOK_NAMES:
        url = f"{scheme}://{config['HOOK_DOMAIN']}/update"
        token = build_hook_token(config["HOOK_SECRET"], names)
        print(
            f"URL:    {url}\n"
            f"Token:  {token}\n\n"
            "A POST with the token starts `berth update` on this machine and answers 202.\n"
            "A GET with the token reports how the last update went:\n\n"
            f'  curl -sS -X POST -H "Authorization: Bearer {token}" {url}\n'
            f'  curl -sS -H "Authorization: Bearer {token}" {url}'
        )
        return
    if len(names) != 3:
        raise BerthError("give '<project> <env> <app>' for an app's hook, or 'update' for the hook that updates Berth")
    resolve_target(names)
    url = f"{scheme}://{config['HOOK_DOMAIN']}/deploy/{'/'.join(names)}"
    token = build_hook_token(config["HOOK_SECRET"], names)
    print(
        f"URL:    {url}\n"
        f"Token:  {token}\n\n"
        "A POST with the token redeploys the app and answers 200 only once it is running:\n\n"
        f'  curl --fail-with-body -sS -X POST -H "Authorization: Bearer {token}" {url}'
    )


class HookHandler(http.server.BaseHTTPRequestHandler):
    """Answers POST /deploy/<project>/<env>/<app> by running `berth deploy <project> <env> <app>`,
    and POST /update by starting `berth update`."""

    secret = ""
    # One deploy per target at a time; a second request for the same target waits its turn.
    target_locks: dict[str, threading.Lock] = {}
    target_locks_guard = threading.Lock()
    update_guard = threading.Lock()

    def respond(self, status: int, text: str) -> None:
        body = (text.rstrip() + "\n").encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def is_update_request(self) -> bool:
        return self.path.strip("/") == "update"

    def has_update_token(self) -> bool:
        expected_header = f"Bearer {build_hook_token(self.secret, UPDATE_HOOK_NAMES)}"
        return hmac.compare_digest(self.headers.get("Authorization", ""), expected_header)

    def do_GET(self) -> None:
        if not self.is_update_request():
            self.respond(405, "use POST /deploy/<project>/<env>/<app>")
        elif not self.has_update_token():
            self.respond(401, "missing or wrong token")
        else:
            self.respond(200, describe_update())

    def start_update(self) -> None:
        if not self.has_update_token():
            self.respond(401, "missing or wrong token")
            return
        with self.update_guard:
            if is_update_running():
                self.respond(409, "an update is already running")
                return
            try:
                start_update()
            except BerthError as error:
                print(f"update: FAILED to start: {error}", flush=True)
                self.respond(500, str(error))
                return
        print("update: started", flush=True)
        # The update restarts this server, so it cannot wait here for the result. GET /update has it.
        self.respond(202, "update started. GET /update reports how it went.")

    def receive_node_report(self) -> None:
        expected_header = f"Bearer {build_hook_token(self.secret, STATUS_HOOK_NAMES)}"
        if not hmac.compare_digest(self.headers.get("Authorization", ""), expected_header):
            self.respond(401, "missing or wrong token")
            return
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= STATUS_REPORT_BYTES_MAX:
            self.respond(413, "a report must be JSON of at most 2 MB")
            return
        try:
            report = json.loads(self.rfile.read(length))
            node_name = report["node"]
            if not isinstance(node_name, str) or not NODE_NAME_PATTERN.match(node_name):
                raise ValueError("node")
        except (ValueError, KeyError, TypeError):
            self.respond(400, "not a node report")
            return
        reports_dir = STATUS_DIR / AGENT_REPORTS_DIR
        reports_dir.mkdir(parents=True, exist_ok=True)
        unfinished_path = reports_dir / f".{node_name}.tmp"
        unfinished_path.write_text(json.dumps(report))
        unfinished_path.replace(reports_dir / f"{node_name}.json")
        self.respond(200, "ok")

    def log_message(self, format: str, *args) -> None:
        # The node agents report every few seconds. Their lines would bury the deploys.
        # A request too broken to parse has no headers yet, and is worth a line.
        headers = getattr(self, "headers", None)
        is_own_check = headers is not None and headers.get("User-Agent") == STATUS_USER_AGENT
        if self.path.strip("/") != "status/node" and not is_own_check:
            super().log_message(format, *args)

    def do_POST(self) -> None:
        if self.is_update_request():
            self.start_update()
            return
        if self.path.strip("/") == "status/node":
            self.receive_node_report()
            return
        parts = self.path.strip("/").split("/")
        if len(parts) != 4 or parts[0] != "deploy" or not all(NAME_PATTERN.match(part) for part in parts[1:]):
            self.respond(404, "use POST /deploy/<project>/<env>/<app>")
            return
        names = parts[1:]
        label = " ".join(names)
        # The token is checked before the target, so a wrong token learns nothing about which apps exist.
        expected_header = f"Bearer {build_hook_token(self.secret, names)}"
        if not hmac.compare_digest(self.headers.get("Authorization", ""), expected_header):
            self.respond(401, "missing or wrong token")
            return
        if not is_stack_folder(PROJECTS_DIR.joinpath(*names)):
            self.respond(404, f"no app '{label}'")
            return

        with self.target_locks_guard:
            target_lock = self.target_locks.setdefault(label, threading.Lock())
        with target_lock:
            deployed = subprocess.run(
                [sys.executable, str(SCRIPT_FILE), "deploy", *names],
                capture_output=True, text=True,
            )
        output = (deployed.stdout + deployed.stderr).strip()
        print(f"deploy {label}: {'ok' if deployed.returncode == 0 else 'FAILED'}", flush=True)
        self.respond(200 if deployed.returncode == 0 else 500, output)


def serve_hooks() -> None:
    config = load_config()
    HookHandler.secret = config["HOOK_SECRET"]
    address = (config["BERTH_NODE_ADDRESS"], int(config["HOOK_PORT"]))
    server = http.server.ThreadingHTTPServer(address, HookHandler)
    print(f"Listening for deploy hooks on {address[0]}:{address[1]}", flush=True)
    # The same process keeps the status folder fresh, so there is one thing to keep running.
    threading.Thread(target=run_status_loop, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="berth", description="Deploy apps that are folders of Compose files to a Docker Swarm."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    target_help = "'<core-service>' or '<project> <env> <app>'"

    commands.add_parser("setup", help="prepare this machine from berth.env; safe to run again")
    commands.add_parser("update", help="pull this checkout's branch from origin, then run setup from it")

    create = commands.add_parser("create", help="scaffold a new app folder from a template")
    create.add_argument("project")
    create.add_argument("env")
    create.add_argument("app")
    create.add_argument("--repo", help="Git repository the app comes from, as an https URL")
    create.add_argument("--branch", help="branch of that repository to deploy")
    create.add_argument("--stack-file", help="path of the stack file inside that repository")
    create.add_argument("--template", help="folder under templates/apps/ (default: repo with --repo, else web)")
    create.add_argument("--image", help="without --repo: image to run, for example registry.gitlab.com/group/project:prod")
    create.add_argument("--domain", help="domain Traefik routes to the app")
    create.add_argument("--port", default="80", help="port the app listens on in its container (default: 80)")
    create.add_argument("--node", help="node to pin the app to (default: this machine)")

    deploy = commands.add_parser("deploy", help="pull or build the images and start the target")
    deploy.add_argument("target", nargs="+", help=target_help)
    timeout_help = f"how long to wait for the target to come up (default: {DEPLOY_TIMEOUT_SECONDS})"
    deploy.add_argument("--timeout-seconds", type=int, default=DEPLOY_TIMEOUT_SECONDS, help=timeout_help)

    restart = commands.add_parser("restart", help="restart the target so it rereads files mounted into it")
    restart.add_argument("target", nargs="+", help=target_help)
    restart.add_argument("--timeout-seconds", type=int, default=DEPLOY_TIMEOUT_SECONDS, help=timeout_help)

    stop = commands.add_parser("stop", help="stop the target and keep its data")
    stop.add_argument("target", nargs="+", help=target_help)

    commands.add_parser("status", help="show every target, its state, its node and its domains")
    commands.add_parser("refresh", help="rewrite the status folder now, instead of waiting for the next round")

    logs = commands.add_parser("logs", help="follow the target's logs")
    logs.add_argument("target", nargs="+", help=target_help)
    logs.add_argument("--tail", type=int, default=100, help="lines of history to show first (default: 100)")

    backup = commands.add_parser("backup", help="back up the target's config and data, or every target with --all")
    backup.add_argument("target", nargs="*", help=target_help)
    backup.add_argument("--all", action="store_true", help="back up every target; this is what the daily timer runs")

    restore = commands.add_parser("restore", help="put a target's data back from a backup, replacing what is there")
    restore.add_argument("target", nargs="+", help=target_help)
    restore.add_argument("--from", dest="timestamp", help="the backup to restore, by its folder name (default: the latest)")
    restore.add_argument("--yes", action="store_true", help="go ahead without asking")

    hook = commands.add_parser("hook", help="show the URL and token of a hook: an app's, or the one that updates Berth")
    hook.add_argument("names", nargs="+", metavar="name", help="'<project> <env> <app>', or 'update'")

    commands.add_parser("extension", help="build the editor extension's package and say how to install it")

    commands.add_parser("serve-hooks", help="run the deploy hook server; the hook-server service runs this")

    return parser


def main() -> int:
    # Line by line, so Berth's own lines and Docker's appear in the order they happened even in a journal.
    sys.stdout.reconfigure(line_buffering=True)
    args = build_parser().parse_args()
    try:
        if args.command == "setup":
            set_up_machine()
        elif args.command == "update":
            update_berth()
        elif args.command == "create":
            values = {
                "image": args.image, "domain": args.domain, "port": args.port, "node": args.node,
                "repo": args.repo, "branch": args.branch, "stack_file": args.stack_file,
            }
            template = args.template or ("repo" if args.repo else "web")
            create_app(args.project, args.env, args.app, template, values)
        elif args.command == "deploy":
            target = resolve_target(args.target)
            run_recorded(
                "deploy", target.label, lambda: deploy_target(target, args.timeout_seconds), lambda: describe_deployed(target)
            )
        elif args.command == "restart":
            target = resolve_target(args.target)
            run_recorded("restart", target.label, lambda: restart_target(target, args.timeout_seconds), lambda: "restarted")
        elif args.command == "stop":
            target = resolve_target(args.target)
            run_recorded("stop", target.label, lambda: stop_target(target), lambda: "stopped")
        elif args.command == "refresh":
            refresh_status()
        elif args.command == "status":
            show_status()
        elif args.command == "logs":
            follow_logs(resolve_target(args.target), args.tail)
        elif args.command == "backup":
            if args.all == bool(args.target):
                raise BerthError("give a target to back up, or --all for every target")
            if args.all:
                backup_all_targets()
            else:
                target = resolve_target(args.target)
                run_recorded("backup", target.label, lambda: backup_target(target), lambda: "backed up")
        elif args.command == "restore":
            target = resolve_target(args.target)
            run_recorded(
                "restore", target.label, lambda: restore_target(target, args.timestamp, args.yes),
                lambda: f"restored from {find_backup(target, args.timestamp).name}",
            )
        elif args.command == "hook":
            show_hook(args.names)
        elif args.command == "extension":
            show_extension()
        elif args.command == "serve-hooks":
            serve_hooks()
    except BerthError as error:
        print(f"berth: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

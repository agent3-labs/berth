#!/usr/bin/env python3
"""Berth: deploy apps that are folders of Compose files to a Docker Swarm.

`berth setup` prepares a machine from berth.env. After that, a target is one
folder in the tree, deployed as one swarm stack:

    berth deploy traefik          core/traefik             stack berth-traefik
    berth deploy shop prod api    projects/shop/prod/api   stack shop-api-prod
"""

import argparse
import getpass
import hashlib
import hmac
import http.server
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

# Worked out once, at start. `berth` on the PATH is a link to this file, and setup replaces that
# link, so resolving it later, in the moment the link is gone, yields the link's own path.
SCRIPT_FILE = Path(__file__).resolve()
ROOT = SCRIPT_FILE.parent.parent
CORE_DIR = ROOT / "core"
PROJECTS_DIR = ROOT / "projects"
APP_TEMPLATES_DIR = ROOT / "templates" / "apps"
CORE_TEMPLATES_DIR = ROOT / "templates" / "core"
BACKUPS_DIR = ROOT / "backups"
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
# `berth update` records how it went here, for the hook that started it to report.
UPDATE_STATUS_FILE = ROOT / ".update-status.json"
# The systemd unit a hook-started update runs in. Its own unit, so the update can restart the hook server.
UPDATE_UNIT = "berth-update"
# What the update hook's token is made from. An app's is made from three names, so the two cannot collide.
UPDATE_HOOK_NAMES = ["update"]
UPDATE_DETAIL_LINE_COUNT = 40

POLL_INTERVAL_SECONDS = 2
# A deploy counts as converged once every poll in a row agrees, so a crash loop is not a success.
STABLE_POLL_COUNT = 3
TASK_STOP_TIMEOUT_SECONDS = 60
BACKUP_CONNECT_ATTEMPT_COUNT = 60

NAME_PATTERN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
PLACEHOLDER_PATTERN = re.compile(r"\{\{(\w+)\}\}")
HOST_RULE_PATTERN = re.compile(r"Host\(`([^`]+)`\)")
PINNED_NODE_PATTERN = re.compile(r"^node\.hostname\s*==\s*(\S+)$")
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
        unit_file = folder / f"{parts[1]}.service"
        return Target(
            label=parts[1],
            folder=folder,
            stack_name=f"berth-{parts[1]}",
            unit_file=unit_file if unit_file.is_file() else None,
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


def deploy_unit(target: Target, timeout_seconds: int) -> None:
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
    try:
        subprocess.run(
            ["journalctl", "--user", "--unit", target.unit_file.name, "--follow", "--lines", str(tail)]
        )
    except KeyboardInterrupt:
        pass


def create_backup_folder(target: Target) -> Path:
    """A new timestamped folder holding a copy of every file in the target's folder."""
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    destination = BACKUPS_DIR / target.folder.relative_to(ROOT) / timestamp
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


def show_status() -> None:
    require_manager()
    rows = [("TARGET", "STATE", "NODE", "DOMAINS")]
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
        rows.append((target.label, state, node_names, ", ".join(read_domains(target)) or "-"))
    if len(rows) == 1:
        print("No targets yet. Create one with: berth create <project> <env> <app> --image <image> --domain <domain>")
        return
    widths = [max(len(row[column]) for row in rows) for column in range(3)]
    for label, state, node_names, domains in rows:
        print(f"{label:<{widths[0]}}  {state:<{widths[1]}}  {node_names:<{widths[2]}}  {domains}")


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


def plan_volume_archives(config: dict) -> list[tuple[str, str]]:
    """Every (volume name, node) pair to archive. A volume lives on the node its service is pinned to."""
    archives = set()
    for service_name, service_config in config["services"].items():
        volume_keys = [mount["source"] for mount in service_config.get("volumes", []) if mount["type"] == "volume"]
        if not volume_keys:
            continue
        node_name = read_pinned_node(service_config)
        if node_name is None:
            raise BerthError(
                f"service {service_name} has volumes but is not pinned to a node, so its data could be anywhere. "
                "Add a 'node.hostname == <node>' placement constraint"
            )
        for volume_key in volume_keys:
            archives.add((config["volumes"][volume_key]["name"], node_name))
    return sorted(archives)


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


def archive_volume(volume_name: str, node_name: str, destination: Path, helper_name: str) -> None:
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


def backup_target(target: Target) -> None:
    if target.unit_file:
        destination = create_backup_folder(target)
        print(f"Backed up config to {destination.relative_to(ROOT)}")
        return
    require_manager()
    ensure_target_networks(target)
    archives = plan_volume_archives(read_stack_config(target))
    destination = create_backup_folder(target)

    # Volumes are copied while the app is scaled to zero, so a database is never caught mid-write.
    replica_counts = {
        service["Spec"]["Name"]: read_desired_replica_count(service)
        for service in read_services(target.stack_name)
        if read_desired_replica_count(service)
    }
    if archives and replica_counts:
        scale_services({service_name: 0 for service_name in replica_counts})
    try:
        if archives and replica_counts:
            wait_until_stopped(target.stack_name)
        for index, (volume_name, node_name) in enumerate(archives):
            print(f"Archiving volume {volume_name} from node {node_name}...")
            archive_volume(volume_name, node_name, destination, f"berth-backup-{destination.name}-{index}")
    finally:
        if archives and replica_counts:
            scale_services(replica_counts)

    volume_summary = f"{len(archives)} volume(s)" if archives else "no volumes"
    print(f"Backed up config and {volume_summary} to {destination.relative_to(ROOT)}")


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
    values = {**config, "BERTH_ROOT": str(ROOT)}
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


def write_update_status(state: str, **details: str) -> None:
    status = {"state": state, "at": datetime.now().astimezone().isoformat(timespec="seconds"), **details}
    UPDATE_STATUS_FILE.write_text(json.dumps(status, indent=2) + "\n")


def read_update_status() -> dict[str, str]:
    if not UPDATE_STATUS_FILE.is_file():
        return {"state": "never-run"}
    return json.loads(UPDATE_STATUS_FILE.read_text())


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
        raise
    detail_lines = setup_output.splitlines()[-UPDATE_DETAIL_LINE_COUNT:]
    write_update_status("done", branch=branch, commit=commit, detail="\n".join(detail_lines))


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

    def do_POST(self) -> None:
        if self.is_update_request():
            self.start_update()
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

    logs = commands.add_parser("logs", help="follow the target's logs")
    logs.add_argument("target", nargs="+", help=target_help)
    logs.add_argument("--tail", type=int, default=100, help="lines of history to show first (default: 100)")

    backup = commands.add_parser("backup", help="archive the target's config and volumes")
    backup.add_argument("target", nargs="+", help=target_help)

    hook = commands.add_parser("hook", help="show the URL and token of a hook: an app's, or the one that updates Berth")
    hook.add_argument("names", nargs="+", metavar="name", help="'<project> <env> <app>', or 'update'")

    commands.add_parser("serve-hooks", help="run the deploy hook server; the hook-server service runs this")

    return parser


def main() -> int:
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
            deploy_target(resolve_target(args.target), args.timeout_seconds)
        elif args.command == "restart":
            restart_target(resolve_target(args.target), args.timeout_seconds)
        elif args.command == "stop":
            stop_target(resolve_target(args.target))
        elif args.command == "status":
            show_status()
        elif args.command == "logs":
            follow_logs(resolve_target(args.target), args.tail)
        elif args.command == "backup":
            backup_target(resolve_target(args.target))
        elif args.command == "hook":
            show_hook(args.names)
        elif args.command == "serve-hooks":
            serve_hooks()
    except BerthError as error:
        print(f"berth: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

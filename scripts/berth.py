#!/usr/bin/env python3
"""Berth: deploy apps that are folders of Compose files to a Docker Swarm.

`berth setup` prepares a machine from berth.env. After that, a target is one
folder in the tree, deployed as one swarm stack:

    berth deploy traefik          core/traefik         stack berth-traefik
    berth deploy shop-api prod    apps/shop-api/prod   stack shop-api-prod
"""

import argparse
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CORE_DIR = ROOT / "core"
APPS_DIR = ROOT / "apps"
APP_TEMPLATES_DIR = ROOT / "templates" / "apps"
CORE_TEMPLATES_DIR = ROOT / "templates" / "core"
BACKUPS_DIR = ROOT / "backups"
ROUTES_DIR = CORE_DIR / "traefik" / "routes"

# This machine's settings. The example file lists every name; all but these need a value.
CONFIG_FILE = ROOT / "berth.env"
CONFIG_EXAMPLE_FILE = ROOT / "berth.env.example"
OPTIONAL_CONFIG_NAMES = {"TRAEFIK_ACME_EMAIL"}

COMPOSE_FILE = "docker-compose.yml"
ENV_FILE = ".env"
PROXY_NETWORK = "berth-proxy"
HELPER_IMAGE = "alpine"
CODE_SERVER_INSTALLER_URL = "https://code-server.dev/install.sh"
# Traefik's static config comes in two variants; setup writes the one berth.env asks for.
TRAEFIK_STATIC_FILE = "traefik.yml"
TRAEFIK_STATIC_VARIANTS = {"http": "traefik.http.yml", "https": "traefik.https.yml"}
DEPLOY_TIMEOUT_SECONDS = 180
BACKUP_PORT = 9000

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


def run_docker(*args: str, cwd: Path | None = None) -> None:
    result = subprocess.run(["docker", *args], cwd=cwd)
    if result.returncode != 0:
        raise BerthError(f"docker {' '.join(args[:2])} failed")


def read_docker(*args: str, cwd: Path | None = None) -> str:
    result = subprocess.run(["docker", *args], cwd=cwd, capture_output=True, text=True)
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
    """berth.env, with a value for every name the example file lists."""
    if not CONFIG_FILE.is_file():
        shutil.copy(CONFIG_EXAMPLE_FILE, CONFIG_FILE)
        CONFIG_FILE.chmod(0o600)
        raise BerthError(
            f"created {CONFIG_FILE.name} from {CONFIG_EXAMPLE_FILE.name}. Fill in its values, then run ./setup.sh again"
        )
    config = {name: "" for name in read_env_file(CONFIG_EXAMPLE_FILE)} | read_env_file(CONFIG_FILE)
    empty_names = sorted(name for name, value in config.items() if not value and name not in OPTIONAL_CONFIG_NAMES)
    if empty_names:
        raise BerthError(f"{CONFIG_FILE.name} has no value for: {', '.join(empty_names)}")
    return config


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
    return Target(label=f"{parts[1]} {parts[2]}", folder=folder, stack_name=f"{parts[1]}-{parts[2]}")


def resolve_target(names: list[str]) -> Target:
    for name in names:
        validate_name(name)
    if len(names) == 1:
        folder = CORE_DIR / names[0]
    elif len(names) == 2:
        folder = APPS_DIR / names[0] / names[1]
    else:
        raise BerthError("a target is '<core-service>' or '<app> <env>'")
    target = build_target(folder)
    if target.unit_file is None and not (folder / COMPOSE_FILE).is_file():
        raise BerthError(f"no {COMPOSE_FILE} or systemd unit in {folder.relative_to(ROOT)}")
    return target


def list_targets() -> list[Target]:
    core_targets = [build_target(folder) for folder in sorted(CORE_DIR.glob("*")) if folder.is_dir()]
    app_folders = sorted(compose_file.parent for compose_file in APPS_DIR.glob(f"*/*/{COMPOSE_FILE}"))
    return [
        target for target in core_targets if target.unit_file or (target.folder / COMPOSE_FILE).is_file()
    ] + [build_target(folder) for folder in app_folders]


def require_manager() -> None:
    if read_docker("info", "--format", "{{.Swarm.ControlAvailable}}").strip() != "true":
        raise BerthError(
            "this machine is not a swarm manager. Berth runs on a manager node; "
            "start a swarm with: docker swarm init --advertise-addr <this machine's address>"
        )


def read_node_names() -> list[str]:
    return sorted(read_docker("node", "ls", "--format", "{{.Hostname}}").split())


def ensure_proxy_network() -> None:
    inspected = subprocess.run(
        ["docker", "network", "inspect", PROXY_NETWORK, "--format", "{{.Scope}}"],
        capture_output=True, text=True,
    )
    if inspected.returncode == 0:
        if inspected.stdout.strip() != "swarm":
            raise BerthError(f"network {PROXY_NETWORK} exists but is not a swarm overlay; remove it and retry")
        return
    read_docker(
        "network", "create", "--driver", "overlay", "--attachable",
        # Docker takes the 50-byte overlay header off the link MTU itself.
        "--opt", f"com.docker.network.driver.mtu={load_config()['SWARM_LINK_MTU_BYTES']}", PROXY_NETWORK,
    )


def read_stack_config(target: Target) -> dict:
    """The Compose file as Docker resolves it, with full volume names."""
    output = read_docker(
        "compose", "--project-name", target.stack_name, "config", "--format", "json", cwd=target.folder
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
    source = ROUTES_DIR / f"{target.label}.yml" if target.unit_file else target.folder / COMPOSE_FILE
    if not source.is_file():
        return []
    return sorted(set(HOST_RULE_PATTERN.findall(source.read_text())))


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
    shutil.copytree(target.folder, destination)
    destination.chmod(0o700)
    return destination


def create_app(app: str, env: str, template: str, values: dict[str, str | None]) -> None:
    validate_name(app)
    validate_name(env)
    template_dir = APP_TEMPLATES_DIR / template
    if not template_dir.is_dir():
        available = ", ".join(sorted(path.name for path in APP_TEMPLATES_DIR.iterdir() if path.is_dir()))
        raise BerthError(f"no template '{template}'. Available: {available}")
    folder = APPS_DIR / app / env
    if folder.exists():
        raise BerthError(f"{folder.relative_to(ROOT)} already exists")

    require_manager()
    node_names = read_node_names()
    if values["node"] is None:
        values["node"] = read_docker("info", "--format", "{{.Name}}").strip()
    elif values["node"] not in node_names:
        raise BerthError(f"no node '{values['node']}' in the swarm. Nodes: {', '.join(node_names)}")

    # Render everything before writing, so a missing value leaves no half-made folder.
    rendered, missing = render_template(template_dir, {**values, "app": app, "env": env})
    if missing:
        flags = ", ".join(f"--{name}" for name in sorted(missing))
        raise BerthError(f"template '{template}' needs {flags}")

    for relative_path, text in rendered.items():
        destination = folder / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text)
        if destination.name == ENV_FILE:
            destination.chmod(0o600)
    print(
        f"Created {folder.relative_to(ROOT)}, pinned to node {values['node']}. "
        f"Edit it, then run: berth deploy {app} {env}"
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
    ensure_proxy_network()
    config = read_stack_config(target)
    # An image built here exists on this node only; other nodes need a registry image.
    if any("build" in service for service in config["services"].values()):
        run_docker("compose", "--project-name", target.stack_name, "build", cwd=target.folder)

    earlier_update_starts = read_update_starts(target.stack_name)
    run_docker(
        "stack", "deploy", "--compose-file", COMPOSE_FILE, "--with-registry-auth", "--prune",
        "--detach=true", target.stack_name, cwd=target.folder,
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
        print("No targets yet. Create one with: berth create <app> <env> --image <image> --domain <domain>")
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
    ensure_proxy_network()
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
    command_link = Path.home() / ".local" / "bin" / "berth"
    command_link.parent.mkdir(parents=True, exist_ok=True)
    if command_link.is_symlink() or not command_link.exists():
        command_link.unlink(missing_ok=True)
        command_link.symlink_to(Path(__file__).resolve())
    if str(command_link.parent) not in os.environ.get("PATH", "").split(os.pathsep):
        print(f"Add {command_link.parent} to your PATH to run `berth` from anywhere")


def set_up_machine() -> None:
    config = load_config()
    CONFIG_FILE.chmod(0o600)
    Path(__file__).resolve().chmod(0o755)
    require_docker()
    ensure_swarm(config["BERTH_NODE_ADDRESS"])
    ensure_proxy_network()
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
        "  next:        berth status"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="berth", description="Deploy apps that are folders of Compose files to a Docker Swarm."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    target_help = "'<core-service>' or '<app> <env>'"

    commands.add_parser("setup", help="prepare this machine from berth.env; safe to run again")

    create = commands.add_parser("create", help="scaffold a new app folder from a template")
    create.add_argument("app")
    create.add_argument("env")
    create.add_argument("--template", default="web", help="folder under templates/apps/ (default: web)")
    create.add_argument("--image", help="image to run, for example registry.gitlab.com/group/project:prod")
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

    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        if args.command == "setup":
            set_up_machine()
        elif args.command == "create":
            values = {"image": args.image, "domain": args.domain, "port": args.port, "node": args.node}
            create_app(args.app, args.env, args.template, values)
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
    except BerthError as error:
        print(f"berth: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

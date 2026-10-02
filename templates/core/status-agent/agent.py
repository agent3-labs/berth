"""Berth's status agent: reports one node's numbers to the manager.

One copy runs on every node of the swarm. Every few seconds it reads how the
machine is doing (processor, memory, disk, network, containers) and posts that
as JSON to Berth's hook server on the manager, which writes it into the status
folder. It only reads; it changes nothing on the node.

It runs in a container with the host's network, the host's root mounted
read-only at /host, and the Docker socket read-only. /proc in a container
already shows the host's processor and memory.

Settings come from the environment: BERTH_STATUS_URL, BERTH_STATUS_TOKEN,
BERTH_STATUS_INTERVAL_SECONDS and NODE_NAME.
"""

import http.client
import json
import os
import socket
import time
import urllib.request
from datetime import datetime, timezone

DOCKER_SOCKET = "/var/run/docker.sock"
HOST_ROOT = "/host"
REQUEST_TIMEOUT_SECONDS = 10
# Measuring every volume walks its files, so it is done now and then, not every round.
VOLUME_TIMEOUT_SECONDS = 120
VOLUME_REFRESH_SECONDS = 600
# Interfaces that are Docker's own plumbing, not the machine's links.
INTERNAL_INTERFACE_PREFIXES = ("lo", "veth", "br-", "docker", "vx-")
STACK_LABEL = "com.docker.stack.namespace"
SERVICE_LABEL = "com.docker.swarm.service.name"


class DockerConnection(http.client.HTTPConnection):
    """HTTP over Docker's unix socket."""

    def __init__(self):
        super().__init__("localhost", timeout=REQUEST_TIMEOUT_SECONDS)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(DOCKER_SOCKET)


def read_docker(path, timeout_seconds=REQUEST_TIMEOUT_SECONDS):
    connection = DockerConnection()
    connection.timeout = timeout_seconds
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        body = response.read()
        if response.status != 200:
            raise OSError(f"docker answered {response.status} for {path}")
        return json.loads(body)
    finally:
        connection.close()


def read_lines(path):
    with open(path) as file:
        return file.read().splitlines()


def read_cpu_times():
    """(busy, total) processor time since boot, in the kernel's ticks."""
    fields = [int(value) for value in read_lines("/proc/stat")[0].split()[1:]]
    idle = fields[3] + fields[4]
    return sum(fields) - idle, sum(fields)


def read_memory():
    values = {}
    for line in read_lines("/proc/meminfo"):
        name, amount = line.split(":")
        values[name] = int(amount.split()[0]) * 1024
    return {
        "total_bytes": values["MemTotal"],
        "available_bytes": values["MemAvailable"],
        "used_bytes": values["MemTotal"] - values["MemAvailable"],
        "swap_total_bytes": values.get("SwapTotal", 0),
        "swap_used_bytes": values.get("SwapTotal", 0) - values.get("SwapFree", 0),
    }


def read_disk():
    usage = os.statvfs(HOST_ROOT)
    total = usage.f_blocks * usage.f_frsize
    free = usage.f_bavail * usage.f_frsize
    # Used is what files take up. Free is what an ordinary user may still write, which is less
    # than the rest: the filesystem holds some blocks back for root.
    used = (usage.f_blocks - usage.f_bfree) * usage.f_frsize
    return {"path": "/", "total_bytes": total, "free_bytes": free, "used_bytes": used}


def read_network_totals():
    """(received, sent) bytes since boot over the machine's own links."""
    received = sent = 0
    for line in read_lines("/proc/net/dev")[2:]:
        name, counters = line.split(":")
        if name.strip().startswith(INTERNAL_INTERFACE_PREFIXES):
            continue
        fields = counters.split()
        received += int(fields[0])
        sent += int(fields[8])
    return received, sent


def read_containers(earlier_cpu):
    """Every running container with what it is using. `earlier_cpu` holds the last reading per container."""
    containers = []
    current_cpu = {}
    for container in read_docker("/containers/json"):
        labels = container.get("Labels") or {}
        entry = {
            "name": container["Names"][0].lstrip("/"),
            "stack": labels.get(STACK_LABEL),
            "service": labels.get(SERVICE_LABEL),
            "image": container["Image"].split("@")[0],
            "created_at": datetime.fromtimestamp(container["Created"], timezone.utc).isoformat(timespec="seconds"),
            "status": container.get("Status", ""),
            "health": "healthy" if "(healthy)" in container.get("Status", "") else (
                "unhealthy" if "(unhealthy)" in container.get("Status", "") else None
            ),
        }
        try:
            stats = read_docker(f"/containers/{container['Id']}/stats?stream=false&one-shot=true")
            cpu_total = stats["cpu_stats"]["cpu_usage"]["total_usage"]
            system_total = stats["cpu_stats"].get("system_cpu_usage", 0)
            cpu_count = stats["cpu_stats"].get("online_cpus") or os.cpu_count()
            current_cpu[container["Id"]] = (cpu_total, system_total)
            if container["Id"] in earlier_cpu and system_total > earlier_cpu[container["Id"]][1]:
                earlier_total, earlier_system = earlier_cpu[container["Id"]]
                # 100 means one whole processor, as `docker stats` shows it.
                entry["cpu_percent"] = round(
                    (cpu_total - earlier_total) / (system_total - earlier_system) * cpu_count * 100, 2
                )
            memory = stats.get("memory_stats", {})
            # Without the page cache, which the kernel gives back on demand.
            cache = memory.get("stats", {}).get("inactive_file", 0)
            entry["memory_bytes"] = max(memory.get("usage", 0) - cache, 0)
        except (OSError, KeyError, ValueError):
            # A container that stopped between the two calls. Report it without numbers.
            pass
        containers.append(entry)
    earlier_cpu.clear()
    earlier_cpu.update(current_cpu)
    return sorted(containers, key=lambda entry: entry["name"])


def read_volumes():
    """Every volume on the node with the space it takes and the stack it belongs to."""
    volumes = []
    for volume in read_docker("/system/df?type=volume", VOLUME_TIMEOUT_SECONDS).get("Volumes") or []:
        usage = volume.get("UsageData") or {}
        volumes.append({
            "name": volume["Name"],
            "stack": (volume.get("Labels") or {}).get(STACK_LABEL),
            "size_bytes": usage.get("Size") if usage.get("Size", -1) >= 0 else None,
            "in_use": usage.get("RefCount", 0) > 0,
        })
    return sorted(volumes, key=lambda volume: volume["name"])


def post_report(url, token, report):
    request = urllib.request.Request(
        url, data=json.dumps(report).encode(), method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    started = time.monotonic()
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
        response.read()
    return round((time.monotonic() - started) * 1000)


def main():
    url = os.environ["BERTH_STATUS_URL"]
    token = os.environ["BERTH_STATUS_TOKEN"]
    interval_seconds = int(os.environ["BERTH_STATUS_INTERVAL_SECONDS"])
    node_name = os.environ.get("NODE_NAME") or socket.gethostname()

    earlier_cpu_times = read_cpu_times()
    earlier_network = read_network_totals()
    earlier_moment = time.monotonic()
    earlier_container_cpu = {}
    read_containers(earlier_container_cpu)
    manager_round_trip_ms = None
    volumes, volumes_read_at = None, 0.0

    while True:
        time.sleep(interval_seconds)
        try:
            cpu_times, network, moment = read_cpu_times(), read_network_totals(), time.monotonic()
            elapsed = moment - earlier_moment
            busy, total = cpu_times[0] - earlier_cpu_times[0], cpu_times[1] - earlier_cpu_times[1]
            load = read_lines("/proc/loadavg")[0].split()
            uptime_seconds = int(float(read_lines("/proc/uptime")[0].split()[0]))
            version = read_docker("/version")
            if volumes is None or moment - volumes_read_at >= VOLUME_REFRESH_SECONDS:
                volumes_read_at = moment
                try:
                    volumes = read_volumes()
                except Exception as error:  # Sizes are worth having, not worth losing the report over.
                    print(f"status agent: volumes: {type(error).__name__}: {error}", flush=True)
            report = {
                "node": node_name,
                "reported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "kernel": os.uname().release,
                "uptime_seconds": uptime_seconds,
                "cpu": {
                    "count": os.cpu_count(),
                    # Of the whole machine: 100 means every processor busy.
                    "percent": round(busy / total * 100, 1) if total else 0.0,
                    "load_1m": float(load[0]), "load_5m": float(load[1]), "load_15m": float(load[2]),
                },
                "memory": read_memory(),
                "disk": read_disk(),
                "network": {
                    "received_bytes_per_second": round((network[0] - earlier_network[0]) / elapsed),
                    "sent_bytes_per_second": round((network[1] - earlier_network[1]) / elapsed),
                },
                "docker": {"version": version.get("Version")},
                "containers": read_containers(earlier_container_cpu),
                "volumes": volumes or [],
                # How long the last report took to reach the manager and be answered.
                "manager_round_trip_ms": manager_round_trip_ms,
            }
            earlier_cpu_times, earlier_network, earlier_moment = cpu_times, network, moment
            manager_round_trip_ms = post_report(url, token, report)
        except Exception as error:  # Keep reporting: one bad reading or a manager that is away must not end the agent.
            print(f"status agent: {type(error).__name__}: {error}", flush=True)


if __name__ == "__main__":
    main()

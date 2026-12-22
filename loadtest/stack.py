"""The gateways under test, and the check that they can only reach the fake provider."""

import socket
import sys

import requests

# Fixed on purpose, so nobody can point the test at another server. These names only exist
# on the closed network in compose.yaml.
GATEWAY = "http://gateway:8000"
BALANCER = "http://balancer:8000"
FAKE_PROVIDER = "http://fake-provider:9000"
ADMIN = {"Authorization": "Bearer only-for-the-load-test"}


def gateways() -> list[str]:
    """The address of each running gateway. There can be several with the same name."""
    _, _, addresses = socket.gethostbyname_ex("gateway")
    return [f"http://{address}:8000" for address in addresses]


def refuse_real_providers() -> None:
    for gateway in gateways():
        mode = requests.get(f"{gateway}/health", timeout=5).json().get("provider_mode")
        if mode != "fake":
            sys.exit(f"Refusing to run: a gateway is in {mode} mode and could spend real quota.")


def new_key() -> str:
    body = {"name": "load test"}
    reply = requests.post(f"{GATEWAY}/admin/keys", headers=ADMIN, json=body, timeout=5)
    reply.raise_for_status()
    return reply.json()["key"]


def counted_and_logged() -> tuple[int, int]:
    """Requests in the memory of all gateways, and rows in their database."""
    counted = 0
    for gateway in gateways():
        lines = requests.get(f"{gateway}/metrics", headers=ADMIN, timeout=10).text.splitlines()
        counted += sum(
            float(x.split()[-1]) for x in lines if x.startswith("switchboard_requests_total")
        )
    usage = requests.get(f"{GATEWAY}/admin/usage?period=24h", headers=ADMIN, timeout=10).json()
    return int(counted), usage["totals"]["requests"]

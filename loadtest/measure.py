"""Runs the load test and prints a table for the README. Takes about two minutes.

Each client asks again as soon as it has its reply, so these are the highest numbers this
computer can reach, with the clients, the gateway, the fake provider, Postgres and Redis all
on it. They say how fast the gateway is, not how fast a real model answers.
"""

import json
import os
import subprocess
import sys
import time

from stack import counted_and_logged, refuse_real_providers

SECONDS = 10
RUNS = [
    # What the clients do, how many there are, and what it shows.
    ("WithoutGateway", 1, "One client, straight to the fake provider"),
    ("WholeReply", 1, "One client, through the gateway"),
    ("WithoutGateway", 50, "50 clients, straight to the fake provider"),
    ("WholeReply", 50, "50 clients, through the gateway"),
    ("FromCache", 50, "50 clients, replies from the cache"),
    ("Stream", 50, "50 clients, streams of half a second"),
    ("Stream", 100, "100 clients, streams of half a second"),
    ("Stream", 200, "200 clients, streams of half a second"),
    ("Stream", 400, "400 clients, streams of half a second"),
]


def run(user: str, clients: int, seconds: int, *options: str) -> dict:
    command = ["locust", "--headless", "--only-summary", "--json", "--exit-code-on-error", "0"]
    command += ["-u", str(clients), "-r", str(clients), "-t", f"{seconds}s", *options, user]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        sys.exit(done.stderr)
    # With --processes, each extra process also prints an empty list, at any moment.
    [stats] = json.loads(done.stdout.replace("[]", ""))
    return stats


def rate(stats: dict) -> float:
    return stats["num_requests"] / (stats["last_request_timestamp"] - stats["start_time"])


def percentile(stats: dict, share: float) -> float:
    """Locust counts how many requests took how long, in milliseconds."""
    left = share * stats["num_requests"]
    for milliseconds, count in sorted((float(k), v) for k, v in stats["response_times"].items()):
        left -= count
        if left <= 0:
            return milliseconds
    raise ValueError("no requests")


def main() -> None:
    refuse_real_providers()
    print(f"{os.cpu_count()} CPU cores, {SECONDS} seconds for each line\n")
    run("WholeReply", 50, 3)  # the first requests are slower
    time.sleep(1)
    counted, logged = counted_and_logged()

    print("| Test | Requests per second | Average | p50 | p95 | p99 | Refused |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for user, clients, title in RUNS:
        stats = run(user, clients, SECONDS)
        requests_done = stats["num_requests"]
        average = stats["total_response_time"] / requests_done
        cells = [title, f"{rate(stats):.0f}", f"{average:.1f} ms"]
        cells += [f"{percentile(stats, share):.0f} ms" for share in (0.5, 0.95, 0.99)]
        cells += [f"{100 * stats['num_failures'] / requests_done:.1f}%"]
        print(f"| {' | '.join(cells)} |", flush=True)

    time.sleep(5)  # rows are written after the replies
    counted_now, logged_now = counted_and_logged()
    print(f"\nRequests: {counted_now - counted}. In the database: {logged_now - logged}.")


if __name__ == "__main__":
    main()

"""How many requests per second the running gateways handle together, behind the load balancer.

Run it once for each number of gateways. It prints one line of the table in the README.
"""

import time

from measure import percentile, rate, run
from stack import counted_and_logged, gateways, refuse_real_providers

# One Locust process is too slow to keep several gateways busy.
FOUR_PROCESSES = ("--processes", "4")


def main() -> None:
    refuse_real_providers()
    run("ThroughBalancer", 100, 3, *FOUR_PROCESSES)  # the first requests are slower
    time.sleep(1)
    counted, logged = counted_and_logged()
    stats = run("ThroughBalancer", 100, 15, *FOUR_PROCESSES)
    time.sleep(3)  # rows are written after the replies
    counted_now, logged_now = counted_and_logged()

    cells = [len(gateways()), f"{rate(stats):.0f}"]
    cells += [f"{percentile(stats, share):.0f} ms" for share in (0.5, 0.95)]
    cells += [stats["num_failures"], f"{counted_now - counted} of {logged_now - logged}"]
    print("| Gateways | Requests per second | p50 | p95 | Failed | In the database |")
    print("| ---: | ---: | ---: | ---: | ---: | ---: |")
    print(f"| {' | '.join(map(str, cells))} |")


main()

"""What clients notice when one of several gateways stops while they are using it."""

from measure import run
from stack import gateways, refuse_real_providers

SECONDS = 20


def main() -> None:
    refuse_real_providers()
    before = len(gateways())
    print(f"{before} gateways are running. Stop one of them now, in a second window:\n")
    print("    docker kill switchboard-load-gateway-2\n", flush=True)
    stats = run("ThroughBalancer", 100, SECONDS)

    print("| Second | Replies | Failed |")
    print("| ---: | ---: | ---: |")
    replies, failures = stats["num_reqs_per_sec"], stats["num_fail_per_sec"]
    for number, second in enumerate(sorted(replies, key=int), start=1):
        failed = failures.get(second, 0)
        print(f"| {number} | {replies[second] - failed} | {failed} |")
    print(f"\n{stats['num_failures']} of {stats['num_requests']} requests failed.")
    print(f"Gateways: {before} at the start, {len(gateways())} at the end.")


main()

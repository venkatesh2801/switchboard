"""What one simulated client does. measure.py runs these classes one after the other."""

from locust import FastHttpUser, task
from stack import BALANCER, FAKE_PROVIDER, GATEWAY, new_key, refuse_real_providers

refuse_real_providers()
KEY = new_key()


class Client(FastHttpUser):
    """Asks again as soon as it has its reply."""

    abstract = True
    host = GATEWAY
    may_use_cache = False
    stream = False

    @task
    def ask(self) -> None:
        question = {
            "model": "fake-ok",
            "messages": [{"role": "user", "content": "hello"}],
            "stream": self.stream,
        }
        headers = {"Authorization": f"Bearer {KEY}"}
        if not self.may_use_cache:
            headers["Cache-Control"] = "no-cache"
        with self.client.post(
            "/v1/chat/completions", json=question, headers=headers, catch_response=True
        ) as reply:
            if reply.status_code != 200:
                reply.failure(f"{reply.status_code} {reply.text[:200]}")
            elif self.stream and not reply.text.endswith("data: [DONE]\n\n"):
                reply.failure("The stream was cut")


class WithoutGateway(Client):
    """Asks the fake provider itself, to know what the gateway adds."""

    host = FAKE_PROVIDER


class WholeReply(Client):
    pass


class ThroughBalancer(Client):
    host = BALANCER


class FromCache(Client):
    may_use_cache = True


class Stream(Client):
    """The fake provider sends ten words in half a second."""

    stream = True

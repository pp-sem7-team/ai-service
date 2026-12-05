from app.broker.topology import declare_topology


class FakeChannel:
    def __init__(self):
        self.exchanges, self.queues, self.binds = [], {}, []

    def exchange_declare(self, exchange, exchange_type, durable):
        assert exchange_type == "direct" and durable
        self.exchanges.append(exchange)

    def queue_declare(self, queue, durable, arguments):
        assert durable
        self.queues[queue] = arguments

    def queue_bind(self, queue, exchange, routing_key):
        self.binds.append((queue, exchange, routing_key))


def test_topology_matches_contract():
    ch = FakeChannel()
    declare_topology(ch)
    assert set(ch.exchanges) == {"generation.commands", "generation.results", "generation.dlx"}
    assert len(ch.queues) == 12  # 6 рабочих + 6 DLQ

    q = "generation.analysis.requests"
    assert ch.queues[q] == {
        "x-queue-type": "quorum",
        "x-dead-letter-exchange": "generation.dlx",
        "x-dead-letter-routing-key": f"{q}.dlq",
        "x-delivery-limit": 5,
    }
    assert ch.queues[f"{q}.dlq"] == {"x-queue-type": "quorum"}
    assert (q, "generation.commands", "analysis.request") in ch.binds
    assert (f"{q}.dlq", "generation.dlx", f"{q}.dlq") in ch.binds
    assert ("generation.pull_request.results", "generation.results", "pull_request.result") in ch.binds

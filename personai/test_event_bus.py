from __future__ import annotations

import unittest

from personai.event_bus import EventBus


class EventBusTest(unittest.TestCase):
    def test_publish_records_history_and_notifies_subscriber(self) -> None:
        bus = EventBus(history_limit=3)
        received = []
        unsubscribe = bus.subscribe(received.append)

        event = bus.publish("task.created", {"taskId": "task-1"}, source="test")

        self.assertEqual(event["type"], "task.created")
        self.assertEqual(event["payload"]["taskId"], "task-1")
        self.assertEqual(received[0]["id"], event["id"])
        self.assertEqual(bus.subscriber_count, 1)
        unsubscribe()
        self.assertEqual(bus.subscriber_count, 0)

    def test_subscription_can_filter_event_types(self) -> None:
        bus = EventBus()
        received = []
        bus.subscribe(received.append, event_types={"task.completed"})
        bus.publish("task.started", {})
        bus.publish("task.completed", {})
        self.assertEqual([item["type"] for item in received], ["task.completed"])

    def test_broken_subscriber_does_not_break_publish(self) -> None:
        bus = EventBus()
        bus.subscribe(lambda _event: (_ for _ in ()).throw(RuntimeError("boom")))
        event = bus.publish("task.failed", {"error": "x"})
        self.assertEqual(event["type"], "task.failed")

    def test_history_is_bounded_and_supports_after_id(self) -> None:
        bus = EventBus(history_limit=2)
        first = bus.publish("one", {})
        second = bus.publish("two", {})
        third = bus.publish("three", {})
        self.assertEqual([item["id"] for item in bus.recent(limit=10)], [second["id"], third["id"]])
        self.assertEqual([item["id"] for item in bus.recent(after_id=second["id"])], [third["id"]])
        self.assertNotIn(first["id"], [item["id"] for item in bus.recent()])


if __name__ == "__main__":
    unittest.main()

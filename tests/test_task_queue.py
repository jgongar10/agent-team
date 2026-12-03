"""Deterministic offline tests for the thread-safe chat task queue."""

from __future__ import annotations

import threading
import time
import unittest

from agent_team.task_queue import (
    PREVIEW_MAX_CHARS,
    ChatTaskQueue,
    QueuedChatTask,
    _single_line_preview,
)


def _drain(queue: ChatTaskQueue, channel: str) -> list[QueuedChatTask]:
    items: list[QueuedChatTask] = []
    while True:
        item = queue.pop_next(channel)
        if item is None:
            return items
        items.append(item)


class QueuedChatTaskTests(unittest.TestCase):
    def test_enqueue_assigns_defaults_and_unique_ids(self) -> None:
        queue = ChatTaskQueue()
        before = time.time()
        first = queue.enqueue("team", "primera tarea")
        second = queue.enqueue("team", "segunda tarea")
        after = time.time()

        self.assertTrue(first.id.startswith("q-"))
        self.assertEqual(len(first.id), len("q-") + 8)
        self.assertNotEqual(first.id, second.id)
        self.assertEqual(first.channel, "team")
        self.assertEqual(first.content, "primera tarea")
        self.assertEqual(first.attachments, [])
        self.assertEqual(first.message_id, "")
        self.assertTrue(first.allow_delegation)
        self.assertTrue(first.auto_execute)
        self.assertEqual(first.agent_id, "")
        self.assertGreaterEqual(first.created_at, before)
        self.assertLessEqual(first.created_at, after)

    def test_enqueue_copies_attachments_and_keeps_options(self) -> None:
        queue = ChatTaskQueue()
        attachments = [{"name": "captura.png", "mime": "image/png"}]
        task = queue.enqueue(
            "agent:ana",
            "revisa esto",
            attachments=attachments,
            message_id="msg-42",
            allow_delegation=False,
            auto_execute=False,
            agent_id="ana",
        )

        attachments.append({"name": "otra.txt"})
        attachments[0]["name"] = "mutado.png"

        self.assertEqual(task.attachments, [{"name": "captura.png", "mime": "image/png"}])
        self.assertIsNot(task.attachments, attachments)
        self.assertEqual(task.message_id, "msg-42")
        self.assertFalse(task.allow_delegation)
        self.assertFalse(task.auto_execute)
        self.assertEqual(task.agent_id, "ana")

    def test_to_dict_contains_contract_fields(self) -> None:
        task = QueuedChatTask(
            id="q-abc12345",
            channel="team",
            content="hola",
            attachments=[{"name": "a.txt"}, {"name": "b.txt"}],
            created_at=123.5,
            message_id="msg-1",
            agent_id="ana",
        )

        data = task.to_dict(3)

        self.assertEqual(
            set(data),
            {
                "id",
                "channel",
                "content",
                "preview",
                "attachments_count",
                "created_at",
                "message_id",
                "agent_id",
                "position",
            },
        )
        self.assertEqual(data["id"], "q-abc12345")
        self.assertEqual(data["channel"], "team")
        self.assertEqual(data["content"], "hola")
        self.assertEqual(data["preview"], "hola")
        self.assertEqual(data["attachments_count"], 2)
        self.assertEqual(data["created_at"], 123.5)
        self.assertEqual(data["message_id"], "msg-1")
        self.assertEqual(data["agent_id"], "ana")
        self.assertEqual(data["position"], 3)

    def test_preview_is_single_line_and_truncated(self) -> None:
        task = QueuedChatTask(
            id="q-1",
            channel="team",
            content="  linea uno\nlinea dos\t\tcon   espacios  ",
            created_at=1.0,
        )
        self.assertEqual(task.to_dict(1)["preview"], "linea uno linea dos con espacios")

        long_task = QueuedChatTask(
            id="q-2",
            channel="team",
            content="x" * (PREVIEW_MAX_CHARS + 100),
            created_at=1.0,
        )
        preview = long_task.to_dict(1)["preview"]
        self.assertEqual(len(preview), PREVIEW_MAX_CHARS)
        self.assertEqual(preview, "x" * PREVIEW_MAX_CHARS)
        self.assertEqual(_single_line_preview(""), "")


class ChatTaskQueueFifoTests(unittest.TestCase):
    def test_strict_fifo_per_channel(self) -> None:
        queue = ChatTaskQueue()
        first = queue.enqueue("team", "uno")
        second = queue.enqueue("team", "dos")
        third = queue.enqueue("team", "tres")

        self.assertEqual(queue.size("team"), 3)
        self.assertEqual(queue.pop_next("team"), first)
        self.assertEqual(queue.pop_next("team"), second)
        self.assertEqual(queue.pop_next("team"), third)
        self.assertIsNone(queue.pop_next("team"))
        self.assertEqual(queue.size("team"), 0)

    def test_channels_are_isolated(self) -> None:
        queue = ChatTaskQueue()
        team_one = queue.enqueue("team", "team uno")
        ana_one = queue.enqueue("agent:ana", "ana uno")
        team_two = queue.enqueue("team", "team dos")
        ana_two = queue.enqueue("agent:ana", "ana dos")
        beto_one = queue.enqueue("agent:beto", "beto uno")

        self.assertEqual(queue.size(), 5)
        self.assertEqual(queue.size("team"), 2)
        self.assertEqual(queue.size("agent:ana"), 2)
        self.assertEqual(queue.size("agent:beto"), 1)
        self.assertEqual(queue.size("agent:missing"), 0)

        self.assertEqual(queue.pop_next("agent:ana"), ana_one)
        self.assertEqual(queue.pop_next("team"), team_one)
        self.assertEqual(queue.pop_next("agent:ana"), ana_two)
        self.assertEqual(queue.pop_next("agent:beto"), beto_one)
        self.assertEqual(queue.pop_next("team"), team_two)
        self.assertEqual(queue.size(), 0)

    def test_list_items_filters_and_flattens_in_fifo_order(self) -> None:
        queue = ChatTaskQueue()
        team_one = queue.enqueue("team", "team uno")
        ana = queue.enqueue("agent:ana", "ana")
        team_two = queue.enqueue("team", "team dos")

        self.assertEqual(queue.list_items("team"), [team_one, team_two])
        self.assertEqual(queue.list_items("agent:ana"), [ana])
        self.assertEqual(queue.list_items("nope"), [])
        self.assertEqual(queue.list_items(), [team_one, team_two, ana])


class ChatTaskQueueRemoveTests(unittest.TestCase):
    def test_remove_by_id_across_channels(self) -> None:
        queue = ChatTaskQueue()
        team_one = queue.enqueue("team", "team uno")
        team_two = queue.enqueue("team", "team dos")
        ana_one = queue.enqueue("agent:ana", "ana uno")
        ana_two = queue.enqueue("agent:ana", "ana dos")

        removed = queue.remove(ana_one.id)
        self.assertIs(removed, ana_one)
        self.assertEqual(queue.list_items("agent:ana"), [ana_two])

        removed = queue.remove(team_one.id)
        self.assertIs(removed, team_one)
        self.assertEqual(queue.list_items("team"), [team_two])

        self.assertIsNone(queue.remove("q-does-not-exist"))
        self.assertEqual(queue.size(), 2)

        # The id index stays consistent after removals and new arrivals.
        fresh = queue.enqueue("team", "team tres")
        self.assertIs(queue.remove(fresh.id), fresh)
        self.assertEqual(queue.size("team"), 1)
        self.assertEqual([item.id for item in _drain(queue, "team")], [team_two.id])
        self.assertEqual([item.id for item in _drain(queue, "agent:ana")], [ana_two.id])

    def test_remove_last_item_drops_empty_channel(self) -> None:
        queue = ChatTaskQueue()
        task = queue.enqueue("team", "solo")
        self.assertIs(queue.remove(task.id), task)
        self.assertEqual(queue.size(), 0)
        self.assertEqual(queue.snapshot(), [])
        self.assertIsNone(queue.remove(task.id))


class ChatTaskQueueClearTests(unittest.TestCase):
    def test_clear_one_channel_returns_only_that_channel(self) -> None:
        queue = ChatTaskQueue()
        team_one = queue.enqueue("team", "team uno")
        team_two = queue.enqueue("team", "team dos")
        ana = queue.enqueue("agent:ana", "ana")

        removed = queue.clear("team")

        self.assertEqual(removed, [team_one, team_two])
        self.assertEqual(queue.size("team"), 0)
        self.assertEqual(queue.list_items("agent:ana"), [ana])
        self.assertEqual(queue.clear("team"), [])
        self.assertEqual(queue.clear("unknown"), [])

    def test_clear_all_channels_returns_everything(self) -> None:
        queue = ChatTaskQueue()
        team_one = queue.enqueue("team", "team uno")
        ana_one = queue.enqueue("agent:ana", "ana uno")
        team_two = queue.enqueue("team", "team dos")
        beto = queue.enqueue("agent:beto", "beto")

        removed = queue.clear()

        self.assertEqual(removed, [team_one, team_two, ana_one, beto])
        self.assertEqual(queue.size(), 0)
        self.assertEqual(queue.list_items(), [])
        self.assertEqual(queue.snapshot(), [])
        self.assertIsNone(queue.pop_next("team"))

    def test_clear_then_reuse_channel(self) -> None:
        queue = ChatTaskQueue()
        queue.enqueue("team", "vieja")
        queue.clear("team")
        fresh = queue.enqueue("team", "nueva")
        self.assertEqual(queue.list_items("team"), [fresh])
        self.assertEqual(queue.snapshot("team"), [fresh.to_dict(1)])


class ChatTaskQueueSnapshotTests(unittest.TestCase):
    def test_snapshot_positions_are_per_channel_and_one_based(self) -> None:
        queue = ChatTaskQueue()
        team_one = queue.enqueue("team", "primera")
        ana_one = queue.enqueue("agent:ana", "uno de ana")
        team_two = queue.enqueue(
            "team",
            "segunda\ncon salto",
            attachments=[{"name": "a"}, {"name": "b"}, {"name": "c"}],
        )

        team_snapshot = queue.snapshot("team")
        self.assertEqual([row["id"] for row in team_snapshot], [team_one.id, team_two.id])
        self.assertEqual([row["position"] for row in team_snapshot], [1, 2])
        self.assertEqual(team_snapshot[1]["preview"], "segunda con salto")
        self.assertEqual(team_snapshot[1]["attachments_count"], 3)

        combined = queue.snapshot()
        self.assertEqual(
            [(row["channel"], row["id"], row["position"]) for row in combined],
            [
                ("team", team_one.id, 1),
                ("team", team_two.id, 2),
                ("agent:ana", ana_one.id, 1),
            ],
        )
        self.assertEqual(queue.snapshot("agent:ana")[0]["position"], 1)
        self.assertEqual(queue.snapshot("missing"), [])

    def test_snapshot_does_not_mutate_queue(self) -> None:
        queue = ChatTaskQueue()
        task = queue.enqueue("team", "contenido", message_id="m-1", agent_id="ana")
        before = queue.snapshot("team")

        before[0]["preview"] = "mutado"
        before[0]["position"] = 99

        after = queue.snapshot("team")
        self.assertEqual(after, [task.to_dict(1)])
        self.assertEqual(after[0]["message_id"], "m-1")
        self.assertEqual(after[0]["agent_id"], "ana")


class ChatTaskQueueConcurrencyTests(unittest.TestCase):
    def test_concurrent_enqueue_is_thread_safe(self) -> None:
        queue = ChatTaskQueue()
        threads_count = 8
        per_thread = 50
        barrier = threading.Barrier(threads_count)

        def produce(worker: int) -> None:
            barrier.wait(timeout=5)
            for index in range(per_thread):
                queue.enqueue("team", f"{worker}:{index}")

        threads = [
            threading.Thread(target=produce, args=(worker,)) for worker in range(threads_count)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())

        expected = threads_count * per_thread
        self.assertEqual(queue.size(), expected)
        self.assertEqual(queue.size("team"), expected)
        items = queue.list_items()
        self.assertEqual(len(items), expected)
        self.assertEqual(len({item.id for item in items}), expected)
        snapshot = queue.snapshot("team")
        self.assertEqual([row["position"] for row in snapshot], list(range(1, expected + 1)))

    def test_concurrent_producers_and_consumers_lose_nothing(self) -> None:
        queue = ChatTaskQueue()
        producers = 6
        consumers = 4
        per_producer = 100
        barrier = threading.Barrier(producers + consumers)
        producers_done = threading.Event()
        results: list[str] = []
        results_lock = threading.Lock()

        def produce(worker: int) -> None:
            barrier.wait(timeout=5)
            for index in range(per_producer):
                queue.enqueue("team", f"p{worker}-{index}")

        def consume() -> None:
            barrier.wait(timeout=5)
            local: list[str] = []
            while True:
                item = queue.pop_next("team")
                if item is not None:
                    local.append(item.content)
                    continue
                if producers_done.is_set() and queue.size("team") == 0:
                    break
                time.sleep(0.001)
            with results_lock:
                results.extend(local)

        producer_threads = [
            threading.Thread(target=produce, args=(worker,)) for worker in range(producers)
        ]
        consumer_threads = [threading.Thread(target=consume) for _ in range(consumers)]
        for thread in [*producer_threads, *consumer_threads]:
            thread.start()
        for thread in producer_threads:
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())
        producers_done.set()
        for thread in consumer_threads:
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())

        expected = {f"p{worker}-{index}" for worker in range(producers) for index in range(per_producer)}
        self.assertEqual(len(results), len(expected))
        self.assertEqual(set(results), expected)
        self.assertEqual(queue.size(), 0)
        self.assertEqual(queue.snapshot(), [])

    def test_concurrent_remove_and_clear_are_consistent(self) -> None:
        queue = ChatTaskQueue()
        tasks = [queue.enqueue("team", f"t{i}") for i in range(100)]
        queue.enqueue("agent:ana", "ana")
        barrier = threading.Barrier(3)
        removed: list[str] = []
        removed_lock = threading.Lock()

        def remove_half() -> None:
            barrier.wait(timeout=5)
            local = []
            for task in tasks[::2]:
                item = queue.remove(task.id)
                if item is not None:
                    local.append(item.id)
            with removed_lock:
                removed.extend(local)

        def clear_agent() -> None:
            barrier.wait(timeout=5)
            queue.clear("agent:ana")

        def observe() -> None:
            barrier.wait(timeout=5)
            for _ in range(200):
                queue.size()
                queue.snapshot()
                time.sleep(0.0005)

        threads = [
            threading.Thread(target=remove_half),
            threading.Thread(target=clear_agent),
            threading.Thread(target=observe),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())

        self.assertEqual(len(removed), 50)
        self.assertEqual(queue.size(), 50)
        self.assertEqual(queue.list_items("agent:ana"), [])
        self.assertEqual(
            [item.id for item in queue.list_items("team")],
            [task.id for task in tasks[1::2]],
        )


if __name__ == "__main__":
    unittest.main()

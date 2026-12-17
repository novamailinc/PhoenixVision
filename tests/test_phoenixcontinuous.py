import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from phoenixcontinuous import ContinuousPipeline, LatestOnly


async def empty_source():
    if False:
        yield None


async def one_value(value):
    yield value


class ContinuousTests(unittest.IsolatedAsyncioTestCase):
    async def test_lanes_overlap_during_action(self):
        async def visual():
            for index in range(30):
                yield {"frame": index}
                await asyncio.sleep(0.005)

        async def audio():
            for index in range(30):
                yield {"token": index}
                await asyncio.sleep(0.005)

        seen = []

        async def perception(kind, value, state):
            seen.append((kind, value))
            if kind == "audio" and value["token"] == 1:
                return {"type": "click"}
            return None

        async def action(value):
            await asyncio.sleep(0.08)

        pipeline = ContinuousPipeline(visual, audio, perception, action)
        task = asyncio.create_task(pipeline.run())
        await asyncio.sleep(0.22)
        state = await pipeline.shutdown()
        await asyncio.wait_for(task, 1.0)
        self.assertGreater(state["metrics"]["visual_frames"], 10)
        self.assertGreater(state["metrics"]["audio_events"], 10)
        self.assertGreater(state["metrics"]["overlap_events"], 0)
        self.assertEqual(state["metrics"]["actions_completed"], 1)
        self.assertEqual(state["metrics"]["actions_succeeded"], 1)
        self.assertEqual(state["metrics"]["actions_failed"], 0)
        self.assertFalse(state["waits_for_screenshot_action_cycle"])

    async def test_finite_sources_finish_and_drain_actions(self):
        actions = []

        async def perception(kind, value, state):
            return (kind, value)

        async def action(value):
            actions.append(value)

        pipeline = ContinuousPipeline(
            lambda: one_value("frame"), lambda: one_value("token"),
            perception, action)
        state = await asyncio.wait_for(pipeline.run(), 1.0)
        self.assertEqual(sorted(actions),
                         [("audio", "token"), ("visual", "frame")])
        self.assertEqual(state["metrics"]["actions_succeeded"], 2)
        self.assertEqual(state["lane_status"]["visual"]["state"], "completed")
        self.assertEqual(state["lane_status"]["action"]["state"], "completed")
        self.assertFalse(state["running"])
        again = await asyncio.wait_for(pipeline.run(), 1.0)
        self.assertEqual(again["metrics"]["actions_succeeded"], 2)
        self.assertEqual(len(actions), 4)

    async def test_stop_cancels_every_lane(self):
        async def forever():
            while True:
                yield "value"
                await asyncio.sleep(0.01)

        async def perception(kind, value, state):
            return None

        async def action(value):
            await asyncio.sleep(10)

        pipeline = ContinuousPipeline(forever, forever, perception, action)
        task = asyncio.create_task(pipeline.run())
        await asyncio.sleep(0.05)
        state = await pipeline.shutdown(timeout=1.0)
        await asyncio.wait_for(task, 1.0)
        self.assertFalse(state["running"])
        self.assertTrue(all(
            lane["state"] in ("stopped", "completed")
            for lane in state["lane_status"].values()))

    async def test_external_cancel_cancels_every_lane(self):
        started = asyncio.Event()

        async def forever():
            started.set()
            while True:
                yield "value"
                await asyncio.sleep(0.01)

        async def perception(kind, value, state):
            return {"type": "wait"}

        async def action(value):
            await asyncio.sleep(10)

        pipeline = ContinuousPipeline(forever, empty_source,
                                      perception, action)
        task = asyncio.create_task(pipeline.run())
        await asyncio.wait_for(started.wait(), 1.0)
        await asyncio.sleep(0.03)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        state = pipeline.state()
        self.assertFalse(state["running"])
        self.assertGreaterEqual(state["metrics"]["actions_cancelled"], 1)
        self.assertTrue(all(
            lane["state"] in ("stopped", "completed")
            for lane in state["lane_status"].values()))

    async def test_bounded_queue_drops_and_counts(self):
        release = asyncio.Event()
        started = asyncio.Event()

        async def visual():
            for index in range(10):
                yield index
                await asyncio.sleep(0.001)

        async def perception(kind, value, state):
            return value

        async def action(value):
            started.set()
            await release.wait()

        pipeline = ContinuousPipeline(
            visual, empty_source, perception, action,
            max_queued_actions=2)
        task = asyncio.create_task(pipeline.run())
        await asyncio.wait_for(started.wait(), 1.0)
        await asyncio.sleep(0.08)
        state = pipeline.state()
        self.assertLessEqual(state["queued_actions"], 2)
        self.assertGreater(state["metrics"]["actions_dropped"], 0)
        release.set()
        final = await asyncio.wait_for(task, 1.0)
        self.assertEqual(
            final["metrics"]["actions_succeeded"],
            final["metrics"]["actions_started"])

    async def test_action_and_perception_failures_are_counted(self):
        calls = {"perception": 0}
        actions = []

        async def visual():
            for index in range(4):
                yield index
                await asyncio.sleep(0.005)

        async def perception(kind, value, state):
            calls["perception"] += 1
            if value == 0:
                raise RuntimeError("perception failed")
            return value

        async def action(value):
            actions.append(value)
            if value == 1:
                raise RuntimeError("action failed")

        pipeline = ContinuousPipeline(visual, empty_source,
                                      perception, action)
        state = await asyncio.wait_for(pipeline.run(), 1.0)
        self.assertEqual(state["metrics"]["perceptions_failed"], 1)
        self.assertGreaterEqual(state["metrics"]["perceptions_succeeded"], 3)
        self.assertEqual(state["metrics"]["actions_failed"], 1)
        self.assertGreaterEqual(state["metrics"]["actions_succeeded"], 2)
        self.assertEqual(
            state["metrics"]["actions_completed"],
            state["metrics"]["actions_succeeded"] +
            state["metrics"]["actions_failed"])
        self.assertIn("action failed",
                      state["lane_status"]["action"]["last_error"])

    async def test_source_restart_recovers(self):
        attempts = {"visual": 0}
        actions = []

        async def visual():
            attempts["visual"] += 1
            if attempts["visual"] == 1:
                raise RuntimeError("source dropped")
                yield None
            yield "frame"

        async def perception(kind, value, state):
            return value

        async def action(value):
            actions.append(value)

        pipeline = ContinuousPipeline(
            visual, empty_source, perception, action,
            max_lane_restarts=2, restart_backoff_seconds=0.001)
        state = await asyncio.wait_for(pipeline.run(), 1.0)
        self.assertEqual(actions, ["frame"])
        self.assertEqual(state["metrics"]["lane_restarts"], 1)
        self.assertEqual(state["lane_status"]["visual"]["failures"], 1)
        self.assertEqual(state["lane_status"]["visual"]["state"], "completed")

    async def test_terminal_source_failure_stops_pipeline(self):
        async def broken():
            raise RuntimeError("source gone")
            yield None

        async def forever():
            while True:
                yield "token"
                await asyncio.sleep(0.01)

        async def perception(kind, value, state):
            return None

        async def action(value):
            return None

        pipeline = ContinuousPipeline(
            broken, forever, perception, action,
            max_lane_restarts=1, restart_backoff_seconds=0.001)
        with self.assertRaisesRegex(RuntimeError, "source gone"):
            await asyncio.wait_for(pipeline.run(), 1.0)
        state = pipeline.state()
        self.assertFalse(state["running"])
        self.assertEqual(state["lane_status"]["visual"]["state"], "failed")
        self.assertEqual(state["lane_status"]["audio"]["state"], "stopped")
        self.assertEqual(state["metrics"]["lane_restarts"], 1)

    async def test_duplicate_run_is_refused(self):
        async def forever():
            while True:
                yield "value"
                await asyncio.sleep(0.01)

        async def perception(kind, value, state):
            return None

        async def action(value):
            return None

        pipeline = ContinuousPipeline(forever, empty_source,
                                      perception, action)
        task = asyncio.create_task(pipeline.run())
        await asyncio.sleep(0.03)
        with self.assertRaises(RuntimeError):
            await pipeline.run()
        await pipeline.shutdown()
        await asyncio.wait_for(task, 1.0)

    async def test_latest_only_close_and_cancelled_waiter(self):
        slot = LatestOnly()
        waiter = asyncio.create_task(slot.next_after(0))
        await asyncio.sleep(0)
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        await slot.put("frame")
        self.assertEqual(await slot.next_after(0), (1, "frame"))
        closed_waiter = asyncio.create_task(slot.next_after(1))
        await asyncio.sleep(0)
        slot.close()
        self.assertIsNone(await closed_waiter)
        self.assertIsNone(await slot.next_after(1))

    def test_constructor_limits_are_checked(self):
        async def perception(kind, value, state):
            return None

        async def action(value):
            return None

        with self.assertRaises(ValueError):
            ContinuousPipeline(empty_source, empty_source, perception,
                               action, max_queued_actions=0)
        with self.assertRaises(ValueError):
            ContinuousPipeline(empty_source, empty_source, perception,
                               action, max_lane_restarts=-1)
        with self.assertRaises(ValueError):
            ContinuousPipeline(None, empty_source, perception, action)


if __name__ == "__main__":
    unittest.main()

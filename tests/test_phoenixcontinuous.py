import asyncio, sys, unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parents[1]/'engine'))
from phoenixcontinuous import ContinuousPipeline

class ContinuousTests(unittest.IsolatedAsyncioTestCase):
    async def test_lanes_overlap_during_action(self):
        async def visual():
            for i in range(30):
                yield {'frame':i}; await asyncio.sleep(0.005)
        async def audio():
            for i in range(30):
                yield {'token':i}; await asyncio.sleep(0.005)
        seen=[]
        async def perception(kind,value,state):
            seen.append((kind,value))
            if kind=='audio' and value['token']==1: return {'type':'click'}
            return None
        async def action(value): await asyncio.sleep(0.08)
        pipeline=ContinuousPipeline(visual,audio,perception,action)
        task=asyncio.create_task(pipeline.run())
        await asyncio.sleep(0.22); pipeline.stop(); task.cancel()
        state=pipeline.state()
        self.assertGreater(state['metrics']['visual_frames'],10)
        self.assertGreater(state['metrics']['audio_tokens'],10)
        self.assertGreater(state['metrics']['overlap_events'],0)
        self.assertEqual(state['metrics']['actions_completed'],1)
        self.assertFalse(state['waits_for_screenshot_action_cycle'])
if __name__=='__main__': unittest.main()

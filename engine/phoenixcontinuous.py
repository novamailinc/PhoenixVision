#!/usr/bin/env python3
import asyncio, time
from collections import deque

class LatestOnly:
    def __init__(self): self.value=None; self.sequence=0; self.event=asyncio.Event()
    async def put(self,value):
        self.value=value; self.sequence+=1; self.event.set()
    async def next_after(self,sequence):
        while self.sequence<=sequence:
            self.event.clear(); await self.event.wait()
        return self.sequence,self.value

class ContinuousPipeline:
    """Four independent lanes. No lane waits for a complete screenshot action cycle."""
    def __init__(self, visual_source, audio_source, perception, action_executor):
        self.visual_source=visual_source; self.audio_source=audio_source; self.perception=perception; self.action_executor=action_executor
        self.visual=LatestOnly(); self.audio=LatestOnly(); self.actions=asyncio.Queue(); self.running=False
        self.metrics={'visual_frames':0,'audio_events':0,'perceptions':0,'actions_started':0,'actions_completed':0,'overlap_events':0,'started_at':None}
        self.action_running=False
    async def visual_lane(self):
        async for frame in self.visual_source():
            self.metrics['visual_frames']+=1
            if self.action_running: self.metrics['overlap_events']+=1
            await self.visual.put(frame)
    async def audio_lane(self):
        async for audio_event in self.audio_source():
            self.metrics['audio_events']+=1
            if self.action_running: self.metrics['overlap_events']+=1
            await self.audio.put(audio_event)
    async def perception_lane(self):
        visual_sequence=0; audio_sequence=0
        while self.running:
            visual_task=asyncio.create_task(self.visual.next_after(visual_sequence))
            audio_task=asyncio.create_task(self.audio.next_after(audio_sequence))
            done,pending=await asyncio.wait({visual_task,audio_task},return_when=asyncio.FIRST_COMPLETED)
            for task in pending: task.cancel()
            for task in done:
                sequence,value=task.result()
                if task is visual_task: visual_sequence=sequence; kind='visual'
                else: audio_sequence=sequence; kind='audio'
                self.metrics['perceptions']+=1
                action=await self.perception(kind,value,self.state())
                if action is not None: await self.actions.put(action)
    async def action_lane(self):
        while self.running:
            action=await self.actions.get(); self.action_running=True; self.metrics['actions_started']+=1
            try: await self.action_executor(action)
            finally:
                self.action_running=False; self.metrics['actions_completed']+=1; self.actions.task_done()
    def state(self):
        return {'running':self.running,'action_running':self.action_running,'latest_visual_sequence':self.visual.sequence,'latest_audio_sequence':self.audio.sequence,'queued_actions':self.actions.qsize(),'metrics':dict(self.metrics),'lanes':['live_visual_stream','live_audio_stream','agent_perception_reasoning','computer_actions'],'overlap':True,'waits_for_screenshot_action_cycle':False}
    async def run(self):
        self.running=True; self.metrics['started_at']=time.time()
        tasks=[asyncio.create_task(self.visual_lane()),asyncio.create_task(self.audio_lane()),asyncio.create_task(self.perception_lane()),asyncio.create_task(self.action_lane())]
        try: await asyncio.gather(*tasks)
        finally:
            self.running=False
            for task in tasks: task.cancel()
    def stop(self): self.running=False

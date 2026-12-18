#!/usr/bin/env python3
import argparse
import hmac
import json
import secrets
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HTML = r"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="csrf" content="__CSRF__"><title>Phoenix Vision</title><style>
*{box-sizing:border-box}body{margin:0;background:#111;color:#fff;font-family:system-ui,sans-serif;padding:18px}.card{max-width:760px;margin:auto;background:#000;border:1px solid #333;border-radius:20px;overflow:hidden}header{display:flex;justify-content:space-between;align-items:center;padding:15px 17px;border-bottom:1px solid #333}h1{font-size:23px;margin:0;letter-spacing:-.04em}.sub{color:#999;font-size:12px}.pill{background:#fff;color:#000;border-radius:999px;padding:7px 10px;font-size:10px;font-weight:900}main{padding:15px}.live{border:1px solid #333;border-radius:15px;overflow:hidden}.bar{display:flex;justify-content:space-between;padding:9px 12px;color:#aaa;font-size:10px;letter-spacing:.12em;border-bottom:1px solid #333}#stream{width:100%;aspect-ratio:16/9;object-fit:contain;background:#111;display:block}.modes{display:grid;grid-template-columns:repeat(5,1fr);gap:6px;margin-top:11px;text-align:center;font-size:10px}.mode{border:1px solid #444;border-radius:9px;padding:8px 2px;background:#000;color:#fff}.mode.active{background:#fff;color:#000;font-weight:900}.voice{background:#fff;color:#000;border-radius:15px;padding:15px;margin-top:11px}.voiceTop{display:flex;justify-content:space-between}.transcript{font-weight:800;line-height:1.45;margin-top:10px}.small{color:#666;font-size:11px;margin-top:7px}.panel{border:1px solid #333;border-radius:15px;padding:15px;margin-top:11px}.setting{margin-top:14px;font-size:12px}.setting b{float:right}.setting input{width:100%;accent-color:#fff}.actions{display:grid;grid-template-columns:1fr 1fr;gap:9px;margin-top:11px}button{border-radius:12px;padding:13px;font-weight:900;cursor:pointer}.primary{background:#fff;color:#000;border:0}.danger{background:#000;color:#fff;border:1px solid #555}footer{color:#999;font-size:11px;margin-top:13px;display:flex;justify-content:space-between;flex-wrap:wrap;gap:7px}.micControls{display:grid;grid-template-columns:1fr auto;gap:8px;margin-top:12px}.micControls select{min-width:0;border:1px solid #bbb;border-radius:10px;padding:11px;background:#fff;color:#000}.micControls button{padding:11px 14px}.meter{height:10px;background:#ddd;border-radius:999px;overflow:hidden;margin-top:10px}.meterFill{height:100%;width:0;background:#16a34a;transition:width .08s linear}.waveform{display:flex;align-items:center;gap:2px;height:68px;margin-top:12px;padding:8px 10px;background:#111;border-radius:13px;overflow:hidden}.waveBar{flex:1;min-width:2px;height:4px;border-radius:999px;background:#555;transition:height .06s linear,background .06s linear}.waveBar.speech{background:#22c55e}.waveBar.peak{background:#f59e0b}.micMeta{font-size:11px;color:#444;margin-top:7px;overflow-wrap:anywhere}.tqueue{margin-top:12px;border-top:1px solid #ddd;padding-top:10px}.tqueueMeta{font-size:11px;color:#444;font-weight:800;letter-spacing:.06em}.tqueueList{margin-top:7px;display:grid;gap:6px}.tqueueItem{display:grid;grid-template-columns:auto 1fr;gap:8px;align-items:start;font-size:12px;line-height:1.4}.tqueueKind{font-size:9px;font-weight:900;letter-spacing:.08em;border:1px solid #111;border-radius:999px;padding:3px 7px}.tqueueKind.final{background:#111;color:#fff}.tqueueDecision{color:#666;font-size:11px}.lanes{display:grid;grid-template-columns:repeat(2,1fr);gap:8px;margin-top:11px}.lane{border:1px solid #333;border-radius:11px;padding:11px;font-size:11px}.lane b{display:block;font-size:13px;margin-top:4px}
</style></head><body><div class="card"><header><div><h1>Phoenix Vision</h1><div class="sub">Entire computer. Live sight. Live voice.</div></div><span class="pill" id="mode">FULL TAKEOVER</span></header><main>
<div class="live"><div class="bar"><span>LIVE ENTIRE DESKTOP</span><span id="frameAge">FRAME AGE CHECKING</span></div><img id="stream" alt="Live entire desktop"></div>
<div class="lanes"><div class="lane">Live visual stream<b id="visualState">Checking</b></div><div class="lane">Live audio stream<b id="audioState">Continuous</b></div><div class="lane">Agent perception and reasoning<b id="perceptionState">Checking</b></div><div class="lane">Computer actions<b id="actionState">Full takeover</b></div></div>
<div class="modes"><button class="mode" data-mode="dry" onclick="setMode(this)">Dry run</button><button class="mode" data-mode="background" onclick="setMode(this)">Background</button><button class="mode" data-mode="drive" onclick="setMode(this)">Drive</button><button class="mode" data-mode="guide" onclick="setMode(this)">Guide</button><button class="mode" data-mode="full" onclick="setMode(this)">Full takeover</button></div>
<div class="voice"><div class="voiceTop"><b>Live voice</b><span id="voiceState">CHECKING</span></div><div class="transcript" id="transcript">Waiting for live state.</div><div class="micControls"><select id="micDevice" aria-label="Microphone device"></select><button class="primary" id="micButton" onclick="startBrowserMic()">Enable microphone</button></div><div class="waveform" id="micWaveform" aria-label="Live microphone waveform"></div><div class="meter" aria-label="Microphone level"><div class="meterFill" id="micLevel"></div></div><div class="micMeta" id="micMeta">Browser microphone checking. Permission already allowed will connect without another prompt.</div><div class="tqueue"><div class="tqueueMeta" id="transcriptQueueMeta">TRANSCRIPT QUEUE CHECKING</div><div class="tqueueList" id="transcriptQueue"></div></div><div class="small">Browser capture is primary. Sounddevice is fallback only. Speech energy proves the exact device. Partial and final words queue in order, persist across restart, relay as events, and hand to the decision loop.</div></div>
<div class="panel"><div style="display:flex;justify-content:space-between"><b>Speed settings</b><span class="pill">MAX</span></div>
<div class="setting">Action speed <b id="actionValue">Fastest</b><input id="actionSpeed" type="range" min="1" max="3" value="3" oninput="saveSettings()"></div>
<div class="setting">Mouse sensitivity <b id="mouseValue">Maximum</b><input id="mouseSpeed" type="range" min="1" max="100" value="100" oninput="saveSettings()"></div>
<div class="setting">Keyboard speed <b id="keyboardValue">Maximum</b><input id="typingSpeed" type="range" min="1" max="100" value="100" oninput="saveSettings()"></div>
<div class="setting">Stream speed <b id="streamValue">60 fps</b><input id="streamFps" type="range" min="5" max="60" value="60" oninput="saveSettings()"></div>
<div class="setting">Accuracy <b>Maximum</b></div><button class="primary" style="width:100%;margin-top:15px" onclick="maxSettings()">Max speed and accuracy</button></div>
<div class="actions"><button class="primary" onclick="armFull()">Give full access</button><button class="danger" onclick="stopAll()">Emergency stop</button><button class="danger" onclick="checkUpdates()">Check for updates</button></div>
<footer><span>Compact card UI</span><span>Automatic dependencies</span><span>No API key</span><span>cursor.kilomene1960.workers.dev</span></footer>
</main></div><script>
const csrf=document.querySelector('meta[name="csrf"]').content;
async function post(path,body){const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Phoenix-CSRF':csrf},body:JSON.stringify(body||{})});const data=await r.json().catch(()=>({ok:false,error:'bad response'}));if(!r.ok||data.ok===false)throw new Error(data.error||('request failed '+r.status));return data}
let currentMode='full';
async function setMode(el){const previous=currentMode;try{await post('/api/settings',{audio_mode:el.dataset.mode});currentMode=el.dataset.mode;document.querySelectorAll('.mode').forEach(b=>b.classList.toggle('active',b===el));transcript.textContent='Mode confirmed: '+el.textContent}catch(e){transcript.textContent='Mode change failed: '+e.message;document.querySelectorAll('.mode').forEach(b=>b.classList.toggle('active',b.dataset.mode===previous))}}
async function saveSettings(){const mouse=+mouseSpeed.value,typing=+typingSpeed.value,fps=+streamFps.value,action=+actionSpeed.value;const names={1:'deliberate',2:'balanced',3:'fastest'};actionValue.textContent=names[action];mouseValue.textContent=mouse===100?'Maximum':mouse;keyboardValue.textContent=typing===100?'Maximum':typing;streamValue.textContent=fps+' fps';try{await post('/api/settings',{action_speed:names[action],mouse_speed:mouse/20,typing_speed:typing/20,stream_fps:fps,frame_pump_fps:fps,accuracy_mode:'maximum'});startStream()}catch(e){transcript.textContent='Settings save failed: '+e.message;refresh()}}
async function maxSettings(){actionSpeed.value=3;mouseSpeed.value=100;typingSpeed.value=100;streamFps.value=60;await saveSettings()}
async function armFull(){try{await post('/api/arm',{minutes:120,scope:'full',full_takeover:true,reason:'Zenas full access'});transcript.textContent='Full access armed.'}catch(e){transcript.textContent='Arm failed: '+e.message}refresh()}
async function stopAll(){try{await post('/api/disarm',{reason:'Emergency stop'});transcript.textContent='Emergency stop confirmed. Disarmed.'}catch(e){transcript.textContent='Emergency stop failed: '+e.message}refresh()}
async function checkUpdates(){try{const r=await post('/api/controller/update_check',{});transcript.textContent=r.update_available?('Phoenix Vision '+r.latest+' is available. Installing needs your consent.'):('Phoenix Vision '+r.current+' is current.')}catch(e){transcript.textContent='Update check failed: '+e.message}}
function renderTranscriptQueue(tr){const q=tr.queue||{};const recent=Array.isArray(q.recent)?q.recent:[];transcriptQueueMeta.textContent='TRANSCRIPT QUEUE '+Number(q.depth||0)+' SAVED · '+Number(q.unacked||0)+' WAITING RELAY · '+Number(q.handed_to_decision||0)+' HANDED TO DECISION';transcriptQueue.innerHTML='';if(!recent.length){const empty=document.createElement('div');empty.className='tqueueDecision';empty.textContent='No transcript events yet. Speak and partial then final words appear here in order.';transcriptQueue.appendChild(empty);return}recent.slice(-6).forEach(ev=>{const row=document.createElement('div');row.className='tqueueItem';const kind=document.createElement('span');kind.className='tqueueKind'+(ev.kind==='final'?' final':'');kind.textContent=String(ev.kind||'').toUpperCase()+' '+Number(ev.sequence||0);const body=document.createElement('span');body.textContent=String(ev.text||'');const decision=document.createElement('span');decision.className='tqueueDecision';decision.textContent=' '+(ev.decision?.status==='handed'?'· decision loop has it':ev.decision?.status==='stop'?'· stopped':'· '+(ev.decision?.status||'queued'));body.appendChild(decision);row.appendChild(kind);row.appendChild(body);transcriptQueue.appendChild(row)})}
async function refresh(){try{const r=await fetch('/api/state');if(!r.ok)throw new Error('state '+r.status);const s=await r.json();mode.textContent=s.full_takeover?'FULL TAKEOVER':(s.armed?s.armed_scope.toUpperCase():'DISARMED');frameAge.textContent='FRAME AGE '+(s.stream_stats?.last_frame_age_ms||0)+' MS · '+(s.published_controller?.health?.cursor?.label||'Ready')+' · '+(s.version||'');const mic=s.microphone||{};const bmic=s.browser_microphone||mic.browser||{};const received=s.audio_stream?.buffer?.received||0;const observed=s.settings?.observation_enabled;const label=mic.device_label||bmic.device_label||bmic.track_label||'exact device checking';audioState.textContent=!observed?'Observation off':(mic.running||browserMicRunning)?('Listening · '+(browserMicRunning?'browser':mic.source)+' · '+label+' · '+received+' chunks'):(s.microphone_error?('Unavailable · '+s.microphone_error):'Starting');voiceState.textContent=(mic.running||browserMicRunning)?('● LISTENING · '+(bmic.speech_fresh?'SPEECH':'SILENCE')):'○ NOT LISTENING';if(!browserMicRunning&&bmic.rms!==undefined){micLevel.style.width=Math.min(100,(bmic.rms||0)*500)+'%';pushWaveform(bmic.rms||0,bmic.peak||0)}visualState.textContent=observed?('Continuous · '+(s.stream_stats?.frames_sent||0)+' frames'):'Observation off';perceptionState.textContent=s.armed?'Armed':'Observation only';actionState.textContent=s.armed?'Overlapping':'Disarmed';const tr=s.transcript||bmic;renderTranscriptQueue(tr);if(tr.final_text||tr.partial_text)transcript.textContent=tr.final_text||tr.partial_text;else if(tr.recognition_status==='unavailable'||tr.status==='unavailable')transcript.textContent='Speech recognition unavailable in this browser. Real PCM voice still connected.';currentMode=s.settings?.audio_mode||'guide';document.querySelectorAll('.mode').forEach(b=>b.classList.toggle('active',b.dataset.mode===currentMode))}catch(e){mode.textContent='UNAVAILABLE';frameAge.textContent='ENGINE UNAVAILABLE';visualState.textContent='Unavailable';audioState.textContent='Unavailable';voiceState.textContent='○ UNAVAILABLE';transcript.textContent='Phoenix Vision engine unavailable: '+e.message}}
let streamRestartTimer=null;
function startStream(){const fps=Math.min(30,+streamFps.value||30);stream.src='/api/stream?seconds=3600&fps='+fps+'&width=960&quality=62&retry='+Date.now();clearTimeout(streamRestartTimer);streamRestartTimer=setTimeout(startStream,55*60*1000)}
stream.onerror=()=>{frameAge.textContent='PREVIEW RECONNECTING';clearTimeout(streamRestartTimer);streamRestartTimer=setTimeout(startStream,1000)};


const waveformBars=[];const waveformHistory=new Array(48).fill(0);
for(let i=0;i<48;i++){const bar=document.createElement('div');bar.className='waveBar';micWaveform.appendChild(bar);waveformBars.push(bar)}
function pushWaveform(rms,peak){let level=Math.max(rms*5,peak*0.9);if(rms<0.003&&peak<0.01)level=0;level=Math.max(0,Math.min(1,level));waveformHistory.shift();waveformHistory.push(level);waveformHistory.forEach((value,i)=>{const bar=waveformBars[i];bar.style.height=(4+value*54)+'px';bar.className='waveBar'+(value>=0.65?' peak':value>=0.08?' speech':'')})}
let browserMicStream=null,browserMicContext=null,browserMicNode=null,browserMicRunning=false,browserMicQueue=Promise.resolve(),browserMicSamples=[],browserMicDeviceId=localStorage.getItem('phoenixMicDeviceId')||'',browserMicLabel=localStorage.getItem('phoenixMicDeviceLabel')||'',browserMicPermission='unknown',browserRecognition=null,browserRecognitionRunning=false,browserRecognitionWanted=false,browserTranscriptText='',browserRecognitionRestart=null;
function micText(value){return String(value||'').slice(0,300)}
async function reportBrowserMic(extra){try{await post('/api/microphone/browser_state',Object.assign({permission:browserMicPermission,device_id:browserMicDeviceId,device_label:browserMicLabel,running:browserMicRunning},extra||{}))}catch(e){}}
async function reportRecognition(status,error,available){try{await post('/api/microphone/transcript',{available:!!available,status:status,error:error||'',device_label:browserMicLabel})}catch(e){}}
function stopBrowserRecognition(){browserRecognitionWanted=false;if(browserRecognitionRestart){clearTimeout(browserRecognitionRestart);browserRecognitionRestart=null}if(browserRecognition){try{browserRecognition.stop()}catch(e){}browserRecognition=null}browserRecognitionRunning=false}
function startBrowserRecognition(){const Recognition=window.SpeechRecognition||window.webkitSpeechRecognition;if(!Recognition){browserTranscriptText='';transcript.textContent='Speech recognition unavailable in this browser. Real PCM voice still connected.';micMeta.textContent='Speech recognition unavailable in this browser · real PCM · '+(browserMicLabel||'exact device');reportRecognition('unavailable','SpeechRecognition unavailable in this browser',false);return}if(browserRecognitionRunning)return;browserRecognitionWanted=true;const recognition=new Recognition();browserRecognition=recognition;recognition.continuous=true;recognition.interimResults=true;recognition.lang=navigator.language||'en-US';recognition.onstart=()=>{browserRecognitionRunning=true;reportRecognition('listening','',true)};recognition.onresult=async event=>{let partial='',final='';for(let i=event.resultIndex;i<event.results.length;i++){const result=event.results[i];const text=result[0]?.transcript||'';if(result.isFinal)final+=text;else partial+=text}partial=partial.trim();final=final.trim();browserTranscriptText=final||partial;if(browserTranscriptText)transcript.textContent=browserTranscriptText;if(partial||final){try{await post('/api/microphone/transcript',{available:true,status:'listening',partial_text:partial,final_text:final,device_label:browserMicLabel})}catch(e){micMeta.textContent='Transcript send failed: '+e.message}}};recognition.onerror=event=>{const exact='Speech recognition error: '+(event.error||'unknown');micMeta.textContent=exact+' · real PCM still connected';reportRecognition('error',exact,true)};recognition.onend=()=>{browserRecognitionRunning=false;if(browserRecognition===recognition)browserRecognition=null;if(browserRecognitionWanted&&browserMicRunning){browserRecognitionRestart=setTimeout(startBrowserRecognition,350)}else reportRecognition('stopped','',true)};try{recognition.start()}catch(e){browserRecognitionRunning=false;const exact='Speech recognition start failed: '+e.name+' '+e.message;micMeta.textContent=exact+' · real PCM still connected';reportRecognition('error',exact,true)}}
async function enumerateMicDevices(){if(!navigator.mediaDevices?.enumerateDevices)return[];const devices=(await navigator.mediaDevices.enumerateDevices()).filter(d=>d.kind==='audioinput');const current=micDevice.value||browserMicDeviceId;micDevice.innerHTML='';const def=document.createElement('option');def.value='';def.textContent='Default microphone';micDevice.appendChild(def);devices.forEach((d,i)=>{const o=document.createElement('option');o.value=d.deviceId;o.textContent=d.label||('Microphone '+(i+1));micDevice.appendChild(o)});if([...micDevice.options].some(o=>o.value===current))micDevice.value=current;await reportBrowserMic({devices:devices.map(d=>({device_id:d.deviceId,label:d.label,kind:d.kind}))});return devices}
function floatToPcm16Base64(samples){const bytes=new Uint8Array(samples.length*2);const view=new DataView(bytes.buffer);samples.forEach((v,i)=>view.setInt16(i*2,Math.max(-32768,Math.min(32767,Math.round(v*32767))),true));let binary='';for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode(...bytes.subarray(i,i+8192));return btoa(binary)}
function downsample(samples,sourceRate){if(sourceRate===16000)return samples;const ratio=sourceRate/16000;const count=Math.floor(samples.length/ratio);const out=new Float32Array(count);for(let i=0;i<count;i++){const pos=i*ratio;const lo=Math.floor(pos);const hi=Math.min(samples.length-1,lo+1);const frac=pos-lo;out[i]=samples[lo]*(1-frac)+samples[hi]*frac}return out}
function queueBrowserPcm(samples){browserMicSamples.push(...samples);while(browserMicSamples.length>=1600){const chunk=browserMicSamples.splice(0,1600);let sum=0,peak=0;chunk.forEach(v=>{sum+=v*v;peak=Math.max(peak,Math.abs(v))});const rms=Math.sqrt(sum/chunk.length);micLevel.style.width=Math.min(100,rms*500)+'%';pushWaveform(rms,peak);const speech=rms>=0.015||peak>=0.08;voiceState.textContent='● LISTENING · '+(speech?'SPEECH':'SILENCE');audioState.textContent='Listening · browser · '+(browserMicLabel||'exact device');if(!browserTranscriptText)transcript.textContent='Voice connected · '+(browserMicLabel||'exact device');micMeta.textContent='Browser · '+(browserMicLabel||'exact device')+' · RMS '+rms.toFixed(4)+' · Peak '+peak.toFixed(3)+(speech?' · SPEECH':' · silence');const payload={pcm_base64:floatToPcm16Base64(chunk),sample_rate:16000,channels:1,permission:browserMicPermission,device_id:browserMicDeviceId,device_label:browserMicLabel,track_label:browserMicLabel};browserMicQueue=browserMicQueue.then(()=>post('/api/microphone/browser',payload)).catch(e=>{micMeta.textContent='Browser voice send failed: '+e.message})}}
function stopBrowserMic(){stopBrowserRecognition();browserMicRunning=false;if(browserMicNode){try{browserMicNode.disconnect()}catch(e){}browserMicNode=null}if(browserMicStream){browserMicStream.getTracks().forEach(t=>t.stop());browserMicStream=null}if(browserMicContext){browserMicContext.close().catch(()=>{});browserMicContext=null}browserMicSamples=[]}
let browserMicStarting=null;async function startBrowserMic(){if(browserMicStarting)return browserMicStarting;browserMicStarting=startBrowserMicInner().finally(()=>{browserMicStarting=null});return browserMicStarting}async function startBrowserMicInner(){if(!navigator.mediaDevices?.getUserMedia){browserMicPermission='denied';micMeta.textContent='Browser microphone unavailable in this browser. Sounddevice fallback standby.';await reportBrowserMic({running:false,error:'getUserMedia unavailable'});return}try{if(navigator.permissions?.query){const status=await navigator.permissions.query({name:'microphone'});browserMicPermission=status.state;status.onchange=()=>{browserMicPermission=status.state;reportBrowserMic({})}}const wanted=micDevice.value||browserMicDeviceId;const audio={channelCount:{ideal:1},sampleRate:{ideal:16000},echoCancellation:true,noiseSuppression:true,autoGainControl:true};if(wanted)audio.deviceId={exact:wanted};stopBrowserMic();browserMicStream=await navigator.mediaDevices.getUserMedia({audio,video:false});browserMicPermission='granted';const track=browserMicStream.getAudioTracks()[0];const settings=track.getSettings?track.getSettings():{};browserMicDeviceId=settings.deviceId||wanted||'';browserMicLabel=track.label||browserMicLabel||'Browser microphone';localStorage.setItem('phoenixMicDeviceId',browserMicDeviceId);localStorage.setItem('phoenixMicDeviceLabel',browserMicLabel);await enumerateMicDevices();if(browserMicDeviceId)micDevice.value=browserMicDeviceId;await post('/api/settings',{microphone_source:'browser',microphone_device_id:browserMicDeviceId,microphone_device_label:browserMicLabel});browserMicContext=new (window.AudioContext||window.webkitAudioContext)({sampleRate:16000});await browserMicContext.resume();const source=browserMicContext.createMediaStreamSource(browserMicStream);const rate=browserMicContext.sampleRate;if(browserMicContext.audioWorklet&&window.AudioWorkletNode){const code="class PhoenixMic extends AudioWorkletProcessor{process(inputs){const ch=inputs[0]&&inputs[0][0];if(ch)this.port.postMessage(ch.slice(0));return true}}registerProcessor('phoenix-mic',PhoenixMic)";const url=URL.createObjectURL(new Blob([code],{type:'application/javascript'}));await browserMicContext.audioWorklet.addModule(url);URL.revokeObjectURL(url);browserMicNode=new AudioWorkletNode(browserMicContext,'phoenix-mic');browserMicNode.port.onmessage=e=>queueBrowserPcm(downsample(new Float32Array(e.data),rate));source.connect(browserMicNode)}else{browserMicNode=browserMicContext.createScriptProcessor(2048,1,1);browserMicNode.onaudioprocess=e=>queueBrowserPcm(downsample(e.inputBuffer.getChannelData(0).slice(0),rate));source.connect(browserMicNode);browserMicNode.connect(browserMicContext.destination)}browserMicRunning=true;micButton.textContent='Restart microphone';voiceState.textContent='● LISTENING · CONNECTED';audioState.textContent='Listening · browser · '+browserMicLabel;transcript.textContent='Voice connected · '+browserMicLabel;micMeta.textContent='Browser permission granted · '+browserMicLabel+' · speak now';track.onended=()=>{stopBrowserRecognition();browserMicRunning=false;micMeta.textContent='Browser microphone ended. Sounddevice fallback standby.';reportBrowserMic({running:false,error:'track ended'})};await reportBrowserMic({running:true,track_label:track.label});startBrowserRecognition();refresh()}catch(e){browserMicRunning=false;browserMicPermission=e.name==='NotAllowedError'?'denied':browserMicPermission;micMeta.textContent='Browser microphone failed: '+e.name+' '+e.message+'. Sounddevice fallback standby.';await reportBrowserMic({running:false,error:e.name+' '+e.message})}}
micDevice.onchange=async()=>{browserMicDeviceId=micDevice.value;browserMicLabel=micDevice.selectedOptions[0]?.textContent||'';localStorage.setItem('phoenixMicDeviceId',browserMicDeviceId);localStorage.setItem('phoenixMicDeviceLabel',browserMicLabel);await startBrowserMic()};
if(navigator.mediaDevices)navigator.mediaDevices.ondevicechange=()=>enumerateMicDevices().catch(()=>{});
enumerateMicDevices().catch(()=>{}).finally(()=>startBrowserMic());

startStream();refresh();setInterval(refresh,2000);
</script></body></html>"""



ALLOWED_GET = {
    "/state", "/windows", "/elements", "/find", "/active",
    "/elements_diff", "/settings", "/context", "/tile_delta",
    "/frame_delta", "/stream", "/audio_tokens", "/voice_stream",
    "/agent/state", "/agent/outbound", "/microphone_state",
    "/visual_state", "/concurrent_state", "/controller_state",
    "/transcript_events",
    "/controller/tray", "/temporal", "/visual_stream",
    "/audio_stream", "/frame", "/health",
}
ALLOWED_POST = {
    "/arm", "/disarm", "/stop", "/action", "/batch", "/speak",
    "/listen", "/privacy", "/overlay", "/wait_change", "/settings",
    "/browser", "/assert", "/verify_target", "/calibration",
    "/frame_pump/start", "/frame_pump/stop", "/speak/interrupt",
    "/draw", "/point", "/visual_crop", "/temporal_mark", "/intent",
    "/plan_cancel", "/concurrent/start", "/concurrent/stop",
    "/concurrent/instruction", "/concurrent/action",
    "/concurrent/interrupt", "/controller/instruction",
    "/controller/action", "/controller/interrupt",
    "/controller/heartbeat", "/controller/update_check",
    "/controller/relay_health", "/agent/message",
    "/agent/observation", "/clear_overlay", "/microphone/start",
    "/microphone/stop", "/audio/interface", "/playback/enqueue",
    "/playback/flush", "/isolation/start", "/isolation/launch", "/microphone/browser",
    "/microphone/browser_state", "/microphone/transcript",
    "/transcript_ack",
    "/isolation/windows", "/isolation/stop",
}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def make_console_handler(bridge, token, csrf_token):
    semaphore = threading.BoundedSemaphore(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *values):
            pass

        def _send_json(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _local_host(self):
            host = self.headers.get("Host", "")
            name = host.rsplit(":", 1)[0].strip("[]").lower() \
                if host.count(":") <= 1 else host.strip("[]").lower()
            return name in LOCAL_HOSTS

        def _origin_ok(self):
            origin = self.headers.get("Origin")
            if not origin:
                return True
            parsed = urllib.parse.urlparse(origin)
            return parsed.hostname in LOCAL_HOSTS

        def do_GET(self):
            if not self._local_host():
                self._send_json(403, {"ok": False, "error": "bad host"})
                return
            if self.path == "/":
                body = HTML.replace("__CSRF__", csrf_token).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)
                return
            self.proxy()

        def do_POST(self):
            if not self._local_host() or not self._origin_ok():
                self._send_json(403, {"ok": False,
                                      "error": "cross origin refused"})
                return
            supplied = self.headers.get("X-Phoenix-CSRF", "")
            if not hmac.compare_digest(supplied, csrf_token):
                self._send_json(403, {"ok": False,
                                      "error": "csrf refused"})
                return
            if "application/json" not in \
                    self.headers.get("Content-Type", ""):
                self._send_json(415, {"ok": False,
                                      "error": "json required"})
                return
            self.proxy()

        def proxy(self):
            parsed = urllib.parse.urlparse(self.path)
            if not parsed.path.startswith("/api/"):
                self._send_json(404, {"ok": False, "error": "not found"})
                return
            route = parsed.path[4:]
            allowed = ALLOWED_GET if self.command == "GET" else ALLOWED_POST
            if route not in allowed:
                self._send_json(404, {"ok": False,
                                      "error": "route not allowed"})
                return
            if not semaphore.acquire(blocking=False):
                self._send_json(503, {"ok": False, "error": "busy"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 0 or length > 2 * 1024 * 1024:
                    self._send_json(413, {"ok": False,
                                          "error": "body too large"})
                    return
                data = self.rfile.read(length) if length else None
                request = urllib.request.Request(
                    bridge + route + (
                        "?" + parsed.query if parsed.query else ""),
                    data=data,
                    method=self.command,
                    headers={
                        "Authorization": "Bearer " + token,
                        "Content-Type": "application/json",
                    },
                )
                timeout = 3700 if route in ("/stream", "/voice_stream",
                                            "/visual_stream",
                                            "/audio_stream") else 60
                try:
                    with urllib.request.urlopen(
                            request, timeout=timeout) as response:
                        self.send_response(response.status)
                        for key, value in response.headers.items():
                            if key.lower() in (
                                    "content-type", "cache-control",
                                    "x-phoenix-metadata"):
                                self.send_header(key, value)
                        self.end_headers()
                        while True:
                            chunk = response.read(65536)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            self.wfile.flush()
                except urllib.error.HTTPError as exc:
                    body = exc.read()
                    self.send_response(exc.code)
                    self.send_header(
                        "Content-Type",
                        exc.headers.get("Content-Type",
                                        "application/json"))
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    return
                except Exception as exc:
                    self._send_json(502, {"ok": False,
                                          "error": str(exc)})
            finally:
                semaphore.release()

    return Handler


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--bridge", default="http://127.0.0.1:8765")
    parser.add_argument("--token-file", required=True)
    args = parser.parse_args()
    token = Path(args.token_file).read_text(encoding="utf-8-sig").strip()
    csrf_token = secrets.token_urlsafe(32)
    handler = make_console_handler(args.bridge, token, csrf_token)
    print(json.dumps({"ok": True,
                      "console": f"http://{args.host}:{args.port}"}))
    server = ThreadingHTTPServer((args.host, args.port), handler)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()

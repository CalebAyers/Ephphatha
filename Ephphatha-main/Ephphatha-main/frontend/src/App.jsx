import React, { useEffect, useMemo, useRef, useState } from "react";
import PlaylistPlayer from "./PlaylistPlayer";

async function getMicStream() {
  return navigator.mediaDevices.getUserMedia({ audio: true });
}
async function getShareStream() {
  const audioConstraints = { echoCancellation: false, noiseSuppression: false };
  try { audioConstraints.systemAudio = "include"; } catch {}
  return navigator.mediaDevices.getDisplayMedia({ video: true, audio: audioConstraints });
}
function toAudioOnlyStream(stream) {
  const tracks = stream?.getAudioTracks?.() || [];
  return tracks.length ? new MediaStream(tracks) : null;
}
function stopStream(stream) {
  if (!stream) return;
  for (const t of stream.getTracks()) { try { t.stop(); } catch {} }
}
function pickSupportedMimeType() {
  const types = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"];
  for (const t of types) { try { if (MediaRecorder.isTypeSupported(t)) return t; } catch {} }
  return "";
}

function attachLevelMeter(stream, onLevel) {
  const Ctx = window.AudioContext || window.webkitAudioContext;
  const ctx = new Ctx();
  const src = ctx.createMediaStreamSource(stream);
  const analyser = ctx.createAnalyser();
  analyser.fftSize = 256;
  const data = new Uint8Array(analyser.frequencyBinCount);
  src.connect(analyser);

  let raf;
  const tick = () => {
    analyser.getByteTimeDomainData(data);
    let sum = 0; for (let i=0;i<data.length;i++){ const v=(data[i]-128)/128; sum+=v*v; }
    const rms = Math.sqrt(sum/data.length);
    onLevel(Math.min(1, rms*2));
    raf = requestAnimationFrame(tick);
  };
  tick();

  let closed = false;
  return () => {
    try { if (raf) cancelAnimationFrame(raf); } catch {}
    if (!closed) {
      closed = true;
      try { if (ctx.state !== "closed") ctx.close().catch(()=>{}); } catch {}
    }
  };
}

function normalizeHttpBase(raw) {
  return (raw || "").trim().replace(/\s+/g, "").replace(/\/+$/, ""); 
}
function toWsBase(httpBase) {
  if (!httpBase) return "";
  try {
    const u = new URL(httpBase);
    u.protocol = u.protocol === "https:" ? "wss:" : "ws:";

    const path = (u.pathname || "").replace(/\/+$/, "");
    return `${u.origin}${path}`;
  } catch {
    return httpBase.replace(/^http/, "ws").replace(/\/+$/, "");
  }
}

function Icon({ name, className="w-5 h-5" }) {
  const paths = {
    mic:"M12 14a4 4 0 0 0 4-4V5a4 4 0 1 0-8 0v5a4 4 0 0 0 4 4Zm-7-4a7 7 0 0 0 14 0m-7 7v3",
    screen:"M3 4h18v12H3zM7 20h10",
    stop:"M6 6h12v12H6z",
    info:"M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20Zm1 15h-2v-6h2v6Zm0-8h-2V7h2v2Z",
    sun:"M12 4V2m0 20v-2m8-8h2M2 12h2m12.728-6.728 1.414-1.414M5.858 18.142l-1.414 1.414m12.728 0 1.414 1.414M5.858 5.858 4.444 4.444",
    moon:"M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z",
    pip: "M3 5h18v12H3zM13 11h6v6h-6z",
  };
  return <svg viewBox="0 0 24 24" className={className} stroke="currentColor" fill="none" strokeWidth="1.5"><path d={paths[name]} strokeLinecap="round" strokeLinejoin="round" /></svg>;
}
function Button({ onClick, disabled, children, variant="primary" }) {
  const base="inline-flex items-center gap-2 px-3.5 py-2.5 rounded-xl text-sm font-semibold transition focus:outline-none focus-visible:ring-2";
  const c = variant==="primary"
    ? "bg-indigo-600 text-white hover:bg-indigo-700 focus-visible:ring-indigo-600"
    : "bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 ring-1 ring-slate-200 dark:ring-slate-700 hover:bg-slate-50 dark:hover:bg-slate-700 focus-visible:ring-slate-400 dark:focus-visible:ring-slate-600";
  return <button onClick={onClick} disabled={disabled} className={`${base} ${c} disabled:opacity-50 disabled:cursor-not-allowed`}>{children}</button>;
}
function Card({ title, right, children }) {
  return (
    <section className="bg-white dark:bg-slate-900 rounded-2xl shadow-sm ring-1 ring-slate-200 dark:ring-slate-800 p-5">
      <div className="flex items-center justify-between mb-3">
        <h2 className="text-slate-900 dark:text-slate-100 font-semibold text-base">{title}</h2>
        {right}
      </div>
      {children}
    </section>
  );
}


export default function App() {

  const [theme, setTheme] = useState(() => localStorage.getItem("asl_theme_mode") || "auto");
  const [sysDark, setSysDark] = useState(() => window.matchMedia?.("(prefers-color-scheme: dark)")?.matches ?? false);
  const effective = theme==="auto" ? (sysDark?"dark":"light") : theme;
  useEffect(()=>{ localStorage.setItem("asl_theme_mode", theme); },[theme]);
  useEffect(()=>{
    document.documentElement.classList.toggle("dark", effective==="dark");
    document.body.classList.toggle("dark", effective==="dark");
    document.documentElement.style.colorScheme = effective==="dark" ? "dark":"light";
    document.body.style.colorScheme = effective==="dark" ? "dark":"light";
  },[effective]);
  useEffect(()=>{
    const m = window.matchMedia?.("(prefers-color-scheme: dark)");
    if (!m) return;
    const h = e => setSysDark(e.matches);
    try { m.addEventListener("change", h); } catch { m.addListener(h); }
    return () => { try { m.removeEventListener("change", h);} catch { m.removeListener(h);} };
  },[]);


  const [apiBase, setApiBase] = useState(() => localStorage.getItem("asl_api_base") || "http://localhost:8000");
  useEffect(()=>{ localStorage.setItem("asl_api_base", apiBase||""); },[apiBase]);
  const baseHttp = useMemo(()=> normalizeHttpBase(apiBase), [apiBase]);
  const baseWs   = useMemo(()=> toWsBase(baseHttp), [baseHttp]);   
  const wsUrlStr = baseWs ? `${baseWs}/ws/stream` : "—";


  const [status, setStatus] = useState("Ready");
  const [src, setSrc] = useState(null);  
  const [level, setLevel] = useState(0);
  const [wsState, setWsState] = useState("closed");
  const [chunks, setChunks] = useState(0);
  const [bytes, setBytes] = useState(0);
  const [elapsed, setElapsed] = useState(0);
  const [avatarUrl, setAvatarUrl] = useState("");
  const [videoQueue, setVideoQueue] = useState([]);

  // refs
  const streamRef = useRef(null);
  const recRef = useRef(null);
  const wsRef = useRef(null);
  const meterCleanupRef = useRef(null);
  const timerRef = useRef(null);

  // timer helpers
  function startTimer(){ if (timerRef.current) clearInterval(timerRef.current); const t0=Date.now(); timerRef.current=setInterval(()=>setElapsed(Date.now()-t0),200); }
  function stopTimer(){ if (timerRef.current) clearInterval(timerRef.current); timerRef.current=null; }

  // socket helpers
  function openSocket() {
    if (!baseWs) { setStatus("Set Backend Base URL."); return false; }
    const url = `${baseWs}/ws/stream`;  // normalized -> NO double slash
    try {
      setWsState("connecting");
      const ws = new WebSocket(url);
      ws.binaryType = "arraybuffer";
      ws.onopen = () => { setWsState("open"); setStatus("Connected. Streaming…"); };
      ws.onclose = () => { setWsState("closed"); setStatus("Disconnected."); };
      ws.onerror = () => { setWsState("closed"); setStatus("WebSocket error."); };
      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data);
          if (msg.avatarUrl) {
            const abs = (() => {
              return msg.avatarUrl; // PlaylistPlayer will handle the URL as is.
            })();
            setVideoQueue(q => [...q, abs]);
          }
          if (msg.status) setStatus(`Live: ${msg.status}`);
        } catch {}
      };
      wsRef.current = ws;
      return true;
    } catch (e) {
      setStatus(`Socket open failed: ${e.message}`);
      setWsState("closed");
      return false;
    }
  }
  function closeSocket(){ try { if (wsRef.current?.readyState===WebSocket.OPEN) wsRef.current.close(); } catch {} wsRef.current=null; }
  function sendChunk(ab){ try { if (wsRef.current?.readyState===WebSocket.OPEN) { wsRef.current.send(ab); setChunks(n=>n+1); setBytes(b=>b+(ab?.byteLength??0)); } } catch {} }

  // start/stop
  async function start(kind) {
    // cleanup previous
    try { if (recRef.current && recRef.current.state!=="inactive") recRef.current.stop(); } catch {}
    stopStream(streamRef.current);
    if (meterCleanupRef.current) { meterCleanupRef.current(); meterCleanupRef.current=null; }
    closeSocket();
    stopTimer();
    setChunks(0); setBytes(0); setElapsed(0); setVideoQueue([]);

    setSrc(kind);
    setStatus(kind==="mic" ? "Requesting microphone…" : "Choose window/tab and enable audio…");

    try {
      const raw = kind==="mic" ? await getMicStream() : await getShareStream();
      const audio = toAudioOnlyStream(raw);
      if (!audio) { setStatus("No audio detected (for tabs, enable 'Share tab audio')."); stopStream(raw); return; }

      meterCleanupRef.current = attachLevelMeter(audio, setLevel);

      const mime = pickSupportedMimeType();
      const rec = mime ? new MediaRecorder(audio, { mimeType: mime }) : new MediaRecorder(audio);
      rec.ondataavailable = async (e) => {
        if (!e.data || !e.data.size) return;
        try { const ab = await e.data.arrayBuffer(); sendChunk(ab); } catch {}
      };
      rec.onstop = () => {
        stopTimer();
        stopStream(audio);
        if (meterCleanupRef.current) { meterCleanupRef.current(); meterCleanupRef.current=null; }
        closeSocket();
        setStatus("Stopped.");
      };

      const ok = openSocket();
      if (!ok) { stopStream(audio); if (meterCleanupRef.current) { meterCleanupRef.current(); meterCleanupRef.current=null; } return; }

      streamRef.current = audio;
      recRef.current = rec;
      rec.start(300);           // ~300ms slices
      startTimer();
      setStatus(`Streaming (${rec.mimeType||"default"})…`);
    } catch (e) {
      setStatus(`Capture failed: ${e.message}`);
    }
  }
  function stopAll() {
    try {
      if (recRef.current && recRef.current.state!=="inactive") {
        recRef.current.stop();
      } else {
        stopTimer();
        stopStream(streamRef.current);
        if (meterCleanupRef.current) { meterCleanupRef.current(); meterCleanupRef.current=null; }
        closeSocket();
        setStatus("Stopped.");
      }
    } catch (e) { setStatus(`Stop failed: ${e.message}`); }
  }
  useEffect(()=>()=>{ // unmount
    try { if (recRef.current && recRef.current.state!=="inactive") recRef.current.stop(); } catch {}
    stopStream(streamRef.current);
    if (meterCleanupRef.current) { meterCleanupRef.current(); meterCleanupRef.current=null; }
    closeSocket();
    stopTimer();
  },[]);

  const duration = useMemo(()=>{ const s=Math.floor(Math.max(0,elapsed)/1000); return `${Math.floor(s/60)}:${String(s%60).padStart(2,"0")}`; },[elapsed]);

  return (
    <div className={`${effective==="dark" ? "dark" : ""} min-h-dvh bg-slate-50 dark:bg-slate-950 text-slate-900 dark:text-slate-100`}>
      <header className="sticky top-0 z-10 bg-white/80 dark:bg-slate-900/70 backdrop-blur border-b border-slate-200 dark:border-slate-800">
        <div className="mx-auto max-w-6xl px-4 py-3 flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className={`size-2.5 rounded-full ${wsState==="open" ? "bg-emerald-500" : "bg-slate-400"}`} />
            <h1 className="font-bold">Voice → ASL Avatar (Live)</h1>
            <div className="text-xs text-slate-500 dark:text-slate-400">{src ?? "idle"} • {duration}</div>
          </div>
          <div className="flex items-center gap-2">
            <Button variant="secondary" onClick={()=>setTheme(effective==="dark"?"light":"dark")}>
              <Icon name={effective==="dark"?"sun":"moon"} /> {effective==="dark"?"Light mode":"Dark mode"}
            </Button>
            <input
              className="w-56 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-600"
              placeholder="http://localhost:8000"
              value={apiBase}
              onChange={(e)=>setApiBase(e.target.value)}
            />
            <span className="text-xs px-2 py-1 rounded-md bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300">WS: {wsUrlStr}</span>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-6xl px-4 py-6 space-y-6">
        <Card title="Audio Source" right={<span className="text-xs">{wsState}</span>}>
          <div className="flex flex-wrap gap-3">
            <Button onClick={()=>start("mic")}><Icon name="mic" /> Use Microphone</Button>
            <Button onClick={()=>start("share")} variant="secondary"><Icon name="screen" /> Share Window/Tab (with audio)</Button>
            <Button onClick={stopAll} variant="secondary"><Icon name="stop" /> Stop</Button>
          </div>

          <div className="mt-4 grid grid-cols-3 gap-3 text-xs">
            <div className="rounded-lg border border-slate-200 dark:border-slate-700 p-2">
              <div className="text-slate-500 dark:text-slate-400">Chunks sent</div><div className="font-semibold">{chunks}</div>
            </div>
            <div className="rounded-lg border border-slate-200 dark:border-slate-700 p-2">
              <div className="text-slate-500 dark:text-slate-400">Bytes sent</div><div className="font-semibold">{bytes.toLocaleString()}</div>
            </div>
            <div className="rounded-lg border border-slate-200 dark:border-slate-700 p-2">
              <div className="text-slate-500 dark:text-slate-400">Input level</div>
              <div className="mt-1 h-2 w-full rounded-full bg-slate-200 dark:bg-slate-800 overflow-hidden">
                <div className="h-full bg-emerald-500 transition-[width]" style={{ width: `${Math.round(level*100)}%` }} />
              </div>
            </div>
          </div>

          <p className="mt-3 text-sm text-slate-600 dark:text-slate-300">{status}</p>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">Tip: for system audio, share a <b>browser tab</b> and tick <b>“Share tab audio.”</b></p>
        </Card>

        <Card title="Avatar">
          <div className="bg-slate-900 dark:bg-black rounded-2xl p-4 flex flex-col items-center gap-3">
            {videoQueue.length > 0 ? (
              <PlaylistPlayer urls={videoQueue} showPipButton />
            ) : (
              <div className="w-full max-w-5xl aspect-video rounded-lg bg-slate-800 grid place-content-center">
                <div className="flex items-center gap-2 text-slate-300"><Icon name="info" /><span>Avatar video will appear here</span></div>
              </div>
            )}
          </div>
        </Card>
      </main>
    </div>
  );
}

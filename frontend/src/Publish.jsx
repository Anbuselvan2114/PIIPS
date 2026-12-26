import { useEffect, useRef, useState } from "react";
import { getPublishConfig, savePublishConfig, publishDeploy, getPublishStatus } from "./api";

// Plain-English steps per environment - MUST match the labels reported by
// backend/services/deploy.py publish() so the checklist lines up with the
// real progress coming back from the server.
const STAGES = {
  uat: [
    "Saving your latest changes",
    "Checking out the right branch",
    "Pulling the latest code",
    "Updating the UAT branch",
    "Installing frontend dependencies",
    "Building the web app",
    "Copying files to the staging folder",
  ],
  live: [
    "Checking out the right branch",
    "Pulling the latest code",
    "Updating the Live branch",
    "Installing frontend dependencies",
    "Building the web app",
    "Copying files to the staging folder",
  ],
};

export default function Publish({ user }) {
  const [root, setRoot] = useState("");
  const [defaultRoot, setDefaultRoot] = useState("");
  const [status, setStatus] = useState({});
  const [saving, setSaving] = useState(false);
  const [showRoot, setShowRoot] = useState(false);
  const [publishing, setPublishing] = useState(false); // env while a publish runs
  const [job, setJob] = useState(null);                // latest server status
  const [displayPct, setDisplayPct] = useState(0);     // smoothed bar
  const [message, setMessage] = useState(null);
  const pollRef = useRef(null);
  const creepRef = useRef(null);
  const jobRef = useRef(null);
  const envRef = useRef(null);  // env the panel shows, even after it finishes
  jobRef.current = job;

  const stopTimers = () => {
    clearInterval(pollRef.current); clearInterval(creepRef.current);
    pollRef.current = null; creepRef.current = null;
  };
  useEffect(() => () => stopTimers(), []);

  const loadConfig = async () => {
    try {
      const r = await getPublishConfig(user?.user_id);
      setDefaultRoot(r.default_root || "");
      // Pre-fill the default path when none is saved yet, so the field is
      // never blank - but publishing still insists on a value (see onPublish).
      setRoot((r.publish_root && r.publish_root.trim()) ? r.publish_root : (r.default_root || ""));
      setStatus(r.status || {});
    } catch (e) { setMessage({ ok: false, text: e.message }); }
  };

  // After a refresh, reconnect to a publish that is still running in the
  // background on the server and keep showing its progress.
  const resume = async () => {
    for (const env of ["uat", "live"]) {
      try {
        const s = await getPublishStatus(env, user?.user_id);
        if (s && s.running) { track(env, s); break; }
      } catch { /* ignore */ }
    }
  };

  useEffect(() => { loadConfig().then(resume); /* eslint-disable-next-line */ }, []);

  const track = (env, initial) => {
    envRef.current = env;
    setPublishing(env);
    if (initial) { setJob(initial); setDisplayPct(initial.percent || 0); }
    stopTimers();
    pollRef.current = setInterval(async () => {
      try {
        const s = await getPublishStatus(env, user?.user_id);
        setJob(s);
        if (!s.running) {
          stopTimers();
          setPublishing(false);
          setDisplayPct(s.ok ? 100 : (s.percent || 0));
          setMessage(s.ok
            ? { ok: true, text: `${env.toUpperCase()} package built in the staging folder.` }
            : { ok: false, text: "Publish failed — see the details below." });
          loadConfig(); // refresh the "last published" lines
        }
      } catch { /* keep polling */ }
    }, 1500);
    // Gentle creep so the bar keeps visibly moving within a long step.
    creepRef.current = setInterval(() => {
      const j = jobRef.current;
      if (!j || !j.running) return;
      const stages = STAGES[env] || [];
      const span = stages.length ? Math.floor(100 / stages.length) : 15;
      const target = Math.min(99, (j.percent || 0) + span - 1);
      setDisplayPct((d) => (d < target ? d + 1 : Math.max(d, j.percent || 0)));
    }, 450);
  };

  const onPublish = async (env) => {
    if (publishing) return;
    if (!root.trim()) {
      setMessage({ ok: false, text: "Please set a staging folder first, then publish." });
      setShowRoot(true);
      return;
    }
    if (env === "live" &&
        !window.confirm("Publish to LIVE? This updates the live branch and builds a LIVE package in the staging folder.")) {
      return;
    }
    setMessage(null);
    try {
      await savePublishConfig(root.trim(), user?.user_id); // use exactly what's shown
      await publishDeploy(env, user?.user_id);             // starts in the background
      setJob({ running: true, index: 0, percent: 0, label: "Starting…" });
      setDisplayPct(0);
      track(env);
    } catch (e) {
      setMessage({ ok: false, text: e.message });
    }
  };

  const onSaveRoot = async () => {
    setSaving(true); setMessage(null);
    try {
      await savePublishConfig(root.trim(), user?.user_id);
      setMessage({ ok: true, text: "Staging folder saved." });
    } catch (e) {
      setMessage({ ok: false, text: e.message });
    } finally { setSaving(false); }
  };

  const env = publishing || envRef.current;
  const stages = STAGES[env] || [];
  const idx = job ? (job.index ?? -1) : -1;
  const running = !!job?.running;
  const failed = !!job && job.running === false && job.ok === false;
  const done = !!job && job.running === false && job.ok === true;
  const pct = failed ? 100 : done ? 100 : Math.max(displayPct, job?.percent || 0);

  const stepState = (i) => {
    if (failed) return i < idx ? "done" : i === idx ? "failed" : "pending";
    if (done) return "done";
    if (running) return i < idx ? "done" : i === idx ? "running" : "pending";
    return "pending";
  };

  return (
    <div className="page">
      <style>{`
        .pub-btns{display:flex;gap:16px;flex-wrap:wrap;margin-top:4px}
        .pub-btn{flex:1;min-width:200px;border:1px solid var(--border,#d0d7de);border-radius:12px;
          padding:22px 20px;background:var(--surface,#fff);cursor:pointer;text-align:left;
          transition:border-color .15s,box-shadow .15s,transform .05s}
        .pub-btn:hover:not(:disabled){border-color:#1f6feb;box-shadow:0 4px 14px rgba(31,111,235,.12)}
        .pub-btn:active:not(:disabled){transform:translateY(1px)}
        .pub-btn:disabled{opacity:.55;cursor:default}
        .pub-btn .t{font-size:17px;font-weight:600;display:flex;align-items:center;gap:9px}
        .pub-btn .d{color:#8b949e;font-size:12.5px;margin-top:5px}
        .pub-btn.live .t{color:#b35900}
        .pub-dot{width:9px;height:9px;border-radius:50%;background:#3fb950}
        .pub-btn.live .pub-dot{background:#d29922}
        .pub-steps{list-style:none;margin:14px 0 0;padding:0}
        .pub-steps li{display:flex;align-items:center;gap:11px;padding:7px 4px}
        .pub-steps .lbl{flex:1}
        .pub-steps li.pending .lbl{color:#8b949e}
        .pub-ic{flex:0 0 22px;height:22px;width:22px;border-radius:50%;display:inline-flex;
          align-items:center;justify-content:center;font-size:12px;font-weight:700;color:#fff}
        .pub-ic.done{background:#238636}
        .pub-ic.failed{background:#da3633}
        .pub-ic.pending{background:#e6e8eb;color:#8b949e}
        .pub-ic.spin{background:transparent;border:3px solid #d0d7de;border-top-color:#1f6feb;
          animation:pubsp .8s linear infinite}
        @keyframes pubsp{to{transform:rotate(360deg)}}
      `}</style>

      <div className="card">
        <h3>Publish</h3>
        <div className="hint" style={{ marginBottom: 14 }}>
          Builds a fresh package into the staging folder, ready to move onto the server. Pick an environment to start.
        </div>

        <div className="pub-btns">
          <button className="pub-btn" onClick={() => onPublish("uat")} disabled={!!publishing}>
            <div className="t"><span className="pub-dot" />Publish to UAT</div>
            <div className="d">
              {status.uat ? `Last: ${status.uat.at} by ${status.uat.by} — ${status.uat.status}` : "Test environment"}
            </div>
          </button>
          <button className="pub-btn live" onClick={() => onPublish("live")} disabled={!!publishing}>
            <div className="t"><span className="pub-dot" />Publish to Live</div>
            <div className="d">
              {status.live ? `Last: ${status.live.at} by ${status.live.by} — ${status.live.status}` : "Production environment"}
            </div>
          </button>
        </div>

        {job && env && (
          <div style={{ marginTop: 20 }}>
            <div className="progress-meta">
              <span>{failed ? `${env.toUpperCase()} publish failed`
                    : done ? `${env.toUpperCase()} publish complete`
                    : `Publishing to ${env.toUpperCase()}…`}</span>
              <span>{pct}%</span>
            </div>
            <div className="progress"><div className="progress-bar" style={{ width: `${pct}%` }} /></div>
            <ul className="pub-steps">
              {stages.map((s, i) => {
                const st = stepState(i);
                return (
                  <li key={i} className={st}>
                    {st === "done" && <span className="pub-ic done">✓</span>}
                    {st === "failed" && <span className="pub-ic failed">✕</span>}
                    {st === "running" && <span className="pub-ic spin" />}
                    {st === "pending" && <span className="pub-ic pending">{i + 1}</span>}
                    <span className="lbl">{s}</span>
                  </li>
                );
              })}
            </ul>
          </div>
        )}

        {message && (
          <div className={`alert ${message.ok ? "alert-success" : "alert-danger"}`} style={{ marginTop: 14 }}>
            {message.text}
          </div>
        )}

        {job && (job.log || job.error) && (
          <pre style={{ maxHeight: 300, overflow: "auto", fontSize: 12, marginTop: 8 }}>{job.log || job.error}</pre>
        )}

        <div style={{ marginTop: 22 }}>
          <button className="btn btn-subtle" onClick={() => setShowRoot((v) => !v)}>
            {showRoot ? "Hide staging folder setting" : "Staging folder setting"}
          </button>
          {showRoot && (
            <div className="field" style={{ marginTop: 12 }}>
              <label className="label">Root path (local)</label>
              <div className="hint">
                Where a published build is staged on this machine, e.g.{" "}
                <code>{defaultRoot || "D:\\WorkSpace\\Projects\\Python\\PIIPS_Published"}</code>. Each environment
                gets its own subfolder (<code>\uat</code>, <code>\live</code>) — move it onto the real server by hand.
              </div>
              <div className="path-field">
                <span className="ico">📁</span>
                <input value={root} onChange={(e) => setRoot(e.target.value)}
                       placeholder={defaultRoot || "D:\\WorkSpace\\Projects\\Python\\PIIPS_Published"} />
              </div>
              <button className="btn btn-subtle" style={{ marginTop: 8 }} onClick={onSaveRoot} disabled={saving}>
                {saving ? "Saving…" : "Save root path"}
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

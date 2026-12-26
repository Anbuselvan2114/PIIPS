import { useEffect, useRef, useState } from "react";
import { getPublishConfig, savePublishConfig, publishDeploy } from "./api";

// Publish runs several minutes of real work (git, npm install/build,
// robocopy) behind one blocking request - the backend has no step-by-step
// progress API, so this is a timed approximation of where it's likely at,
// not a true percentage. It always jumps to the final state the moment the
// real request actually resolves.
const PUBLISH_STAGES = [
  { label: "Checking out the right branch", percent: 8 },
  { label: "Pulling the latest code", percent: 18 },
  { label: "Installing frontend dependencies", percent: 35 },
  { label: "Building the web app", percent: 60 },
  { label: "Copying files to the staging folder", percent: 88 },
];
const PUBLISH_STAGE_MS = 6000;

export default function Publish({ user }) {
  const [root, setRoot] = useState("");
  const [status, setStatus] = useState({});
  const [saving, setSaving] = useState(false);
  const [showRoot, setShowRoot] = useState(false);
  const [publishing, setPublishing] = useState(false); // false | "uat" | "live"
  const [message, setMessage] = useState(null);
  const [log, setLog] = useState(null);
  const [stageIdx, setStageIdx] = useState(0);
  const [done, setDone] = useState(false);
  const [failed, setFailed] = useState(false);
  const timerRef = useRef(null);
  const lastEnvRef = useRef(null); // which env the progress panel shows after the request resolves

  const refresh = () => {
    getPublishConfig(user?.user_id)
      .then((r) => { setRoot(r.publish_root || ""); setStatus(r.status || {}); })
      .catch((e) => setMessage({ ok: false, text: e.message }));
  };

  useEffect(refresh, []);
  useEffect(() => () => clearInterval(timerRef.current), []);

  const onSaveRoot = async () => {
    setSaving(true); setMessage(null);
    try {
      await savePublishConfig(root.trim(), user?.user_id);
      setMessage({ ok: true, text: "Staging folder saved." });
    } catch (e) {
      setMessage({ ok: false, text: e.message });
    } finally {
      setSaving(false);
    }
  };

  const onPublish = async (environment) => {
    if (publishing) return;
    if (environment === "live" &&
        !window.confirm("Publish to LIVE? This builds a fresh LIVE package in the staging folder.")) {
      return;
    }
    setPublishing(environment);
    lastEnvRef.current = environment;
    setMessage(null); setLog(null); setFailed(false); setDone(false); setStageIdx(0);
    timerRef.current = setInterval(() => {
      setStageIdx((i) => Math.min(i + 1, PUBLISH_STAGES.length - 1));
    }, PUBLISH_STAGE_MS);

    try {
      const r = await publishDeploy(environment, user?.user_id);
      clearInterval(timerRef.current);
      setStageIdx(PUBLISH_STAGES.length - 1);
      setDone(true);
      setLog(r.log);
      setMessage({ ok: true, text: `${environment.toUpperCase()} package built in the staging folder.` });
      refresh();
    } catch (e) {
      clearInterval(timerRef.current);
      setFailed(true);
      setLog(e.message);
      setMessage({ ok: false, text: "Publish failed — see the details below." });
    } finally {
      setPublishing(false);
    }
  };

  const pct = failed ? 100 : done ? 100 : PUBLISH_STAGES[stageIdx].percent;
  const panelEnv = publishing || lastEnvRef.current;

  const stepState = (i) => {
    if (failed) return i < stageIdx ? "done" : i === stageIdx ? "failed" : "pending";
    if (done) return "done";
    if (!publishing) return "pending";
    return i < stageIdx ? "done" : i === stageIdx ? "running" : "pending";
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

        {(publishing || done || failed) && panelEnv && (
          <div style={{ marginTop: 20 }}>
            <div className="progress-meta">
              <span>{failed ? `${panelEnv.toUpperCase()} publish failed`
                    : done ? `${panelEnv.toUpperCase()} publish complete`
                    : `Publishing to ${panelEnv.toUpperCase()}…`}</span>
              <span>{pct}%</span>
            </div>
            <div className="progress"><div className="progress-bar" style={{ width: `${pct}%` }} /></div>
            <ul className="pub-steps">
              {PUBLISH_STAGES.map((s, i) => {
                const st = stepState(i);
                return (
                  <li key={i} className={st}>
                    {st === "done" && <span className="pub-ic done">✓</span>}
                    {st === "failed" && <span className="pub-ic failed">✕</span>}
                    {st === "running" && <span className="pub-ic spin" />}
                    {st === "pending" && <span className="pub-ic pending">{i + 1}</span>}
                    <span className="lbl">{s.label}</span>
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

        {log && (
          <pre style={{ maxHeight: 300, overflow: "auto", fontSize: 12, marginTop: 8 }}>{log}</pre>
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
                <code>D:\WorkSpace\Projects\Python\PIIPS_Published</code>. Each environment
                gets its own subfolder (<code>\uat</code>, <code>\live</code>) — move it onto
                the real server by hand from there.
              </div>
              <div className="path-field">
                <span className="ico">📁</span>
                <input value={root} onChange={(e) => setRoot(e.target.value)}
                       placeholder={"D:\\WorkSpace\\Projects\\Python\\PIIPS_Published"} />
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

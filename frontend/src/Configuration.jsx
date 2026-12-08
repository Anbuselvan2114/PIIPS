import { useEffect, useState } from "react";
import { getConfig, saveConfig, setScannedPdfsEnabled, getConfigHistory } from "./api";
import { Modal } from "./components";

export default function Configuration({ user }) {
  const [folderPath, setFolderPath] = useState("");
  const [message, setMessage] = useState(null);
  const [loading, setLoading] = useState(false);
  const [history, setHistory] = useState(null);
  const [historyLoading, setHistoryLoading] = useState(false);

  const isSuperAdmin = ["super admin", "developer"].includes((user?.user_type || "").toLowerCase());

  const openHistory = async () => {
    setHistoryLoading(true);
    try {
      const r = await getConfigHistory("FOLDER_CONFIG_CHANGED", user?.user_id);
      setHistory(r.events || []);
    } catch (e) {
      setMessage({ ok: false, text: e.message });
    } finally {
      setHistoryLoading(false);
    }
  };
  const [scannedPdfsEnabled, setScannedPdfsEnabledState] = useState(false);
  const [scannedPdfsBusy, setScannedPdfsBusy] = useState(false);
  const [scannedPdfsMsg, setScannedPdfsMsg] = useState(null);

  useEffect(() => {
    getConfig()
      .then((cfg) => {
        setFolderPath(cfg.folder_path || "");
        setScannedPdfsEnabledState(!!cfg.allow_scanned_pdfs_new_vendor);
      })
      .catch((e) => setMessage({ ok: false, text: e.message }));
  }, []);

  const onToggleScannedPdfs = async () => {
    const next = !scannedPdfsEnabled;
    setScannedPdfsBusy(true);
    setScannedPdfsMsg(null);
    try {
      await setScannedPdfsEnabled(next, user?.user_id);
      setScannedPdfsEnabledState(next);
    } catch (e) {
      setScannedPdfsMsg({ ok: false, text: e.message });
    } finally {
      setScannedPdfsBusy(false);
    }
  };

  const onSave = async () => {
    setLoading(true); setMessage(null);
    try {
      const cfg = await saveConfig(folderPath.trim(), user?.user_id);
      setMessage({ ok: true, text: "Configuration saved.", folders: cfg.folders });
    } catch (e) {
      setMessage({ ok: false, text: e.message });
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="page">
      <div className="card">
        <div className="card-title-row">
          <h3>Folder</h3>
          <div style={{ flex: 1 }} />
          {isSuperAdmin && (
            <button className="btn btn-subtle btn-sm" disabled={historyLoading} onClick={openHistory}>
              {historyLoading ? "Loading…" : "History"}
            </button>
          )}
        </div>

        <div className="field">
          <label className="label">Folder Path</label>
          <div className="hint">
            The working folder. Must be a folder on the <b>server machine</b> —
            not a network share or a mapped network drive. On save, the
            <b> Input</b> folder (with a subfolder for each template) and
            <b> New_Format</b> are created here, and extracted output is written here.
          </div>
          <div className="path-field">
            <span className="ico">📁</span>
            <input value={folderPath} onChange={(e) => setFolderPath(e.target.value)}
                   placeholder="D:\\PIIPS" />
          </div>
        </div>

        <button className="btn btn-primary" onClick={onSave} disabled={loading || !folderPath.trim()}>
          {loading ? "Saving…" : "Save"}
        </button>

        {message && (
          <div className={`alert ${message.ok ? "alert-success" : "alert-danger"}`}>
            {message.text}
            {message.ok && message.folders && (
              <div className="mono" style={{ marginTop: 8, fontSize: 12 }}>
                <div>Input: {message.folders.input}</div>
                <div>New_Format: {message.folders.new_format}</div>
                <div>Output: {message.folders.output}</div>
              </div>
            )}
          </div>
        )}
      </div>

      {isSuperAdmin && (
        <div className="card">
          <h3>Scanned / Photocopied PDFs — New Vendors</h3>
          <p className="hint">
            By default, an invoice with no embedded text layer (a scan or
            photocopy) is rejected as unsupported rather than OCR-read,
            since a first-time vendor's layout read purely off a scanned
            image is unreliable. This toggle only covers a brand-new vendor
            that has <b>no template yet</b> (Model Training / New_Format) —
            there's nothing else to ask at that point. Once a vendor is
            trained, its own Template's "Allow scanned/photocopied PDFs"
            checkbox takes over instead. A genuine handheld photo is still
            rejected either way.
          </p>
          <div style={{ marginTop: 10 }}>
            <label style={{ display: "inline-flex", alignItems: "center", gap: 10, cursor: "pointer" }}>
              <input type="checkbox" checked={scannedPdfsEnabled}
                     disabled={scannedPdfsBusy}
                     onChange={onToggleScannedPdfs} />
              <span>Allow scanned/photocopied PDFs for new (untrained) vendors</span>
            </label>
            {scannedPdfsMsg && (
              <div className={`alert ${scannedPdfsMsg.ok ? "alert-success" : "alert-danger"}`}
                   style={{ marginTop: 10 }}>
                {scannedPdfsMsg.text}
              </div>
            )}
          </div>
        </div>
      )}

      {history && (
        <Modal title="Folder Configuration History" onClose={() => setHistory(null)} width={640}>
          {history.length === 0 ? (
            <div className="empty">No changes recorded yet.</div>
          ) : (
            <div className="timeline">
              {history.map((ev) => (
                <div key={ev.Id} className="timeline-item">
                  <div className="timeline-dot" />
                  <div className="timeline-content">
                    <div className="timeline-header">
                      <span className="timeline-action">{ev.Action}</span>
                      <span className="timeline-time">{ev.EventDatetime}</span>
                    </div>
                    <div className="timeline-who">{ev.UserName || "Unknown"}</div>
                    {ev.Detail && <div className="timeline-detail">{ev.Detail}</div>}
                  </div>
                </div>
              ))}
            </div>
          )}
        </Modal>
      )}
    </div>
  );
}

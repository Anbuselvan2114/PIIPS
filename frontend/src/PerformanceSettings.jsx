import { useEffect, useRef, useState } from "react";
import { getPerformance, planPerformance, testPerformance, savePerformance } from "./api";
import { DataTable } from "./components";

// Performance Settings (Super Admin only): how many readers read PDFs at the
// same time, OCR threads per reader, and the RAM budget PIIPS may use.
// Each combination shows what it really gives on this server and what it
// risks; "Test speed" reads the same small set of processed PDFs with it and
// times it, so combinations can be compared before one is saved. Saved
// settings apply from the next run - no restart.

const num = (v) => (v === "" || v == null ? null : Number(v));
const auto = (v, unit = "") => (v == null ? "Automatic" : `${v}${unit}`);

export default function PerformanceSettings({ user }) {
  const [info, setInfo] = useState(null);
  const [readers, setReaders] = useState("");
  const [threads, setThreads] = useState("");
  const [memory, setMemory] = useState("");        // as typed, in `unit`
  const [unit, setUnit] = useState("gb");            // "gb" or "pct" (of this server's RAM)
  const [plan, setPlan] = useState(null);
  const [message, setMessage] = useState(null);
  const [busy, setBusy] = useState(false);
  const loaded = useRef(false);

  // The budget is always saved in GB; a percentage is turned into GB here.
  const memoryGb = () => {
    const v = num(memory);
    if (v == null) return null;
    if (unit === "pct") return info?.ram_total_gb ? Math.round(v / 100 * info.ram_total_gb * 10) / 10 : null;
    return v;
  };
  const payload = () => ({ user_id: user?.user_id, readers: num(readers), threads: num(threads), memory_gb: memoryGb() });

  const load = () => getPerformance(user?.user_id).then((r) => {
    setInfo(r);
    if (!loaded.current) {
      loaded.current = true;
      setReaders(r.saved.readers ?? ""); setThreads(r.saved.threads ?? ""); setMemory(r.saved.memory_gb ?? "");
    }
    return r;
  }).catch((e) => setMessage({ ok: false, text: e.message }));

  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Poll faster while a test is going.
  const testing = ["preparing", "loading", "reading"].includes(info?.test?.state);
  useEffect(() => {
    const t = setInterval(load, testing ? 1000 : 10000);
    return () => clearInterval(t);
  }, [testing]); // eslint-disable-line react-hooks/exhaustive-deps

  // What the combination gives / risks, as the values change.
  useEffect(() => {
    if (!loaded.current) return undefined;
    const t = setTimeout(() => planPerformance(payload()).then(setPlan).catch(() => {}), 250);
    return () => clearTimeout(t);
  }, [readers, threads, memory, unit, info?.saved]); // eslint-disable-line react-hooks/exhaustive-deps

  const onTest = async (fresh = false) => {
    setMessage(null);
    try { await testPerformance({ ...payload(), fresh_sample: fresh }); load(); }
    catch (e) { setMessage({ ok: false, text: e.message }); }
  };

  const onSave = async () => {
    setMessage(null); setBusy(true);
    try { const r = await savePerformance(payload()); setMessage({ ok: true, text: r.message }); load(); }
    catch (e) { setMessage({ ok: false, text: e.message }); }
    finally { setBusy(false); }
  };

  const use = (r) => {
    setReaders(r.readers); setThreads(r.threads); setUnit("gb"); setMemory(r.memory_auto ? "" : r.memory_budget_gb);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  if (!info) return <div className="page">{message ? <div className="alert alert-danger">{message.text}</div> : "Loading…"}</div>;

  const lim = info.limits;
  const results = info.results || [];
  const fastest = results.filter((r) => r.fair && !(r.warnings || []).length)
    .reduce((best, r) => (!best || r.seconds < best.seconds ? r : best), null);
  const t = info.test;

  const columns = [
    { key: "readers", label: "Readers" },
    { key: "threads", label: "Threads / reader" },
    { key: "memory_budget_gb", label: "RAM budget", render: (r) => `${r.memory_budget_gb} GB${r.memory_auto ? " (auto)" : ""}` },
    { key: "seconds", label: "Time", render: (r) => `${r.seconds} s` },
    { key: "files_per_min", label: "Files / min" },
    { key: "per_100_files_min", label: "100 files ≈", render: (r) => `${r.per_100_files_min} min` },
    { key: "peak_ram_gb", label: "Peak RAM", render: (r) => `${r.peak_ram_gb} GB` },
    { key: "min_free_ram_gb", label: "Lowest free RAM", render: (r) => (r.min_free_ram_gb != null ? `${r.min_free_ram_gb} GB` : "—") },
    { key: "cpu_avg", label: "CPU avg", render: (r) => (r.cpu_avg != null ? `${r.cpu_avg}%` : "—") },
    { key: "notes", label: "Result", sortable: false, render: (r) => {
      const bad = [...(r.warnings || []), ...(r.notes || [])];
      return (
        <span>
          {fastest && r.id === fastest.id && r.at === fastest.at && <span className="badge badge-success" style={{ marginRight: 6 }}>Fastest safe</span>}
          {bad.length ? <span style={{ color: "var(--danger, #dc2626)" }} title={bad.join("\n")}>⚠ {bad[0]}</span>
            : <span className="muted">OK</span>}
        </span>
      );
    } },
    { key: "_use", label: "", sortable: false, render: (r) => <button className="btn btn-subtle btn-sm" onClick={() => use(r)}>Use this</button> },
  ];

  return (
    <div className="page">
      {message && <div className={`alert ${message.ok ? "alert-success" : "alert-danger"}`}>{message.text}</div>}

      <div className="card">
        <h3>This machine</h3>
        <div style={{ display: "flex", gap: 28, flexWrap: "wrap" }}>
          <div><div className="muted">CPU cores</div><b>{info.cores}</b></div>
          <div><div className="muted">RAM</div><b>{info.ram_total_gb} GB</b></div>
          <div><div className="muted">RAM free now</div><b>{info.ram_free_gb} GB</b></div>
          <div><div className="muted">Saved</div>
            <b>{auto(info.saved.readers)} readers · {auto(info.saved.threads)} threads · {auto(info.saved.memory_gb, " GB")} RAM</b></div>
          <div><div className="muted">Saved settings run as</div>
            <b>{info.saved_plan.readers} × {info.saved_plan.threads} threads · {info.saved_plan.memory_budget_gb} GB budget</b></div>
          {plan && (
            <div><div className="muted">Your selection runs as</div>
              <b style={{ color: plan.warnings.length ? "var(--danger, #dc2626)" : "var(--success, #16a34a)" }}>
                {plan.readers} × {plan.threads} threads · peak {plan.peak_ram_gb} GB
              </b>
              {plan.readers < plan.asked_readers && <div className="muted" style={{ fontSize: 12 }}>{plan.asked_readers} asked - RAM budget allows {plan.readers}</div>}
            </div>
          )}
          <div><div className="muted">Readers running now</div>
            <b>{info.running_now ? `${info.running_now.readers} × ${info.running_now.threads} threads${info.running_now.in_use ? " (busy)" : ""}` : "None (closed when idle)"}</b></div>
        </div>
      </div>

      <div className="card">
        <h3>Try a combination</h3>
        <div className="perf-form">
          <div className="perf-field">
            <span className="perf-label">Readers (files read at once)</span>
            <select className="input" value={readers} onChange={(e) => setReaders(e.target.value)}>
              <option value="">Automatic</option>
              {Array.from({ length: lim.max_readers }, (_, i) => i + 1).map((n) => <option key={n} value={n}>{n}</option>)}
            </select>
            <span className="perf-hint">{plan && plan.readers < plan.asked_readers ? `RAM budget allows ${plan.readers}` : `1 to ${lim.max_readers}`}</span>
          </div>
          <div className="perf-field">
            <span className="perf-label">OCR threads per reader</span>
            <select className="input" value={threads} onChange={(e) => setThreads(e.target.value)}>
              <option value="">Automatic</option>
              {Array.from({ length: lim.max_threads }, (_, i) => i + 1).map((n) => <option key={n} value={n}>{n}</option>)}
            </select>
            <span className="perf-hint">{plan && threads === "" ? `Automatic = ${plan.threads}` : `1 to ${lim.max_threads}`}</span>
          </div>
          <div className="perf-field">
            <span className="perf-label">RAM budget</span>
            <div className="perf-ram">
              <input className="input" type="number" min={unit === "pct" ? 1 : lim.reader_gb} max={unit === "pct" ? 90 : undefined}
                     step={unit === "pct" ? 1 : 0.5} value={memory}
                     placeholder={`Automatic (${info.ram_total_gb ? (info.ram_total_gb * 0.3).toFixed(1) : "?"} GB)`}
                     onChange={(e) => setMemory(e.target.value)} />
              <select className="input" value={unit}
                      onChange={(e) => {
                        // Keep the same amount when switching unit.
                        const v = num(memory); const total = info.ram_total_gb;
                        if (v != null && total) {
                          setMemory(e.target.value === "pct" ? Math.round(v / total * 100) : Math.round(v / 100 * total * 10) / 10);
                        }
                        setUnit(e.target.value);
                      }}>
                <option value="gb">GB</option>
                <option value="pct">% of RAM</option>
              </select>
            </div>
            {(() => {
              const gb = memoryGb();
              if (gb == null) return <span className="perf-hint">2 GB per reader</span>;
              if (gb < lim.reader_gb) return <span className="perf-hint perf-bad">{gb} GB - below the {lim.reader_gb} GB minimum (one reader)</span>;
              return <span className="perf-hint">{unit === "pct" ? `= ${gb} GB of ${info.ram_total_gb} GB · ` : ""}room for {Math.floor(gb / lim.reader_gb)} reader{Math.floor(gb / lim.reader_gb) === 1 ? "" : "s"}</span>;
            })()}
          </div>
          <div className="perf-actions">
            <button className="btn btn-subtle" disabled={testing || info.run_going} onClick={() => onTest(false)}
                    title={info.run_going ? "A processing run is going - test when it has finished" : "Read the test files with this combination and time it"}>
              ⏱ Test speed
            </button>
            <button className="btn btn-primary" disabled={busy || (memoryGb() != null && memoryGb() < lim.reader_gb)} onClick={onSave}>
              {busy ? "Saving…" : "Save"}
            </button>
          </div>
        </div>

        {plan && (
          <div style={{ marginTop: 14 }}>
            <div>
              Will run <b>{plan.readers}</b> reader{plan.readers === 1 ? "" : "s"} × <b>{plan.threads}</b> thread{plan.threads === 1 ? "" : "s"}
              {" "}= {plan.threads_total} of {plan.cores} CPU cores · peak RAM about <b>{plan.peak_ram_gb} GB</b>
              {" "}of a {plan.memory_budget_gb} GB budget{plan.memory_auto ? " (automatic)" : ""}.
            </div>
            {plan.notes.map((n) => <div key={n} className="muted">ℹ {n}</div>)}
            {plan.warnings.map((w) => <div key={w} style={{ color: "var(--danger, #dc2626)" }}>⚠ {w}</div>)}
            {!plan.warnings.length && <div style={{ color: "var(--success, #16a34a)" }}>✓ Safe for this machine.</div>}
          </div>
        )}
        <p className="hint" style={{ marginBottom: 0 }}>
          Limits: at most {lim.max_readers} readers and {lim.max_threads} threads per reader; each reader needs up to {lim.reader_gb} GB.
          Saved settings apply from the next run - no restart. A run going now keeps its readers until it ends.
        </p>
      </div>

      <div className="card">
        <div className="card-title-row">
          <h3>Speed tests</h3><div style={{ flex: 1 }} />
          <button className="btn btn-subtle btn-sm" disabled={testing || info.run_going} onClick={() => onTest(true)}
                  title="Test with a different set of files">Test with new files</button>
        </div>
        {t && (
          <div className={`alert ${t.state === "failed" ? "alert-danger" : testing ? "" : "alert-success"}`}>
            {testing ? "⏳ " : ""}{t.readers} readers × {t.threads} threads: {t.message}
            {t.state === "reading" && t.total ? ` - ${t.done} of ${t.total} files` : ""}
          </div>
        )}
        <p className="muted" style={{ marginTop: 0 }}>
          Every test reads the same {info.sample.length || "few"} already-processed PDFs
          {info.sample.length ? ` (${info.sample.filter((s) => s.kind === "scanned").length} scanned, ${info.sample.filter((s) => s.kind === "original").length} original)` : ""}
          {" "}in its own readers, so times compare. Nothing is saved or moved. Starting the readers is not timed.
          Test when no run is going - the test uses the same CPU and memory as runs.
        </p>
        <DataTable columns={columns} rows={results.map((r, i) => ({ ...r, _key: `${r.at}-${r.id}-${i}` }))}
                   empty="No tests yet. Choose a combination and click Test speed." />
      </div>
    </div>
  );
}

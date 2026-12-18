import { useEffect, useState } from "react";
import {
  getSchedules, saveSchedule, setScheduleActive, deleteSchedule, runScheduleNow, getActiveTemplates,
} from "./api";
import { DataTable, confirmDialog } from "./components";

// Scheduler menu: timed background processing runs. Every user sees the
// schedules (read only); only Super Admin / Admin can add, change, switch,
// run or delete them. A schedule processes every user's files waiting in its
// templates; its progress fills the Scheduler menu button for everyone.

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const EMPTY = {
  id: null, name: "", kind: "daily", template_keys: [], times: ["13:00"],
  interval_minutes: 60, window_from: "", window_to: "", weekdays: [], active: true,
};

const when = (s) => {
  const days = s.weekdays?.length ? ` · ${s.weekdays.map((d) => DAYS[d]).join(", ")}` : " · every day";
  if (s.kind === "daily") return `Daily at ${s.times.join(", ")}${days}`;
  const every = s.interval_minutes % 60 === 0
    ? `${s.interval_minutes / 60} hour${s.interval_minutes === 60 ? "" : "s"}`
    : `${s.interval_minutes} minutes`;
  const win = s.window_from ? ` from ${s.window_from} to ${s.window_to}` : "";
  return `Every ${every}${win}${days}`;
};
const nice = (iso) => (iso ? iso.replace("T", " ") : "—");

export default function Scheduler({ user }) {
  const [items, setItems] = useState([]);
  const [templates, setTemplates] = useState([]);
  const [form, setForm] = useState(null);           // null = list only
  const [message, setMessage] = useState(null);
  const [busy, setBusy] = useState(false);
  const [canEdit, setCanEdit] = useState(false);   // Super Admin / Admin (from the server)

  const refresh = () =>
    getSchedules(user?.user_id)
      .then((r) => { setItems(r.schedules || []); setCanEdit(!!r.can_edit); })
      .catch((e) => setMessage({ ok: false, text: e.message }));

  useEffect(() => {
    refresh();
    getActiveTemplates().then((r) => setTemplates(r.templates || [])).catch(() => {});
    const t = setInterval(refresh, 15000);          // next/last run stay current
    return () => clearInterval(t);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const set = (patch) => setForm((f) => ({ ...f, ...patch }));
  const toggleIn = (list, value) => (list.includes(value) ? list.filter((v) => v !== value) : [...list, value]);

  const onSave = async () => {
    setMessage(null);
    setBusy(true);
    try {
      const body = { ...form, user_id: user?.user_id,
                     interval_minutes: form.kind === "interval" ? Number(form.interval_minutes) : null,
                     times: form.kind === "daily" ? form.times : [] };
      await saveSchedule(body);
      setMessage({ ok: true, text: `Schedule "${form.name}" saved.` });
      setForm(null);
      refresh();
    } catch (e) { setMessage({ ok: false, text: e.message }); }
    finally { setBusy(false); }
  };

  const act = async (fn, okText) => {
    setMessage(null);
    try { const r = await fn(); setMessage({ ok: true, text: r?.result || okText }); refresh(); }
    catch (e) { setMessage({ ok: false, text: e.message }); }
  };

  const columns = [
    { key: "name", label: "Schedule" },
    { key: "templates", label: "Templates",
      render: (s) => (s.template_keys.length ? s.template_keys.map((k) => k.replace(/\\/g, " / ")).join(", ") : "All templates") },
    { key: "when", label: "When", render: (s) => when(s) },
    { key: "next_run_at", label: "Next run", render: (s) => (s.active ? nice(s.next_run_at) : "Off") },
    { key: "last_run_at", label: "Last run", render: (s) => nice(s.last_run_at) },
    { key: "last_result", label: "Last result", render: (s) => s.last_result || "—" },
    { key: "created_by_name", label: "Created by" },
  ].concat(!canEdit ? [] : [
    { key: "_actions", label: "Actions", sortable: false, render: (s) => (
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                <button className="btn btn-subtle btn-sm" onClick={() => setForm({ ...EMPTY, ...s })}>Edit</button>
                <button className="btn btn-subtle btn-sm"
                        onClick={() => act(() => setScheduleActive(s.id, user?.user_id, !s.active),
                                           s.active ? "Schedule switched off." : "Schedule switched on.")}>
                  {s.active ? "Switch off" : "Switch on"}
                </button>
                <button className="btn btn-subtle btn-sm"
                        onClick={() => act(() => runScheduleNow(s.id, user?.user_id), "Started.")}>Run now</button>
                <button className="btn btn-danger btn-sm"
                        onClick={async () => {
                          if (await confirmDialog(`Delete the schedule "${s.name}"?`)) {
                            act(() => deleteSchedule(s.id, user?.user_id), "Schedule deleted.");
                          }
                        }}>Delete</button>
              </div>
            ) },
  ]);

  return (
    <div className="page">
      {message && <div className={`alert ${message.ok ? "alert-success" : "alert-danger"}`}>{message.text}</div>}

      {form && canEdit ? (
        <div className="card">
          <h3>{form.id ? "Edit schedule" : "New schedule"}</h3>
          <div className="form-grid" style={{ display: "grid", gap: 12, maxWidth: 720 }}>
            <label>Name
              <input className="input" value={form.name} onChange={(e) => set({ name: e.target.value })}
                     placeholder="e.g. Daily 1 PM" />
            </label>

            <div>
              <div style={{ marginBottom: 6 }}>Templates <span className="muted">(none ticked = all templates)</span></div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: "6px 16px", maxHeight: 150, overflowY: "auto" }}>
                {templates.map((k) => (
                  <label key={k} style={{ display: "flex", gap: 6, alignItems: "center" }}>
                    <input type="checkbox" checked={form.template_keys.includes(k)}
                           onChange={() => set({ template_keys: toggleIn(form.template_keys, k) })} />
                    {k.replace(/\\/g, " / ")}
                  </label>
                ))}
              </div>
            </div>

            <div style={{ display: "flex", gap: 16 }}>
              <label style={{ display: "flex", gap: 6, alignItems: "center" }}>
                <input type="radio" checked={form.kind === "daily"} onChange={() => set({ kind: "daily" })} />
                At set times every day
              </label>
              <label style={{ display: "flex", gap: 6, alignItems: "center" }}>
                <input type="radio" checked={form.kind === "interval"} onChange={() => set({ kind: "interval" })} />
                Repeat every …
              </label>
            </div>

            {form.kind === "daily" ? (
              <div>
                <div style={{ marginBottom: 6 }}>Times of day</div>
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                  {form.times.map((t, i) => (
                    <span key={i} style={{ display: "inline-flex", gap: 4, alignItems: "center" }}>
                      <input className="input" type="time" value={t} style={{ width: 120 }}
                             onChange={(e) => set({ times: form.times.map((x, j) => (j === i ? e.target.value : x)) })} />
                      {form.times.length > 1 && (
                        <button className="btn btn-subtle btn-sm" title="Remove this time"
                                onClick={() => set({ times: form.times.filter((_, j) => j !== i) })}>✕</button>
                      )}
                    </span>
                  ))}
                  <button className="btn btn-subtle btn-sm" onClick={() => set({ times: [...form.times, "18:00"] })}>
                    + Add time
                  </button>
                </div>
              </div>
            ) : (
              <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "end" }}>
                <label>Every
                  <select className="input" value={form.interval_minutes}
                          onChange={(e) => set({ interval_minutes: Number(e.target.value) })}>
                    {[15, 30, 45, 60, 120, 180, 240, 360, 480, 720].map((m) => (
                      <option key={m} value={m}>{m < 60 ? `${m} minutes` : `${m / 60} hour${m === 60 ? "" : "s"}`}</option>
                    ))}
                  </select>
                </label>
                <label>From <span className="muted">(optional)</span>
                  <input className="input" type="time" value={form.window_from} style={{ width: 120 }}
                         onChange={(e) => set({ window_from: e.target.value })} />
                </label>
                <label>To
                  <input className="input" type="time" value={form.window_to} style={{ width: 120 }}
                         onChange={(e) => set({ window_to: e.target.value })} />
                </label>
              </div>
            )}

            <div>
              <div style={{ marginBottom: 6 }}>Days <span className="muted">(none ticked = every day)</span></div>
              <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
                {DAYS.map((d, i) => (
                  <label key={d} style={{ display: "flex", gap: 4, alignItems: "center" }}>
                    <input type="checkbox" checked={form.weekdays.includes(i)}
                           onChange={() => set({ weekdays: toggleIn(form.weekdays, i).sort() })} />
                    {d}
                  </label>
                ))}
              </div>
            </div>

            <label style={{ display: "flex", gap: 6, alignItems: "center" }}>
              <input type="checkbox" checked={form.active} onChange={(e) => set({ active: e.target.checked })} />
              Switched on
            </label>

            <div style={{ display: "flex", gap: 8 }}>
              <button className="btn btn-primary" disabled={busy} onClick={onSave}>{busy ? "Saving…" : "Save schedule"}</button>
              <button className="btn btn-subtle" disabled={busy} onClick={() => setForm(null)}>Cancel</button>
            </div>
          </div>
        </div>
      ) : (
        <div className="card">
          <div className="card-title-row">
            <h3>Schedules</h3><div style={{ flex: 1 }} />
            {canEdit
              ? <button className="btn btn-primary btn-sm" onClick={() => setForm({ ...EMPTY })}>+ New schedule</button>
              : <span className="badge">View only</span>}
          </div>
          <p className="muted" style={{ marginTop: 0 }}>
            A schedule processes every user's files waiting in its templates, in the background. While it runs,
            the Scheduler menu button fills like a progress bar. Only Super Admin and Admin can add, change or
            delete schedules. A time missed while PIIPS was stopped is run once when it starts again.
          </p>
          <DataTable
            columns={columns}
            rows={items.map((x) => ({ ...x, _key: x.id }))}
            searchKeys={["name", "created_by_name", "last_result"]}
            empty={canEdit ? "No schedules yet. Click + New schedule." : "No schedules yet."}
            rowStyle={(s) => (s.active ? undefined : { opacity: 0.55 })}
          />
        </div>
      )}
    </div>
  );
}

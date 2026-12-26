import { useEffect, useState } from "react";
import { getTemplates, saveTemplate, deleteTemplate, activateTemplate, getTemplateHistory } from "./api";
import { DataTable, confirmDialog, Modal } from "./components";

export default function Template({ user }) {
  const [data, setData] = useState(null);
  const [view, setView] = useState("list");
  const [editKey, setEditKey] = useState(null);
  const [error, setError] = useState(null);
  const [actionError, setActionError] = useState(null);
  const [history, setHistory] = useState(null);   // {key, events} | null
  const [historyLoading, setHistoryLoading] = useState(null);   // template key currently loading

  const refresh = () => getTemplates().then(setData).catch((e) => setError(e.message));
  useEffect(() => { refresh(); }, []);

  if (error) return <div className="page"><div className="alert alert-danger">{error}</div></div>;
  if (!data) return <div className="page"><div className="card">Loading…</div></div>;

  if (view === "edit") {
    return <TemplateEdit data={data} sources={data.sources || {}} editKey={editKey} user={user}
             onBack={() => { setView("list"); refresh(); }} />;
  }

  const templates = data.templates || {};
  const keys = Object.keys(templates);

  const onToggleActive = async (key, isActive, e) => {
    e.stopPropagation();
    setActionError(null);
    const action = isActive ? "Deactivate" : "Activate";
    if (!(await confirmDialog(`${action} template "${key}"?`,
          { confirmLabel: action, danger: isActive }))) return;
    try {
      if (isActive) await deleteTemplate(key, user?.user_id);
      else await activateTemplate(key, user?.user_id);
      refresh();
    } catch (e2) {
      setActionError(e2.message);
    }
  };

  const openHistory = async (key) => {
    setHistoryLoading(key);
    setActionError(null);
    try {
      const r = await getTemplateHistory(key);
      setHistory({ key, events: r.events || [] });
    } catch (e2) {
      setActionError(e2.message);
    } finally {
      setHistoryLoading(null);
    }
  };

  return (
    <div className="page">
      <div className="card">
        <div className="card-title-row">
          <button className="btn btn-primary" onClick={() => { setEditKey(null); setView("edit"); }}>✚ New Template</button>
          <h3 style={{ margin: 0 }}>Templates</h3>
        </div>
        {actionError && <div className="alert alert-danger" style={{ whiteSpace: "pre-line" }}>{actionError}</div>}
        <DataTable
          rows={keys.map((key) => {
            const t = templates[key];
            const count = ["Purchase Header", "Purchase Line", "Reservation Entry"]
              .reduce((n, s) => n + Object.keys(t[s] || {}).length, 0);
            const isActive = t.IsActive !== false;
            return { _key: key, template: key, entity: key.split("\\")[0],
                     invoiceType: key.split("\\")[1],
                     po: t.PO_Number_Format || "", statics: count, isActive,
                     allowScanned: !!t.AllowScannedPdfs, gstUnregistered: !!t.GstUnregistered };
          })}
          searchKeys={["template", "entity", "invoiceType", "po"]} empty="No templates yet."
          defaultSortKey="invoiceType"
          groupBy={(row) => row.invoiceType}
          renderGroupHeader={(invoiceType) => <strong>{invoiceType}</strong>}
          hidePaging
          columns={[
            { key: "template", label: "Template",
              render: (r) => <button className="btn-link mono" style={{ fontWeight: 600 }}
                                     onClick={() => { setEditKey(r.template); setView("edit"); }}>{r.template}</button> },
            { key: "entity", label: "Entity" },
            { key: "invoiceType", label: "Invoice Type" },
            { key: "po", label: "PO Number Format" },
            { key: "statics", label: "Static values" },
            { key: "gstUnregistered", label: "GST",
              render: (r) => <span style={{ fontWeight: 600, color: r.gstUnregistered ? "var(--warning, #b45309)" : "var(--muted)" }}>
                                {r.gstUnregistered ? "Unregistered" : "Registered"}
                              </span> },
            { key: "allowScanned", label: "Scanned/Photocopied",
              render: (r) => <span style={{ fontWeight: 600, color: r.allowScanned ? "var(--success)" : "var(--muted)" }}>
                                {r.allowScanned ? "Allowed" : "Not allowed"}
                              </span> },
            { key: "isActive", label: "Status",
              render: (r) => <span style={{ fontWeight: 600, color: r.isActive ? "var(--success)" : "var(--danger)" }}>
                                {r.isActive ? "Active" : "Inactive"}
                              </span> },
            { key: "_action", label: "", sortable: false,
              render: (r) => <button className={`btn btn-sm ${r.isActive ? "btn-danger" : "btn-primary"}`}
                                     onClick={(e) => onToggleActive(r.template, r.isActive, e)}>
                                {r.isActive ? "Deactivate" : "Activate"}
                              </button> },
            { key: "_history", label: "", sortable: false,
              render: (r) => <button className="btn btn-subtle btn-sm" disabled={historyLoading === r.template}
                                     onClick={(e) => { e.stopPropagation(); openHistory(r.template); }}>
                                {historyLoading === r.template ? "Loading…" : "History"}
                              </button> },
          ]} />
      </div>

      {history && (
        <Modal title={`History — ${history.key}`} onClose={() => setHistory(null)} width={600}>
          {history.events.length === 0 ? (
            <div className="empty">No activate/deactivate history recorded for this template yet.</div>
          ) : (
            <div className="timeline">
              {history.events.map((ev) => (
                <div key={ev.Id} className="timeline-item">
                  <div className="timeline-dot" />
                  <div className="timeline-content">
                    <div className="timeline-header">
                      <span className="timeline-action">{ev.Action || "Unknown"}</span>
                      <span className="timeline-time">{ev.EventDatetime || "Unknown"}</span>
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

function TemplateEdit({ data, sources, editKey, user, onBack }) {
  const { entities, invoice_types: invoiceTypes, sheets, columns, mapping, templates } = data;
  const existing = editKey ? templates[editKey] : null;

  const [entity, setEntity] = useState(editKey ? editKey.split("\\")[0] : entities[0] || "");
  const [invoiceType, setInvoiceType] = useState(editKey ? editKey.split("\\")[1] : (invoiceTypes || [])[0] || "");
  // An unregistered vendor template is saved under the UnRegistered level
  // (PT\\SERVICE\\UnRegistered\\Outlocation); the name box shows only the
  // plain name and the tick below says which level it lives under.
  const [gstUnregistered, setGstUnregistered] = useState(!!existing?.GstUnregistered);
  const [name, setName] = useState(() => {
    if (!editKey) return "";
    const plain = editKey.split("\\").slice(2).join("\\");
    return existing?.GstUnregistered ? plain.replace(/^unregistered[\\/]+/i, "") : plain;
  });
  const fullKey = `${entity}\\${invoiceType}\\${gstUnregistered ? "UnRegistered\\" : ""}${name.trim()}`;
  const [poFormat, setPoFormat] = useState(existing?.PO_Number_Format || "");
  // Default when creating a new template, every invoice type: unchecked.
  // A Super Admin can still turn it on per template - this is just the
  // starting point, not a lock.
  const defaultAllowScanned = () => false;
  const [allowScannedPdfs, setAllowScannedPdfs] = useState(
    editKey ? !!existing?.AllowScannedPdfs : defaultAllowScanned(invoiceType)
  );
  const [values, setValues] = useState(() => {
    const v = {}; (sheets || []).forEach((s) => (v[s] = { ...(existing?.[s] || {}) })); return v;
  });
  // Columns with no saved value (source "None") the user has explicitly
  // opted to configure this session via the dropdown below - kept visible
  // even while still blank, unlike every other "None" column which stays
  // hidden until picked.
  const [addedFields, setAddedFields] = useState({});
  const [pendingField, setPendingField] = useState({});
  const [message, setMessage] = useState(null);
  // The key this row is CURRENTLY saved under - starts at editKey, but
  // updates after a successful rename so a second Save (without leaving
  // this screen first) renames again in place instead of looking up a
  // key that no longer exists and creating a duplicate row.
  const [currentKey, setCurrentKey] = useState(editKey || null);
  const [saving, setSaving] = useState(false);

  // Purchase Line "No." is globally mapped to Service First (PART's own
  // Nav Item lookup), so the ordinary "already mapped -> not template-
  // editable" rule below would hide it for SERVICE too - but SERVICE
  // never calls Service First at all, so its own "No." is a template
  // field instead (see excel_export._SERVICE_TEMPLATE_FIELDS / the
  // backend override that actually uses this value at export time). This
  // is the one deliberate carve-out; PART's own "No." stays exactly as
  // hidden/Service-First-sourced as it always was.
  const isServiceNo = (sheet, col) => invoiceType === "SERVICE" && sheet === "Purchase Line" && col === "No.";
  // "Location GST Reg. No." is this one receiving location's own fixed
  // GST registration number - it never changes from one vendor's bill to
  // the next, so it's configured once here same as any other Template
  // static value, but it's read PDF-first at export time (see
  // excel_export._link_override): a vendor that DOES print this
  // consumer/buyer's GSTIN still wins, this static value only fills the
  // gap when a particular bill states none at all (e.g. a GST-
  // unregistered recipient, or a layout that just never prints it).
  const isLocationGstReg = (sheet, col) => sheet === "Purchase Header" && col === "Location GST Reg. No.";
  // Purchase Line "Description" is normally PDF-read (per-line, varies by
  // invoice) so the ordinary "already mapped -> not template-editable" rule
  // hides it - but a vendor whose own printed description is noise-filled
  // can have it deliberately overridden here with one clean static value
  // instead. When set, the invoice's real extracted description isn't
  // discarded - it's diverted into "Narration" instead (see
  // excel_export._description_override). Leave this field unconfigured
  // (the ordinary case) and nothing changes: Description stays PDF-read,
  // Narration stays blank, exactly as before.
  const isDescriptionOverride = (sheet, col) => sheet === "Purchase Line" && col === "Description";
  const unmapped = (sheet) => (columns[sheet] || []).filter((c) =>
    isServiceNo(sheet, c) || isLocationGstReg(sheet, c) || isDescriptionOverride(sheet, c)
    || !(mapping[sheet] && mapping[sheet][c]));
  const setVal = (sheet, col, val) => setValues((v) => ({ ...v, [sheet]: { ...v[sheet], [col]: val } }));
  const sourceOf = (sheet, col) => {
    const base = (isServiceNo(sheet, col) || isLocationGstReg(sheet, col) || isDescriptionOverride(sheet, col))
      ? "Template" : ((sources[sheet] || {})[col] || "Template");
    const hasStatic = Boolean((values[sheet] || {})[col]);
    return base === "Template" && !hasStatic ? "None" : base;
  };
  const addField = (sheet) => {
    const col = pendingField[sheet];
    if (!col) return;
    setAddedFields((a) => ({ ...a, [sheet]: [...(a[sheet] || []), col] }));
    setPendingField((p) => ({ ...p, [sheet]: "" }));
  };
  // Clears this column's static value (so Save drops it, deactivating the
  // row server-side - see usp_SaveTemplate's "NOT MATCHED BY SOURCE" merge
  // branch) and un-adds it, so the row disappears from the list via an
  // explicit action instead of vanishing the instant its text field is
  // typed down to empty.
  const removeField = (sheet, col) => {
    setValues((v) => {
      const next = { ...v, [sheet]: { ...(v[sheet] || {}) } };
      delete next[sheet][col];
      return next;
    });
    setAddedFields((a) => ({ ...a, [sheet]: (a[sheet] || []).filter((c) => c !== col) }));
  };

  const isSuperAdmin = ["super admin", "developer"].includes((user?.user_type || "").toLowerCase());
  const onInvoiceTypeChange = (it) => {
    setInvoiceType(it);
    if (!editKey) setAllowScannedPdfs(defaultAllowScanned(it));
  };

  const onSave = async () => {
    if (saving) return;                 // ignore a second click while the save is in flight
    setSaving(true);
    setMessage(null);
    const staticObj = {};
    (sheets || []).forEach((s) => {
      staticObj[s] = {};
      unmapped(s).forEach((c) => { const val = (values[s] || {})[c]; if (val) staticObj[s][c] = val; });
    });
    try {
      const r = await saveTemplate({
        entity, invoice_type: invoiceType, name, po_format: poFormat, static: staticObj,
        user_id: user?.user_id, original_key: currentKey || undefined,
        allow_scanned_pdfs: allowScannedPdfs,
        gst_unregistered: gstUnregistered,
      });
      setMessage({ ok: true, text: currentKey && currentKey !== r.key ? `Renamed to "${r.key}".` : `Saved "${r.key}".` });
      setCurrentKey(r.key);
      // On success, go back to the Templates list (it refreshes there, so the
      // new/updated template shows up). Short pause so the "Saved" message is
      // seen first. Button stays disabled until we leave.
      setTimeout(() => onBack(), 800);
    } catch (e) {
      setMessage({ ok: false, text: e.message });
      setSaving(false);
    }
  };

  return (
    <div className="page">
      <div className="card">
        <div className="card-title-row">
          <button className="btn btn-subtle" onClick={onBack}>← Back</button>
          <h3 style={{ margin: 0 }}>{editKey ? `Edit: ${currentKey}` : "New Template"}</h3>
        </div>

        <div className="row">
          <div className="field" style={{ flex: "0 0 120px" }}>
            <label className="label">Entity</label>
            <select value={entity} disabled={!!editKey} onChange={(e) => setEntity(e.target.value)}>
              {entities.map((en) => <option key={en} value={en}>{en}</option>)}
            </select>
          </div>
          <div className="field" style={{ flex: "0 0 140px" }}>
            <label className="label">Invoice Type</label>
            <select value={invoiceType} disabled={!!editKey} onChange={(e) => onInvoiceTypeChange(e.target.value)}>
              {(invoiceTypes || []).map((it) => <option key={it} value={it}>{it}</option>)}
            </select>
          </div>
          <div className="field">
            <label className="label">Template name</label>
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Services_Chennai  or  trichy/service" />
          </div>
          <div className="field">
            <label className="label">PO Number Format</label>
            <input value={poFormat} onChange={(e) => setPoFormat(e.target.value)} placeholder="PO-2627-" />
          </div>
        </div>
        <div className="field" style={{ marginTop: 10 }}>
          <label style={{ display: "inline-flex", alignItems: "center", gap: 10, cursor: "pointer" }}>
            <input type="checkbox" checked={gstUnregistered}
                   onChange={(e) => setGstUnregistered(e.target.checked)} />
            <span>GST Unregistered vendor template</span>
          </label>
          <p className="hint" style={{ marginTop: 4 }}>
            Tick for vendors with no GST number. The template is kept under its own
            UnRegistered level, apart from the GST-registered templates.
            Template path: <b className="mono">{fullKey}</b>
          </p>
        </div>
        {isSuperAdmin && (
          <div className="field" style={{ marginTop: 10 }}>
            <label style={{ display: "inline-flex", alignItems: "center", gap: 10, cursor: "pointer" }}>
              <input type="checkbox" checked={allowScannedPdfs}
                     onChange={(e) => setAllowScannedPdfs(e.target.checked)} />
              <span>Allow scanned/photocopied PDFs for this template</span>
            </label>
            <p className="hint" style={{ marginTop: 4 }}>
              By default a scanned/photocopied invoice (no embedded text layer) under this
              template is rejected as unsupported rather than OCR-read. Turning this on lets
              one be OCR-extracted instead — safe here since this template's layout is already
              trained, so it'll simply match (or fail to match) the same trained format as any
              other invoice. A genuine handheld photo is still rejected either way.
            </p>
          </div>
        )}
        <p className="hint">Enter static values for columns <b>not mapped</b> in Field Mapping. Mapped columns are filled from the invoice JSON and hidden here.</p>
      </div>

      {(sheets || [])
        // SERVICE/EXPENSES never call Service First at all, so Reservation
        // Entry has no real data source for either - every field in it
        // would only ever be a meaningless static placeholder (Positive,
        // Reservation Status, Qty. to Handle (Base), ...), never anything
        // an actual invoice needs. Hidden entirely for these two types;
        // PART still configures it exactly as before.
        .filter((sheet) => !(sheet === "Reservation Entry" && ["SERVICE", "EXPENSES"].includes(invoiceType)))
        .map((sheet) => {
        const added = addedFields[sheet] || [];
        // On load, only columns that already have a saved value (source
        // "Template") - blank/"None" columns stay hidden unless explicitly
        // added below. Service First / PDF / System-computed columns are
        // never shown at all, since a static value here can't affect them.
        const rows = unmapped(sheet)
          .filter((col) => sourceOf(sheet, col) === "Template" || added.includes(col))
          .map((col) => ({ _key: col, column: col, source: sourceOf(sheet, col) }));

        // Candidates for the dropdown: blank, not-yet-added "None" columns.
        // Purchase Line's "Description"/"Narration" are mutually exclusive -
        // Narration only ever holds the invoice's own real description as
        // an automatic side effect of overriding Description with a static
        // value (see excel_export._description_override), so once either
        // one is configured the other is hidden rather than offered as a
        // second, independently-set static field.
        const configuredCols = rows.map((r) => r.column);
        const descNarrationPair = ["Description", "Narration"];
        const noneOptions = unmapped(sheet).filter((col) => {
          if (sourceOf(sheet, col) !== "None" || added.includes(col)) return false;
          if (sheet === "Purchase Line" && descNarrationPair.includes(col)) {
            const other = col === "Description" ? "Narration" : "Description";
            if (configuredCols.includes(other)) return false;
          }
          return true;
        });

        const addControls = (
          <>
            <select style={{ width: "auto", minWidth: 220 }}
                    value={pendingField[sheet] || ""}
                    onChange={(e) => setPendingField((p) => ({ ...p, [sheet]: e.target.value }))}>
              <option value="">Add a field…</option>
              {noneOptions.map((col) => <option key={col} value={col}>{col}</option>)}
            </select>
            <button className="btn btn-subtle btn-sm" onClick={() => addField(sheet)}
                    disabled={!pendingField[sheet]}>+ Add</button>
          </>
        );

        return (
          <div className="card" key={sheet}>
            <h3>{sheet} <span className="muted" style={{ fontWeight: 400, fontSize: 13 }}>({rows.length} configured)</span></h3>

            <DataTable
              rows={rows}
              actions={addControls}
              searchKeys={["column"]} empty="No configured static-value columns for this sheet yet — add one above."
              columns={[
                { key: "column", label: "Column" },
                { key: "source", label: "Source" },
                { key: "value", label: "Static value", sortable: false,
                  render: (r) => (
                    <input value={(values[sheet] || {})[r.column] || ""}
                           onChange={(e) => setVal(sheet, r.column, e.target.value)}
                           placeholder="static value" />
                  ) },
                { key: "remove", label: "", sortable: false,
                  render: (r) => (
                    <button className="btn btn-subtle btn-sm"
                            onClick={() => removeField(sheet, r.column)}>Remove</button>
                  ) },
              ]} />
          </div>
        );
      })}

      <div className="card">
        <button className="btn btn-primary" onClick={onSave} disabled={saving || !entity || !invoiceType || !name.trim()}>{saving ? "Saving…" : "Save Template"}</button>
        {message && <span style={{ marginLeft: 14, fontWeight: 600, color: message.ok ? "var(--success)" : "var(--danger)" }}>{message.text}</span>}
      </div>
    </div>
  );
}

import { useEffect, useMemo, useState } from "react";
import { getUsers, createUser, setUserActive, adminResetPassword, adminChangeUserType, adminUpdateUser,
         getUserLoginHistory } from "./api";
import { DataTable, confirmDialog, PasswordInput, Modal } from "./components";

// Fields stacked vertically instead of the shared ".row"'s default
// side-by-side layout — scoped here so other pages that reuse ".row"
// (DatabaseConfig, ApiConfiguration, ...) keep their own layout.
const stackStyle = { flexDirection: "column", alignItems: "stretch", maxWidth: 420, gap: 14 };

export default function UserManagement({ user }) {
  const [users, setUsers] = useState([]);
  const [types, setTypes] = useState([]);
  const [form, setForm] = useState({ username: "", full_name: "", email: "", user_type_id: "", password: "" });
  const [message, setMessage] = useState(null);
  const [loading, setLoading] = useState(true);
  const [typeEdits, setTypeEdits] = useState({});   // user_id -> pending selected type id
  const [typeBusyId, setTypeBusyId] = useState(null);
  const [history, setHistory] = useState(null);   // {username, events} | null
  const [historyLoading, setHistoryLoading] = useState(null);   // user id currently loading

  const [edit, setEdit] = useState(null);   // the user being edited + form values | null
  const [editError, setEditError] = useState(null);
  const [editBusy, setEditBusy] = useState(false);

  const isSuperAdmin = ["super admin", "developer"].includes((user?.user_type || "").toLowerCase());

  // A Viewer account is set up directly by a Super Admin with a chosen
  // password (no email, no auto-generated temp password - see app.py's
  // api_create_user) instead of the normal emailed-temp-password flow
  // every other type uses, so the form below swaps Email for Password
  // when this type is selected.
  const isViewerType = (types.find((t) => String(t.id) === String(form.user_type_id))?.name || "")
    .trim().toLowerCase() === "viewer";

  const refresh = () =>
    getUsers()
      .then((r) => {
        setUsers(r.users || []); setTypes(r.user_types || []);
        setForm((f) => ({ ...f, user_type_id: f.user_type_id || (r.user_types?.[0]?.id ?? "") }));
      })
      .catch((e) => setMessage({ ok: false, text: e.message }))
      .finally(() => setLoading(false));

  useEffect(() => { refresh(); }, []);

  const emailNote = (r) =>
    r.email_sent === false
      ? ` (could not send the notification email: ${r.email_error})`
      : "";

  const onCreate = async () => {
    setMessage(null);
    try {
      const r = await createUser(
        form.username.trim(), form.email.trim(), Number(form.user_type_id), user?.user_id,
        isViewerType ? form.password : undefined,
        form.full_name.trim() || undefined,
      );
      const text = isViewerType
        ? `User "${form.username.trim()}" created with the password you set.`
        : `User "${form.username.trim()}" created. Their initial password is their Employee Code - they must change it at first login.${emailNote(r)}`;
      setMessage({ ok: true, text });
      setForm({ username: "", full_name: "", email: "", user_type_id: types[0]?.id ?? "", password: "" });
      refresh();
    } catch (e) { setMessage({ ok: false, text: e.message }); }
  };

  const toggle = async (u) => {
    const action = u.IsActive ? "inactivate" : "give access to";
    const ok = await confirmDialog(`Are you sure you want to ${action} "${u.UserName}"?`, {
      confirmLabel: u.IsActive ? "Inactivate" : "Give access", danger: u.IsActive,
    });
    if (!ok) return;
    try {
      const r = await setUserActive(u.UserId, !u.IsActive, user?.user_id);
      setMessage({ ok: true, text: `"${u.UserName}" ${u.IsActive ? "deactivated" : "activated"}.${emailNote(r)}` });
      refresh();
    } catch (e) { setMessage({ ok: false, text: e.message }); }
  };

  const resetPw = async (u) => {
    const ok = await confirmDialog(`Reset "${u.UserName}" to the initial password (their Employee Code)? They must change it at next login.`, {
      confirmLabel: "Reset password",
    });
    if (!ok) return;
    try {
      const r = await adminResetPassword(user?.user_id, u.UserId);
      setMessage({ ok: true, text: `"${u.UserName}" reset - the password is now their Employee Code; they must change it at next login.${emailNote(r)}` });
    } catch (e) { setMessage({ ok: false, text: e.message }); }
  };

  // Super Admin may target anyone, including themselves. An Admin may
  // target only a plain User/Accounts account - never themselves, another
  // Admin, or a Super Admin. Mirrors the backend's own check in
  // /api/users/reset-password (which is the real enforcement).
  const canAssignFor = (u) => {
    if (isSuperAdmin) return true;
    const role = (u.UserTypeName || "").toLowerCase();
    return u.UserId !== user?.user_id && role !== "admin" && role !== "super admin";
  };

  // Same rule as canAssignFor, applied to the role being ASSIGNED rather
  // than who it's assigned to: an Admin may only hand out the plain
  // User/Accounts role - never promote someone to Admin/Super Admin.
  // Mirrors /api/users/change-type's own check (the real enforcement).
  const assignableTypes = isSuperAdmin
    ? types
    : types.filter((t) => ["user", "accounts"].includes((t.name || "").toLowerCase()));

  const saveType = async (u) => {
    const newTypeId = Number(typeEdits[u.UserId]);
    if (!newTypeId || newTypeId === u.UserTypeID) return;
    setTypeBusyId(u.UserId);
    try {
      const r = await adminChangeUserType(user?.user_id, u.UserId, newTypeId);
      setMessage({ ok: true, text: `"${u.UserName}" is now ${r.user_type_name}.` });
      setTypeEdits((s) => { const n = { ...s }; delete n[u.UserId]; return n; });
      refresh();
    } catch (e) { setMessage({ ok: false, text: e.message }); }
    finally { setTypeBusyId(null); }
  };

  const openEdit = (u) => {
    setEditError(null);
    setEdit({ u, full_name: u.FullName || "", email: u.Email || "", user_type_id: u.UserTypeID, new_password: "" });
  };

  const typeName = (id) => (types.find((t) => String(t.id) === String(id))?.name || "").trim().toLowerCase();

  const saveEdit = async () => {
    setEditError(null);
    setEditBusy(true);
    try {
      const r = await adminUpdateUser(user?.user_id, edit.u.UserId, {
        full_name: edit.full_name.trim(), email: edit.email.trim(),
        user_type_id: Number(edit.user_type_id), new_password: edit.new_password,
      });
      setMessage({ ok: true, text: `"${edit.u.UserName}" updated.${edit.new_password ? " The password was changed." : ""}${emailNote(r)}` });
      setTypeEdits((s) => { const n = { ...s }; delete n[edit.u.UserId]; return n; });
      setEdit(null);
      refresh();
    } catch (e) { setEditError(e.message); }
    finally { setEditBusy(false); }
  };

  const openHistory = async (u) => {
    setHistoryLoading(u.UserId);
    try {
      const r = await getUserLoginHistory(u.UserId, user?.user_id);
      setHistory({ username: u.FullName || u.UserName, events: r.events || [] });
    } catch (e) { setMessage({ ok: false, text: e.message }); }
    finally { setHistoryLoading(null); }
  };

  if (loading) return <div className="page"><div className="card">Loading…</div></div>;

  return (
    <div className="page">
      <div className="card">
        <h3>Add user</h3>
        <p className="hint">
          {isViewerType
            ? "A Viewer account is read-only, so it's set up directly here with a password of your choosing instead of an emailed temporary one — no email address is needed."
            : "The initial password is the same as the Employee Code. The user is required to set their own password the first time they log in."}
        </p>
        <div className="row" style={stackStyle}>
          <div className="field">
            <label className="label">Employee Code</label>
            <div className="input-group">
              <span className="ico">👤</span>
              <input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} placeholder="Employee code" />
            </div>
          </div>
          <div className="field">
            <label className="label">Employee Name <span className="hint">(optional)</span></label>
            <div className="input-group">
              <span className="ico">🪪</span>
              <input value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} placeholder="Employee name" />
            </div>
          </div>
          <div className="field">
            <label className="label">User Type</label>
            <select value={form.user_type_id} onChange={(e) => setForm({ ...form, user_type_id: e.target.value, password: "" })}>
              {types.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
            </select>
          </div>
          {isViewerType ? (
            <div className="field">
              <label className="label">Password</label>
              <PasswordInput value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} placeholder="Password" />
            </div>
          ) : (
            <div className="field">
              <label className="label">Email</label>
              <div className="input-group">
                <span className="ico">✉</span>
                <input type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} placeholder="name@precisionit.co.in" />
              </div>
            </div>
          )}
          <button className="btn btn-primary" onClick={onCreate}
                  disabled={!form.username.trim() || (isViewerType ? !form.password : !form.email.trim())}
                  style={{ alignSelf: "flex-start" }}>✚ Create user</button>
        </div>
        {message && <div className={`alert ${message.ok ? "alert-success" : "alert-danger"}`}>{message.text}</div>}
      </div>

      <div className="card">
        <h3>Users ({users.length})</h3>
        <DataTable
          rows={users.map((u) => ({
            _key: u.UserId, user: u.UserName, fullName: u.FullName || "—", type: u.UserTypeName || u.UserTypeID,
            email: u.Email || "—",
            password: u.InitialPasswordIsUserName ? u.UserName : "",
            active: u.IsActive ? "Active" : "Inactive", created: u.CreatedDatetime || "—", _u: u,
          }))}
          searchKeys={["user", "fullName", "type", "email", "active", "created"]}
          empty="No users yet."
          columns={[
            { key: "user", label: "Employee Code" },
            { key: "fullName", label: "Employee Name" },
            { key: "email", label: "Email" },
            { key: "password", label: "Password", sortable: false,
              render: (r) => r._u.MustChangePassword && !r._u.InitialPasswordIsUserName
                ? <span className="hint" title="Passwords are stored one-way encrypted and can't be shown; the user must change this one at next login">
                    set by admin (change pending)
                  </span>
                : r._u.MustChangePassword
                ? <span title="First login pending - the initial password is the Employee Code, and must be changed at first login">
                    <code>{r._u.UserName}</code> <span className="hint">(initial - change pending)</span>
                  </span>
                : <span className="hint" title="Passwords are stored one-way encrypted; the user chose this one">set by the user</span> },
            { key: "type", label: "Type", sortable: false,
              render: (r) => {
                if (!canAssignFor(r._u)) return r.type;
                const pending = typeEdits[r._u.UserId];
                const changed = pending !== undefined && Number(pending) !== r._u.UserTypeID;
                return (
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <select value={pending ?? r._u.UserTypeID}
                            onChange={(e) => setTypeEdits((s) => ({ ...s, [r._u.UserId]: e.target.value }))}>
                      {assignableTypes.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                    </select>
                    {changed && (
                      <button className="btn btn-sm btn-primary" disabled={typeBusyId === r._u.UserId}
                              onClick={() => saveType(r._u)}>
                        {typeBusyId === r._u.UserId ? "Saving…" : "Save"}
                      </button>
                    )}
                  </div>
                );
              } },
            { key: "active", label: "Status",
              render: (r) => <span className={`badge ${r._u.IsActive ? "badge-success" : "badge-danger"}`}>{r.active}</span> },
            { key: "created", label: "Created" },
            { key: "_action", label: "Action", sortable: false,
              render: (r) => {
                // Deactivating your own row, or the default Sadmin account,
                // is blocked server-side too - disabled here so the button
                // doesn't invite a click that can only fail.
                const lockedFromDeactivate = r._u.IsActive
                  && (r._u.UserId === user?.user_id || r._u.UserName === "Sadmin");
                return (
                <div style={{ display: "flex", gap: 6 }}>
                  <button className={`btn btn-sm ${r._u.IsActive ? "btn-danger" : "btn-success"}`}
                          onClick={() => toggle(r._u)}
                          disabled={lockedFromDeactivate}
                          title={lockedFromDeactivate
                            ? (r._u.UserName === "Sadmin"
                                ? "Sadmin is always available and can't be deactivated."
                                : "You can't deactivate your own account.")
                            : undefined}>
                    {r._u.IsActive ? "Inactivate" : "Give access"}
                  </button>
                  {canAssignFor(r._u) && (
                    <button className="btn btn-sm btn-primary" onClick={() => openEdit(r._u)}>Edit</button>
                  )}
                  {canAssignFor(r._u) && r._u.UserName !== "Sadmin" && (
                    <button className="btn btn-sm btn-subtle" onClick={() => resetPw(r._u)}>
                      Reset password
                    </button>
                  )}
                  {isSuperAdmin && (
                    <button className="btn btn-sm btn-subtle" disabled={historyLoading === r._u.UserId}
                            onClick={() => openHistory(r._u)}>
                      {historyLoading === r._u.UserId ? "Loading…" : "History"}
                    </button>
                  )}
                </div>
              );} },
          ]} />
      </div>

      {edit && (
        <Modal title={`Edit user — ${edit.u.UserName}`} onClose={() => setEdit(null)} width={480}>
          <div className="row" style={stackStyle}>
            <div className="field">
              <label className="label">Employee Code <span className="hint">(login ID, can't be changed)</span></label>
              <div className="input-group"><span className="ico">👤</span><input value={edit.u.UserName} disabled /></div>
            </div>
            <div className="field">
              <label className="label">Employee Name <span className="hint">(optional)</span></label>
              <div className="input-group">
                <span className="ico">🪪</span>
                <input value={edit.full_name} maxLength={200} autoFocus placeholder="Employee name"
                       onChange={(e) => setEdit({ ...edit, full_name: e.target.value })} />
              </div>
            </div>
            <div className="field">
              <label className="label">Email {typeName(edit.user_type_id) === "viewer" && <span className="hint">(optional)</span>}</label>
              <div className="input-group">
                <span className="ico">✉</span>
                <input type="email" value={edit.email} maxLength={200} placeholder="name@precisionit.co.in"
                       onChange={(e) => setEdit({ ...edit, email: e.target.value })} />
              </div>
            </div>
            <div className="field">
              <label className="label">User Type</label>
              <select value={edit.user_type_id} disabled={edit.u.UserName === "Sadmin"}
                      onChange={(e) => setEdit({ ...edit, user_type_id: e.target.value })}>
                {/* The user's current type is always listed, even one an Admin can't assign. */}
                {types.filter((t) => t.id === edit.u.UserTypeID || assignableTypes.some((a) => a.id === t.id))
                  .map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
              </select>
            </div>
            <div className="field">
              <label className="label">New Password <span className="hint">
                {edit.u.UserName === "Sadmin" ? "(fixed for Sadmin)" : "(leave blank to keep the current one)"}</span></label>
              <PasswordInput value={edit.new_password} disabled={edit.u.UserName === "Sadmin"} autoComplete="new-password"
                             placeholder="New password" onChange={(e) => setEdit({ ...edit, new_password: e.target.value })} />
              {edit.new_password && (
                <div className="hint" style={{ marginTop: 4 }}>
                  {isSuperAdmin ? "" : "At least 5 characters, with an uppercase letter, a lowercase letter, a number, and a special character. "}
                  {isSuperAdmin && typeName(edit.user_type_id) === "viewer"
                    ? "" : "The user must change it at next login."}
                </div>
              )}
            </div>
            {editError && <div className="alert alert-danger">{editError}</div>}
            <button className="btn btn-primary" style={{ alignSelf: "flex-start" }} onClick={saveEdit}
                    disabled={editBusy || (typeName(edit.user_type_id) !== "viewer" && !edit.email.trim())}>
              {editBusy ? "Saving…" : "Save changes"}
            </button>
          </div>
        </Modal>
      )}

      {history && (
        <Modal title={`Login History — ${history.username}`} onClose={() => setHistory(null)} width={560}>
          {history.events.length === 0 ? (
            <div className="empty">No login/logout history recorded for this user yet.</div>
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

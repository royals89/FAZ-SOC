import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Minus, Plus, X } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router";
import { api } from "../api/client";
import type { AdminUser, ConfigItem, EffectiveSettings, Page, Role } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { DataTable, type Column } from "../components/DataTable";
import { FilterBar, SearchInput } from "../components/filters";
import { useToast } from "../components/toast";
import { Badge, Button, Card, Code, Confirm, Dialog, EmptyState, ErrorState, Field, Input, KeyValue, Mono, PageHeader, Select, Spinner, Tabs, Textarea } from "../components/ui";
import { ago, dateTime, title } from "../lib/format";
import { useFilters } from "../lib/useFilters";

type Tab = "users" | "roles" | "config" | "settings" | "more";
const roleLabel = (r: string) => title(r.replace(/^soc_/, ""));

// --- Users ------------------------------------------------------------------------------------
function Users() {
  const f = useFilters(["q", "active"] as const);
  const { me } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [state, setState] = useState<AdminUser | null>(null);
  const [granting, setGranting] = useState<{ user: AdminUser; role: string } | null>(null);
  const users = useQuery({ queryKey: ["admin", "users", f.values], queryFn: () => api<Page<AdminUser>>("/admin/users", { params: { q: f.values.q.length >= 2 ? f.values.q : undefined, active: f.values.active, limit: 200 } }) });
  const roles = useQuery({ queryKey: ["admin", "roles"], queryFn: () => api<Role[]>("/admin/roles") });
  const done = (msg: string) => () => { toast.success(msg); setState(null); setGranting(null); void qc.invalidateQueries({ queryKey: ["admin", "users"] }); };
  const setActive = useMutation({ mutationFn: (u: AdminUser) => api(`/admin/users/${u.id}`, { method: "PATCH", body: { is_active: !u.is_active } }), onSuccess: done("Account updated"), onError: (e) => toast.error("Account not changed", e) });
  const grant = useMutation({ mutationFn: (g: { user: AdminUser; role: string }) => api(`/admin/users/${g.user.id}/roles`, { method: "POST", body: { role: g.role } }), onSuccess: done("Role assigned"), onError: (e) => toast.error("Role not assigned", e) });
  const revoke = useMutation({ mutationFn: (g: { user: AdminUser; role: string }) => api(`/admin/users/${g.user.id}/roles/${g.role}`, { method: "DELETE" }), onSuccess: done("Role removed"), onError: (e) => toast.error("Role not removed", e) });

  const columns = useMemo<Column<AdminUser>[]>(() => [
    { id: "user", header: "User", cell: (u) => <div><p className="font-medium">{u.display_name ?? u.email ?? u.oidc_subject}{u.id === me?.id && <span className="ml-1.5 text-xs text-ink-3">you</span>}</p><p className="text-xs text-ink-2">{u.email ?? u.oidc_subject}</p></div>, sort: (u) => u.display_name ?? u.email ?? u.oidc_subject },
    { id: "roles", header: "Roles", cell: (u) => (
      <span className="flex flex-wrap items-center gap-1.5">
        {u.roles.length === 0 && <span className="text-ink-3">No role</span>}
        {u.roles.map((r) => (
          <span key={r.role} className="inline-flex items-center gap-1 rounded-full bg-neutral-wash py-0.5 pl-2 pr-1 text-xs font-medium" title={r.source === "oidc" ? "Granted by an identity-provider group; it returns at the next sign-in if removed here" : "Granted here by an administrator"}>
            {roleLabel(r.role)}<span className="text-ink-3">{r.source === "oidc" ? "· SSO group" : ""}</span>
            <button type="button" aria-label={`Remove role ${roleLabel(r.role)} from ${u.display_name ?? u.email}`} className="rounded-full p-0.5 text-ink-3 hover:text-critical" onClick={() => revoke.mutate({ user: u, role: r.role })}><X className="size-3" /></button>
          </span>))}
        <Button size="sm" variant="ghost" aria-label={`Assign a role to ${u.display_name ?? u.email}`} onClick={() => setGranting({ user: u, role: "" })}><Plus className="size-3.5" /></Button>
      </span>) },
    { id: "state", header: "Account", cell: (u) => <Badge tone={u.is_active ? "good" : "neutral"}>{u.is_active ? "Active" : "Disabled"}</Badge>, sort: (u) => String(u.is_active) },
    { id: "login", header: "Last sign-in", hideBelow: "md", cell: (u) => <span className="text-ink-2" title={dateTime(u.last_login_at)}>{ago(u.last_login_at)}</span>, sort: (u) => u.last_login_at },
    { id: "act", header: "", cell: (u) => <Button size="sm" variant="ghost" disabled={u.id === me?.id} title={u.id === me?.id ? "You cannot disable your own account" : undefined} onClick={() => setState(u)}>{u.is_active ? "Disable" : "Enable"}</Button> },
  ], [me, revoke]);
  const available = (roles.data ?? []).filter((r) => !granting?.user.roles.some((x) => x.role === r.name));

  return (
    <>
      <FilterBar active={f.active} onReset={() => f.replaceAll({})}>
        <SearchInput label="Search users" placeholder="Search name or email…" value={f.values.q} onChange={(q) => f.set({ q })} />
        <Select aria-label="Account state" className="w-48" value={f.values.active} onChange={(e) => f.set({ active: e.target.value })}><option value="">Any account state</option><option value="true">Active</option><option value="false">Disabled</option></Select>
      </FilterBar>
      <Card pad={false}>
        {users.isPending ? <Spinner /> : users.isError ? <ErrorState error={users.error} retry={() => void users.refetch()} />
          : <DataTable caption="Users" columns={columns} rows={users.data.items} rowKey={(u) => u.id} empty={<EmptyState title="No users match">Accounts are created at first sign-in through the identity provider.</EmptyState>} />}
      </Card>
      <p className="mt-2 text-xs text-ink-3">Accounts are created at first sign-in. There are no local passwords. Role and account changes take effect on the user's next request.</p>
      <Confirm open={!!state} onClose={() => setState(null)} onConfirm={() => state && setActive.mutate(state)} busy={setActive.isPending} danger={state?.is_active} title={state?.is_active ? "Disable this account?" : "Enable this account?"} confirmLabel={state?.is_active ? "Disable account" : "Enable account"}>
        <strong className="text-ink">{state?.display_name ?? state?.email}</strong> {state?.is_active ? "is signed out everywhere at once and cannot sign in again until enabled." : "can sign in again."} The change is audited.
      </Confirm>
      <Dialog open={!!granting} onClose={() => setGranting(null)} title="Assign a role"
        footer={<><Button onClick={() => setGranting(null)}>Cancel</Button><Button variant="primary" busy={grant.isPending} disabled={!granting?.role} onClick={() => granting && grant.mutate(granting)}>Assign role</Button></>}>
        <Field label={`Role for ${granting?.user.display_name ?? granting?.user.email ?? ""}`}>{(id) => (
          <Select id={id} value={granting?.role ?? ""} onChange={(e) => granting && setGranting({ ...granting, role: e.target.value })}><option value="">Choose a role…</option>{available.map((r) => <option key={r.name} value={r.name}>{roleLabel(r.name)} — {r.description}</option>)}</Select>)}</Field>
      </Dialog>
    </>
  );
}

// --- Roles and permissions --------------------------------------------------------------------
function Roles() {
  const roles = useQuery({ queryKey: ["admin", "roles"], queryFn: () => api<Role[]>("/admin/roles") });
  if (roles.isPending) return <Spinner />;
  if (roles.isError) return <ErrorState error={roles.error} />;
  const perms = [...new Set(roles.data.flatMap((r) => r.permissions))].sort();
  return (
    <Card pad={false} title="Roles and permissions" subtitle="Defined by database migrations and enforced by the API on every request. They are not editable here.">
      <div className="scroll-thin mt-3 overflow-x-auto"><table className="w-full text-sm">
        <thead><tr className="border-b border-line"><th scope="col" className="px-4 py-2 text-left text-xs font-medium text-ink-2">Permission</th>{roles.data.map((r) => <th key={r.name} scope="col" className="px-3 py-2 text-center text-xs font-medium text-ink-2" title={r.description}>{roleLabel(r.name)}</th>)}</tr></thead>
        <tbody>{perms.map((p) => (
          <tr key={p} className="border-b border-line last:border-0"><th scope="row" className="px-4 py-1.5 text-left font-normal"><Mono>{p}</Mono></th>
            {roles.data.map((r) => <td key={r.name} className="px-3 py-1.5 text-center">{r.permissions.includes(p) ? <Check className="mx-auto size-4 text-good" aria-label="granted" /> : <Minus className="mx-auto size-4 text-ink-3 opacity-40" aria-label="not granted" />}</td>)}</tr>))}</tbody>
      </table></div>
    </Card>
  );
}

// --- Application configuration ----------------------------------------------------------------
function Config() {
  const toast = useToast();
  const qc = useQueryClient();
  const [editing, setEditing] = useState<{ key: string; value: string; description: string; version: number | null } | null>(null);
  const items = useQuery({ queryKey: ["admin", "config"], queryFn: () => api<ConfigItem[]>("/admin/config") });
  let parsed: unknown, parseError: string | null = null;
  try { parsed = editing ? JSON.parse(editing.value) : null; if (editing && (typeof parsed !== "object" || parsed === null || Array.isArray(parsed))) parseError = "The value must be a JSON object"; } catch { parseError = "Not valid JSON"; }
  const keyError = editing && editing.version === null && !/^[a-z][a-z0-9_.]{1,63}$/.test(editing.key) ? "Lower-case letters, digits, dots and underscores" : null;
  const save = useMutation({
    mutationFn: () => api<ConfigItem>(`/admin/config/${encodeURIComponent(editing!.key)}`, { method: "PUT", body: { value: parsed, description: editing!.description.trim() || null, version: editing!.version } }),
    onSuccess: (c) => { toast.success("Configuration saved", `${c.key}, version ${c.version}`); setEditing(null); void qc.invalidateQueries({ queryKey: ["admin", "config"] }); },
    onError: (e) => { toast.error("Configuration not saved", e); void qc.invalidateQueries({ queryKey: ["admin", "config"] }); },
  });
  return (
    <>
      <Card pad={false} title="Application settings" subtitle="Key and value entries stored in the database. Each change is versioned and written to the audit trail (the value itself is not copied there)."
        actions={<Button size="sm" variant="primary" onClick={() => setEditing({ key: "", value: "{\n  \n}", description: "", version: null })}><Plus className="size-3.5" />New entry</Button>}>
        <div className="mt-3">
          {items.isPending ? <Spinner /> : items.isError ? <ErrorState error={items.error} retry={() => void items.refetch()} /> : items.data.length === 0 ? <EmptyState title="No configuration entries">Nothing has been stored yet. Deployment settings are on the next tab.</EmptyState> : (
            <ul className="divide-y divide-line border-t border-line">{items.data.map((c) => (
              <li key={c.key} className="flex flex-wrap items-start justify-between gap-3 px-4 py-3">
                <div className="min-w-0 flex-1"><p><Mono className="font-medium">{c.key}</Mono> <span className="text-xs text-ink-3">v{c.version} · changed {ago(c.updated_at)}</span></p>
                  {c.description && <p className="text-xs text-ink-2">{c.description}</p>}<div className="mt-1.5"><Code>{JSON.stringify(c.value, null, 2)}</Code></div></div>
                <Button size="sm" onClick={() => setEditing({ key: c.key, value: JSON.stringify(c.value, null, 2), description: c.description ?? "", version: c.version })}>Edit</Button>
              </li>))}</ul>
          )}
        </div>
      </Card>
      <Dialog open={!!editing} onClose={() => setEditing(null)} title={editing?.version === null ? "New configuration entry" : `Edit ${editing?.key ?? ""}`} wide
        footer={<><Button onClick={() => setEditing(null)}>Cancel</Button><Button variant="primary" busy={save.isPending} disabled={!!parseError || !!keyError || !editing?.key} onClick={() => save.mutate()}>Save</Button></>}>
        {editing && <div className="flex flex-col gap-3">
          <Field label="Key" error={editing.key ? keyError : null}>{(id) => <Input id={id} className="font-mono" value={editing.key} disabled={editing.version !== null} onChange={(e) => setEditing({ ...editing, key: e.target.value })} />}</Field>
          <Field label="Description">{(id) => <Input id={id} value={editing.description} maxLength={255} onChange={(e) => setEditing({ ...editing, description: e.target.value })} />}</Field>
          <Field label="Value (JSON object)" error={parseError} hint="Never store passwords, keys or tokens here.">{(id) => <Textarea id={id} rows={8} className="font-mono text-xs" value={editing.value} onChange={(e) => setEditing({ ...editing, value: e.target.value })} />}</Field>
        </div>}
      </Dialog>
    </>
  );
}

// --- Deployment settings ----------------------------------------------------------------------
function Settings() {
  const q = useQuery({ queryKey: ["admin", "settings"], queryFn: () => api<EffectiveSettings>("/admin/settings") });
  if (q.isPending) return <Spinner />;
  if (q.isError) return <ErrorState error={q.error} retry={() => void q.refetch()} />;
  const s = q.data;
  const yes = (b: boolean, on = "Enabled", off = "Not enabled") => <Badge tone={b ? "good" : "neutral"}>{b ? on : off}</Badge>;
  return (
    <div className="grid gap-3 lg:grid-cols-2">
      <Card title="System configuration" subtitle="Values this API process was started with. They change through a deployment, not here.">
        <KeyValue items={[
          ["Environment", s.environment], ["Public address", <Mono key="u">{s.public_base_url}</Mono>],
          ["Session idle timeout", `${s.session.idle_minutes} minutes`], ["Session maximum", `${s.session.absolute_hours} hours`],
          ["Single sign-on", yes(s.identity_provider.configured, "Configured", "Not configured")], ["Issuer", s.identity_provider.issuer ? <Mono key="i">{s.identity_provider.issuer}</Mono> : "—"],
          ["Groups claim", s.identity_provider.groups_claim ?? "—"],
        ]} />
        <h3 className="mb-1.5 mt-4 text-xs font-semibold uppercase tracking-wider text-ink-3">Identity-provider group to role</h3>
        {Object.keys(s.identity_provider.group_role_map).length === 0 ? <p className="text-sm text-ink-2">No group mapping configured. Roles are assigned on the Users tab.</p>
          : <KeyValue items={Object.entries(s.identity_provider.group_role_map).map(([g, r]) => [g, roleLabel(r)])} />}
      </Card>
      <div className="flex flex-col gap-3">
        <Card title="Model configuration">
          <KeyValue items={[["AI investigation", yes(s.ai.enabled)], ["Daily investigation limit", String(s.ai.daily_limit)], ["Model", s.managed_elsewhere.model ?? "—"]]} />
          <p className="mt-2 text-xs text-ink-3">The model is fixed on the agent runtime at deployment. No default model is assumed.</p>
        </Card>
        <Card title="Retention settings">
          <KeyValue items={[["Searchable events", `${s.event_search.retention_days} days in OpenSearch`], ["Raw archive", `${s.archive.retention_days} days in S3`], ["Event search", yes(s.event_search.configured, "Connected", "Not connected")], ["Managed by", s.managed_elsewhere.retention ?? "—"]]} />
        </Card>
        <Card title="Alert destinations">
          <p className="text-sm text-ink-2">{s.managed_elsewhere.alert_destinations}</p>
          <p className="mt-2 text-xs text-ink-3">Recipients are SNS subscriptions created by Terraform and confirmed by the recipient. They are not stored in the application, so none are listed or editable here.</p>
        </Card>
      </div>
    </div>
  );
}

export default function Admin() {
  const { can } = useAuth();
  const tabs = [
    ...(can("admin.users") ? [{ key: "users" as Tab, label: "Users" }, { key: "roles" as Tab, label: "Roles and permissions" }] : []),
    ...(can("admin.config") ? [{ key: "config" as Tab, label: "Application settings" }, { key: "settings" as Tab, label: "System configuration" }] : []),
    { key: "more" as Tab, label: "Rules, schedules and devices" },
  ];
  const [tab, setTab] = useState<Tab>(tabs[0]!.key);
  return (
    <>
      <PageHeader title="Administration" description="Users, roles and configuration. Every change on this page is recorded in the audit trail with the administrator's name." />
      <Tabs label="Administration" value={tab} onChange={setTab} tabs={tabs} />
      {tab === "users" && <Users />}
      {tab === "roles" && <Roles />}
      {tab === "config" && <Config />}
      {tab === "settings" && <Settings />}
      {tab === "more" && (
        <div className="grid gap-3 md:grid-cols-3">
          <Card title="Detection rules"><p className="text-sm text-ink-2">Enable or disable rules and review how they perform.</p><Link to="/detections" className="mt-2 inline-block text-sm font-medium text-accent-ink hover:underline">Open threat detection</Link></Card>
          <Card title="Report schedules"><p className="text-sm text-ink-2">Create, pause and delete scheduled reports.</p><Link to="/reports" className="mt-2 inline-block text-sm font-medium text-accent-ink hover:underline">Open reports</Link></Card>
          <Card title="FortiAnalyzers, firewalls and sites"><p className="text-sm text-ink-2">Register devices and assign them to sites.</p><Link to="/inventory" className="mt-2 inline-block text-sm font-medium text-accent-ink hover:underline">Open the inventory</Link></Card>
        </div>
      )}
    </>
  );
}

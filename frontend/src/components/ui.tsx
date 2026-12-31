// Design-system primitives. Every page is built from these, so spacing, colour roles and
// interaction states stay consistent in light and dark mode.
import { AlertTriangle, CircleAlert, Inbox, Loader2, Lock, X } from "lucide-react";
import {
  useEffect, useId, useRef,
  type ButtonHTMLAttributes, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes, type TextareaHTMLAttributes,
} from "react";
import { ApiError, errorMessage } from "../api/client";

export const cx = (...c: (string | false | null | undefined)[]) => c.filter(Boolean).join(" ");

// --- Buttons ----------------------------------------------------------------------------------
type Variant = "primary" | "secondary" | "ghost" | "danger";
const VARIANT: Record<Variant, string> = {
  primary: "bg-accent text-on-accent hover:brightness-110 border-transparent",
  secondary: "bg-surface text-ink border-line-strong hover:bg-sunken",
  ghost: "bg-transparent text-ink-2 border-transparent hover:bg-sunken hover:text-ink",
  danger: "bg-critical text-white border-transparent hover:brightness-110",
};

export function Button({ variant = "secondary", size = "md", busy, className, children, disabled, ...rest }:
  ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: "sm" | "md"; busy?: boolean }) {
  return (
    <button
      type="button"
      {...rest}
      disabled={disabled || busy}
      className={cx(
        "inline-flex items-center justify-center gap-1.5 rounded-md border font-medium transition",
        "disabled:cursor-not-allowed disabled:opacity-50",
        size === "sm" ? "h-7 px-2 text-xs" : "h-9 px-3 text-sm",
        VARIANT[variant], className,
      )}
    >
      {busy && <Loader2 className="size-3.5 animate-spin" aria-hidden />}
      {children}
    </button>
  );
}

export function IconButton({ label, className, children, ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & { label: string }) {
  return (
    <button type="button" aria-label={label} title={label} {...rest}
      className={cx("inline-flex size-8 items-center justify-center rounded-md text-ink-2 transition hover:bg-sunken hover:text-ink disabled:opacity-40", className)}>
      {children}
    </button>
  );
}

// --- Form controls ----------------------------------------------------------------------------
// A caller that sets a width (w-36 ...) wins; otherwise the control fills its container.
const sized = (className?: string) => (className && /(^|\s)w-/.test(className) ? "" : "w-full");
const control = "h-9 rounded-md border border-line-strong bg-surface px-2.5 text-sm text-ink placeholder:text-ink-3 focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/25 disabled:opacity-50";

export function Field({ label, hint, error, children, className }: { label: string; hint?: string; error?: string | null; children: (id: string) => ReactNode; className?: string }) {
  const id = useId();
  return (
    <div className={cx("flex min-w-0 flex-col gap-1", className)}>
      <label htmlFor={id} className="text-xs font-medium text-ink-2">{label}</label>
      {children(id)}
      {error ? <p className="text-xs text-critical">{error}</p> : hint ? <p className="text-xs text-ink-3">{hint}</p> : null}
    </div>
  );
}
export const Input = ({ className, ...p }: InputHTMLAttributes<HTMLInputElement>) => <input {...p} className={cx(control, sized(className), className)} />;
export const Textarea = ({ className, ...p }: TextareaHTMLAttributes<HTMLTextAreaElement>) => <textarea {...p} className={cx(control, sized(className), "h-auto min-h-20 py-2", className)} />;
export const Select = ({ className, children, ...p }: SelectHTMLAttributes<HTMLSelectElement>) => <select {...p} className={cx(control, sized(className), "pr-7", className)}>{children}</select>;

// --- Surfaces ---------------------------------------------------------------------------------
export function Card({ title, subtitle, actions, children, className, pad = true }: { title?: ReactNode; subtitle?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; pad?: boolean }) {
  return (
    <section className={cx("min-w-0 rounded-xl border border-line bg-surface shadow-card", className)}>
      {(title || actions) && (
        <header className="flex items-start justify-between gap-3 px-4 pt-3.5">
          <div className="min-w-0">
            {title && <h2 className="truncate text-sm font-semibold text-ink">{title}</h2>}
            {subtitle && <p className="mt-0.5 text-xs text-ink-2">{subtitle}</p>}
          </div>
          {actions && <div className="flex shrink-0 items-center gap-1">{actions}</div>}
        </header>
      )}
      <div className={pad ? "p-4" : ""}>{children}</div>
    </section>
  );
}

export function PageHeader({ title, description, actions }: { title: string; description?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
      <div className="min-w-0">
        <h1 className="text-xl font-semibold tracking-tight text-ink">{title}</h1>
        {description && <p className="mt-0.5 max-w-3xl text-sm text-ink-2">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}

// --- Badges -----------------------------------------------------------------------------------
export type Tone = "critical" | "serious" | "warning" | "good" | "neutral" | "accent";
const TONE_DOT: Record<Tone, string> = { critical: "bg-critical", serious: "bg-serious", warning: "bg-warning", good: "bg-good", neutral: "bg-neutral", accent: "bg-accent" };
const TONE_WASH: Record<Tone, string> = { critical: "bg-critical-wash", serious: "bg-serious-wash", warning: "bg-warning-wash", good: "bg-good-wash", neutral: "bg-neutral-wash", accent: "bg-accent-wash" };

/** Status is always a coloured dot plus a word: the text keeps the ink colour so it stays readable. */
export function Badge({ tone = "neutral", children, title }: { tone?: Tone; children: ReactNode; title?: string }) {
  return (
    <span title={title} className={cx("inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium text-ink", TONE_WASH[tone])}>
      <span className={cx("size-1.5 rounded-full", TONE_DOT[tone])} aria-hidden />
      {children}
    </span>
  );
}

export function DemoBadge() {
  return <span className="rounded border border-warning bg-warning-wash px-1.5 py-0.5 text-[10px] font-bold uppercase tracking-wider text-ink">Demo data</span>;
}

// --- States -----------------------------------------------------------------------------------
export function Spinner({ label = "Loading" }: { label?: string }) {
  return (
    <div role="status" className="flex items-center justify-center gap-2 py-10 text-sm text-ink-2">
      <Loader2 className="size-4 animate-spin" aria-hidden /> {label}…
    </div>
  );
}
export function Skeleton({ className }: { className?: string }) {
  return <div className={cx("pulse rounded-md bg-sunken", className)} aria-hidden />;
}
export function EmptyState({ title, children, icon }: { title: string; children?: ReactNode; icon?: ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-1.5 px-6 py-10 text-center">
      <div className="text-ink-3">{icon ?? <Inbox className="size-6" aria-hidden />}</div>
      <p className="text-sm font-medium text-ink">{title}</p>
      {children && <div className="max-w-md text-xs text-ink-2">{children}</div>}
    </div>
  );
}
export function ErrorState({ error, retry }: { error: unknown; retry?: () => void }) {
  const denied = error instanceof ApiError && error.status === 403;
  return (
    <div role="alert" className="flex flex-col items-center gap-2 px-6 py-10 text-center">
      {denied ? <Lock className="size-6 text-ink-3" aria-hidden /> : <CircleAlert className="size-6 text-critical" aria-hidden />}
      <p className="text-sm font-medium text-ink">{denied ? "You do not have access to this" : "This could not be loaded"}</p>
      <p className="max-w-md text-xs text-ink-2">{errorMessage(error)}</p>
      {retry && !denied && <Button size="sm" onClick={retry}>Try again</Button>}
    </div>
  );
}
/** A capability that is not connected or not built yet. Shown instead of an invented value. */
export function NotAvailable({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="flex items-start gap-2.5 rounded-lg border border-dashed border-line-strong bg-sunken px-3 py-2.5">
      <AlertTriangle className="mt-0.5 size-4 shrink-0 text-ink-3" aria-hidden />
      <div className="min-w-0">
        <p className="text-sm font-medium text-ink">{title}</p>
        <p className="text-xs text-ink-2">{children}</p>
      </div>
    </div>
  );
}

// --- Overlays ---------------------------------------------------------------------------------
function useDialog(open: boolean, onClose: () => void) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) d.showModal();
    if (!open && d.open) d.close();
  }, [open]);
  return {
    ref,
    onClose,
    onClick: (e: React.MouseEvent<HTMLDialogElement>) => { if (e.target === ref.current) onClose(); },
  };
}

export function Dialog({ open, onClose, title, children, footer, wide }: { open: boolean; onClose: () => void; title: string; children: ReactNode; footer?: ReactNode; wide?: boolean }) {
  const d = useDialog(open, onClose);
  return (
    <dialog {...d} aria-label={title}
      className={cx("m-auto w-[calc(100vw-2rem)] rounded-xl border border-line bg-surface p-0 text-ink shadow-card backdrop:bg-black/50", wide ? "max-w-2xl" : "max-w-md")}>
      {open && (
        <div className="flex max-h-[85vh] flex-col">
          <header className="flex items-center justify-between border-b border-line px-4 py-3">
            <h2 className="text-sm font-semibold">{title}</h2>
            <IconButton label="Close" onClick={onClose}><X className="size-4" /></IconButton>
          </header>
          <div className="scroll-thin overflow-y-auto p-4">{children}</div>
          {footer && <footer className="flex justify-end gap-2 border-t border-line px-4 py-3">{footer}</footer>}
        </div>
      )}
    </dialog>
  );
}

export function Drawer({ open, onClose, title, subtitle, children, width = "max-w-2xl" }: { open: boolean; onClose: () => void; title: ReactNode; subtitle?: ReactNode; children: ReactNode; width?: string }) {
  const d = useDialog(open, onClose);
  return (
    <dialog {...d} aria-label={typeof title === "string" ? title : "Details"}
      className={cx("m-0 ml-auto h-dvh max-h-none w-full border-l border-line bg-surface p-0 text-ink shadow-card backdrop:bg-black/40", width)}>
      {open && (
        <div className="flex h-full flex-col">
          <header className="flex items-start justify-between gap-3 border-b border-line px-5 py-3.5">
            <div className="min-w-0">
              <h2 className="truncate text-base font-semibold">{title}</h2>
              {subtitle && <div className="mt-0.5 text-xs text-ink-2">{subtitle}</div>}
            </div>
            <IconButton label="Close" onClick={onClose}><X className="size-4" /></IconButton>
          </header>
          <div className="scroll-thin flex-1 overflow-y-auto p-5">{children}</div>
        </div>
      )}
    </dialog>
  );
}

export function Confirm({ open, onClose, onConfirm, title, children, confirmLabel = "Confirm", danger, busy }: { open: boolean; onClose: () => void; onConfirm: () => void; title: string; children: ReactNode; confirmLabel?: string; danger?: boolean; busy?: boolean }) {
  return (
    <Dialog open={open} onClose={onClose} title={title}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant={danger ? "danger" : "primary"} busy={busy} onClick={onConfirm}>{confirmLabel}</Button></>}>
      <div className="text-sm text-ink-2">{children}</div>
    </Dialog>
  );
}

// --- Tabs -------------------------------------------------------------------------------------
export function Tabs<T extends string>({ tabs, value, onChange, label }: { tabs: { key: T; label: string; count?: number | null }[]; value: T; onChange: (k: T) => void; label: string }) {
  return (
    <div role="tablist" aria-label={label} className="scroll-thin mb-4 flex gap-1 overflow-x-auto border-b border-line">
      {tabs.map((t) => (
        <button key={t.key} role="tab" type="button" aria-selected={value === t.key} onClick={() => onChange(t.key)}
          className={cx("-mb-px flex items-center gap-1.5 whitespace-nowrap border-b-2 px-3 py-2 text-sm font-medium transition",
            value === t.key ? "border-accent text-ink" : "border-transparent text-ink-2 hover:text-ink")}>
          {t.label}
          {t.count !== undefined && t.count !== null && <span className="tnum rounded-full bg-sunken px-1.5 text-xs text-ink-2">{t.count}</span>}
        </button>
      ))}
    </div>
  );
}

// --- Small pieces -----------------------------------------------------------------------------
export function KeyValue({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[minmax(7rem,max-content)_1fr] gap-x-4 gap-y-1.5 text-sm">
      {items.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-ink-2">{k}</dt>
          <dd className="min-w-0 break-words text-ink">{v ?? "—"}</dd>
        </div>
      ))}
    </dl>
  );
}
export function Code({ children }: { children: ReactNode }) {
  return <pre className="scroll-thin max-h-96 overflow-auto whitespace-pre-wrap break-all rounded-lg border border-line bg-sunken p-3 font-mono text-xs leading-relaxed text-ink">{children}</pre>;
}
export const Mono = ({ children, className }: { children: ReactNode; className?: string }) => <span className={cx("font-mono text-[12.5px]", className)}>{children}</span>;

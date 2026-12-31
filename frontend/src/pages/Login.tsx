import { ShieldCheck } from "lucide-react";
import { API } from "../api/client";

/** There is no password form: sign-in happens at the organisation's identity provider. */
export function Login({ notice }: { notice?: string }) {
  const here = window.location.pathname + window.location.search;
  const returnTo = here.startsWith("/") && !here.startsWith("//") ? here : "/";
  return (
    <div className="flex h-full items-center justify-center p-6">
      <div className="w-full max-w-sm rounded-2xl border border-line bg-surface p-8 text-center shadow-card">
        <span className="mx-auto flex size-12 items-center justify-center rounded-xl bg-accent text-on-accent"><ShieldCheck className="size-6" aria-hidden /></span>
        <h1 className="mt-4 text-lg font-semibold text-ink">FortiAnalyzer SOC</h1>
        <p className="mt-1 text-sm text-ink-2">Sign in with your organisation account to continue.</p>
        {notice && <p role="alert" className="mt-3 rounded-md bg-warning-wash px-3 py-2 text-xs text-ink">{notice}</p>}
        <a href={`${API}/auth/login?return_to=${encodeURIComponent(returnTo)}`}
          className="mt-6 inline-flex h-10 w-full items-center justify-center rounded-md bg-accent text-sm font-medium text-on-accent transition hover:brightness-110">
          Sign in with single sign-on
        </a>
        <p className="mt-4 text-xs text-ink-3">Access is granted by role. Every action is recorded in the audit trail.</p>
      </div>
    </div>
  );
}

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider, Can } from "../auth/AuthContext";
import { StatTile } from "./charts/StatTile";
import { DataTable, Pagination, type Column } from "./DataTable";
import { Shell } from "./Shell";
import { ToastProvider } from "./toast";
import { ErrorState } from "./ui";
import { ApiError } from "../api/client";

afterEach(() => vi.restoreAllMocks());

function mockMe(permissions: string[] | null) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    if (url.endsWith("/auth/me")) {
      return permissions === null ? new Response(JSON.stringify({ error: { code: "unauthenticated", message: "Sign in" } }), { status: 401 })
        : new Response(JSON.stringify({ id: "u1", email: "a@example.test", display_name: "Test User", roles: ["soc_analyst"], permissions, csrf_token: "t" }), { status: 200 });
    }
    return new Response("{}", { status: 200 });
  });
}
const wrap = (ui: ReactNode) => (
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter><ToastProvider><AuthProvider>{ui}</AuthProvider></ToastProvider></MemoryRouter>
  </QueryClientProvider>
);

describe("permission-aware rendering", () => {
  it("shows a control only to users holding the permission", async () => {
    mockMe(["incident.read"]);
    render(wrap(<><Can permission="incident.read"><span>can read</span></Can><Can permission="admin.users" fallback={<span>hidden</span>}><button>Disable user</button></Can></>));
    expect(await screen.findByText("can read")).toBeInTheDocument();
    expect(screen.getByText("hidden")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Disable user" })).not.toBeInTheDocument();
  });

  it("renders nothing protected while signed out", async () => {
    mockMe(null);
    render(wrap(<Can permission="incident.read" fallback={<span>nothing</span>}><span>secret</span></Can>));
    await waitFor(() => expect(screen.getByText("nothing")).toBeInTheDocument());
    expect(screen.queryByText("secret")).not.toBeInTheDocument();
    await new Promise((r) => setTimeout(r, 300));
    const checks = vi.mocked(globalThis.fetch).mock.calls.filter((c) => String(c[0]).endsWith("/auth/me")).length;
    expect(checks).toBeLessThanOrEqual(2);       // regression: a signed-out page must not poll its session in a loop
  });

  it("builds the navigation from the user's permissions", async () => {
    mockMe(["dashboard.read", "event.read", "incident.read"]);
    render(wrap(<Shell />));
    const nav = await screen.findByRole("navigation", { name: "Main" });
    await waitFor(() => expect(within(nav).getByRole("link", { name: "Incidents" })).toBeInTheDocument());
    expect(within(nav).getByRole("link", { name: "Live events" })).toBeInTheDocument();
    expect(within(nav).queryByRole("link", { name: "Administration" })).not.toBeInTheDocument();
    expect(within(nav).queryByRole("link", { name: "Audit trail" })).not.toBeInTheDocument();
    expect(within(nav).queryByRole("link", { name: "Threat detection" })).not.toBeInTheDocument();
  });
});

interface Row { id: string; name: string; count: number }
const rows: Row[] = [{ id: "a", name: "bravo", count: 2 }, { id: "b", name: "alpha", count: 10 }, { id: "c", name: "charlie", count: 1 }];
const columns: Column<Row>[] = [
  { id: "name", header: "Name", cell: (r) => r.name, sort: (r) => r.name },
  { id: "count", header: "Count", cell: (r) => r.count, sort: (r) => r.count, align: "right" },
];
const firstColumn = () => screen.getAllByRole("row").slice(1).map((r) => within(r).getAllByRole("cell")[0]!.textContent);

describe("data table", () => {
  it("sorts by a column, numerically for numbers, and reverses on a second click", async () => {
    const user = userEvent.setup();
    render(<DataTable caption="Things" columns={columns} rows={rows} rowKey={(r) => r.id} />);
    expect(firstColumn()).toEqual(["bravo", "alpha", "charlie"]);
    await user.click(screen.getByRole("button", { name: /name/i }));
    expect(firstColumn()).toEqual(["alpha", "bravo", "charlie"]);
    await user.click(screen.getByRole("button", { name: /count/i }));
    const asc = firstColumn();
    await user.click(screen.getByRole("button", { name: /count/i }));
    expect(new Set([asc.join(), firstColumn().join()])).toEqual(new Set(["charlie,bravo,alpha", "alpha,bravo,charlie"]));
  });

  it("shows the empty state instead of an empty grid, and opens a row from the keyboard", async () => {
    const user = userEvent.setup();
    const open = vi.fn();
    const { rerender } = render(<DataTable caption="Things" columns={columns} rows={[]} rowKey={(r) => r.id} empty={<p>Nothing here</p>} />);
    expect(screen.getByText("Nothing here")).toBeInTheDocument();
    rerender(<DataTable caption="Things" columns={columns} rows={rows} rowKey={(r) => r.id} onRowClick={open} />);
    screen.getAllByRole("row")[1]!.focus();
    await user.keyboard("{Enter}");
    expect(open).toHaveBeenCalledWith(rows[0]);
  });

  it("pages by offset and disables the ends", async () => {
    const user = userEvent.setup();
    const change = vi.fn();
    render(<Pagination total={120} limit={50} offset={0} onChange={change} />);
    expect(screen.getByRole("button", { name: /previous/i })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: /next/i }));
    expect(change).toHaveBeenCalledWith(50);
  });
});

describe("honest states", () => {
  it("a tile with no source says so instead of showing zero", () => {
    render(<MemoryRouter><StatTile label="Ingestion volume" value={null} /></MemoryRouter>);
    expect(screen.getByText("Not connected")).toBeInTheDocument();
    expect(screen.queryByText("0")).not.toBeInTheDocument();
  });

  it("an error state shows the API message, its reference, and a retry", async () => {
    const user = userEvent.setup();
    const retry = vi.fn();
    render(<ErrorState error={new ApiError(503, "event_store_unavailable", "Event search is unavailable", "1234567890abcdef")} retry={retry} />);
    expect(screen.getByText(/Event search is unavailable/)).toBeInTheDocument();
    expect(screen.getByText(/12345678/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /try again|retry/i }));
    expect(retry).toHaveBeenCalled();
  });
});

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ControlPage } from "@/components/control-page";
import type { User } from "@/lib/types";
import { useAuthStore } from "@/stores/auth";

vi.mock("next/navigation", () => ({
  usePathname: () => "/dashboard",
  useRouter: () => ({
    push: vi.fn(),
    replace: vi.fn(),
  }),
}));

const baseOrg = {
  id: "org-1",
  name: "ARVA Labs",
  slug: "arva-labs",
  deployment_mode: "simulation" as const,
};

function makeUser(role: User["role"]): User {
  return {
    id: `user-${role}`,
    organization_id: "org-1",
    name: `ARVA ${role}`,
    email: `${role}@arva.local`,
    role,
    is_active: true,
    last_login_at: null,
    organization: baseOrg,
  };
}

class MockWebSocket {
  static instances: MockWebSocket[] = [];
  url: string;
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;

  constructor(url: string) {
    this.url = url;
    MockWebSocket.instances.push(this);
  }

  close() {
    // No-op in unit tests.
  }
}

function renderWithQuery(ui: React.ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

describe("ControlPage Tier 3 behavior", () => {
  beforeEach(() => {
    MockWebSocket.instances = [];
    vi.stubGlobal("WebSocket", MockWebSocket);
  });

  afterEach(() => {
    useAuthStore.getState().clearSession();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("disables operator mutations for viewer role and avoids token in WebSocket URL", async () => {
    useAuthStore.getState().setSession(makeUser("viewer"));
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/metrics/summary")) {
          return new Response(
            JSON.stringify({
              simulation: { current_minute: 5, status: "paused" },
              clusters: 3,
              nodes: 15,
              healthy_nodes: 15,
              failed_nodes: 0,
              gpu_capacity: 100,
              allocated_gpus: 20,
              gpu_utilization: 20,
              workloads: { total: 200, queued: 1, running: 4, completed: 0, failed: 0 },
              cost: 42.5,
              energy_kwh: 12.1,
              hourly_cost_rate: 64.0,
              power_kw: 8.5,
              sla_success: 100,
              open_risks: 0,
              critical_risks: 0,
              active_incidents: 0,
              recent_decisions: [],
            }),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );

    renderWithQuery(<ControlPage kind="dashboard" />);

    expect(
      await screen.findByText(/Signed in as/i),
    ).toHaveTextContent(/viewer/i);
    expect(
      screen.getByRole("button", { name: /Advance 10 minutes/i }),
    ).toBeDisabled();

    expect(MockWebSocket.instances).toHaveLength(1);
    expect(MockWebSocket.instances[0].url).not.toContain("token=");
    expect(MockWebSocket.instances[0].url).toMatch(/\/ws\/telemetry$/);
  });

  it("submits custom workload parameters from the workloads page", async () => {
    useAuthStore.getState().setSession(makeUser("ai_engineer"));
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/teams")) {
        return new Response(
          JSON.stringify([{ id: "team-1", name: "Foundation Models" }]),
          { status: 200 },
        );
      }
      if (url.endsWith("/workloads") && init?.method === "POST") {
        return new Response(JSON.stringify({ id: "wl-99" }), { status: 201 });
      }
      return new Response(JSON.stringify([]), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    renderWithQuery(<ControlPage kind="workloads" />);

    const nameInput = await screen.findByLabelText("Workload name");
    fireEvent.change(nameInput, { target: { value: "EU Sovereign LLM Run" } });
    fireEvent.change(screen.getByLabelText("Requested GPUs"), {
      target: { value: "4" },
    });
    fireEvent.change(screen.getByLabelText("Data residency"), {
      target: { value: "eu-north-1" },
    });

    fireEvent.click(screen.getByRole("button", { name: /Submit workload/i }));

    await waitFor(() => {
      const postCall = fetchMock.mock.calls.find(
        ([url, init]) =>
          String(url).endsWith("/workloads") && init?.method === "POST",
      );
      expect(postCall).toBeDefined();
      const body = JSON.parse(String(postCall?.[1]?.body));
      expect(body.name).toBe("EU Sovereign LLM Run");
      expect(body.requested_gpus).toBe(4);
      expect(body.team_id).toBe("team-1");
      expect(body.constraints).toEqual({ data_residency: "eu-north-1" });
    });
  });

  it("allows administrators to author custom policies and displays live model metrics", async () => {
    useAuthStore.getState().setSession(makeUser("administrator"));
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/policies") && init?.method === "POST") {
        return new Response(JSON.stringify({ id: "pol-new" }), { status: 201 });
      }
      if (url.endsWith("/models")) {
        return new Response(
          JSON.stringify([
            {
              id: "mod-1",
              name: "Gpu Utilization Forecaster",
              task: "gpu_utilization",
              algorithm: "random_forest",
              version: "1.0.0",
              status: "active",
              metrics: { mae: 1.25, rmse: 1.8, coverage: 0.9 },
              updated_at: "2026-12-01T12:00:00Z",
            },
          ]),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify([]), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const { unmount } = renderWithQuery(<ControlPage kind="policies" />);

    fireEvent.change(await screen.findByLabelText("Policy name"), {
      target: { value: "Strict Carbon Cap" },
    });
    fireEvent.change(screen.getByLabelText("Description"), {
      target: { value: "Keep burn under 125/hr" },
    });
    fireEvent.change(screen.getByLabelText("Max hourly cost ($)"), {
      target: { value: "125" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Create policy version/i }));

    await waitFor(() => {
      const postCall = fetchMock.mock.calls.find(
        ([url, init]) =>
          String(url).endsWith("/policies") && init?.method === "POST",
      );
      expect(postCall).toBeDefined();
      const body = JSON.parse(String(postCall?.[1]?.body));
      expect(body.name).toBe("Strict Carbon Cap");
      expect(body.rules.max_hourly_cost).toBe(125);
    });

    unmount();
    renderWithQuery(<ControlPage kind="models" />);
    expect(
      await screen.findByText(/MAE 1\.25 · RMSE 1\.8 · Cov 90%/i),
    ).toBeInTheDocument();
  });
});

"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { API_BASE_URL } from "@/lib/api";

const channelByPage: Record<string, string> = {
  dashboard: "telemetry",
  infrastructure: "telemetry",
  nodes: "telemetry",
  workloads: "telemetry",
  forecasting: "metrics",
  risks: "risks",
  decisions: "decisions",
  simulation: "simulation",
  experiments: "experiments",
  replay: "decisions",
  policies: "decisions",
  models: "metrics",
  audit: "decisions",
  settings: "telemetry",
};

const primaryPathByPage: Record<string, string> = {
  dashboard: "/metrics/summary",
  risks: "/risks",
  decisions: "/decisions",
  simulation: "/simulation",
  experiments: "/experiments",
};

export type LiveConnectionState = "connecting" | "live" | "reconnecting";

export function useLiveUpdates(page: string, authenticated: boolean) {
  const queryClient = useQueryClient();
  const [state, setState] = useState<LiveConnectionState>("connecting");

  useEffect(() => {
    if (!authenticated || typeof WebSocket === "undefined") return;

    let socket: WebSocket | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;
    let stopped = false;
    let retries = 0;
    const channel = channelByPage[page] ?? "telemetry";
    const primaryPath = primaryPathByPage[page];
    const wsBaseUrl = API_BASE_URL.replace(/^http/, "ws");

    function connect() {
      if (stopped) return;
      setState(retries ? "reconnecting" : "connecting");
      // Browser sends the HTTP-only arva_access_token cookie on the WS handshake;
      // no secret token is exposed in the URL query string.
      socket = new WebSocket(`${wsBaseUrl}/ws/${channel}`);

      socket.onopen = () => {
        retries = 0;
        setState("live");
      };
      socket.onmessage = (message) => {
        try {
          const payload = JSON.parse(String(message.data)) as {
            type?: string;
            data?: unknown;
          };
          if (payload.type === "snapshot" && payload.data !== undefined && primaryPath) {
            if (page === "simulation" && typeof payload.data === "object" && payload.data !== null) {
              const simPayload = payload.data as { summary?: unknown };
              if (simPayload.summary !== undefined) {
                queryClient.setQueryData(["control", "/simulation"], simPayload.summary);
              }
            } else {
              queryClient.setQueryData(["control", primaryPath], payload.data);
            }
          } else if (payload.type === "event") {
            void queryClient.invalidateQueries({
              queryKey: ["control"],
              predicate: (query) => !primaryPath || query.queryKey[1] !== primaryPath,
            });
          }
        } catch {
          // A malformed live message must not break the REST polling fallback.
        }
      };
      socket.onclose = () => {
        if (stopped) return;
        retries += 1;
        setState("reconnecting");
        retryTimer = setTimeout(connect, Math.min(1_000 * 2 ** retries, 15_000));
      };
      socket.onerror = () => socket?.close();
    }

    connect();
    return () => {
      stopped = true;
      if (retryTimer) clearTimeout(retryTimer);
      socket?.close();
    };
  }, [authenticated, page, queryClient]);

  return state;
}

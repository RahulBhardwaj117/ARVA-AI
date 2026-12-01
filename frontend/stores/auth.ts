"use client";

import { create } from "zustand";
import { getCurrentUser } from "@/lib/api";
import type { User } from "@/lib/types";

interface AuthState {
  user: User | null;
  hydrated: boolean;
  hydrate: () => void;
  setSession: (user: User) => void;
  clearSession: () => void;
  setUser: (user: User) => void;
}

let inflightHydration: Promise<void> | null = null;

export const useAuthStore = create<AuthState>((set, get) => ({
  user: null,
  hydrated: false,
  hydrate: () => {
    if (typeof window === "undefined") {
      return;
    }
    if (get().user) {
      if (!get().hydrated) {
        set({ hydrated: true });
      }
      return;
    }
    if (inflightHydration) {
      return;
    }
    inflightHydration = getCurrentUser()
      .then((user) => {
        set({ user, hydrated: true });
      })
      .catch(() => {
        set({ user: null, hydrated: true });
      })
      .finally(() => {
        inflightHydration = null;
      });
  },
  setSession: (user) => {
    inflightHydration = null;
    set({ user, hydrated: true });
  },
  clearSession: () => {
    inflightHydration = null;
    set({ user: null, hydrated: true });
  },
  setUser: (user) => {
    set({ user });
  },
}));

import type { UserRole } from "./types";

export type Permission =
  | "manage_users"
  | "operate_infrastructure"
  | "submit_workload"
  | "view_platform"
  | "view_audit"
  | "manage_policies"
  | "manage_simulation"
  | "manage_decisions"
  | "run_experiments";

const ROLE_PERMISSIONS: Record<UserRole, ReadonlySet<Permission>> = {
  administrator: new Set<Permission>([
    "manage_users",
    "operate_infrastructure",
    "submit_workload",
    "view_platform",
    "view_audit",
    "manage_policies",
    "manage_simulation",
    "manage_decisions",
    "run_experiments",
  ]),
  infrastructure_operator: new Set<Permission>([
    "operate_infrastructure",
    "submit_workload",
    "view_platform",
    "view_audit",
    "manage_simulation",
    "manage_decisions",
    "run_experiments",
  ]),
  ai_engineer: new Set<Permission>([
    "submit_workload",
    "view_platform",
    "run_experiments",
  ]),
  researcher: new Set<Permission>([
    "submit_workload",
    "view_platform",
    "run_experiments",
  ]),
  viewer: new Set<Permission>(["view_platform"]),
  auditor: new Set<Permission>(["view_platform", "view_audit"]),
};

export function hasPermission(
  role: UserRole | undefined | null,
  permission: Permission,
): boolean {
  if (!role) return false;
  return ROLE_PERMISSIONS[role]?.has(permission) ?? false;
}

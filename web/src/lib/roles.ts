import type { MsgKey } from "../i18n";
import type { BadgeTone } from "../ui/Badge";

/** 研发体系角色：label 走 i18n，tone 用于列表徽标；People 与 ProfileModal 共用。 */
export const ROLES: { value: string; label: MsgKey; tone: BadgeTone }[] = [
  { value: "project_lead", label: "people.role.projectLead", tone: "violet" },
  { value: "pm", label: "people.role.pm", tone: "info" },
  { value: "product", label: "people.role.product", tone: "info" },
  { value: "tech_lead", label: "people.role.techLead", tone: "violet" },
  { value: "dev", label: "people.role.dev", tone: "success" },
  { value: "qa", label: "people.role.qa", tone: "warning" },
];

export const ROLE_LABEL: Record<string, MsgKey> = {
  ...Object.fromEntries(ROLES.map((r) => [r.value, r.label])),
  admin: "people.admin",
};

export function roleLabel(t: (k: MsgKey) => string, role: string): string {
  const key = ROLE_LABEL[role];
  return key ? t(key) : role;
}

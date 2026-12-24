import i18n from "../i18n";
import { confirm } from "../ui/confirmStore";

export { isDeepEqual } from "./compare";

/** 放弃未保存改动的统一确认框；危险的丢弃动作用 danger 样式。 */
export function confirmDiscard(): Promise<boolean> {
  return confirm({
    title: i18n.t("common.unsavedTitle"),
    description: i18n.t("common.unsavedDesc"),
    confirmText: i18n.t("common.discard"),
    danger: true,
  });
}

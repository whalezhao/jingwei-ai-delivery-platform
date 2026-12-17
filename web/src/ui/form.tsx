import { Info } from "lucide-react";
import {
  cloneElement,
  isValidElement,
  useId,
  useState,
  type ReactElement,
  type ReactNode,
} from "react";
import i18n from "../i18n";
import { Tooltip } from "../components/motion/tooltip";

export type Rule = { required?: boolean; message?: string };
type Errors = Record<string, string | undefined>;

/** 够用就好的表单状态：值、错误、重置、必填校验。不引第三方表单库。 */
export function useForm<T extends Record<string, any>>(initial: T) {
  const [values, setValues] = useState<T>(initial);
  const [errors, setErrors] = useState<Errors>({});

  const set = <K extends keyof T & string>(key: K, value: T[K]) => {
    setValues((prev) => ({ ...prev, [key]: value }));
    setErrors((prev) => ({ ...prev, [key]: undefined }));
  };

  const reset = (next: T = initial) => {
    setValues(next);
    setErrors({});
  };

  const validate = (rules: Record<string, Rule>) => {
    const next: Errors = {};
    for (const [key, rule] of Object.entries(rules)) {
      if (!rule.required) continue;
      const value = values[key as keyof T];
      const empty =
        value == null ||
        value === "" ||
        (Array.isArray(value) && value.length === 0);
      if (empty) next[key] = rule.message ?? i18n.t("common.required");
    }
    setErrors(next);
    return Object.keys(next).length === 0;
  };

  return { values, errors, set, reset, validate };
}

const NATIVE_FIELDS = new Set(["input", "select", "textarea"]);

/** 给没有内建 label/error 的控件（MultiSelect 等）补上同样的字段外壳。 */
export function Field({
  label,
  hint,
  tip,
  error,
  children,
}: {
  label: ReactNode;
  hint?: ReactNode;
  /** 悬浮说明：替代 antd Form.Item 的 tooltip 图标。 */
  tip?: ReactNode;
  error?: string;
  children: ReactNode;
}) {
  const reactId = useId();
  const descId = `${reactId}-desc`;
  const hasDesc = Boolean(error || hint);
  const childProps =
    isValidElement(children)
      ? (children.props as Record<string, any>)
      : undefined;
  // 只给真正的表单控件注入 label 关联；div/span 包装层不注入无意义的 id
  const inject =
    isValidElement(children) &&
    (typeof children.type !== "string" ||
      NATIVE_FIELDS.has(children.type as string));
  const controlId = inject ? (childProps?.id ?? reactId) : undefined;
  const control = inject
    ? cloneElement(children as ReactElement<any>, {
        id: controlId,
        "aria-describedby":
          [hasDesc ? descId : null, childProps?.["aria-describedby"]]
            .filter(Boolean)
            .join(" ") || undefined,
        "aria-invalid": error ? true : childProps?.["aria-invalid"],
      })
    : children;

  return (
    <div className="flex flex-col gap-1.5">
      <label
        htmlFor={controlId}
        className="flex items-center gap-1 px-1 text-sm font-medium text-foreground"
      >
        {label}
        {tip ? (
          <Tooltip content={tip}>
            <span className="text-muted-foreground">
              <Info className="size-3.5" aria-hidden="true" />
            </span>
          </Tooltip>
        ) : null}
      </label>
      {control}
      {error ? (
        <span id={descId} role="alert" className="px-1 text-xs text-destructive">
          {error}
        </span>
      ) : hint ? (
        <span id={descId} className="px-1 text-xs text-muted-foreground">
          {hint}
        </span>
      ) : null}
    </div>
  );
}

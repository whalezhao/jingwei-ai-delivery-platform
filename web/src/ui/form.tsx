import { Info } from "lucide-react";
import {
  cloneElement,
  useEffect,
  useRef,
  isValidElement,
  useId,
  useMemo,
  useState,
  type ReactElement,
  type ReactNode,
} from "react";
import i18n from "../i18n";
import { isDeepEqual } from "../lib/dirty";
import { Input } from "../components/motion/input";
import { Checkbox } from "../components/motion/checkbox";
import { Switch } from "../components/motion/switch";
import { MultiSelect } from "../components/motion/multi-select";
import AmSelect from "../components/AmSelect";
import SearchSelect from "./SearchSelect";
import Textarea from "./Textarea";
import EffortSelect from "./EffortSelect";
import AutoCompactSelect from "./AutoCompactSelect";
import { Tooltip } from "../components/motion/tooltip";

export const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
export const URL_PATTERN = /^https?:\/\/.+/i;
export const VAR_KEY_PATTERN = /^[A-Za-z_][A-Za-z0-9_]*$/;

export type Rule<T = any> = {
  required?: boolean;
  message?: string;
  /** 正则校验（仅对非空字符串生效） */
  pattern?: RegExp;
  /** 自定义校验：返回错误文案 / false 表示失败，true / undefined / null 表示通过 */
  validate?: (value: any, values: T) => string | boolean | undefined | null;
};
type Errors = Record<string, string | undefined>;

/** 够用就好的表单状态：值、错误、重置、必填校验、dirty。不引第三方表单库。 */
export function useForm<T extends Record<string, any>>(initial: T) {
  const [values, setValues] = useState<T>(initial);
  // baseline 随 reset 更新：打开编辑弹窗/加载数据后 reset 即认为干净
  const [baseline, setBaseline] = useState<T>(initial);
  const [errors, setErrors] = useState<Errors>({});
  const dirty = useMemo(() => !isDeepEqual(values, baseline), [values, baseline]);

  const set = <K extends keyof T & string>(key: K, value: T[K]) => {
    setValues((prev) => ({ ...prev, [key]: value }));
    setErrors((prev) => ({ ...prev, [key]: undefined }));
  };

  const reset = (next: T = initial) => {
    setValues(next);
    setBaseline(next);
    setErrors({});
  };

  const checkRule = (key: string, rule: Rule<T>, all: T): string | undefined => {
    const value = all[key];
    const empty =
      value == null || value === "" || (Array.isArray(value) && value.length === 0);
    if (empty) {
      return rule.required ? rule.message ?? i18n.t("common.required") : undefined;
    }
    if (rule.pattern && typeof value === "string" && !rule.pattern.test(value)) {
      return rule.message ?? i18n.t("common.invalid");
    }
    if (rule.validate) {
      const result = rule.validate(value, all);
      if (typeof result === "string") return result;
      if (result === false) return rule.message ?? i18n.t("common.invalid");
    }
    return undefined;
  };

  const validate = (rules: Record<string, Rule<T>>) => {
    const next: Errors = {};
    for (const [key, rule] of Object.entries(rules)) {
      const message = checkRule(key, rule, values);
      if (message) next[key] = message;
    }
    setErrors(next);
    return Object.keys(next).length === 0;
  };

  /** 交互后单字段校验（失焦/修改时用），不触发其他字段重算 */
  const validateField = (key: keyof T & string, rule: Rule<T>) => {
    const message = checkRule(key, rule, values);
    setErrors((prev) => {
      if (prev[key] === message) return prev;
      return { ...prev, [key]: message };
    });
    return !message;
  };

  return { values, errors, dirty, set, reset, validate, validateField };
}

const NATIVE_FIELDS = new Set(["input", "select", "textarea"]);

/** 接受 id / aria-describedby / aria-invalid 并透传到内部控件的表单控件。 */
const FIELD_CONTROLS = new Set<unknown>([
  Input,
  Textarea,
  Checkbox,
  Switch,
  SearchSelect,
  AmSelect,
  EffortSelect,
  AutoCompactSelect,
  MultiSelect,
]);

function isFieldControl(type: unknown) {
  return typeof type === "string"
    ? NATIVE_FIELDS.has(type)
    : FIELD_CONTROLS.has(type);
}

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
  const labelTextRef = useRef<HTMLSpanElement>(null);
  const [labelClipped, setLabelClipped] = useState(false);
  useEffect(() => {
    const el = labelTextRef.current;
    if (!el) return;
    const check = () => setLabelClipped(el.scrollWidth > el.clientWidth + 1);
    check();
    const observer = new ResizeObserver(check);
    observer.observe(el);
    return () => observer.disconnect();
  }, [label]);
  const hasDesc = Boolean(error || hint);
  const childProps =
    isValidElement(children)
      ? (children.props as Record<string, any>)
      : undefined;
  // 只给支持 label/aria 关联的表单控件注入；包装层与其他组件不注入悬空 id
  const inject = isValidElement(children) && isFieldControl(children.type);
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
        className="flex h-5 min-w-0 items-center gap-1 px-1 text-sm font-medium text-foreground"
      >
        {/* 标签保持单行对齐输入框；超长截断时悬停只展示完整 label，提示说明仍由右侧 ⓘ 按钮展示 */}
        <Tooltip content={label} disabled={!labelClipped}>
          <span ref={labelTextRef} className="min-w-0 truncate">
            {label}
          </span>
        </Tooltip>
        {tip ? (
          <Tooltip content={tip}>
            <span className="inline-flex shrink-0 items-center text-muted-foreground">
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

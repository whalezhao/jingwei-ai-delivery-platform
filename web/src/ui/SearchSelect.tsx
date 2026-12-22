import { Fragment, useState, type CSSProperties, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Combobox } from "../components/motion/combobox/context";
import { ComboboxContent } from "../components/motion/combobox/content";
import {
  ComboboxInput,
  ComboboxTrigger,
  ComboboxValue,
} from "../components/motion/combobox/trigger";
import {
  ComboboxEmpty,
  ComboboxGroup,
  ComboboxItem,
  ComboboxLabel,
  ComboboxList,
} from "../components/motion/combobox/list";
import { cn } from "@/lib/utils";

/** 空值也必须走受控字符串，否则 Combobox 会切回非受控内部状态。 */
const CLEAR = "__clear__";

export interface SearchSelectOption {
  value: string | number;
  label: string;
  /** 可选分组名（如下拉里区分分支 / 标签），同组项连续展示并带组标题。 */
  group?: string;
}

/** 表单里的单选下拉：可搜索、可清空，值保持原始 number/string。 */
export default function SearchSelect({
  value,
  onChange,
  options,
  placeholder,
  searchPlaceholder,
  clearable = false,
  allowCustom = false,
  disabled = false,
  onOpen,
  leftIcon,
  className,
  style,
}: {
  value: string | number | null | undefined;
  onChange: (value: string | number | null) => void;
  options: SearchSelectOption[];
  placeholder?: string;
  searchPlaceholder?: string;
  clearable?: boolean;
  /** 允许把搜索框里的任意输入作为值（回车/点击「使用 …」），兼容手输。 */
  allowCustom?: boolean;
  disabled?: boolean;
  onOpen?: () => void;
  leftIcon?: ReactNode;
  className?: string;
  style?: CSSProperties;
}) {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const grouped = new Map<string | undefined, SearchSelectOption[]>();
  for (const option of options) {
    const list = grouped.get(option.group);
    if (list) list.push(option);
    else grouped.set(option.group, [option]);
  }
  const custom = query.trim();
  const showCustom =
    allowCustom &&
    custom.length > 0 &&
    !options.some((o) => String(o.value) === custom);
  const renderOption = (option: SearchSelectOption) => (
    <ComboboxItem
      key={String(option.value)}
      value={String(option.value)}
      textValue={option.label}
    >
      {option.label}
    </ComboboxItem>
  );
  return (
    <div className="min-w-0" style={style}>
      <Combobox
        value={value == null ? "" : String(value)}
        onValueChange={(v) => {
          if (v === CLEAR) return onChange(null);
          const option = options.find((o) => String(o.value) === v);
          onChange(option ? option.value : v);
        }}
        query={query}
        onQueryChange={setQuery}
        onOpenChange={(open) => open && onOpen?.()}
        disabled={disabled}
      >
        <ComboboxTrigger
          className={cn(
            "h-9 min-w-0 rounded-lg bg-card px-2.5 text-[13px]",
            className,
          )}
        >
          <span className="flex min-w-0 items-center gap-1.5">
            {leftIcon ? (
              <span className="shrink-0 text-muted-foreground [&_svg]:size-4">
                {leftIcon}
              </span>
            ) : null}
            <ComboboxValue>
              {(current, label) =>
                label != null ? (
                  label
                ) : current ? (
                  <span className="font-mono text-[12px]">{current}</span>
                ) : (
                  <span className="text-muted-foreground">{placeholder}</span>
                )
              }
            </ComboboxValue>
          </span>
        </ComboboxTrigger>
        <ComboboxContent>
          <div className="border-b border-border p-1.5">
            <ComboboxInput
              placeholder={
                searchPlaceholder ?? placeholder ?? t("common.search")
              }
              wrapperClassName="rounded-lg bg-muted/50 px-2"
              className="h-8 text-sm outline-none placeholder:text-muted-foreground"
            />
          </div>
          <ComboboxList>
            {clearable ? (
              <ComboboxItem value={CLEAR} textValue={t("common.clear")}>
                {t("common.clear")}
              </ComboboxItem>
            ) : null}
            {Array.from(grouped, ([group, items]) =>
              group ? (
                <ComboboxGroup key={group}>
                  <ComboboxLabel>{group}</ComboboxLabel>
                  {items.map(renderOption)}
                </ComboboxGroup>
              ) : (
                <Fragment key="__ungrouped__">{items.map(renderOption)}</Fragment>
              ),
            )}
            {showCustom ? (
              <ComboboxItem
                key="__custom__"
                value={custom}
                textValue={custom}
                keywords={[custom]}
              >
                {t("common.useValue", { value: custom })}
              </ComboboxItem>
            ) : null}
            <ComboboxEmpty>{t("common.noData")}</ComboboxEmpty>
          </ComboboxList>
        </ComboboxContent>
      </Combobox>
    </div>
  );
}

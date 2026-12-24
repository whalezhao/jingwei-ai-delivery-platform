import { Combobox } from "../components/motion/combobox/context";
import { ComboboxContent } from "../components/motion/combobox/content";
import {
  ComboboxInput,
  ComboboxTrigger,
} from "../components/motion/combobox/trigger";
import { ComboboxItem, ComboboxList } from "../components/motion/combobox/list";
import { cn } from "@/lib/utils";

const ALL = "__all__";

/** 顶栏全局筛选：可搜索、带「全部」项，值仍以 number | null 对外。 */
export default function FilterSelect({
  value,
  onChange,
  options,
  placeholder,
  allLabel,
  className,
}: {
  value: number | null;
  onChange: (value: number | null) => void;
  options: { value: number; label: string }[];
  placeholder: string;
  allLabel: string;
  className?: string;
}) {
  const items = [{ value: ALL, label: allLabel }, ...options.map((o) => ({ value: String(o.value), label: o.label }))];

  return (
    <Combobox
      value={value == null ? ALL : String(value)}
      onValueChange={(v) => onChange(v === ALL ? null : Number(v))}
    >
      <ComboboxTrigger
        className={cn(
          "h-9 min-w-0 rounded-lg bg-card px-2.5 text-[0.8125rem]",
          className,
        )}
      >
        <ComboboxInput
          aria-label={placeholder}
          placeholder={placeholder}
          showIcon={false}
          wrapperClassName="min-w-0"
          className="min-w-0"
        />
      </ComboboxTrigger>
      <ComboboxContent>
        <ComboboxList>
          {items.map((item) => (
            <ComboboxItem
              key={item.value}
              value={item.value}
              textValue={item.label}
            >
              {item.label}
            </ComboboxItem>
          ))}
        </ComboboxList>
      </ComboboxContent>
    </Combobox>
  );
}
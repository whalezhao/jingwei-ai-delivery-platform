import { useId, type TextareaHTMLAttributes } from "react";
import { cn } from "@/lib/utils";

export interface TextareaProps
  extends Omit<TextareaHTMLAttributes<HTMLTextAreaElement>, "value" | "onChange" | "className"> {
  label?: string;
  value?: string;
  onChange?: (value: string) => void;
  error?: string;
  className?: string;
}

/** beUI Input 没有 textarea 形态：补一个同样外观的多行输入。 */
export default function Textarea({
  label,
  value = "",
  onChange,
  error,
  className,
  rows = 4,
  id: idProp,
  "aria-describedby": ariaDescribedBy,
  "aria-invalid": ariaInvalid,
  ...rest
}: TextareaProps) {
  const autoId = useId();
  const id = idProp ?? autoId;
  const errorId = `${id}-error`;
  const describedBy =
    [error ? errorId : null, ariaDescribedBy].filter(Boolean).join(" ") ||
    undefined;
  return (
    <div className={cn("flex flex-col gap-1.5", className)}>
      {label ? (
        <label
          htmlFor={id}
          className="px-1 text-sm font-medium text-foreground"
        >
          {label}
        </label>
      ) : null}
      <textarea
        {...rest}
        id={id}
        rows={rows}
        value={value}
        aria-invalid={error ? true : ariaInvalid}
        aria-describedby={describedBy}
        onChange={(e) => onChange?.(e.target.value)}
        className={cn(
          "w-full resize-y rounded-lg border border-border-strong bg-card px-3 py-2 text-sm leading-relaxed outline-none placeholder:text-muted-foreground focus-visible:border-primary focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-inset",
          error && "border-destructive",
        )}
      />
      {error ? (
        <span id={errorId} role="alert" className="px-1 text-xs text-destructive">
          {error}
        </span>
      ) : null}
    </div>
  );
}
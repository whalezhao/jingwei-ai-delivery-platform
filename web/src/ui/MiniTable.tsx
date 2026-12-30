import { useEffect, useRef, useState, type ReactNode } from "react";
import { Table, type TableColumn } from "../components/motion/table";

/**
 * 统计/明细用的小表：
 * 高度贴合实际渲染出的 <table> 高度（并补偿可能存在的横向滚动条厚度），
 * 内容能放下时绝不出内部纵向滚动条；超行数时在表内滚动。
 */
export default function MiniTable<T extends object>({
  data,
  columns,
  rowKey,
  rowHeight = 32,
  maxRows = 10,
  loading = false,
  emptyText,
}: {
  data: T[];
  columns: TableColumn<T>[];
  rowKey: keyof T | ((row: T) => string | number);
  rowHeight?: number;
  maxRows?: number;
  loading?: boolean;
  emptyText?: ReactNode;
}) {
  const hostRef = useRef<HTMLDivElement>(null);
  const [naturalHeight, setNaturalHeight] = useState<number | null>(null);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const measure = () => {
      const table = host.querySelector("table");
      const scroller = host.querySelector<HTMLElement>("[data-table-scroll]");
      if (!table || !scroller) return;
      // table.offsetHeight 与容器高度无关；补偿横向滚动条（offsetHeight - clientHeight）防止其偷占纵向空间
      const hbar = scroller.offsetHeight - scroller.clientHeight;
      const next = Math.ceil(table.offsetHeight + hbar + 2);
      setNaturalHeight((prev) => (prev === next ? prev : next));
    };
    measure();
    const table = host.querySelector("table");
    const observer = new ResizeObserver(measure);
    if (table) observer.observe(table);
    window.addEventListener("resize", measure);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", measure);
    };
  }, [data.length, loading, maxRows, columns.length]);

  const getRowId =
    typeof rowKey === "function"
      ? (row: T) => String(rowKey(row))
      : (row: T) => String(row[rowKey]);

  // 表头与数据行同高 rowHeight，另预留边框与横向滚动条高度（约 14px），避免上限刚好卡掉滚动条高度
  const maxHeight = rowHeight * (maxRows + 1) + 16;
  const height =
    naturalHeight != null
      ? Math.min(naturalHeight, maxHeight)
      : Math.min(rowHeight * (Math.min(Math.max(data.length, 1), maxRows) + 1) + 6, maxHeight);

  return (
    <div ref={hostRef} className="mini-table w-full shrink-0">
      <Table<T>
        data={data}
        columns={columns}
        getRowId={getRowId}
        minColumnWidth={36}
        rowHeight={rowHeight}
        height={height}
        loading={loading}
        skeletonRows={Math.min(Math.max(data.length, 1), maxRows)}
        emptyState={emptyText}
        className="rounded-lg bg-card"
      />
    </div>
  );
}

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import {
  Table,
  useRootFontSize,
  type SortState,
  type TableColumn,
} from "../components/motion/table";
import { Pagination } from "../components/motion/pagination";
import { Popover, PopoverContent, PopoverTrigger } from "../components/motion/popover";
import { cn } from "@/lib/utils";

export interface DataTableColumn<T> {
  title: ReactNode;
  dataIndex?: keyof T & string;
  key?: string;
  width?: number;
  align?: "left" | "center" | "right";
  render?: (value: any, row: T, index: number) => ReactNode;
  sortable?: boolean;
  sortValue?: (row: T) => string | number;
}

export interface DataTableProps<T> {
  rowKey: keyof T | ((row: T) => string | number);
  dataSource: T[];
  columns: DataTableColumn<T>[];
  loading?: boolean;
  onRowClick?: (row: T) => void;
  emptyText?: ReactNode;
  rowHeight?: number;
  defaultPageSize?: number;
  pageSizeOptions?: number[];
  className?: string;
  /** 服务端分页：传当前页与总数后，表格不再本地切页，也隐藏每页条数。 */
  serverPagination?: {
    page: number;
    total: number;
    pageSize?: number;
    onPageChange: (page: number) => void;
  };
  /** 过滤条件 / 搜索词变化时传新值：表格回到第一页。 */
  resetPageKey?: string | number | boolean | null;
  /** 排序变化（含服务端分页：可透传给后端查询）。 */
  onSortChange?: (sort: SortState | null) => void;
  /** 填充父容器高度（抽屉/分栏内表格）：用 ResizeObserver 跟随容器，避免双层滚动。 */
  fill?: boolean;
}

const PAGE_SIZE_STORAGE_KEY = "vega_table_page_size";

function readStoredPageSize(options: number[], fallback: number): number {
  if (typeof window === "undefined") return fallback;
  try {
    const stored = Number(window.localStorage.getItem(PAGE_SIZE_STORAGE_KEY));
    return options.includes(stored) ? stored : fallback;
  } catch {
    return fallback;
  }
}

/**
 * beUI Table 的应用层包装：列映射、定高虚拟滚动、分页脚、行点击、空态。
 * 表格内部滚动；高度按卡片在视口中的位置算，窗口变化时重算。
 */
export default function DataTable<T extends object>({
  rowKey,
  dataSource,
  columns,
  loading = false,
  onRowClick,
  emptyText,
  rowHeight = 52,
  defaultPageSize = 20,
  pageSizeOptions = [10, 20, 50, 100],
  className,
  serverPagination,
  resetPageKey,
  onSortChange,
  fill = false,
}: DataTableProps<T>) {
  const { t } = useTranslation();
  const rootFontSize = useRootFontSize();
  // 行高随根字号缩放（等价 rem 实测），用户调大浏览器字号时行高同步增长
  const resolvedRowHeight = Math.max(1, Math.round(rowHeight * (rootFontSize / 16)));
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(() =>
    readStoredPageSize(pageSizeOptions, defaultPageSize),
  );
  const [sort, setSort] = useState<SortState | null>(null);
  const [sizeOpen, setSizeOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const footerRef = useRef<HTMLDivElement>(null);
  const prevResetKey = useRef(resetPageKey);
  const [height, setHeight] = useState(440);
  // 定高行里被省略号截断的内容，悬停时给出完整文本
  const [tip, setTip] = useState<{
    text: string;
    x: number;
    y: number;
    above: boolean;
  } | null>(null);
  const tipCell = useRef<HTMLElement | null>(null);
  const hideTip = () => {
    tipCell.current = null;
    setTip(null);
  };
  const inspectForTip = (rawTarget: EventTarget | null) => {
    const target = rawTarget as HTMLElement | null;
    if (!target) return hideTip();
    // 单元格里的控件自己带标签，别再弹一层
    if (target.closest("button,a,input,select,textarea,[role='combobox']")) return hideTip();
    const td = target.closest("td") as HTMLElement | null;
    if (!td) return hideTip();
    if (td === tipCell.current) return;
    const clipped =
      td.scrollWidth > td.clientWidth + 2
        ? td
        : [...td.querySelectorAll<HTMLElement>("span, div, p")].find(
            (el) => el.scrollWidth > el.clientWidth + 2,
          );
    const text = (clipped?.textContent || "").trim();
    if (!clipped || !text) return hideTip();
    const rect = td.getBoundingClientRect();
    const above = window.innerHeight - rect.bottom < 72;
    tipCell.current = td;
    setTip({
      text,
      x: Math.max(8, Math.min(rect.left, window.innerWidth - 308)),
      y: above ? rect.top - 6 : rect.bottom + 6,
      above,
    });
  };
  const showTip = (event: { target: EventTarget | null }) => {
    inspectForTip(event.target);
  };

  const isServer = Boolean(serverPagination);
  const currentPage = serverPagination?.page ?? page;
  const currentPageSize = serverPagination?.pageSize ?? pageSize;
  const total = serverPagination?.total ?? dataSource.length;
  const totalPages = Math.max(1, Math.ceil(total / currentPageSize));
  const visibleRowCount = Math.max(0, Math.min(currentPageSize, total - (currentPage - 1) * currentPageSize));
  useEffect(() => {
    if (!isServer && page > totalPages) setPage(totalPages);
  }, [isServer, page, totalPages]);

  useEffect(() => {
    if (prevResetKey.current === resetPageKey) return;
    prevResetKey.current = resetPageKey;
    if (isServer) {
      if (serverPagination && serverPagination.page !== 1) {
        serverPagination.onPageChange(1);
      }
    } else {
      setPage(1);
    }
  }, [resetPageKey, isServer, serverPagination]);

  useEffect(() => {
    if (fill) {
      const el = rootRef.current;
      if (!el) return;
      const measure = () => {
        const total = el.clientHeight;
        const footer = footerRef.current?.offsetHeight ?? 0;
        if (total > 0) setHeight(Math.max(180, total - footer));
      };
      measure();
      const observer = new ResizeObserver(measure);
      observer.observe(el);
      if (footerRef.current) observer.observe(footerRef.current);
      window.addEventListener("resize", measure);
      return () => {
        observer.disconnect();
        window.removeEventListener("resize", measure);
      };
    }
    let raf = 0;
    const measure = () => {
      const root = rootRef.current;
      // 非激活 Tab 面板处于 display:none，getBoundingClientRect 全为 0，此时跳过测量避免把表撑成视口高度
      if (!root || root.getClientRects().length === 0) return;
      const top = root.getBoundingClientRect().top;
      const scroller = root.closest<HTMLElement>("[data-app-scroll]");
      // 底部可用边界 = min(壳层滚动区底边, 窗口底) 再扣除各级祖先元素的内边距/边框/底部 margin，
      // 这样卡片带 p-4、Tab 面板带 mb-3 等场景都不会被表体往下顶出 10~20px 的外层滚动条
      let bottomLimit = Math.min(
        scroller ? scroller.getBoundingClientRect().bottom : window.innerHeight,
        window.innerHeight,
      );
      let node: HTMLElement | null = root;
      while (node) {
        const cs = getComputedStyle(node);
        bottomLimit -=
          (parseFloat(cs.paddingBottom) || 0) +
          (parseFloat(cs.borderBottomWidth) || 0) +
          (parseFloat(cs.marginBottom) || 0);
        node = node.parentElement;
      }
      bottomLimit -= 8;
      const footer = footerRef.current?.getBoundingClientRect().height ?? 44;
      const availHeight = Math.max(180, Math.round(bottomLimit - top - footer - 2));
      // 行数少时高度贴合内容，避免 1~2 行数据下面留出一大块空白；行数多时撑满可视区并在表内滚动
      const naturalHeight = Math.ceil(resolvedRowHeight + 1 + visibleRowCount * resolvedRowHeight) + 2;
      setHeight(Math.min(availHeight, Math.max(180, naturalHeight)));
    };
    const scheduleMeasure = () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(measure);
    };
    measure();
    const scroller = rootRef.current?.closest<HTMLElement>("[data-app-scroll]");
    const observer = new ResizeObserver(scheduleMeasure);
    if (scroller) observer.observe(scroller);
    if (footerRef.current) observer.observe(footerRef.current);
    window.addEventListener("resize", scheduleMeasure);
    return () => {
      cancelAnimationFrame(raf);
      observer.disconnect();
      window.removeEventListener("resize", scheduleMeasure);
    };
  }, [fill, visibleRowCount, resolvedRowHeight]);

  // 排序必须在切页之前：先对全量排序，再按当前页切片；服务端分页对当前页排序并透传排序状态。
  const sortedSource = useMemo(() => {
    if (!sort) return dataSource;
    const target = columns.findIndex(
      (column, i) => (column.key ?? String(column.dataIndex ?? i)) === sort.key,
    );
    if (target < 0) return dataSource;
    const column = columns[target];
    const valueOf = (row: T): string | number => {
      if (column.sortValue) return column.sortValue(row);
      if (!column.dataIndex) return "";
      const v = row[column.dataIndex as keyof T] as unknown;
      return typeof v === "number" ? v : String(v ?? "");
    };
    const copy = [...dataSource];
    copy.sort((a, b) => {
      const av = valueOf(a);
      const bv = valueOf(b);
      const cmp =
        typeof av === "number" && typeof bv === "number"
          ? av - bv
          : String(av).localeCompare(String(bv));
      return sort.direction === "asc" ? cmp : -cmp;
    });
    return copy;
  }, [dataSource, columns, sort]);

  const pageRows = useMemo(
    () => (isServer ? sortedSource : sortedSource.slice((page - 1) * pageSize, page * pageSize)),
    [isServer, sortedSource, page, pageSize],
  );

  // 渲染函数需要行号；对象引用在列表里唯一，用它建索引。
  const indexOf = useMemo(() => new Map(dataSource.map((row, i) => [row, i])), [dataSource]);

  const tableColumns: TableColumn<T>[] = useMemo(
    () =>
      columns.map((column, i) => {
        const key = column.key ?? String(column.dataIndex ?? i);
        return {
          key,
          header: column.title,
          align: column.align,
          width: column.width ? `${column.width}px` : undefined,
          sortable: column.sortable,
          sortValue:
            column.sortValue ??
            (column.dataIndex
              ? (row: T) => row[column.dataIndex as keyof T] as string | number
              : undefined),
          cell: column.render
            ? (row: T) =>
                column.render!(
                  column.dataIndex ? row[column.dataIndex] : undefined,
                  row,
                  indexOf.get(row) ?? 0,
                )
            : undefined,
        };
      }),
    [columns, indexOf],
  );

  // 截断单元格：键盘聚焦可读（tabIndex + title），触屏点按也给出完整文本提示
  useEffect(() => {
    const root = rootRef.current;
    if (!root) return;
    const mark = () => {
      root.querySelectorAll<HTMLElement>("td").forEach((td) => {
        const inner = [...td.querySelectorAll<HTMLElement>("span, div, p")].some(
          (el) => el.scrollWidth > el.clientWidth + 2,
        );
        const clipped = td.scrollWidth > td.clientWidth + 2 || inner;
        if (clipped) {
          const text = td.textContent?.trim() ?? "";
          if (!text) return;
          td.tabIndex = 0;
          td.dataset.truncated = "1";
          if (!td.title) td.title = text;
        } else if (td.dataset.truncated) {
          td.removeAttribute("tabindex");
          delete td.dataset.truncated;
          td.removeAttribute("title");
        }
      });
    };
    const raf = requestAnimationFrame(mark);
    const observer = new ResizeObserver(mark);
    observer.observe(root);
    return () => {
      cancelAnimationFrame(raf);
      observer.disconnect();
    };
  }, [pageRows, height, sort, pageSize]);

  const getRowId =
    typeof rowKey === "function"
      ? (row: T) => String(rowKey(row))
      : (row: T) => String(row[rowKey]);

  return (
    <div
      ref={rootRef}
      onPointerOver={showTip}
      onPointerDown={showTip}
      onPointerLeave={hideTip}
      onFocusCapture={showTip}
      onBlurCapture={hideTip}
      onScrollCapture={hideTip}
      className={cn(
        "overflow-hidden rounded-xl border border-border bg-card",
        fill && "flex h-full min-h-0 flex-col",
        className,
      )}
    >
      <Table<T>
        data={pageRows}
        columns={tableColumns}
        getRowId={(row) => getRowId(row)}
        rowHeight={resolvedRowHeight}
        height={height}
        loading={loading && dataSource.length === 0}
        sort={sort}
        onSortChange={(next) => {
          setSort(next);
          onSortChange?.(next);
        }}
        onRowClick={onRowClick}
        emptyState={emptyText ?? t("common.noData")}
        className="rounded-none border-0 bg-card"
      />
      <div
        ref={footerRef}
        className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-t border-border px-3 py-2 text-xs text-muted-foreground"
      >
        <span>{t("pagination.total", { total })}</span>
        <div className="flex flex-wrap items-center justify-end gap-2">
          <Pagination
            totalPages={totalPages}
            page={currentPage}
            onPageChange={serverPagination?.onPageChange ?? setPage}
            className="[&_button]:h-7 [&_button]:min-w-7 [&_a]:h-7 [&_a]:min-w-7"
          />
          {serverPagination ? null : (
            <Popover
              open={sizeOpen}
              onOpenChange={setSizeOpen}
              align="end"
              side="top"
              sideOffset={8}
            >
              <PopoverTrigger>
                <button
                  type="button"
                  className="h-7 rounded-lg border border-border px-2 tabular-nums text-muted-foreground transition-colors hover:border-(--color-border-strong) hover:text-foreground"
                >
                  {t("pagination.perPage", { n: pageSize })}
                </button>
              </PopoverTrigger>
              <PopoverContent className="w-28 p-1">
                {pageSizeOptions.map((size) => (
                  <button
                    key={size}
                    type="button"
                    onClick={() => {
                      setPageSize(size);
                      try {
                        window.localStorage.setItem(PAGE_SIZE_STORAGE_KEY, String(size));
                      } catch {
                        // 存储不可用不影响本次切换
                      }
                      setPage(1);
                      setSizeOpen(false);
                    }}
                    className={cn(
                      "flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left text-sm transition-colors hover:bg-muted",
                      size === pageSize ? "text-foreground" : "text-muted-foreground",
                    )}
                  >
                    {size}
                    {size === pageSize ? <span className="text-primary">•</span> : null}
                  </button>
                ))}
              </PopoverContent>
            </Popover>
          )}
        </div>
      </div>
      {tip ? (
        <div
          role="tooltip"
          className="pointer-events-none fixed z-[var(--z-popover)] max-w-[300px] rounded-lg bg-foreground px-2.5 py-1.5 text-[0.6875rem] leading-4 break-words text-background shadow-lg"
          style={{
            left: tip.x,
            top: tip.y,
            transform: tip.above ? "translateY(-100%)" : undefined,
          }}
        >
          {tip.text}
        </div>
      ) : null}
    </div>
  );
}

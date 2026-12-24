/** 测试任务处于排队或执行中（qa 任务枚举不含 active，旧代码用 active 永不命中）。 */
export function isActiveTaskStatus(status: string | null | undefined): boolean {
  return status === "queued" || status === "running";
}

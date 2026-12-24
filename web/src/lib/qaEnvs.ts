/** 与后端 qa.app.environments.DEFAULT_ENVIRONMENT 一致；默认环境在任务环境选择里单独展示。 */
export const QA_DEFAULT_ENV = "默认";

export type NamedEnv = { name: string };

/**
 * 多系统任务可选环境：取各系统环境名的交集，并去掉默认环境（默认项始终单独提供）。
 * 后端要求同名环境在每个系统都存在，缺一个就整体拒绝，所以前端只展示交集。
 */
export function intersectEnvNames(lists: NamedEnv[][]): string[] {
  if (!lists.length) return [];
  const common = lists.slice(1).reduce(
    (acc, list) => acc.filter((n) => list.some((e) => e.name === n)),
    lists[0].map((e) => e.name),
  );
  return common.filter((n) => n !== QA_DEFAULT_ENV);
}

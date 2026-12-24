import type { MsgKey } from "../i18n";
import type { QaVar, QaVarInput, QaVarMode } from "../qa";

/** 环境变量抽屉的一行：保留原值/模式，记录是否改过值，避免密钥回显与误清空。 */
export interface EnvVarRow {
  uid: string;
  /** 已保存变量在服务端的 id；新增行留空 */
  id: string;
  key: string;
  /** 已保存变量的原始 key，删除时写 clear tombstone 用 */
  originalKey: string | null;
  /** 明文固定值直接展示；密钥/随机值初始为空，只有用户输入后才有值 */
  value: string;
  valueDirty: boolean;
  valueMode: QaVarMode;
  randomLength: number | null;
  isSecret: boolean;
  valueSet: boolean;
  description: string;
}

export type EnvVarKeyError = "required" | "invalid" | "duplicate";

export const ENV_VAR_KEY_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;

export const ENV_VAR_KEY_ERROR_KEYS: Record<EnvVarKeyError, MsgKey> = {
  required: "qa.env.varKeyRequired",
  invalid: "qa.env.varKeyInvalid",
  duplicate: "qa.env.varKeyDuplicate",
};

let uidSeed = 0;

export function nextEnvVarUid(): string {
  uidSeed += 1;
  return `env-var-${uidSeed}`;
}

export function emptyEnvVarRow(uid = nextEnvVarUid()): EnvVarRow {
  return {
    uid,
    id: "",
    key: "",
    originalKey: null,
    value: "",
    valueDirty: false,
    valueMode: "fixed",
    randomLength: null,
    isSecret: false,
    valueSet: false,
    description: "",
  };
}

export function envVarsToRows(vars: QaVar[], makeUid: () => string = nextEnvVarUid): EnvVarRow[] {
  return vars.map((v) => ({
    uid: makeUid(),
    id: v.id ?? "",
    key: v.key,
    originalKey: v.key,
    value: v.value ?? "",
    valueDirty: false,
    valueMode: v.value_mode ?? "fixed",
    randomLength: v.random_length ?? null,
    isSecret: v.is_secret,
    valueSet: v.value_set,
    description: v.description ?? "",
  }));
}

/** 校验 key 格式与重复；空 key 也报错，不再静默过滤。 */
export function validateEnvVarKeys(rows: EnvVarRow[]): Record<string, EnvVarKeyError> {
  const errors: Record<string, EnvVarKeyError> = {};
  const counts = new Map<string, number>();
  for (const row of rows) {
    const key = row.key.trim();
    if (key) counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  for (const row of rows) {
    const key = row.key.trim();
    if (!key) errors[row.uid] = "required";
    else if (!ENV_VAR_KEY_RE.test(key)) errors[row.uid] = "invalid";
    else if ((counts.get(key) ?? 0) > 1) errors[row.uid] = "duplicate";
  }
  return errors;
}

/**
 * 组装 PUT /api/environments/:id/variables 的 payload。
 * - 明文固定值必须回传当前值：后端对非密钥无条件 `row.value = item.value or ""`，省略即清空。
 * - 密钥/随机模式未编辑时省略 value，配合后端「留空不改」保持原值。
 * - 已删除但重新添加同名 key 时过滤掉 clear，避免旧 tombstone 把新值删掉；clear 放最前。
 */
export function buildEnvVarPayload(rows: EnvVarRow[], cleared: string[]): QaVarInput[] {
  const activeKeys = new Set(rows.map((row) => row.key.trim()).filter(Boolean));
  const clears: QaVarInput[] = cleared
    .filter((key) => !activeKeys.has(key))
    .map((key) => ({ key, clear: true }));
  const sets: QaVarInput[] = rows.map((row) => {
    const input: QaVarInput = {
      key: row.key.trim(),
      is_secret: row.isSecret,
      description: row.description.trim() || null,
      value_mode: row.valueMode,
      random_length: row.valueMode === "fixed" ? null : row.randomLength,
    };
    if (row.isSecret) {
      if (row.valueDirty && row.value !== "") input.value = row.value;
    } else if (row.valueMode === "fixed" || row.valueDirty) {
      input.value = row.value;
    }
    return input;
  });
  return [...clears, ...sets];
}

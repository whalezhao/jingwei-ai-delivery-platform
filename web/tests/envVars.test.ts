import test from "node:test";
import assert from "node:assert/strict";
import {
  buildEnvVarPayload,
  emptyEnvVarRow,
  envVarsToRows,
  validateEnvVarKeys,
  type EnvVarRow,
} from "../src/lib/envVars.ts";

const v = (over: Partial<EnvVarRow>): EnvVarRow => ({
  ...emptyEnvVarRow("u"),
  ...over,
});

test("envVarsToRows 保留明文值/模式/长度，密钥与随机值初始为空", () => {
  const rows = envVarsToRows([
    {
      id: "v1",
      key: "BASE_URL",
      value: "https://staging.example.com",
      value_mode: "fixed",
      random_length: null,
      is_secret: false,
      value_set: true,
      description: "地址",
    },
    {
      id: "v2",
      key: "TOKEN",
      value: null,
      value_mode: "fixed",
      random_length: null,
      is_secret: true,
      value_set: true,
      description: null,
    },
    {
      id: "v3",
      key: "NONCE",
      value: null,
      value_mode: "random_string",
      random_length: 12,
      is_secret: false,
      value_set: true,
      description: null,
    },
  ]);
  assert.equal(rows[0].value, "https://staging.example.com");
  assert.equal(rows[0].valueDirty, false);
  assert.equal(rows[1].value, "");
  assert.equal(rows[1].isSecret, true);
  assert.equal(rows[2].valueMode, "random_string");
  assert.equal(rows[2].randomLength, 12);
});

test("buildEnvVarPayload 明文固定值回传现值，密钥留空省略 value，随机模式保留原模式", () => {
  const rows = [
    v({ uid: "a", id: "1", key: "BASE_URL", value: "https://keep", valueSet: true }),
    v({ uid: "b", id: "2", key: "TOKEN", isSecret: true, valueSet: true }),
    v({
      uid: "c",
      id: "3",
      key: "NONCE",
      valueMode: "random_string",
      randomLength: 12,
      valueSet: true,
    }),
  ];
  const payload = buildEnvVarPayload(rows, []);
  assert.deepEqual(payload, [
    {
      key: "BASE_URL",
      is_secret: false,
      description: null,
      value_mode: "fixed",
      random_length: null,
      value: "https://keep",
    },
    {
      key: "TOKEN",
      is_secret: true,
      description: null,
      value_mode: "fixed",
      random_length: null,
    },
    {
      key: "NONCE",
      is_secret: false,
      description: null,
      value_mode: "random_string",
      random_length: 12,
    },
  ]);
});

test("buildEnvVarPayload 编辑密钥后带新值，删除后重加同名 key 不发 clear", () => {
  const rows = [
    v({
      uid: "a",
      id: "1",
      key: "TOKEN",
      originalKey: "TOKEN",
      isSecret: true,
      value: "new-secret",
      valueDirty: true,
      valueSet: true,
    }),
    v({ uid: "b", key: "NEW_VAR", value: "v" }),
  ];
  const payload = buildEnvVarPayload(rows, ["TOKEN", "GONE"]);
  assert.deepEqual(payload[0], { key: "GONE", clear: true });
  assert.equal(payload.filter((x) => x.clear).length, 1);
  assert.equal(payload.find((x) => x.key === "TOKEN")?.value, "new-secret");
  assert.equal(payload.find((x) => x.key === "NEW_VAR")?.value, "v");
});

test("validateEnvVarKeys 校验空 key、非法格式与重复 key", () => {
  const rows = [
    v({ uid: "a", key: "" }),
    v({ uid: "b", key: "1BAD" }),
    v({ uid: "c", key: "DUP" }),
    v({ uid: "d", key: " DUP " }),
    v({ uid: "e", key: "OK_KEY" }),
  ];
  assert.deepEqual(validateEnvVarKeys(rows), {
    a: "required",
    b: "invalid",
    c: "duplicate",
    d: "duplicate",
  });
});

import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname } from 'node:path';

import { defineNode, z } from '@midscene/test';
import type { NodeExecutionContext } from '@midscene/test';
import type { APIRequestContext, Page } from 'playwright';

/**
 * 平台扩展节点：apiRequest。
 *
 * - api project 用 request.newContext，纯接口用例不启动 Chromium；
 * - web/mixed project 复用 page.context().request，自动带浏览器 Cookie；
 * - bindings 把上游 capture 变量写入 path/query/header/body，UI 只写结构化绑定，不写表达式。
 */

export interface ApiNodeContext {
  api?: APIRequestContext;
  page?: Page;
}

interface Binding {
  target: string;
  source: string;
  prefix?: string;
  suffix?: string;
}

interface CaptureInput {
  jsonpath: string;
  as?: 'number' | 'string' | 'boolean';
}

interface ExpectInput {
  status?: number | number[];
  headers?: Record<string, string>;
  body?: Record<string, string | number | boolean | null>;
  jsonpath?: Record<string, unknown>;
  durationMsLte?: number;
}

interface ApiRequestInput {
  method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE' | 'HEAD' | 'OPTIONS';
  url: string;
  headers?: Record<string, unknown>;
  query?: Record<string, unknown>;
  json?: unknown;
  form?: Record<string, unknown>;
  body?: string;
  bindings?: Binding[];
  expect?: ExpectInput;
  capture?: Record<string, string | CaptureInput>;
  timeoutMs?: number;
  message?: string;
}

const STORE: Record<string, unknown> = (() => {
  try {
    const parsed = JSON.parse(process.env.QA_FLOW_INPUTS || '{}');
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : {};
  } catch {
    return {};
  }
})();

function writeFlowOutput(name: string, value: unknown): void {
  STORE[name] = value;
  const path = process.env.QA_FLOW_OUTPUT;
  if (!path) return;
  let data: Record<string, unknown> = {};
  try {
    const parsed = JSON.parse(readFileSync(path, 'utf8'));
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      data = parsed as Record<string, unknown>;
    }
  } catch {
    data = {};
  }
  data[name] = value;
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, JSON.stringify(data), 'utf8');
}

function variable(name: string): unknown {
  if (!(name in STORE)) {
    throw new Error(`变量 ${name} 未由上游 capture 提供`);
  }
  return STORE[name];
}

const EXACT = /^\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}$/;
const EMBEDDED = /\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}/g;

function interpolate(value: unknown): unknown {
  if (typeof value === 'string') {
    const exact = EXACT.exec(value);
    if (exact) return variable(exact[1]);
    return value.replace(EMBEDDED, (_all, name: string) => {
      const resolved = variable(name);
      if (resolved !== null && typeof resolved === 'object') {
        throw new Error(`变量 ${name} 是对象/数组，不能嵌入字符串`);
      }
      return String(resolved ?? '');
    });
  }
  if (Array.isArray(value)) return value.map(interpolate);
  if (value && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>).map(([key, item]) => [
        key,
        interpolate(item),
      ]),
    );
  }
  return value;
}

function pathSegments(expression: string): string[] {
  let expr = expression.trim();
  if (expr.startsWith('$')) expr = expr.slice(1);
  if (expr.startsWith('.')) expr = expr.slice(1);
  if (!expr) return [];
  const segments = expr.match(/[^.[\]]+/g);
  if (!segments) return [];
  if (segments.some((part) => part === '*')) {
    throw new Error('暂不支持 JSONPath 通配符 *');
  }
  return segments;
}

function readPath(value: unknown, expression: string): unknown {
  let current = value;
  for (const segment of pathSegments(expression)) {
    if (current === null || current === undefined) return undefined;
    if (Array.isArray(current)) {
      const index = Number(segment);
      if (!Number.isInteger(index)) return undefined;
      current = current[index];
    } else if (typeof current === 'object') {
      current = (current as Record<string, unknown>)[segment];
    } else {
      return undefined;
    }
  }
  return current;
}

function setPath(target: Record<string, unknown>, segments: string[], value: unknown): void {
  let current = target;
  for (const segment of segments.slice(0, -1)) {
    const next = current[segment];
    if (!next || typeof next !== 'object' || Array.isArray(next)) {
      current[segment] = {};
    }
    current = current[segment] as Record<string, unknown>;
  }
  if (segments.length > 0) {
    current[segments[segments.length - 1]] = value;
  }
}

function withAffix(value: unknown, binding: Binding): unknown {
  if (!binding.prefix && !binding.suffix) return value;
  if (value !== null && typeof value === 'object') {
    throw new Error(`绑定 ${binding.target} 使用前后缀时，变量 ${binding.source} 必须是标量`);
  }
  return `${binding.prefix || ''}${String(value ?? '')}${binding.suffix || ''}`;
}

function deepClone<T>(value: T): T {
  if (value === undefined) return value;
  return JSON.parse(JSON.stringify(value)) as T;
}

function numberValue(value: unknown): number {
  const parsed = Number(String(value ?? '').replace(/[,\s￥¥$€£]/g, ''));
  if (!Number.isFinite(parsed)) throw new Error(`无法把「${String(value)}」解析为数字`);
  return parsed;
}

function booleanValue(value: unknown): boolean {
  if (typeof value === 'boolean') return value;
  const text = String(value ?? '').trim().toLowerCase();
  if (['true', '1', 'yes', 'y', 'on', '是', '启用', '开启'].includes(text)) return true;
  if (['false', '0', 'no', 'n', 'off', '否', '禁用', '关闭', ''].includes(text)) return false;
  throw new Error(`无法把「${String(value)}」解析为布尔值`);
}

function captured(value: unknown, spec: string | CaptureInput): unknown {
  if (typeof spec === 'string') return value;
  if (spec.as === 'number') return numberValue(value);
  if (spec.as === 'boolean') return booleanValue(value);
  return value === null || value === undefined ? '' : String(value);
}

function assert(condition: boolean, message: string): void {
  if (!condition) throw new Error(message);
}

function checkJsonPath(actual: unknown, expected: unknown, expression: string): void {
  if (expected && typeof expected === 'object' && !Array.isArray(expected)) {
    const rule = expected as Record<string, unknown>;
    if ('exists' in rule) {
      assert(
        rule.exists ? actual !== undefined : actual === undefined,
        `JSONPath ${expression} 的 exists 断言失败`,
      );
    }
    if ('equals' in rule) {
      assert(
        JSON.stringify(actual) === JSON.stringify(rule.equals),
        `JSONPath ${expression} 期望 ${JSON.stringify(rule.equals)}，实际 ${JSON.stringify(actual)}`,
      );
    }
    if ('gte' in rule) {
      assert(numberValue(actual) >= numberValue(rule.gte), `JSONPath ${expression} 小于 ${rule.gte}`);
    }
    if ('lte' in rule) {
      assert(numberValue(actual) <= numberValue(rule.lte), `JSONPath ${expression} 大于 ${rule.lte}`);
    }
    return;
  }
  assert(
    JSON.stringify(actual) === JSON.stringify(expected),
    `JSONPath ${expression} 期望 ${JSON.stringify(expected)}，实际 ${JSON.stringify(actual)}`,
  );
}

function requestContext(context: ApiNodeContext): APIRequestContext {
  if (context.api) return context.api;
  const viaBrowser = context.page?.context().request;
  if (viaBrowser) return viaBrowser;
  throw new Error('apiRequest 需要 api project 或浏览器上下文');
}

function buildUrl(input: ApiRequestInput, bindings: Binding[]): {
  url: string;
  query: Record<string, unknown>;
  pathParams: Record<string, unknown>;
} {
  let rawUrl = (interpolate(input.url) as string).trim();
  const query = {
    ...(interpolate(input.query ?? {}) as Record<string, unknown>),
  };
  const pathParams: Record<string, unknown> = {};

  for (const binding of bindings) {
    const parts = binding.target.split('.');
    const kind = parts.shift() || '';
    const value = withAffix(variable(binding.source), binding);
    if (kind === 'query') {
      setPath(query, parts, value);
    } else if (kind === 'header') {
      if (!input.headers) input.headers = {};
      input.headers[parts.join('.')] = value;
    } else if (kind === 'path') {
      pathParams[parts.join('.')] = value;
    }
  }

  for (const [key, value] of Object.entries(pathParams)) {
    const text = String(value);
    rawUrl = rawUrl.replace(`{${key}}`, text).replace(`:${key}`, text);
  }

  const base = process.env.QA_BASE_URL;
  if (!/^https?:\/\//i.test(rawUrl)) {
    if (!base) throw new Error('apiRequest 使用了相对地址，但当前环境没有配置 Base URL');
    rawUrl = new URL(rawUrl, base.endsWith('/') ? base : `${base}/`).toString();
  }

  const url = new URL(rawUrl);
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null) continue;
    if (typeof value === 'object') {
      url.searchParams.set(key, JSON.stringify(value));
    } else {
      url.searchParams.set(key, String(value));
    }
  }
  return { url: url.toString(), query, pathParams };
}

function applyBodyBindings(
  input: ApiRequestInput,
  bindings: Binding[],
): void {
  if (bindings.length === 0) return;
  let body = deepClone(input.json);
  if (body === undefined) body = {};
  let replaced = false;
  let touched = false;
  for (const binding of bindings) {
    if (!binding.target.startsWith('body')) continue;
    touched = true;
    const parts = binding.target.split('.');
    parts.shift();
    const value = withAffix(variable(binding.source), binding);
    if (parts.length === 0) {
      body = value;
      replaced = true;
    } else {
      if (!body || typeof body !== 'object' || Array.isArray(body)) {
        throw new Error('当前请求体不是 JSON 对象，无法按字段绑定');
      }
      setPath(body as Record<string, unknown>, parts, value);
    }
  }
  if (touched || replaced || input.json !== undefined) {
    input.json = body;
  }
}

function headersForReport(headers: Record<string, string>): Record<string, string> {
  const masked: Record<string, string> = {};
  for (const [key, value] of Object.entries(headers)) {
    masked[key] = /authorization|cookie|token/i.test(key) ? '***' : value;
  }
  return masked;
}

export function createApiNodes() {
  return [
    defineNode<ApiRequestInput, unknown, ApiNodeContext>({
      name: 'apiRequest',
      title: 'HTTP request',
      description: 'Send an HTTP request, assert the response, and capture values for orchestration.',
      inputSchema: z.strictObject({
        method: z.enum(['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS']),
        url: z.string(),
        headers: z.record(z.string(), z.any()).optional(),
        query: z.record(z.string(), z.any()).optional(),
        json: z.any().optional(),
        form: z.record(z.string(), z.any()).optional(),
        body: z.string().optional(),
        bindings: z
          .array(
            z.strictObject({
              target: z.string(),
              source: z.string(),
              prefix: z.string().optional(),
              suffix: z.string().optional(),
            }),
          )
          .optional(),
        expect: z
          .strictObject({
            status: z.union([z.number(), z.array(z.number())]).optional(),
            headers: z.record(z.string(), z.string()).optional(),
            body: z
              .record(
                z.string(),
                z.union([z.string(), z.number(), z.boolean(), z.null()]),
              )
              .optional(),
            jsonpath: z.record(z.string(), z.any()).optional(),
            durationMsLte: z.number().nonnegative().optional(),
          })
          .optional(),
        capture: z
          .record(
            z.string(),
            z.union([
              z.string(),
              z.strictObject({
                jsonpath: z.string(),
                as: z.enum(['number', 'string', 'boolean']).optional(),
              }),
            ]),
          )
          .optional(),
        timeoutMs: z.number().int().positive().optional(),
        message: z.string().optional(),
      }),
      async execute(ctx: NodeExecutionContext<ApiRequestInput, ApiNodeContext>) {
        const { input, context } = ctx;
        const bindings = input.bindings ?? [];
        const request = requestContext(context);
        if (input.headers) input.headers = interpolate(input.headers) as Record<string, unknown>;
        if (input.json !== undefined) input.json = interpolate(input.json);
        if (input.form) input.form = interpolate(input.form) as Record<string, unknown>;
        if (input.body) input.body = String(interpolate(input.body));
        if (!input.headers) input.headers = {};
        if (!input.headers['Content-Type'] && input.json !== undefined) {
          input.headers['Content-Type'] = 'application/json';
        }

        applyBodyBindings(input, bindings);
        const { url } = buildUrl(input, bindings);

        const started = Date.now();
        const response = await request.fetch(url, {
          method: input.method,
          headers: Object.fromEntries(
            Object.entries(input.headers).map(([key, value]) => [key, String(value)]),
          ),
          form: input.form as Record<string, string | number | boolean> | undefined,
          data:
            input.form !== undefined
              ? undefined
              : input.json !== undefined
                ? (input.json as any)
                : (input.body as any),
          timeout: input.timeoutMs ?? 30_000,
          failOnStatusCode: false,
        });
        const durationMs = Date.now() - started;
        const status = response.status();
        const responseHeaders = response.headers();
        const text = await response.text();
        let json: unknown = undefined;
        try {
          json = JSON.parse(text);
        } catch {
          json = undefined;
        }

        const expect = input.expect;
        if (expect?.status !== undefined) {
          const allowed = Array.isArray(expect.status) ? expect.status : [expect.status];
          assert(
            allowed.includes(status),
            input.message || `HTTP 状态码 ${status} 不在期望 ${allowed.join('/')} 内`,
          );
        }
        for (const [name, expected] of Object.entries(expect?.headers ?? {})) {
          const actual = responseHeaders[name.toLowerCase()] ?? '';
          assert(
            actual.includes(expected),
            input.message || `响应头 ${name} 期望包含「${expected}」，实际「${actual}」`,
          );
        }
        if (expect?.body) {
          assert(json !== undefined, '响应不是 JSON，无法按字段断言 body');
          for (const [path, expected] of Object.entries(expect.body)) {
            const actual = readPath(json, path);
            assert(
              JSON.stringify(actual) === JSON.stringify(expected),
              input.message || `响应字段 ${path} 期望 ${JSON.stringify(expected)}，实际 ${JSON.stringify(actual)}`,
            );
          }
        }
        for (const [path, expected] of Object.entries(expect?.jsonpath ?? {})) {
          assert(json !== undefined, '响应不是 JSON，无法执行 JSONPath 断言');
          checkJsonPath(readPath(json, path), expected, path);
        }
        if (expect?.durationMsLte !== undefined) {
          assert(
            durationMs <= expect.durationMsLte,
            input.message || `请求耗时 ${durationMs}ms 超过上限 ${expect.durationMsLte}ms`,
          );
        }

        const captures: Record<string, unknown> = {};
        for (const [name, spec] of Object.entries(input.capture ?? {})) {
          assert(json !== undefined, `capture ${name} 需要 JSON 响应`);
          const expression = typeof spec === 'string' ? spec : spec.jsonpath;
          const value = captured(readPath(json, expression), spec);
          captures[name] = value;
          writeFlowOutput(name, value);
        }

        return {
          summary: `${input.method} ${url} → ${status}（${durationMs}ms）`,
          data: {
            request: {
              method: input.method,
              url,
              headers: headersForReport(
                Object.fromEntries(
                  Object.entries(input.headers).map(([key, value]) => [key, String(value)]),
                ),
              ),
            },
            response: {
              status,
              durationMs,
              headers: headersForReport(responseHeaders),
              body: text.slice(0, 8000),
            },
            captures,
          },
        };
      },
    }),
  ];
}
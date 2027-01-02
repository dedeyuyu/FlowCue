/**
 * FlowCue 使用教程 Worker
 *
 * - POST /api/login      { password } -> { token, expires_in }   （密码与 Secret TUTORIAL_PASSWORD 比对）
 * - GET  /api/catalog    Authorization: Bearer <token> -> 教程目录（含 2 小时有效的视频签名链接）
 * - GET  /v/<key>?exp=&sig=  从 R2 流式返回视频（支持 Range，可拖动进度条）
 *
 * 代码中不包含任何密码或视频地址；密码、签名密钥均为 Cloudflare Secret，视频保存在私有 R2 存储桶。
 */

export interface Env {
  TUTORIALS: R2Bucket;
  TUTORIAL_PASSWORD: string;
  SIGNING_KEY: string;
  LOGIN_LIMITER?: { limit(options: { key: string }): Promise<{ success: boolean }> };
}

const SESSION_TTL_SEC = 12 * 3600;
const VIDEO_LINK_TTL_SEC = 2 * 3600;
const CATALOG_KEY = "catalog.json";
const VIDEO_PREFIX = "videos/";
const SKILLS_CATALOG_KEY = "skills_catalog.json";
const SKILL_PREFIX = "skills/";

const encoder = new TextEncoder();

function b64url(bytes: ArrayBuffer | Uint8Array): string {
  const arr = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  let s = "";
  for (const b of arr) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

async function hmac(secret: string, data: string): Promise<string> {
  const key = await crypto.subtle.importKey("raw", encoder.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return b64url(await crypto.subtle.sign("HMAC", key, encoder.encode(data)));
}

async function sha256(data: string): Promise<ArrayBuffer> {
  return crypto.subtle.digest("SHA-256", encoder.encode(data));
}

async function safeEqual(a: string, b: string): Promise<boolean> {
  const [ha, hb] = await Promise.all([sha256(a), sha256(b)]);
  return crypto.subtle.timingSafeEqual(ha, hb);
}

function json(body: unknown, status = 200, extra: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
      "x-frame-options": "DENY",
      ...extra,
    },
  });
}

async function issueSession(env: Env): Promise<{ token: string; expires_in: number }> {
  const exp = Math.floor(Date.now() / 1000) + SESSION_TTL_SEC;
  const payload = `s.${exp}`;
  return { token: `${payload}.${await hmac(env.SIGNING_KEY, payload)}`, expires_in: SESSION_TTL_SEC };
}

async function verifySession(env: Env, request: Request): Promise<boolean> {
  if (!env.SIGNING_KEY) return false;
  const auth = request.headers.get("authorization") || "";
  const token = auth.startsWith("Bearer ") ? auth.slice(7).trim() : "";
  const parts = token.split(".");
  if (parts.length !== 3 || parts[0] !== "s") return false;
  const exp = Number(parts[1]);
  if (!Number.isFinite(exp) || exp < Math.floor(Date.now() / 1000)) return false;
  return safeEqual(await hmac(env.SIGNING_KEY, `s.${parts[1]}`), parts[2]);
}

async function signVideoUrl(env: Env, origin: string, key: string): Promise<string> {
  const exp = Math.floor(Date.now() / 1000) + VIDEO_LINK_TTL_SEC;
  const sig = await hmac(env.SIGNING_KEY, `v|${key}|${exp}`);
  return `${origin}/v/${key.split("/").map(encodeURIComponent).join("/")}?exp=${exp}&sig=${sig}`;
}

async function signSkillUrl(env: Env, origin: string, key: string): Promise<string> {
  const exp = Math.floor(Date.now() / 1000) + VIDEO_LINK_TTL_SEC;
  const sig = await hmac(env.SIGNING_KEY, `s|${key}|${exp}`);
  return `${origin}/s/${key.split("/").map(encodeURIComponent).join("/")}?exp=${exp}&sig=${sig}`;
}

async function handleLogin(request: Request, env: Env): Promise<Response> {
  const ip = request.headers.get("cf-connecting-ip") || "unknown";
  if (env.LOGIN_LIMITER) {
    const { success } = await env.LOGIN_LIMITER.limit({ key: `login:${ip}` });
    if (!success) return json({ ok: false, error: "尝试次数过多，请稍后再试" }, 429);
  }
  let password = "";
  try {
    const body = (await request.json()) as { password?: unknown };
    password = typeof body?.password === "string" ? body.password : "";
  } catch {
    return json({ ok: false, error: "请求格式错误" }, 400);
  }
  if (!env.TUTORIAL_PASSWORD || !env.SIGNING_KEY) return json({ ok: false, error: "服务未配置" }, 503);
  if (!password || !(await safeEqual(password, env.TUTORIAL_PASSWORD))) {
    return json({ ok: false, error: "教程密码不正确" }, 403);
  }
  return json({ ok: true, ...(await issueSession(env)) });
}

async function handleCatalog(request: Request, env: Env): Promise<Response> {
  if (!(await verifySession(env, request))) return json({ ok: false, error: "请先输入教程密码" }, 401);
  const obj = await env.TUTORIALS.get(CATALOG_KEY);
  if (!obj) return json({ ok: false, error: "教程目录不存在" }, 404);
  const catalog = (await obj.json()) as { items?: Array<Record<string, unknown>>; [k: string]: unknown };
  const origin = new URL(request.url).origin;
  const items = await Promise.all(
    (catalog.items || []).map(async (it) => {
      const { video_key, ...rest } = it as { video_key?: string };
      const key = typeof video_key === "string" ? video_key : "";
      return {
        ...rest,
        stream_url: key.startsWith(VIDEO_PREFIX) ? await signVideoUrl(env, origin, key) : "",
      };
    }),
  );
  return json({ ok: true, ...catalog, items, link_ttl_sec: VIDEO_LINK_TTL_SEC });
}

async function handleVideo(request: Request, env: Env, url: URL): Promise<Response> {
  if (!env.SIGNING_KEY) return new Response("Service unavailable", { status: 503 });
  let segments: string[];
  try {
    segments = url.pathname.slice(3).split("/").map(decodeURIComponent);
  } catch {
    return new Response("Bad request", { status: 400 });
  }
  const key = segments.join("/");
  const exp = url.searchParams.get("exp") || "";
  const sig = url.searchParams.get("sig") || "";
  if (
    !key.startsWith(VIDEO_PREFIX) ||
    segments.some((s) => s === ".." || s === "." || s.includes("\\") || s.includes("\0"))
  ) {
    return new Response("Not found", { status: 404 });
  }
  const expNum = Number(exp);
  if (!Number.isFinite(expNum) || expNum < Math.floor(Date.now() / 1000)) {
    return new Response("Link expired", { status: 403 });
  }
  if (!(await safeEqual(await hmac(env.SIGNING_KEY, `v|${key}|${exp}`), sig))) {
    return new Response("Forbidden", { status: 403 });
  }

  const headers = new Headers({
    "accept-ranges": "bytes",
    "cache-control": "private, no-store",
    "x-content-type-options": "nosniff",
  });
  if (request.method === "HEAD") {
    const head = await env.TUTORIALS.head(key);
    if (!head) return new Response(null, { status: 404 });
    head.writeHttpMetadata(headers);
    headers.set("content-length", String(head.size));
    headers.set("etag", head.httpEtag);
    return new Response(null, { status: 200, headers });
  }

  const object = await env.TUTORIALS.get(key, { range: request.headers, onlyIf: request.headers });
  if (!object) return new Response("Not found", { status: 404 });
  object.writeHttpMetadata(headers);
  headers.set("etag", object.httpEtag);
  if (!("body" in object) || !object.body) return new Response(null, { status: 304, headers });

  const range = object.range as { offset?: number; length?: number; suffix?: number } | undefined;
  if (request.headers.has("range") && range) {
    let start = 0;
    let length = object.size;
    if (typeof range.suffix === "number") {
      length = Math.min(range.suffix, object.size);
      start = object.size - length;
    } else {
      start = range.offset ?? 0;
      length = range.length ?? object.size - start;
    }
    headers.set("content-range", `bytes ${start}-${start + length - 1}/${object.size}`);
    headers.set("content-length", String(length));
    return new Response(object.body, { status: 206, headers });
  }
  headers.set("content-length", String(object.size));
  return new Response(object.body, { status: 200, headers });
}

async function handleSkillsCatalog(request: Request, env: Env): Promise<Response> {
  if (!(await verifySession(env, request))) return json({ ok: false, error: "请先输入教程密码" }, 401);
  const obj = await env.TUTORIALS.get(SKILLS_CATALOG_KEY);
  if (!obj) return json({ ok: false, error: "技能包目录不存在" }, 404);
  const catalog = (await obj.json()) as {
    bundle_key?: string;
    items?: Array<Record<string, unknown>>;
    [k: string]: unknown;
  };
  const { bundle_key, items: rawItems, ...rest } = catalog;
  const origin = new URL(request.url).origin;
  const bKey = typeof bundle_key === "string" ? bundle_key : "";
  const bundle_download_url = bKey.startsWith(SKILL_PREFIX) ? await signSkillUrl(env, origin, bKey) : "";
  const items = await Promise.all(
    (rawItems || []).map(async (it) => {
      const { skill_key, ...itemRest } = it as { skill_key?: string };
      const key = typeof skill_key === "string" ? skill_key : "";
      return {
        ...itemRest,
        download_url: key.startsWith(SKILL_PREFIX) ? await signSkillUrl(env, origin, key) : "",
      };
    }),
  );
  return json({ ok: true, ...rest, bundle_download_url, items, link_ttl_sec: VIDEO_LINK_TTL_SEC });
}

async function handleSkillDownload(request: Request, env: Env, url: URL): Promise<Response> {
  const key = url.pathname.slice(3).split("/").map(decodeURIComponent).join("/");
  const exp = url.searchParams.get("exp") || "";
  const sig = url.searchParams.get("sig") || "";
  if (!key.startsWith(SKILL_PREFIX) || key.includes("..")) return new Response("Not found", { status: 404 });
  const expNum = Number(exp);
  if (!Number.isFinite(expNum) || expNum < Math.floor(Date.now() / 1000)) {
    return new Response("Link expired", { status: 403 });
  }
  if (!(await safeEqual(await hmac(env.SIGNING_KEY, `s|${key}|${exp}`), sig))) {
    return new Response("Forbidden", { status: 403 });
  }

  const fname = key.split("/").pop() || "skill.zip";
  const headers = new Headers({
    "content-type": "application/zip",
    "content-disposition": `attachment; filename="${fname}"`,
    "cache-control": "private, no-store",
    "x-content-type-options": "nosniff",
  });
  if (request.method === "HEAD") {
    const head = await env.TUTORIALS.head(key);
    if (!head) return new Response(null, { status: 404 });
    headers.set("content-length", String(head.size));
    headers.set("etag", head.httpEtag);
    return new Response(null, { status: 200, headers });
  }
  const object = await env.TUTORIALS.get(key);
  if (!object) return new Response("Not found", { status: 404 });
  headers.set("etag", object.httpEtag);
  headers.set("content-length", String(object.size));
  return new Response(object.body, { status: 200, headers });
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    try {
      if (url.pathname === "/api/health") return json({ ok: true });
      if (url.pathname === "/api/login" && request.method === "POST") return handleLogin(request, env);
      if (url.pathname === "/api/catalog" && request.method === "GET") return handleCatalog(request, env);
      if (url.pathname === "/api/skills/catalog" && request.method === "GET") return handleSkillsCatalog(request, env);
      if (url.pathname.startsWith("/v/") && (request.method === "GET" || request.method === "HEAD")) {
        return handleVideo(request, env, url);
      }
      if (url.pathname.startsWith("/s/") && (request.method === "GET" || request.method === "HEAD")) {
        return handleSkillDownload(request, env, url);
      }
      return json({ ok: false, error: "Not found" }, 404);
    } catch (err) {
      console.error("tutorials worker error", err);
      return json({ ok: false, error: "服务器内部错误" }, 500);
    }
  },
} satisfies ExportedHandler<Env>;

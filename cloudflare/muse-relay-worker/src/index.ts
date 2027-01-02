/**
 * FlowCue Muse 视频中转 Worker (Cloudflare R2 + HMAC-SHA256 签名上传/下载)
 *
 * - GET  /api/health                  -> { ok: true, service: "flowcue-muse-relay", ttl_hours: 24 }
 * - GET  /api/ping-auth?exp=&sig=     -> 验证签名密钥配置是否有效
 * - PUT|POST /u/<key>?exp=&sig=       -> 一次性签名上传（支持原始二进制 body 或 multipart/form-data），
 *                                        存入私有 R2 存储桶 flowcue-muse-videos，返回 24 小时有效下载直链
 * - GET|HEAD /d/<key>?exp=&sig=       -> 从 R2 流式返回 MP4 视频（支持 Range 请求，供 FlowCue 极速下载）
 *
 * 安全设计：
 * - RELAY_SIGNING_KEY 仅作为 Cloudflare Secret 与本地 .env 私有保存，绝不暴露给外部客户端或 Muse 提示词。
 * - Muse 仅拿到针对单条任务的 12 小时有效签名上传 URL。
 * - 存储桶配置 24 小时自动过期清理规则（Lifecycle Rule），避免长期堆积。
 */

export interface Env {
  MUSE_VIDEOS: R2Bucket;
  RELAY_SIGNING_KEY: string;
}

const MIN_VIDEO_BYTES = 50 * 1024;
const MAX_VIDEO_BYTES = 150 * 1024 * 1024;
const MAX_UPLOAD_EXP_AHEAD_SEC = 48 * 3600;
const DOWNLOAD_LINK_TTL_SEC = 24 * 3600;
const SAFE_KEY_RE = /^[A-Za-z0-9_./-]{1,220}\.mp4$/;

const encoder = new TextEncoder();

function b64url(bytes: ArrayBuffer | Uint8Array): string {
  const arr = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  let s = "";
  for (const b of arr) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

async function hmac(secret: string, data: string): Promise<string> {
  const key = await crypto.subtle.importKey(
    "raw",
    encoder.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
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

function decodeAndValidateKey(rawPath: string): string | null {
  let segments: string[];
  try {
    segments = rawPath.split("/").map(decodeURIComponent);
  } catch {
    return null;
  }
  if (!segments.length) return null;
  for (const seg of segments) {
    if (!seg || seg === "." || seg === ".." || seg.includes("\\") || seg.includes("\0")) {
      return null;
    }
  }
  const key = segments.join("/");
  if (key.startsWith("/") || !SAFE_KEY_RE.test(key)) {
    return null;
  }
  return key;
}

async function signDownloadUrl(env: Env, origin: string, key: string): Promise<string> {
  const dlExp = Math.floor(Date.now() / 1000) + DOWNLOAD_LINK_TTL_SEC;
  const sig = await hmac(env.RELAY_SIGNING_KEY, `d|${key}|${dlExp}`);
  const encodedKey = key.split("/").map(encodeURIComponent).join("/");
  return `${origin}/d/${encodedKey}?exp=${dlExp}&sig=${sig}`;
}

async function handlePingAuth(env: Env, url: URL): Promise<Response> {
  if (!env.RELAY_SIGNING_KEY) return json({ ok: false, error: "RELAY_SIGNING_KEY 未配置" }, 503);
  const exp = url.searchParams.get("exp") || "";
  const sig = url.searchParams.get("sig") || "";
  const expNum = Number(exp);
  const now = Math.floor(Date.now() / 1000);
  if (!Number.isFinite(expNum) || expNum < now) {
    return json({ ok: false, error: "签名已过期" }, 403);
  }
  const expected = await hmac(env.RELAY_SIGNING_KEY, `ping|${exp}`);
  if (!(await safeEqual(expected, sig))) {
    return json({ ok: false, error: "签名校验失败" }, 403);
  }
  return json({ ok: true, auth: "valid" });
}

async function handleUpload(request: Request, env: Env, url: URL): Promise<Response> {
  if (!env.RELAY_SIGNING_KEY) return json({ ok: false, error: "Service unavailable" }, 503);
  const key = decodeAndValidateKey(url.pathname.slice(3));
  if (!key) return json({ ok: false, error: "Invalid object key (must end with .mp4)" }, 400);

  const exp = url.searchParams.get("exp") || "";
  const sig = url.searchParams.get("sig") || "";
  const expNum = Number(exp);
  const now = Math.floor(Date.now() / 1000);
  if (!Number.isFinite(expNum) || expNum < now) {
    return json({ ok: false, error: "Upload URL expired" }, 403);
  }
  if (expNum > now + MAX_UPLOAD_EXP_AHEAD_SEC) {
    return json({ ok: false, error: "Upload URL expiry exceeds 48h limit" }, 403);
  }
  if (!(await safeEqual(await hmac(env.RELAY_SIGNING_KEY, `u|${key}|${exp}`), sig))) {
    return json({ ok: false, error: "Forbidden" }, 403);
  }

  const contentType = (request.headers.get("content-type") || "").toLowerCase();
  let payload: ArrayBuffer;
  if (contentType.includes("multipart/form-data")) {
    let form: FormData;
    try {
      form = await request.formData();
    } catch {
      return json({ ok: false, error: "Invalid multipart form data" }, 400);
    }
    let foundFile: Blob | null = null;
    for (const val of form.values()) {
      if (val && typeof val !== "string" && typeof (val as Blob).arrayBuffer === "function") {
        foundFile = val as Blob;
        break;
      }
    }
    if (!foundFile) {
      return json({ ok: false, error: "No file part found in multipart upload" }, 400);
    }
    payload = await foundFile.arrayBuffer();
  } else {
    const clHeader = request.headers.get("content-length");
    if (clHeader) {
      const clNum = Number(clHeader);
      if (Number.isFinite(clNum) && clNum > MAX_VIDEO_BYTES) {
        return json({ ok: false, error: `File too large (max ${MAX_VIDEO_BYTES} bytes)` }, 400);
      }
    }
    payload = await request.arrayBuffer();
  }

  const size = payload.byteLength;
  if (size < MIN_VIDEO_BYTES || size > MAX_VIDEO_BYTES) {
    return json(
      { ok: false, error: `Invalid video size: ${size} bytes (expected ${MIN_VIDEO_BYTES}..${MAX_VIDEO_BYTES})` },
      400,
    );
  }

  await env.MUSE_VIDEOS.put(key, payload, {
    httpMetadata: { contentType: "video/mp4" },
  });

  const downloadUrl = await signDownloadUrl(env, url.origin, key);
  return json({
    ok: true,
    key,
    size,
    download_url: downloadUrl,
    url: downloadUrl,
    expires_in_sec: DOWNLOAD_LINK_TTL_SEC,
  });
}

async function handleDownload(request: Request, env: Env, url: URL): Promise<Response> {
  if (!env.RELAY_SIGNING_KEY) return new Response("Service unavailable", { status: 503 });
  const key = decodeAndValidateKey(url.pathname.slice(3));
  if (!key) return new Response("Not found", { status: 404 });

  const exp = url.searchParams.get("exp") || "";
  const sig = url.searchParams.get("sig") || "";
  const expNum = Number(exp);
  if (!Number.isFinite(expNum) || expNum < Math.floor(Date.now() / 1000)) {
    return new Response("Link expired", { status: 403 });
  }
  if (!(await safeEqual(await hmac(env.RELAY_SIGNING_KEY, `d|${key}|${exp}`), sig))) {
    return new Response("Forbidden", { status: 403 });
  }

  const headers = new Headers({
    "accept-ranges": "bytes",
    "content-type": "video/mp4",
    "cache-control": "private, no-store",
    "x-content-type-options": "nosniff",
  });
  if (request.method === "HEAD") {
    const head = await env.MUSE_VIDEOS.head(key);
    if (!head) return new Response(null, { status: 404 });
    head.writeHttpMetadata(headers);
    headers.set("content-type", "video/mp4");
    headers.set("content-length", String(head.size));
    headers.set("etag", head.httpEtag);
    return new Response(null, { status: 200, headers });
  }

  const object = await env.MUSE_VIDEOS.get(key, { range: request.headers, onlyIf: request.headers });
  if (!object) return new Response("Not found", { status: 404 });
  object.writeHttpMetadata(headers);
  headers.set("content-type", "video/mp4");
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

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    if (url.pathname === "/api/health" && request.method === "GET") {
      return json({ ok: true, service: "flowcue-muse-relay", ttl_hours: 24 });
    }
    if (url.pathname === "/api/ping-auth" && request.method === "GET") {
      return handlePingAuth(env, url);
    }
    if (url.pathname.startsWith("/u/") && (request.method === "PUT" || request.method === "POST")) {
      return handleUpload(request, env, url);
    }
    if (url.pathname.startsWith("/d/") && (request.method === "GET" || request.method === "HEAD")) {
      return handleDownload(request, env, url);
    }
    return new Response("Not found", { status: 404 });
  },
};

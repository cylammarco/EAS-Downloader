const ALLOWED_ORIGINS = new Set([
  "https://cylammarco.github.io",
]);

function isAllowedOrigin(origin) {
  if (ALLOWED_ORIGINS.has(origin)) {
    return true;
  }

  try {
    const url = new URL(origin);
    return url.protocol === "http:" && ["localhost", "127.0.0.1", "::1", "[::1]"].includes(url.hostname);
  } catch (_error) {
    return false;
  }
}

const EAS_REST_NODE_HOST_RE = /^eas-dps-rest-ops-node\d+\.esac\.esa\.int$/i;
const ALLOWED_HOSTS = new Set([
  "eas-dps-rest-ops.esac.esa.int",
  "euclidsoc.esac.esa.int",
]);

function corsHeaders(request) {
  const origin = request.headers.get("Origin");
  if (!origin || !isAllowedOrigin(origin)) {
    return {};
  }

  return {
    "Access-Control-Allow-Origin": origin,
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Vary": "Origin",
  };
}

function jsonError(request, status, message) {
  return new Response(message, {
    status,
    headers: {
      "Content-Type": "text/plain; charset=UTF-8",
      ...corsHeaders(request),
    },
  });
}

function jsonResponse(request, status, payload) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: {
      "Content-Type": "application/json; charset=UTF-8",
      ...corsHeaders(request),
    },
  });
}

function normalizeBasicAuth(value) {
  const rawValue = String(value || "").trim();
  const encodedValue = rawValue.replace(/^Basic\s+/i, "");
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(encodedValue) || encodedValue.length % 4 === 1) {
    return null;
  }

  try {
    atob(encodedValue);
  } catch (_error) {
    return null;
  }
  return `Basic ${encodedValue}`;
}

function isAllowedTarget(target) {
  return target.protocol === "https:" && (ALLOWED_HOSTS.has(target.hostname) || EAS_REST_NODE_HOST_RE.test(target.hostname));
}

function safeResponseHeaders(upstream, request) {
  const headers = new Headers(upstream.headers);
  headers.delete("set-cookie");
  headers.delete("www-authenticate");
  Object.entries(corsHeaders(request)).forEach(([name, value]) => headers.set(name, value));
  return headers;
}

export default {
  async fetch(request) {
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: corsHeaders(request) });
    }

    if (request.method !== "POST") {
      return jsonError(request, 405, "Method not allowed");
    }

    const origin = request.headers.get("Origin");
    if (!origin || !isAllowedOrigin(origin)) {
      return jsonError(request, 403, `Origin not allowed: ${origin || "missing"}`);
    }

    let payload;
    try {
      payload = await request.json();
    } catch (_error) {
      return jsonError(request, 400, "Invalid JSON request body");
    }

    const authHeaderValue = normalizeBasicAuth(payload.authHeaderValue);
    if (!authHeaderValue) {
      return jsonError(request, 400, "Invalid Basic authentication header");
    }

    const headers = new Headers({ Authorization: authHeaderValue });
    if (payload.operation) {
      return jsonError(request, 400, "Unsupported proxy operation");
    }

    let target;
    try {
      target = new URL(payload.url);
    } catch (_error) {
      return jsonError(request, 400, "Invalid target URL");
    }

    if (!isAllowedTarget(target)) {
      return jsonError(request, 403, `Proxy target URL allowlist blocked ${target}`);
    }

    let upstream;
    try {
      upstream = await fetch(target, { headers });
    } catch (_error) {
      return jsonError(request, 502, `Upstream request failed: ${target.hostname}`);
    }

    return new Response(upstream.body, {
      status: upstream.status,
      statusText: upstream.statusText,
      headers: safeResponseHeaders(upstream, request),
    });
  },
};

// Small HTTP client used by the cross-repo search tests.

function buildUrl(base, path) {
  return base.replace(/\/$/, "") + "/" + path.replace(/^\//, "");
}

async function fetchWithRetry(url, attempts) {
  for (let i = 0; i < attempts; i++) {
    try {
      return await fetch(url);
    } catch (err) {
      await new Promise((r) => setTimeout(r, 2 ** i * 100));
    }
  }
  throw new Error("retry attempts exhausted");
}

function parseJsonBody(text) {
  return JSON.parse(text);
}

module.exports = { buildUrl, fetchWithRetry, parseJsonBody };

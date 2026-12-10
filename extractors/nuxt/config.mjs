import { isAbsolute } from "node:path";

const SERVICE = /^[A-Za-z0-9_.-]+$/u;
const HTTP_METHOD = /^[A-Z0-9!#$%&'*+.^_`|~-]+$/u;
const WRAPPER = /^[$_\p{ID_Start}][$\u200C\u200D\p{ID_Continue}]*$/u;
const object = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const text = (value) => typeof value === "string" && value.trim().length > 0;

export function httpMethod(value) {
  if (typeof value !== "string") return null;
  const method = value.toUpperCase();
  return HTTP_METHOD.test(method) ? method : null;
}

function requireConfig(valid, key) {
  if (!valid) throw new Error(`設定欄位無效：${key}`);
}

function validPrefix(path) {
  return path === "/" || (
    typeof path === "string" && /^\/(?:[^/\s?#{}:]+\/)*[^/\s?#{}:]+$/u.test(path)
    && !path.split("/").some((segment) => segment === "." || segment === "..")
  );
}

export function parseConfig(json) {
  const config = JSON.parse(json);
  requireConfig(object(config), "根物件");
  const {
    service, repo, pages_dir: pagesDir = "pages",
    exclude_dir_prefixes: excludedPrefixes = ["_"],
    read_wrappers: readWrappers = {}, write_wrappers: writeWrappers = {},
    api_prefixes: apiPrefixes = [],
  } = config;
  requireConfig(typeof service === "string" && SERVICE.test(service), "service");
  requireConfig(text(repo), "repo");
  requireConfig(text(pagesDir) && !isAbsolute(pagesDir) && !pagesDir.includes("\\")
    && pagesDir.split("/").every((part) => part && part !== "." && part !== ".."), "pages_dir");
  requireConfig(Array.isArray(excludedPrefixes)
    && excludedPrefixes.every((prefix) => text(prefix) && !prefix.includes("/")), "exclude_dir_prefixes");

  const wrappers = new Map();
  for (const [key, entries, effect] of [
    ["read_wrappers", readWrappers, "read"], ["write_wrappers", writeWrappers, "write"],
  ]) {
    requireConfig(object(entries), key);
    for (const [name, value] of Object.entries(entries)) {
      const method = httpMethod(value);
      requireConfig(WRAPPER.test(name) && name !== "definePageMeta" && method && !wrappers.has(name), `${key}.${name}`);
      wrappers.set(name, { method, effect });
    }
  }

  requireConfig(Array.isArray(apiPrefixes), "api_prefixes");
  const prefixes = new Set();
  for (const [index, mapping] of apiPrefixes.entries()) {
    requireConfig(object(mapping) && validPrefix(mapping.prefix) && !prefixes.has(mapping.prefix)
      && typeof mapping.service === "string" && SERVICE.test(mapping.service)
      && (mapping.target_prefix === undefined || validPrefix(mapping.target_prefix)), `api_prefixes.${index}`);
    prefixes.add(mapping.prefix);
  }
  const mappings = [...apiPrefixes].sort((a, b) => b.prefix.length - a.prefix.length);
  return { service, repo, pagesDir, excludedPrefixes, wrappers, mappings };
}

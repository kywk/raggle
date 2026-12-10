const PARAMETER = "[A-Za-z_][A-Za-z0-9_]*";
const FILE_PARAMETER = new RegExp(`\\[(${PARAMETER})\\]`, "g");
const COLON_PARAMETER = new RegExp(`:(${PARAMETER})(?=/|$)`, "g");
const ROUTE = /^\/(?:[^\s?#{}]|\{[A-Za-z_][A-Za-z0-9_.-]*\})*$/u;

export function normalizeRoute(path) {
  const route = path.replace(COLON_PARAMETER, "{$1}");
  return !route.startsWith("//") && !route.includes("/:") && ROUTE.test(route) ? route : null;
}

export function fileRoute(stem) {
  const segments = stem.split("/").filter((segment) => !/^\([^()]+\)$/.test(segment));
  if (segments.at(-1) === "index") segments.pop();
  const route = "/" + segments.join("/").replace(FILE_PARAMETER, "{$1}");
  if (/[\[\]()*:]/u.test(route)) return null;
  return normalizeRoute(route);
}

export function overrideRoute(path) {
  const route = normalizeRoute(path);
  return route && !/[:()[\]*+]/u.test(route) ? route : null;
}

export function mapOperation(path, mappings) {
  const mapping = mappings.find(({ prefix }) =>
    prefix === "/" || path === prefix || path.startsWith(prefix + "/"),
  );
  if (!mapping) return null;

  const { prefix, target_prefix: targetPrefix, service } = mapping;
  if (targetPrefix === undefined) return { service, route: path };
  const suffix = prefix === "/" && path !== "/" ? path : path.slice(prefix.length);
  const route = ((targetPrefix === "/" ? "" : targetPrefix) + suffix) || "/";
  return { service, route };
}

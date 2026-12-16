import { httpMethod } from "./config.mjs";
import { fileRoute, mapOperation, normalizeRoute, overrideRoute } from "./routes.mjs";
import { stringValue, unwrap } from "./source.mjs";

const AUDIENCES = new Set(["policyholder", "sales_agent", "staff"]);
const FEATURE_KINDS = new Set(["navigate", "transactional_entry"]);

// Dynamic keys and spreads may override any field, so the object's keys must be static.
function objectProperties(node) {
  const value = unwrap(node);
  if (value?.type !== "ObjectExpression") return null;
  const properties = new Map();
  for (const property of value.properties) {
    if (!["ObjectProperty", "ObjectMethod"].includes(property.type) || property.computed) return null;
    const key = property.key.type === "Identifier" ? property.key.name : property.key.value;
    properties.set(key, property.value ?? property);
  }
  return properties;
}

function labelList(node) {
  const value = unwrap(node);
  if (value?.type !== "ArrayExpression") return null;
  const labels = value.elements.map(stringValue);
  return labels.every((label) => label?.trim()) ? [...new Set(labels)] : null;
}

function assistantMetadata(node) {
  const properties = objectProperties(node);
  if (!properties) return null;

  const title = stringValue(properties.get("title"));
  const summary = stringValue(properties.get("summary"));
  const featureKind = stringValue(properties.get("kind"));
  const audiences = labelList(properties.get("audiences"));
  const keywords = properties.has("keywords") ? labelList(properties.get("keywords")) : [];
  const requiredRoles = properties.has("required_roles") ? labelList(properties.get("required_roles")) : [];
  if (!title?.trim() || typeof summary !== "string" || !FEATURE_KINDS.has(featureKind)
    || !audiences?.every((audience) => AUDIENCES.has(audience)) || !keywords || !requiredRoles) return null;

  const field_sources = Object.fromEntries(["title", "summary", "keywords", "audiences", "required_roles"]
    .map(key => [key, properties.has(key) ? "declared" : "extracted"]));
  return { field_sources, title, summary, keywords, audiences, required_roles: requiredRoles, feature_kind: featureKind };
}

function memberName(node) {
  if (node?.type !== "MemberExpression") return null;
  return node.computed ? stringValue(node.property) : node.property.name;
}

function requestPath(node) {
  const value = unwrap(node);
  if (value?.type !== "TemplateLiteral" || value.expressions.length === 0) return stringValue(value);

  let path = value.quasis[0].value.cooked;
  for (const [index, expression] of value.expressions.entries()) {
    const member = unwrap(expression);
    const parameter = memberName(member);
    const suffix = value.quasis[index + 1].value.cooked;
    if (memberName(member?.object) !== "params" || !/^[A-Za-z_][A-Za-z0-9_.-]*$/u.test(parameter ?? "")
      || !path?.endsWith("/") || suffix === null || (suffix && !/^[/?#]/u.test(suffix))) return null;

    path += `{${parameter}}${suffix}`;
  }
  return path;
}

function resolveCall(name, [pathArgument, optionsArgument], wrapper, mappings) {
  const path = requestPath(pathArgument);
  const route = path && normalizeRoute(path.split(/[?#]/u, 1)[0]);
  if (!route) return ["dynamic_call", `${name} 的路徑無法靜態解析。`];

  const options = optionsArgument ? objectProperties(optionsArgument) : new Map();
  const method = options?.has("method") ? httpMethod(stringValue(options.get("method"))) : wrapper.method;
  if (!options || !method) return ["dynamic_call", `${name} 的 HTTP 方法無法靜態解析。`];

  const operation = mapOperation(route, mappings);
  if (!operation) return ["unmapped_call", `${name} 的路徑沒有對應的服務前綴。`];
  return { ...operation, method, effect: wrapper.effect };
}

export function scanPage(file, stem, { declarations, requests, gaps }, { wrappers, mappings }) {
  const addGap = (kind, reason, site) => gaps.push({ ...site, kind, reason });
  const metadataSite = (location) => ({ file, location, method: "page-metadata" });
  declarations.sort((a, b) => a.location.line - b.location.line || a.location.column - b.location.column);
  const declaration = declarations[0];
  const properties = declaration ? objectProperties(declaration.arguments[0]) : new Map();
  let feature;
  if (declarations.length > 1 || !properties) {
    addGap("invalid_assistant_metadata", "無法判定唯一的 definePageMeta 物件。", metadataSite(declaration.location));
  } else if (properties.has("assistant")) {
    const metadata = assistantMetadata(properties.get("assistant"));
    const path = stringValue(properties.get("path"));
    const route = properties.has("path") ? path && overrideRoute(path) : fileRoute(stem);
    if (!metadata) {
      addGap("invalid_assistant_metadata", "assistant 宣告的必要欄位或值無效。", metadataSite(declaration.location));
    } else if (!route) {
      addGap("dynamic_route", "無法靜態解析功能的路由樣板。", metadataSite(declaration.location));
    } else {
      feature = { ...metadata, url_template: route, location: declaration.location };
    }
  } else if (requests.length && !gaps.some((gap) => gap.file === file && gap.method === "page-parse")) {
    addGap("missing_assistant_metadata", "頁面有操作呼叫，但缺少 assistant 宣告。", { ...requests[0], method: "page-metadata" });
  }

  const resolved = [];
  for (const call of requests) {
    const { name, arguments: args, ...site } = call;
    const operation = resolveCall(name, args, wrappers.get(name), mappings);
    if (Array.isArray(operation)) {
      const [kind, reason] = operation;
      addGap(kind, reason, site);
    } else if (feature) {
      resolved.push({ ...site, operation });
    }
  }
  return { feature, calls: resolved, gaps };
}

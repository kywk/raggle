import { parse as parseScript } from "@babel/parser";
import { parse as parseVue } from "@vue/compiler-sfc";
import { httpMethod } from "./config.mjs";
import { fileRoute, mapOperation, normalizeRoute, overrideRoute } from "./routes.mjs";

const AUDIENCES = new Set(["policyholder", "sales_agent", "staff"]);
const FEATURE_KINDS = new Set(["navigate", "transactional_entry"]);

function unwrap(node) {
  while (["TSAsExpression", "TSSatisfiesExpression", "TSNonNullExpression", "TSTypeAssertion"].includes(node?.type)) {
    node = node.expression;
  }
  return node;
}

function stringValue(node) {
  const value = unwrap(node);
  if (value?.type === "StringLiteral") return value.value;
  if (value?.type === "TemplateLiteral" && value.expressions.length === 0) return value.quasis[0].value.cooked;
}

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

  return { title, summary, keywords, audiences, required_roles: requiredRoles, feature_kind: featureKind };
}

function collectCalls(node, calls, wrappers) {
  if (!node?.type) return;
  if (node.type === "CallExpression" || node.type === "OptionalCallExpression") {
    const callee = unwrap(node.callee);
    if (callee?.type === "Identifier" && (callee.name === "definePageMeta" || wrappers.has(callee.name))) {
      calls.push({ name: callee.name, arguments: node.arguments, location: node.loc.start });
    }
  }
  for (const child of Object.values(node)) {
    if (Array.isArray(child)) {
      for (const item of child) collectCalls(item, calls, wrappers);
    } else {
      collectCalls(child, calls, wrappers);
    }
  }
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

function resolveCall(call, wrapper, mappings) {
  const [pathArgument, optionsArgument] = call.arguments;
  const path = requestPath(pathArgument);
  const route = path && normalizeRoute(path.split(/[?#]/u, 1)[0]);
  if (!route) return ["dynamic_call", `${call.name} 的路徑無法靜態解析。`];

  const options = optionsArgument ? objectProperties(optionsArgument) : new Map();
  const method = options?.has("method") ? httpMethod(stringValue(options.get("method"))) : wrapper.method;
  if (!options || !method) return ["dynamic_call", `${call.name} 的 HTTP 方法無法靜態解析。`];

  const operation = mapOperation(route, mappings);
  if (!operation) return ["unmapped_call", `${call.name} 的路徑沒有對應的服務前綴。`];
  return { ...operation, method, effect: wrapper.effect };
}

export function scanPage(source, file, stem, { wrappers, mappings }) {
  const { descriptor, errors } = parseVue(source, { filename: file, sourceMap: false });
  const gaps = [];
  const addGap = (kind, reason, location, method) => gaps.push({ kind, reason, location, method });
  if (errors.length) {
    const start = errors[0].loc?.start;
    const location = start && { line: start.line, column: start.column - 1 };
    addGap("page_parse_error", "無法解析 Vue 元件。", location, "page-parse");
    return { gaps, calls: [] };
  }

  const calls = [];
  for (const block of [descriptor.script, descriptor.scriptSetup].filter(Boolean)) {
    const lang = block.lang ?? "js";
    const { line, column } = block.loc.start;
    if (block.src || !["js", "ts", "jsx", "tsx"].includes(lang)) {
      addGap("unsupported_script", "無法掃描此指令碼類型或外部來源。", { line, column: column - 1 }, "page-parse");
      continue;
    }
    try {
      const plugins = [];
      if (lang.startsWith("ts")) plugins.push("typescript");
      if (lang.endsWith("x")) plugins.push("jsx");
      const ast = parseScript(block.content, { sourceType: "module", startLine: line, startColumn: column - 1, plugins });
      collectCalls(ast.program, calls, wrappers);
    } catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
      addGap("page_parse_error", "無法解析頁面的 JavaScript 或 TypeScript。", error.loc, "page-parse");
    }
  }
  calls.sort((a, b) => a.location.line - b.location.line || a.location.column - b.location.column);

  const declarations = calls.filter(({ name }) => name === "definePageMeta");
  const requests = calls.filter(({ name }) => wrappers.has(name));
  const declaration = declarations[0];
  const properties = declaration ? objectProperties(declaration.arguments[0]) : new Map();
  let feature;
  if (declarations.length > 1 || !properties) {
    addGap("invalid_assistant_metadata", "無法判定唯一的 definePageMeta 物件。", declaration.location, "page-metadata");
  } else if (properties.has("assistant")) {
    const metadata = assistantMetadata(properties.get("assistant"));
    const path = stringValue(properties.get("path"));
    const route = properties.has("path") ? path && overrideRoute(path) : fileRoute(stem);
    if (!metadata) {
      addGap("invalid_assistant_metadata", "assistant 宣告的必要欄位或值無效。", declaration.location, "page-metadata");
    } else if (!route) {
      addGap("dynamic_route", "無法靜態解析功能的路由樣板。", declaration.location, "page-metadata");
    } else {
      feature = { ...metadata, url_template: route, location: declaration.location };
    }
  } else if (requests.length && !gaps.length) {
    addGap("missing_assistant_metadata", "頁面有操作呼叫，但缺少 assistant 宣告。", requests[0].location, "page-metadata");
  }

  const resolved = [];
  for (const call of requests) {
    const wrapper = wrappers.get(call.name);
    const operation = resolveCall(call, wrapper, mappings);
    const method = `call-scan:${wrapper.effect}`;
    if (Array.isArray(operation)) {
      const [kind, reason] = operation;
      addGap(kind, reason, call.location, method);
    } else if (feature) {
      resolved.push({ operation, location: call.location, method });
    }
  }
  return { feature, calls: resolved, gaps };
}

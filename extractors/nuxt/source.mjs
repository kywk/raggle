import { readFileSync, readdirSync, realpathSync, statSync } from "node:fs";
import { dirname, extname, isAbsolute, join, relative, resolve, sep } from "node:path";
import { parse as parseScript } from "@babel/parser";
import babelTraverse from "@babel/traverse";
import { parse as parseVue } from "@vue/compiler-sfc";

const { default: traverse } = babelTraverse;
const SCRIPT_LANGS = ["ts", "js", "tsx", "jsx", "mts", "mjs", "cts", "cjs"];
const EXTENSIONS = [...SCRIPT_LANGS.map((lang) => "." + lang), ".vue"];

export function unwrap(node) {
  while (["TSAsExpression", "TSSatisfiesExpression", "TSNonNullExpression", "TSTypeAssertion"].includes(node?.type)) {
    node = node.expression;
  }
  return node;
}

export function stringValue(node) {
  const value = unwrap(node);
  if (value?.type === "StringLiteral") return value.value;
  if (value?.type === "TemplateLiteral" && value.expressions.length === 0) return value.quasis[0].value.cooked;
}

function sourceModule(text, file) {
  const vue = file.endsWith(".vue");
  const module = { file, programs: [], gaps: [], exports: new Map() };
  const method = vue ? "page-parse" : "module-parse";
  const kind = vue ? "page_parse_error" : "module_parse_error";
  const addGap = (gapKind, reason, location) => module.gaps.push({ file, kind: gapKind, reason, location, method });
  let blocks = [{ content: text, lang: extname(file).slice(1), line: 1, column: 0 }];
  if (vue) {
    const { descriptor, errors } = parseVue(text, { filename: file, sourceMap: false });
    if (errors.length) {
      const start = errors[0].loc?.start;
      addGap(kind, "無法解析 Vue 元件。", start && { line: start.line, column: start.column - 1 });
      return module;
    }
    blocks = [descriptor.script, descriptor.scriptSetup].filter(Boolean).map((block) => ({
      content: block.content, lang: block.lang ?? "js", src: block.src,
      line: block.loc.start.line, column: block.loc.start.column - 1,
    }));
  }

  for (const { content, lang, src, line, column } of blocks) {
    if (src || !SCRIPT_LANGS.includes(lang)) {
      addGap("unsupported_script", "無法掃描此指令碼類型或外部來源。", { line, column });
      continue;
    }
    try {
      const plugins = [];
      if (["ts", "tsx", "mts", "cts"].includes(lang)) plugins.push("typescript");
      if (lang.endsWith("x")) plugins.push("jsx");
      const ast = parseScript(content, { sourceType: "module", startLine: line, startColumn: column, plugins });
      traverse(ast, {
        Program(path) {
          module.programs.push(path);
          path.stop();
        },
      });
    } catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
      const reason = vue ? "無法解析頁面的 JavaScript 或 TypeScript。" : "無法解析模組的 JavaScript 或 TypeScript。";
      addGap(kind, reason, error.loc);
    }
  }
  module.programs.sort((a, b) => (
    a.node.loc.start.line - b.node.loc.start.line || a.node.loc.start.column - b.node.loc.start.column
  ));
  if (!vue) indexExports(module);
  return module;
}

function indexExports(module) {
  for (const program of module.programs) {
    for (const statement of program.get("body")) {
      if (statement.isExportDefaultDeclaration()) {
        module.exports.set("default", { path: statement });
      } else if (statement.isExportNamedDeclaration() && statement.node.exportKind !== "type") {
        const declaration = statement.get("declaration");
        for (const name of Object.keys(declaration.getOuterBindingIdentifiers())) {
          module.exports.set(name, { binding: program.scope.getBinding(name) });
        }
        for (const specifier of statement.node.specifiers) {
          if (specifier.type !== "ExportSpecifier" || specifier.exportKind === "type") continue;
          const name = specifier.exported.name ?? specifier.exported.value;
          const local = specifier.local.name ?? specifier.local.value;
          const request = statement.node.source?.value;
          module.exports.set(name, request
            ? { request, name: local, location: specifier.loc.start }
            : { binding: program.scope.getBinding(local), location: specifier.loc.start });
        }
      }
    }
  }
}

export function createSourceLoader(root, { srcDir, autoImportDirs }) {
  root = realpathSync(root);
  const sourceRoot = resolve(root, srcDir);
  const modules = new Map();
  const imports = new Map();
  let autoImports;

  function withinRoot(path) {
    const rel = relative(root, path);
    return rel !== ".." && !rel.startsWith(".." + sep) && !isAbsolute(rel);
  }

  function existingPath(path, isType) {
    if (!withinRoot(path)) return null;
    try {
      const real = realpathSync(path);
      return withinRoot(real) && isType(statSync(real)) ? real : null;
    } catch (error) {
      if (["ENOENT", "ENOTDIR", "ELOOP"].includes(error.code)) return null;
      throw error;
    }
  }

  function load(file) {
    if (!modules.has(file)) {
      modules.set(file, sourceModule(readFileSync(resolve(root, file), "utf8"), file));
    }
    return modules.get(file);
  }

  const relativeFile = (path) => relative(root, path).split(sep).join("/");

  function resolveImport(from, request) {
    const key = JSON.stringify([from, request]);
    if (imports.has(key)) return imports.get(key);

    let base;
    if (request.startsWith("./") || request.startsWith("../")) {
      base = resolve(root, dirname(from), request);
    } else if (request.startsWith("~/") || request.startsWith("@/")) {
      base = resolve(sourceRoot, request.slice(2));
    } else {
      return undefined;
    }
    const extension = extname(base);
    if (extension && !EXTENSIONS.includes(extension)) return undefined;
    const candidates = extension ? [base] : [
      ...EXTENSIONS.map((suffix) => base + suffix),
      ...EXTENSIONS.map((suffix) => join(base, "index" + suffix)),
    ];
    let path;
    for (const candidate of candidates) {
      path = existingPath(candidate, (info) => info.isFile());
      if (path) break;
    }
    const file = path ? relativeFile(path) : null;
    imports.set(key, file);
    return file;
  }

  function findAutoImports(name) {
    if (!autoImports) {
      autoImports = new Map();
      for (const directory of new Set(autoImportDirs)) {
        const path = existingPath(resolve(root, directory), (info) => info.isDirectory());
        if (!path) continue;
        const files = readdirSync(path, { withFileTypes: true }).filter((entry) => entry.isFile())
          .map((entry) => entry.name).sort();
        for (const name of files) {
          const extension = extname(name);
          if (!SCRIPT_LANGS.includes(extension.slice(1)) || /\.d\.[cm]?ts$/u.test(name)) continue;
          const file = relativeFile(join(path, name));
          for (const exported of load(file).exports.keys()) {
            const local = exported === "default"
              ? name.slice(0, -extension.length).replace(/-([a-z])/gu, (_, letter) => letter.toUpperCase())
              : exported;
            if (!autoImports.has(local)) autoImports.set(local, []);
            const matches = autoImports.get(local);
            if (!matches.some((match) => match.file === file && match.name === exported)) {
              matches.push({ file, name: exported });
            }
          }
        }
      }
    }
    return autoImports.get(name) ?? [];
  }

  return { load, resolveImport, findAutoImports };
}

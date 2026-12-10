import { stringValue, unwrap } from "./source.mjs";

function importedBinding(binding) {
  const path = binding?.path;
  if (!path?.isImportSpecifier() && !path?.isImportDefaultSpecifier() && !path?.isImportNamespaceSpecifier()) return null;
  const declaration = path.parentPath.node;
  const { imported, importKind } = path.node;
  if (declaration.importKind === "type" || importKind === "type") return null;
  return {
    request: declaration.source.value,
    name: imported?.name ?? imported?.value ?? (path.isImportDefaultSpecifier() ? "default" : null),
  };
}

function memberName(node) {
  return node.computed ? stringValue(node.property) : node.property.name;
}

function wrapperName(callee, scope, wrappers) {
  if (callee?.type === "Identifier") {
    const imported = importedBinding(scope.getBinding(callee.name));
    if (wrappers.has(imported?.name)) return imported.name;
    if (wrappers.has(callee.name)) return callee.name;
  } else if (["MemberExpression", "OptionalMemberExpression"].includes(callee?.type) && callee.object.type === "Identifier") {
    const imported = importedBinding(scope.getBinding(callee.object.name));
    const name = memberName(callee);
    if (imported?.name === null && wrappers.has(name)) return name;
  }
}

const siteKey = ({ file, location }) => JSON.stringify([file, location?.line, location?.column]);
const targetKey = ({ file, name }) => JSON.stringify([file, name]);

export function tracePage(pageFile, loader, { wrappers, maxImportDepth }) {
  const declarations = [];
  const requests = new Map();
  const gaps = new Map();
  const overDepth = new Map();
  const queue = [{ file: pageFile, name: null, chain: [], depth: 0 }];
  const scheduled = new Set(queue.map(targetKey));
  const scanned = new Set();
  const wrapperCallees = new WeakSet();

  function addGap(kind, reason, site, chain) {
    const key = JSON.stringify([kind, reason, siteKey(site)]);
    if (!gaps.has(key)) gaps.set(key, { ...site, kind, reason, chain });
  }

  function follow(target, job, site, chain) {
    const next = {
      file: target.file,
      name: target.file.endsWith(".vue") ? null : target.name,
      chain: [...chain, site],
      depth: job.depth + 1,
    };
    const key = targetKey(next);
    if (scheduled.has(key)) return;
    if (next.depth > maxImportDepth) {
      if (!overDepth.has(key)) overDepth.set(key, { site, chain, next });
      return;
    }
    scheduled.add(key);
    queue.push(next);
  }

  function followImport(request, name, job, site, chain) {
    if (request === "#imports" && name) {
      followAutoImport(name, job, site, chain, true);
      return;
    }
    const file = loader.resolveImport(job.file, request);
    if (file) follow({ file, name }, job, site, chain);
    else if (file === null) addGap("unresolved_import", `無法解析本機匯入 ${request}。`, site, chain);
  }

  function followAutoImport(name, job, site, chain, explicit = false) {
    const candidates = loader.findAutoImports(name);
    if (candidates.length === 1) {
      follow(candidates[0], job, site, chain);
    } else if (candidates.length || explicit) {
      const reason = candidates.length ? `auto-import ${name} 有多個來源。` : `找不到 auto-import ${name}。`;
      addGap("unresolved_import", reason, site, chain);
    }
  }

  // Visit the shortest import chains first so a longer path cannot exhaust a shared module's depth budget.
  for (const job of queue) {
    const module = loader.load(job.file);
    const { file, chain } = job;
    for (const gap of module.gaps) addGap(gap.kind, gap.reason, gap, chain);

    const regions = [];
    const siteAt = (node, method = "import-scan") => ({ file, location: node.loc.start, method });
    function followBinding(binding, site, chain) {
      const imported = importedBinding(binding);
      if (imported?.name) {
        followImport(imported.request, imported.name, job, site, chain);
      } else if (binding?.path.isFunctionDeclaration() || binding?.path.isVariableDeclarator()) {
        regions.push({ path: binding.path, chain: site ? [...chain, site] : chain });
      }
    }

    if (job.name === null) {
      for (const path of module.programs) regions.push({ path, chain });
    } else {
      const exported = module.exports.get(job.name);
      if (exported?.request) {
        const site = { file, location: exported.location, method: "import-scan" };
        followImport(exported.request, exported.name, job, site, chain);
      } else if (exported?.binding) {
        const site = exported.location && { file, location: exported.location, method: "import-scan" };
        followBinding(exported.binding, site, chain);
      } else if (exported?.path) {
        regions.push({ path: exported.path, chain });
      } else if (!module.gaps.length) {
        const site = chain.at(-1);
        addGap("unresolved_import", `${file} 沒有可追蹤的匯出 ${job.name}。`, site, chain.slice(0, -1));
      }
    }

    for (const region of regions) {
      if (scanned.has(region.path.node)) continue;
      scanned.add(region.path.node);
      const chain = region.chain;
      region.path.traverse({
        ImportDeclaration(path) {
          const { node } = path;
          if (node.importKind === "type") return;
          const request = node.source.value;
          const importedFile = loader.resolveImport(file, request);
          if (importedFile?.endsWith(".vue") || request.endsWith(".vue")) {
            followImport(request, null, job, siteAt(node), chain);
          }
        },
        "CallExpression|OptionalCallExpression"(path) {
          const { node } = path;
          const callee = unwrap(node.callee);
          if (callee?.type === "Import") {
            const request = stringValue(node.arguments[0]);
            if (typeof request !== "string" || request.startsWith(".") || request.startsWith("~/") || request.startsWith("@/")) {
              addGap("dynamic_import", "執行期匯入無法納入靜態追蹤。", siteAt(node), chain);
            }
            return;
          }
          if (file === pageFile && callee?.type === "Identifier" && callee.name === "definePageMeta") {
            declarations.push({ arguments: node.arguments, location: node.loc.start });
            return;
          }
          const name = wrapperName(callee, path.scope, wrappers);
          if (!name) return;
          wrapperCallees.add(callee);
          const site = siteAt(node, `call-scan:${wrappers.get(name).effect}`);
          const key = siteKey(site);
          if (!requests.has(key)) requests.set(key, { ...site, name, arguments: node.arguments, chain });
        },
        ReferencedIdentifier(path) {
          if (!path.isIdentifier()) return;
          const access = path.parentPath;
          const member = (access.isMemberExpression() || access.isOptionalMemberExpression()) && path.key === "object";
          if (wrapperCallees.has(path.node) || (member && wrapperCallees.has(access.node))) return;

          const name = path.node.name;
          const binding = path.scope.getBinding(name);
          const imported = importedBinding(binding);
          const site = siteAt(path.node);
          if (imported?.name === null) {
            if (!member) return;
            const property = memberName(access.node);
            if (property !== undefined) followImport(imported.request, property, job, site, chain);
            else if ((access.parentPath.isCallExpression() || access.parentPath.isOptionalCallExpression())
              && access.key === "callee") {
              addGap("dynamic_call", `${name} 的呼叫目標無法靜態解析。`, siteAt(access.parentPath.node), chain);
            }
          } else if (imported) {
            followImport(imported.request, imported.name, job, site, chain);
          } else if (binding) {
            if (binding.path.node === region.path.node
              || binding.path.findParent((parent) => parent.node === region.path.node)) return;
            followBinding(binding, site, chain);
          } else {
            followAutoImport(name, job, site, chain);
          }
        },
      });
    }
  }

  for (const [key, { site, chain, next }] of overDepth) {
    if (scheduled.has(key)) continue;
    addGap("import_depth_limit", `追蹤 ${next.file} 超過匯入深度上限 ${maxImportDepth}。`, site, chain);
  }
  return { declarations, requests: [...requests.values()], gaps: [...gaps.values()] };
}
